#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sdk/python/pcbridge_client.py 的黑盒测试。只用标准库。

    python3 tests/test_sdk.py

用一个假 agent + 真 registry 子进程，走完整候选链。
"""
import json
import os
import socket
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "sdk", "python"))

from test_registry import Registry  # noqa: E402
from pcbridge_client import PCBridge, PCBridgeError  # noqa: E402

DEV_TOKEN = "dev-token"
REG_TOKEN = "test-token"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class AgentHandler(BaseHTTPRequestHandler):
    seen = []

    def _json(self, code, obj):
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _guard(self):
        tok = self.headers.get("X-Device-Token")
        if tok != DEV_TOKEN:
            self._json(401, {"error": "bad token", "got": tok})
            return False
        return True

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/health":
            return self._json(200, {"ok": True})
        if not self._guard():
            return
        if path == "/info":
            return self._json(200, {"device": "fake-pc", "addresses": [], "version": "2.0.0"})
        if path == "/ls":
            return self._json(200, {"path": self.path, "entries": ["a.txt"]})
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        if not self._guard():
            return
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        if self.path == "/exec":
            AgentHandler.seen.append(body.get("cmd"))
            return self._json(200, {"ok": True, "output": "ran:" + str(body.get("cmd"))})
        return self._json(404, {"error": "not found"})

    def log_message(self, *a):
        pass


class Agent(object):
    def __init__(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), AgentHandler)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class SdkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reg = Registry("--ttl", "60")
        cls.agent = Agent()

    @classmethod
    def tearDownClass(cls):
        cls.agent.close()
        cls.reg.close()

    def register(self, name, addresses=None, port=9101, agent_port=None):
        body = {
            "device": name,
            "port": port,
            "version": "2.0.0",
            "addresses": addresses if addresses is not None else [{"ip": "127.0.0.1", "kind": "lan"}],
        }
        if agent_port:
            body["agent_port"] = agent_port
        code, _ = self.reg.post("/register", body)
        self.assertEqual(code, 200)

    def client(self, device):
        return PCBridge(device=device, registry="http://127.0.0.1:%d" % self.reg.port,
                        device_token=DEV_TOKEN, registry_token=REG_TOKEN)

    def test_candidates_from_registry(self):
        self.register("sdk-cand", addresses=[{"ip": "127.0.0.1", "kind": "lan"}],
                      agent_port=self.agent.port)
        urls = self.client("sdk-cand").candidates()
        self.assertTrue(urls[0].startswith("http://127.0.0.1:"))
        self.assertIn(str(self.agent.port), urls[0])

    def test_info_hits_agent(self):
        self.register("sdk-info", agent_port=self.agent.port)
        pc = self.client("sdk-info")
        self.assertEqual(pc.candidates()[0], "http://127.0.0.1:%d" % self.agent.port)
        self.assertEqual(pc.info()["device"], "fake-pc")

    def test_exec_posts_body(self):
        self.register("sdk-exec", agent_port=self.agent.port)
        pc = self.client("sdk-exec")
        res = pc.exec("whoami")
        self.assertTrue(res["ok"])
        self.assertEqual(res["output"], "ran:whoami")
        self.assertIn("whoami", AgentHandler.seen)

    def test_fallback_when_first_candidate_dead(self):
        dead = free_port()
        self.register("sdk-fb", addresses=[
            {"ip": "127.0.0.1", "kind": "other"},
            {"ip": "127.0.0.1", "kind": "lan"},
        ][:1], agent_port=dead)
        # 第一个候选（agent_port=死端口）不通，改走 relay 候选前先看 candidates 顺序
        pc = self.client("sdk-fb")
        urls = pc.candidates()
        self.assertIn("http://127.0.0.1:%d" % dead, urls)
        with self.assertRaises(PCBridgeError):
            pc.info()

    def test_second_candidate_works(self):
        dead = free_port()
        self.register("sdk-two", addresses=[
            {"ip": "127.0.0.1", "kind": "other"},
            {"ip": "127.0.0.1", "kind": "lan"},
        ], agent_port=dead)
        # 直接把候选链改成 [死端口, 活端口] 验证换下一个
        pc = self.client("sdk-two")
        pc.base = None
        pc.candidates = lambda: ["http://127.0.0.1:%d" % dead,
                                 "http://127.0.0.1:%d" % self.agent.port]
        self.assertEqual(pc.info()["device"], "fake-pc")

    def test_bad_device_token(self):
        self.register("sdk-bad", agent_port=self.agent.port)
        pc = PCBridge(device="sdk-bad", registry="http://127.0.0.1:%d" % self.reg.port,
                      device_token="wrong", registry_token=REG_TOKEN)
        with self.assertRaises(PCBridgeError) as ctx:
            pc.info()
        self.assertEqual(ctx.exception.status, 401)

    def test_unknown_device(self):
        with self.assertRaises(PCBridgeError) as ctx:
            self.client("no-such-device").candidates()
        self.assertEqual(ctx.exception.status, 404)

    def test_missing_args(self):
        with self.assertRaises(ValueError):
            PCBridge()

    def test_token_from_file(self):
        import tempfile
        path = os.path.join(tempfile.mkdtemp(prefix="pcb-tok-"), "t")
        with open(path, "w", encoding="utf-8") as f:
            f.write(DEV_TOKEN + "\n")
        pc = PCBridge(device="x", registry="http://127.0.0.1:1",
                      device_token=None, registry_token=REG_TOKEN, token_file=path)
        self.assertEqual(pc.device_token(), DEV_TOKEN)


if __name__ == "__main__":
    unittest.main(verbosity=2)
