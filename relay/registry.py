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
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "2.0.0"
STATE = {}
LOCK = threading.Lock()
TOKEN = ""
TTL = 90  # 秒，超过就算离线
SCHEME = "http"
RATE_WRITE = 60   # 每分钟写操作上限（/register、/unregister），0 = 关闭
RATE_READ = 240   # 每分钟读操作上限
RATE_WINDOW = 60.0
RATE_HITS = {}
RATE_LOCK = threading.Lock()


def rate_allow(ip, bucket, limit):
    """滑动窗口限速，返回 (是否放行, 建议等待秒数)。"""
    if limit <= 0:
        return True, 0
    now = time.time()
    key = (ip, bucket)
    with RATE_LOCK:
        q = RATE_HITS.setdefault(key, [])
        cutoff = now - RATE_WINDOW
        while q and q[0] < cutoff:
            q.pop(0)
        if len(q) >= limit:
            return False, int(q[0] + RATE_WINDOW - now) + 1
        q.append(now)
        if len(RATE_HITS) > 4096:
            for k in [k for k, v in RATE_HITS.items() if not v or v[-1] < cutoff]:
                RATE_HITS.pop(k, None)
        return True, 0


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
            {"url": "%s://%s:%d" % (SCHEME, relay_host, v["port"]), "kind": "relay", "via": "relay"}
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

    def _rate(self, bucket, limit):
        ip = self.client_address[0] if self.client_address else "-"
        allowed, retry = rate_allow(ip, bucket, limit)
        if allowed:
            return True
        self._send(429, {"error": "rate limited", "retry_after": retry, "bucket": bucket})
        return False

    def _ok(self):
        if not TOKEN:
            return True
        if self.headers.get("X-Registry-Token") == TOKEN:
            return True
        self._send(401, {"error": "bad token"})
        return False

    def do_GET(self):  # noqa: N802
        if not self._rate("read", RATE_READ):
            return
        path = self.path.split("?")[0]
        # /health 免鉴权，用来做存活探测
        if path == "/health":
            self._send(200, {"ok": True, "registry": VERSION, "devices": len(STATE), "ttl": TTL})
            return
        if not self._ok():
            return
        now = int(time.time())
        relay = host_of(self.headers)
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
        if not self._rate("write", RATE_WRITE):
            return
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
    global TOKEN, TTL, ARGS, RATE_WRITE, RATE_READ, SCHEME
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--token", default=os.environ.get("REGISTRY_TOKEN", ""))
    ap.add_argument("--ttl", type=int, default=90)
    ap.add_argument("--state", default="registry.json")
    ap.add_argument("--rate-limit", type=int, default=60, help="每分钟写操作上限，0 关闭")
    ap.add_argument("--rate-read", type=int, default=240, help="每分钟读操作上限，0 关闭")
    ap.add_argument("--tls-cert", default=os.environ.get("PCB_REGISTRY_TLS_CERT", ""))
    ap.add_argument("--tls-key", default=os.environ.get("PCB_REGISTRY_TLS_KEY", ""))
    ap.add_argument("--tls-ca", default=os.environ.get("PCB_REGISTRY_TLS_CA", ""), help="给了就要求客户端证书")
    ARGS = ap.parse_args()
    TOKEN = ARGS.token
    TTL = ARGS.ttl
    RATE_WRITE = max(0, ARGS.rate_limit)
    RATE_READ = max(0, ARGS.rate_read)
    load(ARGS.state)
    srv = ThreadingHTTPServer((ARGS.host, ARGS.port), Handler)
    if ARGS.tls_cert or ARGS.tls_key:
        if not (ARGS.tls_cert and ARGS.tls_key):
            ap.error("--tls-cert 与 --tls-key 必须成对")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(ARGS.tls_cert, ARGS.tls_key)
        if ARGS.tls_ca:
            ctx.verify_mode = ssl.CERT_REQUIRED
            ctx.load_verify_locations(ARGS.tls_ca)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        SCHEME = "https"
    print(
        "registry %s listening on %s://%s:%d ttl=%ds devices=%d rate=%d/%d per %ds"
        % (VERSION, SCHEME, ARGS.host, ARGS.port, TTL, len(STATE), RATE_WRITE, RATE_READ, int(RATE_WINDOW))
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()