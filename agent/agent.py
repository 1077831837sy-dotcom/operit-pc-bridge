#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""operit-pc-bridge agent
在本机跑一个只监听回环地址的小服务，把「读文件 / 写文件 / 执行命令 / 截屏 /
系统信息」这几件事包成 JSON 接口。外面怎么进来由 tunnel 决定，agent 自己不开公网。

只依赖 Python 3 标准库。

用法：
    python agent.py --token <TOKEN> --port 8765

2.0：
    - /health 带版本和运行时长，手机端可以据此判断对面是不是活的、是不是新版
    - /info 带本机可用地址（局域网 / Tailscale），给中继登记用，跨网络时先试直连
    - /ls 支持 GET ?path= ，和 README 写的一致
    - 设备标识统一用 hostname，IP 变了也不影响寻址
"""

import argparse
import base64
import json
import logging
import os
import platform
import socket
import subprocess
import sys
import tempfile
import time
from logging.handlers import RotatingFileHandler
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "2.0.0"
LOG = logging.getLogger("pcbridge")
TOKEN = ""
MAX_OUTPUT = 1 << 20  # 1MB，超过就截断，防止把手机端撑爆
MAX_TIMEOUT = 600
ALLOW_EXEC = True
SHELL = None
START_TS = int(time.time())


def setup_logging(path, level="info", max_bytes=2 << 20, backups=3):
    LOG.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%dT%H:%M:%S%z")
    if not LOG.handlers:
        handler = None
        if path:
            try:
                d = os.path.dirname(os.path.abspath(path))
                if d:
                    os.makedirs(d, exist_ok=True)
                handler = RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
            except Exception as e:  # noqa: BLE001
                print("log file unusable (%s), falling back to stderr" % e, file=sys.stderr)
        if handler is None:
            handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(fmt)
        LOG.addHandler(handler)
    LOG.propagate = False
    return LOG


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


def _ip_kind(ip):
    if ip.startswith("100."):
        return "tailscale"
    if ip.startswith("192.168.") or ip.startswith("10."):
        return "lan"
    if ip.startswith("172."):
        try:
            second = int(ip.split(".")[1])
        except (IndexError, ValueError):
            return "other"
        if 16 <= second <= 31:
            return "lan"
    if ip.startswith("169.254."):
        return "linklocal"
    return "other"


def local_addresses():
    """本机可被外部访问的 IPv4，Tailscale 地址排前面。"""
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass

    out = []
    for ip in ips:
        if ip.startswith("127.") or ip == "0.0.0.0":
            continue
        out.append({"ip": ip, "kind": _ip_kind(ip)})
    order = {"tailscale": 0, "lan": 1, "other": 2, "linklocal": 3}
    out.sort(key=lambda x: (order.get(x["kind"], 9), x["ip"]))
    return out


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
        "agent": "pcbridge",
        "version": VERSION,
        "hostname": platform.node(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "user": os.environ.get("USER") or os.environ.get("USERNAME") or "",
        "cwd": os.getcwd(),
        "time": int(time.time()),
        "uptime": int(time.time()) - START_TS,
        "addresses": local_addresses(),
    }


def list_dir(fp):
    if not os.path.isdir(fp):
        return None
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
    return {"path": os.path.abspath(fp), "items": items}


def parse_qs(path):
    if "?" not in path:
        return {}
    out = {}
    for part in path.split("?", 1)[1].split("&"):
        if not part:
            continue
        k, _, v = part.partition("=")
        out[k] = v
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "pcbridge/" + VERSION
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
        dur = int((time.time() - getattr(self, "_t0", time.time())) * 1000)
        LOG.info(
            "%s %s %s -> %d %dms %dB",
            self.command or "-",
            self.path or "-",
            getattr(self, "client_address", ("-",))[0],
            code,
            dur,
            len(body),
        )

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
        self._t0 = time.time()
        raw_path = self.path
        path = raw_path.split("?")[0]
        if path == "/health":
            self._send(
                200,
                {
                    "ok": True,
                    "agent": "pcbridge",
                    "version": VERSION,
                    "exec": ALLOW_EXEC,
                    "uptime": int(time.time()) - START_TS,
                },
            )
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
        elif path == "/ls":
            q = parse_qs(raw_path)
            res = list_dir(q.get("path") or ".")
            if res is None:
                self._send(404, {"error": "no such dir"})
            else:
                self._send(200, res)
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        self._t0 = time.time()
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
            try:
                timeout = int(body.get("timeout") or 30)
            except (TypeError, ValueError):
                timeout = 30
            timeout = max(1, min(timeout, MAX_TIMEOUT))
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
            res = list_dir(body.get("path") or ".")
            if res is None:
                self._send(404, {"error": "no such dir"})
            else:
                self._send(200, res)

        else:
            self._send(404, {"error": "not found"})


def _load_token_file():
    path = os.environ.get("PCBRIDGE_TOKEN_FILE") or os.path.join(os.path.expanduser("~"), ".pcbridge-token")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def main():
    global TOKEN, ALLOW_EXEC, SHELL
    ap = argparse.ArgumentParser()
    ap.add_argument("--token", default=os.environ.get("PCBRIDGE_TOKEN", ""))
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-exec", action="store_true", help="只允许文件与截屏")
    ap.add_argument(
        "--log-file",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent.log"),
        help="日志文件，传空串则只输出到 stderr",
    )
    ap.add_argument("--log-level", default=os.environ.get("PCBRIDGE_LOG_LEVEL", "info"))
    ap.add_argument("--log-max-bytes", type=int, default=2 << 20)
    ap.add_argument("--log-backups", type=int, default=3)
    args = ap.parse_args()

    if not args.token:
        args.token = _load_token_file()

    if not args.token:
        print("缺少 token。用 --token、环境变量 PCBRIDGE_TOKEN 或 ~/.pcbridge-token 指定。", file=sys.stderr)
        sys.exit(2)

    setup_logging(args.log_file, args.log_level, args.log_max_bytes, args.log_backups)
    TOKEN = args.token
    ALLOW_EXEC = not args.no_exec
    SHELL = default_shell()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(
        "pcbridge agent %s listening on %s:%d exec=%s"
        % (VERSION, args.host, args.port, ALLOW_EXEC)
    )
    LOG.info(
        "pcbridge agent %s listening on %s:%d exec=%s pid=%d",
        VERSION,
        args.host,
        args.port,
        ALLOW_EXEC,
        os.getpid(),
    )
    addrs = ", ".join("%s(%s)" % (a["ip"], a["kind"]) for a in local_addresses())
    if addrs:
        print("local addresses: %s" % addrs)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        LOG.info("shutdown")


if __name__ == "__main__":
    main()
