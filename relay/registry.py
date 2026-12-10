#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""operit-pc-bridge / registry 2.0
中继上的设备登记表。电脑的隧道一起来就报到，AI 只需要问「home-pc 现在怎么进」，
不用知道对方 IP，也不用扫网段。

    POST /register            心跳登记 {device, port, agent_port, addresses[], note}
    GET  /resolve/<device>    返回可尝试的入口，直连在前、中继兜底
    GET  /devices             列出全部
    POST /unregister          主动下线

只监听回环，前面套 nginx 或 Tailscale 都行，别直接暴露到公网。
"""
import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "2.0.0"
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


def host_of(headers):
    h = headers.get("Host") or ""
    return h.rsplit(":", 1)[0] if h else ""


def entry(name, v, now, relay_host=""):
    age = now - v["ts"]
    addresses = v.get("addresses") or []
    agent_port = v.get("agent_port") or 0
    # 直连顺序统一：Tailscale 优先，其次局域网，最后其他。
    rank = {"tailscale": 0, "lan": 1, "other": 2}
    ordered = sorted(
        [a for a in addresses if isinstance(a, dict) and a.get("ip")],
        key=lambda a: rank.get(a.get("kind") or "other", 2),
    )
    candidates = []
    for a in ordered:
        ip = a["ip"]
        kind = a.get("kind") or "other"
        if agent_port:
            candidates.append(
                {"url": "http://%s:%d" % (ip, agent_port), "kind": kind, "via": "direct"}
            )
    if relay_host:
        candidates.append(
            {"url": "http://%s:%d" % (relay_host, v["port"]), "kind": "relay", "via": "relay"}
        )
    return {
        "device": name,
        "port": v["port"],
        "agent_port": agent_port,
        "age": age,
        "online": age <= TTL,
        "note": v.get("note", ""),
        "version": v.get("version", ""),
        "addresses": addresses,
        "candidates": candidates,
        "best": candidates[0]["url"] if candidates else "",
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "pcbridge-registry/" + VERSION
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
        relay = host_of(self.headers)
        if path == "/health":
            self._send(200, {"ok": True, "registry": VERSION, "devices": len(STATE), "ttl": TTL})
            return
        if path == "/devices":
            with LOCK:
                out = [entry(k, v, now, relay) for k, v in STATE.items()]
            out.sort(key=lambda x: x["device"])
            self._send(200, {"version": VERSION, "count": len(out), "devices": out})
            return
        if path.startswith("/resolve/"):
            name = path[len("/resolve/"):]
            with LOCK:
                v = STATE.get(name)
            if not v:
                self._send(404, {"error": "unknown device", "device": name})
                return
            self._send(200, entry(name, v, now, relay))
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
            addresses = body.get("addresses")
            if not isinstance(addresses, list):
                addresses = []
            clean = []
            for a in addresses[:8]:
                if isinstance(a, dict) and a.get("ip"):
                    clean.append({"ip": str(a["ip"]), "kind": str(a.get("kind") or "other")})
            try:
                agent_port = int(body.get("agent_port") or 0)
            except (TypeError, ValueError):
                agent_port = 0
            with LOCK:
                STATE[name] = {
                    "port": port,
                    "agent_port": agent_port,
                    "addresses": clean,
                    "ts": int(time.time()),
                    "note": body.get("note", ""),
                    "version": str(body.get("version") or ""),
                }
                snapshot = len(STATE)
            try:
                save(ARGS.state)
            except Exception:  # noqa: BLE001
                pass
            self._send(
                200,
                {"ok": True, "device": name, "port": port, "addresses": len(clean), "devices": snapshot},
            )
            return

        if path == "/unregister":
            name = (body.get("device") or "").strip()
            with LOCK:
                existed = STATE.pop(name, None)
            if existed:
                try:
                    save(ARGS.state)
                except Exception:  # noqa: BLE001
                    pass
            self._send(200, {"ok": True, "device": name, "removed": bool(existed)})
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
    print("registry %s listening on %s:%d ttl=%ds devices=%d" % (VERSION, ARGS.host, ARGS.port, TTL, len(STATE)))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()