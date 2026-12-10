#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""relay/registry.py 的黑盒测试。只用标准库，不用装 pytest。

    python3 tests/test_registry.py

每个用例自己起一个 registry 子进程，端口随机，状态文件在临时目录，跑完删。
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGISTRY = os.path.join(ROOT, "relay", "registry.py")
TOKEN = "test-token"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Registry(object):
    def __init__(self, *args):
        self.port = free_port()
        self.state = os.path.join(tempfile.mkdtemp(prefix="pcb-test-"), "registry.json")
        cmd = [
            sys.executable, REGISTRY,
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "--token", TOKEN,
            "--state", self.state,
        ] + list(args)
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                if self.get("/health")[0] == 200:
                    return
            except Exception:  # noqa: BLE001
                pass
            if self.proc.poll() is not None:
                out = self.proc.stdout.read().decode("utf-8", "replace")
                raise RuntimeError("registry exited early:\n" + out)
            time.sleep(0.1)
        raise RuntimeError("registry did not start in time")

    def url(self, path):
        return "http://127.0.0.1:%d%s" % (self.port, path)

    def req(self, method, path, body=None, token=TOKEN, timeout=5):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        r = urllib.request.Request(self.url(path), data=data, method=method)
        r.add_header("Content-Type", "application/json")
        if token:
            r.add_header("X-Registry-Token", token)
        try:
            with urllib.request.urlopen(r, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8") or "{}"
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, {"raw": raw}

    def get(self, path, **kw):
        return self.req("GET", path, **kw)

    def post(self, path, body, **kw):
        return self.req("POST", path, body, **kw)

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except Exception:  # noqa: BLE001
            self.proc.kill()
        try:
            self.proc.stdout.close()
        except Exception:  # noqa: BLE001
            pass
        for p in (self.state, self.state + ".tmp"):
            if os.path.exists(p):
                try:
                    os.unlink(p)
                except OSError:
                    pass


class RegistryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = Registry("--ttl", "2")

    @classmethod
    def tearDownClass(cls):
        cls.srv.close()

    def test_health_without_token(self):
        code, body = self.srv.get("/health", token=None)
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"])
        self.assertIn("ttl", body)

    def test_auth_required(self):
        code, _ = self.srv.get("/devices", token=None)
        self.assertEqual(code, 401)
        code, _ = self.srv.post("/register", {"device": "x", "port": 1}, token="wrong")
        self.assertEqual(code, 401)

    def test_register_needs_fields(self):
        code, _ = self.srv.post("/register", {"device": "noport"})
        self.assertEqual(code, 400)
        code, _ = self.srv.post("/register", {"port": 9000})
        self.assertEqual(code, 400)

    def test_candidate_order(self):
        code, body = self.srv.post("/register", {
            "device": "home-pc",
            "port": 9101,
            "agent_port": 8765,
            "version": "2.0.0",
            "addresses": [
                {"ip": "192.168.31.107", "kind": "lan"},
                {"ip": "100.73.99.22", "kind": "tailscale"},
                {"ip": "10.0.0.9", "kind": "other"},
            ],
        })
        self.assertEqual(code, 200)
        self.assertEqual(body["addresses"], 3)

        code, res = self.srv.get("/resolve/home-pc")
        self.assertEqual(code, 200)
        self.assertTrue(res["online"])
        urls = [c["url"] for c in res["candidates"]]
        self.assertEqual(urls[0], "http://100.73.99.22:8765")
        self.assertEqual(urls[1], "http://192.168.31.107:8765")
        self.assertEqual(urls[2], "http://10.0.0.9:8765")
        # 最后一个是 relay，Host 头是 127.0.0.1:<port>，无 TLS 时应该是 http
        self.assertEqual(res["candidates"][-1]["via"], "relay")
        self.assertEqual(res["candidates"][-1]["url"], "http://127.0.0.1:9101")
        self.assertEqual(res["best"], urls[0])

    def test_unknown_device(self):
        code, body = self.srv.get("/resolve/no-such-device")
        self.assertEqual(code, 404)
        self.assertIn("error", body)

    def test_unregister(self):
        self.srv.post("/register", {"device": "tmp-dev", "port": 9102})
        self.assertEqual(self.srv.get("/resolve/tmp-dev")[0], 200)
        code, body = self.srv.post("/unregister", {"device": "tmp-dev"})
        self.assertEqual(code, 200)
        self.assertTrue(body.get("ok"))
        self.assertEqual(self.srv.get("/resolve/tmp-dev")[0], 404)

    def test_devices_listing(self):
        self.srv.post("/register", {"device": "list-me", "port": 9103})
        code, body = self.srv.get("/devices")
        self.assertEqual(code, 200)
        names = [d["device"] for d in body["devices"]]
        self.assertIn("list-me", names)
        self.assertEqual(body["count"], len(names))

    def test_ttl_marks_offline(self):
        self.srv.post("/register", {"device": "sleepy", "port": 9104})
        time.sleep(3)
        code, res = self.srv.get("/resolve/sleepy")
        self.assertEqual(code, 200)
        self.assertFalse(res["online"])
        self.assertGreaterEqual(res["age"], 2)


class RateLimitTest(unittest.TestCase):
    def setUp(self):
        self.srv = Registry("--rate-limit", "3", "--rate-read", "1000")

    def tearDown(self):
        self.srv.close()

    def test_write_bucket(self):
        codes = []
        for i in range(4):
            code, body = self.srv.post("/register", {"device": "rl%d" % i, "port": 9100 + i})
            codes.append(code)
            if code == 429:
                self.assertEqual(body["bucket"], "write")
                self.assertTrue(1 <= body["retry_after"] <= 61)
        self.assertEqual(codes[:3], [200, 200, 200])
        self.assertEqual(codes[3], 429)

    def test_read_bucket(self):
        self.srv.post("/register", {"device": "reader", "port": 9105})
        codes = [self.srv.get("/devices")[0] for _ in range(3)]
        self.assertTrue(all(c == 200 for c in codes))
        self.srv.close()
        self.srv = Registry("--rate-limit", "1000", "--rate-read", "2")
        codes = [self.srv.get("/devices")[0] for _ in range(3)]
        self.assertEqual(codes[2], 429)


if __name__ == "__main__":
    unittest.main(verbosity=2)