#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""operit-pc-bridge agent

在电脑上跑一个只监听回环地址的小服务，把「读文件 / 写文件 / 执行命令 / 截屏 /
系统信息」这几件事包成 JSON 接口。外面怎么进来由 tunnel 决定，agent 自己不开公网。

只依赖 Python 3 标准库。

用法：
    python agent.py --token <TOKEN> --port 8765
"""

import argparse
import base64
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = ""
MAX_OUTPUT = 1 << 20  # 1MB，超过就截断，防止把手机端撑爆
ALLOW_EXEC = True
SHELL = None


def default_shell():
    if platform.system() == "Windows":
        return ["powershell", "-NoProfile", "-Command"]
    return ["/bin/bash", "-lc"]


def run_cmd(cmd, timeout=30, cwd=None):
    try:
        p = subprocess.run(
            SHELL + [cmd],
            capture_output=True,
            timeout=timeout,
            cwd=cwd,
        )
        out = p.stdout.decode("utf-8", "replace")
        err = p.stderr.decode("utf-8", "replace")
        code = p.returncode
    except subprocess.TimeoutExpired:
        return {"exit": -1, "stdout": "", "stderr": "timeout after %ss" % timeout}
    except Exception as e:  # noqa: BLE001
        return {"exit": -2, "stdout": "", "stderr": "%s: %s" % (type(e).__name__, e)}

    def clip(s):
        return s if len(s) <= MAX_OUTPUT else s[:MAX_OUTPUT] + "\n...[truncated]"

    return {"exit": code, "stdout": clip(out), "stderr": clip(err)}


def screenshot():
    system = platform.system()
    tmp = os.path.join(tempfile.gettempdir(), "pcbridge_shot_%d.png" % int(time.time()))
    if system == "Windows":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
            "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
            "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
            "$g=[System.Drawing.Graphics]::FromImage($bmp);"
            "$g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size);"
            "$bmp.Save('%s',[System.Drawing.Imaging.ImageFormat]::Png);" % tmp.replace("\\", "\\\\")
        )
        run_cmd(ps, timeout=20)
    elif system == "Darwin":
        run_cmd("screencapture -x '%s'" % tmp, timeout=20)
    else:
        for tool in ("grim", "scrot", "import"):
            r = run_cmd("command -v %s" % tool, timeout=5)
            if r["exit"] == 0 and r["stdout"].strip():
                if tool == "grim":
                    run_cmd("grim '%s'" % tmp, timeout=20)
                elif tool == "scrot":
                    run_cmd("scrot -o '%s'" % tmp, timeout=20)
                else:
                    run_cmd("import -window root '%s'" % tmp, timeout=20)
                break
    if not os.path.exists(tmp):
        return None
    with open(tmp, "rb") as f:
        data = f.read()
    try:
        os.remove(tmp)
    except OSError:
        pass
    return data


def system_info():
    return {
        "hostname": platform.node(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "user": os.environ.get("USER") or os.environ.get("USERNAME") or "",
        "cwd": os.getcwd(),
        "time": int(time.time()),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "pcbridge/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静音，日志交给调用方
        pass

    def _send(self, code, payload, ctype="application/json"):
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, bytes):
            body = payload
        else:
            body = str(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _authed(self):
        if self.headers.get("X-Device-Token") == TOKEN:
            return True
        self._send(401, {"error": "bad token"})
        return False

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return {}

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/health":
            self._send(200, {"ok": True, "agent": "pcbridge", "exec": ALLOW_EXEC})
            return
        if not self._authed():
            return
        if path == "/info":
            self._send(200, system_info())
        elif path == "/screenshot":
            img = screenshot()
            if img is None:
                self._send(500, {"error": "screenshot failed"})
            else:
                self._send(200, img, ctype="image/png")
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if not self._authed():
            return
        path = self.path.split("?")[0]
        body = self._body()

        if path == "/exec":
            if not ALLOW_EXEC:
                self._send(403, {"error": "exec disabled"})
                return
            cmd = body.get("cmd") or ""
            if not cmd:
                self._send(400, {"error": "missing cmd"})
                return
            timeout = int(body.get("timeout") or 30)
            cwd = body.get("cwd") or None
            self._send(200, run_cmd(cmd, timeout=timeout, cwd=cwd))

        elif path == "/read":
            fp = body.get("path") or ""
            if not fp or not os.path.isfile(fp):
                self._send(404, {"error": "no such file"})
                return
            size = os.path.getsize(fp)
            if size > 8 << 20:
                self._send(413, {"error": "file too large", "size": size})
                return
            with open(fp, "rb") as f:
                data = f.read()
            try:
                self._send(200, {"path": fp, "text": data.decode("utf-8")})
            except UnicodeDecodeError:
                self._send(200, {"path": fp, "b64": base64.b64encode(data).decode()})

        elif path == "/write":
            fp = body.get("path") or ""
            if not fp:
                self._send(400, {"error": "missing path"})
                return
            os.makedirs(os.path.dirname(os.path.abspath(fp)), exist_ok=True)
            if body.get("b64"):
                data = base64.b64decode(body["b64"])
            else:
                data = (body.get("text") or "").encode("utf-8")
            with open(fp, "wb") as f:
                f.write(data)
            self._send(200, {"ok": True, "path": fp, "bytes": len(data)})

        elif path == "/ls":
            fp = body.get("path") or "."
            if not os.path.isdir(fp):
                self._send(404, {"error": "no such dir"})
                return
            items = []
            for name in sorted(os.listdir(fp))[:500]:
                full = os.path.join(fp, name)
                try:
                    st = os.stat(full)
                    items.append(
                        {
                            "name": name,
                            "dir": os.path.isdir(full),
                            "size": st.st_size,
                            "mtime": int(st.st_mtime),
                        }
                    )
                except OSError:
                    continue
            self._send(200, {"path": os.path.abspath(fp), "items": items})

        else:
            self._send(404, {"error": "not found"})


def main():
    global TOKEN, ALLOW_EXEC, SHELL
    ap = argparse.ArgumentParser()
    ap.add_argument("--token", default=os.environ.get("PCBRIDGE_TOKEN", ""))
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-exec", action="store_true", help="只允许文件与截屏")
    args = ap.parse_args()

    if not args.token:
        print("缺少 token。用 --token 或环境变量 PCBRIDGE_TOKEN 指定。", file=sys.stderr)
        sys.exit(2)

    TOKEN = args.token
    ALLOW_EXEC = not args.no_exec
    SHELL = default_shell()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print("pcbridge agent listening on %s:%d exec=%s" % (args.host, args.port, ALLOW_EXEC))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
