# Python 客户端

单文件，只用标准库，Python 3.8+。把 `pcbridge_client.py` 拷到项目里就能用。

## 两种用法

```python
from pcbridge_client import PCBridge, PCBridgeError

# 1) 走登记表，自动按候选链回退
pc = PCBridge(device="home-pc", registry="http://1.2.3.4:8770")

# 2) 直连，已经知道地址
pc = PCBridge(base="http://100.73.99.22:8765")
```

## 接口

| 方法 | 说明 |
| --- | --- |
| `candidates()` | 按优先级返回可用 base URL |
| `health()` | 存活探测 |
| `info()` | 设备信息与地址列表 |
| `screenshot()` | 截屏，返回 base64 |
| `exec(cmd, timeout=None)` | 执行命令 |
| `ls(path=".")` | 列目录 |
| `read(path)` | 读文件 |
| `write(path, content)` | 写文件 |

## 令牌

顺序固定：构造参数 > 环境变量 > 令牌文件。

- `device_token` → `PCBRIDGE_TOKEN` → `~/.pcbridge-token`
- `registry_token` → `PCBRIDGE_REGISTRY_TOKEN` → `~/.pcbridge-registry-token`

## 错误

`PCBridgeError.status` 为 `None` 表示没拿到 HTTP 响应（连不上、超时）；有值就是 HTTP 状态码，`body` 里是服务端返回的 JSON。

`request()` 遇到连接类错误会换下一个候选，遇到 HTTP 错误直接抛，不会拿 401 去试下一台。
