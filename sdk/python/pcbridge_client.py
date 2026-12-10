"""operit-pc-bridge 客户端（Python 3.8+，只用标准库）。

按登记表返回的候选链逐个试，第一个通的就是当前路径。

    from pcbridge_client import PCBridge

    pc = PCBridge(device="home-pc", registry="http://1.2.3.4:8770")
    pc.info()
    pc.exec("whoami")

令牌读取顺序和 agent 一致：构造参数 > 环境变量 > 令牌文件。
"""
import json
import os
import threading
import urllib.error
import urllib.request

DEFAULT_TIMEOUT = 8
_TRY_NEXT = ("timed out", "Connection refused", "Name or service not known",
             "Network is unreachable", "No route to host", "Connection reset")


class PCBridgeError(Exception):
    """请求失败。status 为 None 表示没拿到 HTTP 响应。"""

    def __init__(self, message, status=None, body=None):
        Exception.__init__(self, message)
        self.status = status
        self.body = body


class PCBridge(object):
    def __init__(self, base=None, device=None, registry=None,
                 device_token=None, registry_token=None,
                 token_file=None, registry_token_file=None, timeout=DEFAULT_TIMEOUT):
        if not base and not (device and registry):
            raise ValueError("要么给 base，要么给 device + registry")
        self.base = base.rstrip("/") if base else None
        self.device = device
        self.registry = registry.rstrip("/") if registry else None
        self._device_token = device_token
        self._registry_token = registry_token
        self._token_file = token_file
        self._registry_token_file = registry_token_file
        self.timeout = timeout
        self._lock = threading.Lock()

    # ---------- 令牌 ----------

    @staticmethod
    def _read_file(path):
        if path and os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                return f.read().strip()
        return ""

    def device_token(self):
        if self._device_token:
            return self._device_token
        env = os.environ.get("PCBRIDGE_TOKEN")
        if env:
            return env.strip()
        path = self._token_file or os.environ.get("PCBRIDGE_TOKEN_FILE") \
            or os.path.expanduser("~/.pcbridge-token")
        return self._read_file(path)

    def registry_token(self):
        if self._registry_token:
            return self._registry_token
        env = os.environ.get("PCBRIDGE_REGISTRY_TOKEN")
        if env:
            return env.strip()
        path = self._registry_token_file or os.environ.get("PCBRIDGE_REGISTRY_TOKEN_FILE") \
            or os.path.expanduser("~/.pcbridge-registry-token")
        return self._read_file(path)

    # ---------- 底层请求 ----------

    def _http(self, method, url, body=None, headers=None, timeout=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            if v:
                req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {"raw": raw}
            raise PCBridgeError("HTTP %d: %s" % (e.code, payload), status=e.code, body=payload)

    def candidates(self):
        """当前可用的 base URL 列表，按优先级排。"""
        if self.base:
            return [self.base]
        data = self._http(
            "GET", "%s/resolve/%s" % (self.registry, self.device),
            headers={"X-Registry-Token": self.registry_token()},
        )
        urls = [c["url"] for c in data.get("candidates") or [] if c.get("url")]
        if not urls:
            raise PCBridgeError("登记表里没有可用候选: %s" % data, status=404, body=data)
        return urls

    def request(self, method, path, body=None):
        """按候选链顺序试，连接类错误换下一个，HTTP 错误直接抛。"""
        errors = []
        for base in self.candidates():
            try:
                return self._http(method, base + path, body,
                                  headers={"X-Device-Token": self.device_token()})
            except PCBridgeError:
                raise
            except (urllib.error.URLError, OSError) as e:
                errors.append("%s -> %s" % (base, e))
        raise PCBridgeError("所有候选都不通: " + "; ".join(errors))

    # ---------- 接口 ----------

    def health(self):
        return self._http("GET", (self.base or self.candidates()[0]) + "/health")

    def info(self):
        return self.request("GET", "/info")

    def screenshot(self):
        return self.request("GET", "/screenshot")

    def exec(self, cmd, timeout=None):
        body = {"cmd": cmd}
        if timeout:
            body["timeout"] = timeout
        return self.request("POST", "/exec", body)

    def ls(self, path="."):
        from urllib.parse import quote
        return self.request("GET", "/ls?path=" + quote(path))

    def read(self, path):
        return self.request("POST", "/read", {"path": path})

    def write(self, path, content):
        return self.request("POST", "/write", {"path": path, "content": content})