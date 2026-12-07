#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""operit-pc-bridge / registry

中继上的设备登记表。电脑的 tunnel 一起来就报到，AI 只需要问「home-pc 现在在
哪个端口」，不用知道对方的 IP，也不用扫网段。

    GET  /resolve/<device>   查设备当前端口
    POST /register           设备心跳登记 {"device":"home-pc","port":9101}
    GET  /devices            列出全部

只监听回环，前面套 nginx 或 Tailscale 都行，别直接暴露到公网。
"""

import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {}
LOCK = threading.Lock()
TOKEN = ""
TTL = 90  # 秒，超过就算离线


def load(path):
    if not path or not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        with LOCK:
            STATE.update(data)
    except Exception:  # noqa: BLE001
        pass


def save(path):
    if not path:
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(STATE, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


class Handler(BaseHTTPRequestHandler):
    server_version = "pcbridge-registry/0.1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _ok(self):
        if not TOKEN:
            return True
        if self.headers.get("X-Registry-Token") == TOKEN:
            return True
        self._send(401, {"error": "bad token"})
        return False

    def do_GET(self):  # noqa: N802
        if not self._ok():
            return
        path = self.path.split("?")[0]
        now = int(time.time())

        if path == "/devices":
            with LOCK:
                out = [
                    {
                        "device": k,
                        "port": v["port"],
                        "age": now - v["ts"],
                        "online": (now - v["ts"]) <= TTL,
                        "note": v.get("note", ""),
                    }
                    for k, v in STATE.items()
                ]
            out.sort(key=lambda x: x["device"])
            self._send(200, {"count": len(out), "devices": out})
            return

        if path.startswith("/resolve/"):
            name = path[len("/resolve/"):]
            with LOCK:
                v = STATE.get(name)
            if not v:
                self._send(404, {"error": "unknown device", "device": name})
                return
            age = now - v["ts"]
            self._send(
                200,
                {
                    "device": name,
                    "port": v["port"],
                    "age": age,
                    "online": age <= TTL,
                    "note": v.get("note", ""),
                },
            )
            return

        self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if not self._ok():
            return
        path = self.path.split("?")[0]
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:  # noqa: BLE001
            self._send(400, {"error": "bad json"})
            return

        if path == "/register":
            name = (body.get("device") or "").strip()
            port = body.get("port")
            if not name or not isinstance(port, int):
                self._send(400, {"error": "need device and port"})
                return
            with LOCK:
                STATE[name] = {
                    "port": port,
                    "ts": int(time.time()),
                    "note": body.get("note", ""),
                }
                snapshot = dict(STATE)
            try:
                save(ARGS.state)
            except Exception:  # noqa: BLE001
                pass
            self._send(200, {"ok": True, "device": name, "port": port, "devices": len(snapshot)})
            return

        self._send(404, {"error": "not found"})


ARGS = None


def main():
    global TOKEN, TTL, ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--token", default=os.environ.get("REGISTRY_TOKEN", ""))
    ap.add_argument("--ttl", type=int, default=90)
    ap.add_argument("--state", default="registry.json")
    ARGS = ap.parse_args()

    TOKEN = ARGS.token
    TTL = ARGS.ttl
    load(ARGS.state)

    srv = ThreadingHTTPServer((ARGS.host, ARGS.port), Handler)
    print("registry listening on %s:%d ttl=%ds" % (ARGS.host, ARGS.port, TTL))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()