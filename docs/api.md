# 接口参考

两套接口，两套令牌：agent 用 `X-Device-Token`，登记表用 `X-Registry-Token`。不要混用。

## agent

默认 `127.0.0.1:8765`。请求体和响应体都是 JSON，`Content-Type: application/json`。

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/health` | 否 | `{ok, version, uptime, pid}` |
| GET | `/info` | 是 | 主机名、系统、用户、工作目录、`addresses[]` |
| GET | `/screenshot` | 是 | 全屏截图，`{ok, format: "png", data: "<base64>"}` |
| POST | `/exec` | 是 | `{cmd, timeout?}`，输出超 1MB 截断 |
| GET | `/ls?path=` | 是 | 列目录，最多 500 项 |
| POST | `/read` | 是 | `{path}`，最大 8MB |
| POST | `/write` | 是 | `{path, content}`，UTF-8 无 BOM |

### 鉴权失败

```json
{"error": "unauthorized"}
```

HTTP 401。`/health` 不需要令牌，用来做存活探测。

### /exec

```json
{"cmd": "whoami", "timeout": 30}
```

`timeout` 夹在 1~600 秒。关掉执行能力（`--no-exec` / `-NoExec`）时返回 403。

### /info 的地址列表

```json
{
  "hostname": "home-pc",
  "addresses": [
    {"ip": "100.73.99.22", "kind": "tailscale"},
    {"ip": "192.168.31.107", "kind": "lan"}
  ]
}
```

`kind` 只用于排序，不影响能不能连。排序规则：`tailscale` > `lan` > `other`。

## 登记表

默认 `127.0.0.1:8770`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 版本、设备数、TTL |
| POST | `/register` | 心跳登记 |
| POST | `/unregister` | 主动下线 |
| GET | `/resolve/<device>` | 候选链与在线状态 |
| GET | `/devices` | 全部设备 |

除 `/health` 外都要 `X-Registry-Token`。

### POST /register

```json
{
  "device": "home-pc",
  "port": 9101,
  "agent_port": 8765,
  "addresses": [{"ip": "100.73.99.22", "kind": "tailscale"}],
  "version": "2.0.0",
  "note": ""
}
```

- `port`：中继上那条反向隧道的端口，用来拼 relay 候选。
- `agent_port`：本机 agent 端口，用来拼直连候选。为 0 或缺失就不生成直连候选。
- `addresses`：最多 8 个，超出丢弃。
- 每 30 秒重发一次即可，重复登记就是更新。

### POST /unregister

```json
{"device": "home-pc"}
```

设备从表里删掉，`/resolve` 立刻返回 404。不等 TTL。

### GET /resolve/<device>

```json
{
  "device": "home-pc",
  "online": true,
  "age": 3,
  "version": "2.0.0",
  "addresses": [{"ip": "100.73.99.22", "kind": "tailscale"}],
  "candidates": [
    {"url": "http://100.73.99.22:8765", "kind": "tailscale", "via": "direct"},
    {"url": "http://1.2.3.4:9101", "kind": "relay", "via": "relay"}
  ],
  "best": "http://100.73.99.22:8765"
}
```

设备不存在返回 404。超过 TTL（默认 90 秒）没心跳，`online` 变 `false`，但条目还在，候选链仍返回。

`best` 就是 `candidates[0]`，连着的时候它是最优，不代表一定通。客户端要按顺序试。

## 限速

滑动窗口，按 `(客户端 IP, 桶)` 计数。默认写 60 次/分钟、读 240 次/分钟。

超限返回 429：

```json
{"error": "rate limited", "retry_after": 12, "bucket": "write"}
```

`retry_after` 是秒，建议按它退避。启动参数 `--rate-limit`（写）、`--rate-read`（读），填 0 关闭限速。

心跳 30 秒一次，写桶 60/分钟给了 30 倍余量，正常部署不用调。

## TLS

```bash
--tls-cert 证书链 --tls-key 私钥 [--tls-ca 客户端 CA]
```

- 只给 cert + key：普通 HTTPS，客户端不用带证书。
- 再给 `--tls-ca`：双向 TLS，客户端证书必须由这个 CA 签，否则握手失败。
- cert 和 key 必须成对，只给一个会直接退出。
- 最低版本 TLS 1.2。

对应环境变量：`PCB_REGISTRY_TLS_CERT`、`PCB_REGISTRY_TLS_KEY`、`PCB_REGISTRY_TLS_CA`。

开了 TLS 之后，`/resolve` 里 relay 候选自动用 `https://`。
