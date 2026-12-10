# operit-pc-bridge

让 AI 真正接进你自己的电脑，并且换网络、换 IP 之后还能找到它。

## 它解决什么

大部分「AI 桌宠」只是桌面上放了一个聊天窗口，AI 并没有碰过你的电脑。这个仓库补的是中间那段：

- 电脑上跑一个常驻 agent，暴露一组本地接口（截屏、执行命令、读写文件、列目录）。
- agent 默认只监听 `127.0.0.1`，不对外开端口。
- 通过反向隧道把本地端口挂到中继上，Operit 侧用设备 ID 找它。
- 设备 ID 不变，IP 变了也能找到。

## 2.0 改了什么

1.0 只有一个入口：中继。中继挂了或者绕路慢，就没得选。2.0 把「怎么进去」变成一串候选：

- **地址自报**：agent 的 `/info` 会返回自己的 IPv4 列表，并标好 `tailscale` / `lan` / `other`。
- **候选链**：隧道脚本连上中继后把地址报给登记表；`/resolve/<device>` 返回 `candidates[]`，直连在前、中继兜底，并给出 `best`。
- **多中继回退**：`RELAY_HOSTS` 支持逗号分隔多个中继，前一个连不上自动换下一个。
- **心跳自愈**：默认 30 秒重登记一次，IP 变了登记表自己会更新。
- **主动下线**：`POST /unregister` 让设备干净退出，不用等 TTL 过期。

客户端只需要照 `candidates` 顺序试，第一个通的就是当前最优路径。

## 快速开始

### 1. 电脑端起 agent

**Windows（不装任何东西，PowerShell 5.1 起）**

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File agent\agent.ps1 -Port 8765
```

**跨平台（Python 3.8+，无第三方依赖）**

```bash
python3 agent/agent.py --port 8765
```

令牌不需要写进命令行。取令牌的顺序是：`-Token` / `--token` 参数 → 环境变量 `PCBRIDGE_TOKEN` → 令牌文件（默认 `%USERPROFILE%\.pcbridge-token`，可用 `PCBRIDGE_TOKEN_FILE` 改路径）。命令行传令牌在 Windows 上会被 `Get-CimInstance Win32_Process` 直接看到，能用文件就别用参数。

生成一个令牌：

```powershell
# PowerShell
$b = New-Object byte[] 24; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
[BitConverter]::ToString($b).Replace('-','').ToLower() | Set-Content "$env:USERPROFILE\.pcbridge-token" -NoNewline -Encoding utf8
```

```bash
# bash
openssl rand -hex 24 > ~/.pcbridge-token
```

`tunnel.ps1` / `tunnel.sh` 用同一套规则读设备令牌，登记令牌则读 `%USERPROFILE%\.pcbridge-registry-token`（或 `PCBRIDGE_REGISTRY_TOKEN`）。

想走直连，把监听地址放开：

```powershell
.\agent\agent.ps1 -Bind 0.0.0.0 -Port 8765 -Token <设备令牌>
```

```bash
python3 agent/agent.py --host 0.0.0.0 --port 8765 --token <设备令牌>
```

默认绑回环。加 `--no-exec`（PowerShell 为 `-NoExec`）可以关掉命令执行，只留截屏和文件读写。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 免鉴权，返回版本与 uptime |
| GET | `/info` | 主机名、系统、用户、工作目录、本机地址列表 |
| GET | `/screenshot` | 截全屏，返回 PNG（base64） |
| POST | `/exec` | 执行命令，timeout 夹在 1~600 秒，输出超 1MB 截断 |
| GET | `/ls?path=` | 列目录 |
| POST | `/read` | 读文件 |
| POST | `/write` | 写文件 |

除 `/health` 外都要请求头 `X-Device-Token`。

### 2. 建反向隧道并自动登记

Windows：

```powershell
.\agent\tunnel.ps1 -Relay "root@1.2.3.4,root@5.6.7.8" -Port 9101 `
  -RegistryToken <登记令牌> -AgentToken <设备令牌> -Device home-pc
```

Linux / macOS：

```bash
RELAY_HOSTS=root@1.2.3.4,root@5.6.7.8 \
REGISTRY_TOKEN=<登记令牌> PCBRIDGE_TOKEN=<设备令牌> \
./agent/tunnel.sh "root@1.2.3.4,root@5.6.7.8" 9101
```

脚本做的事：`ssh -N -R 127.0.0.1:<远端端口>:127.0.0.1:8765 <中继>` 带保活；连上后从本机 `/info` 取地址，ssh 到中继上本地 `curl` 登记，避免把登记端口暴露出去；每 30 秒一次心跳；断了 5 秒重连，换下一个中继。

### 3. 起登记表

```bash
python3 relay/registry.py --port 8770 --token <登记令牌>
```

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 版本、设备数、TTL（免鉴权，方便存活探测） |
| POST | `/register` | 心跳登记 `device / port / agent_port / addresses[] / version / note` |
| POST | `/unregister` | 主动下线 |
| GET | `/resolve/<device>` | 返回候选链与在线状态 |
| GET | `/devices` | 列出全部设备 |

`/resolve` 返回长这样：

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

除 `/health` 外都要 `X-Registry-Token`。90 秒没心跳算离线，状态落 `registry.json`。

默认限速写 60 次/分、读 240 次/分，按来源 IP 分桶，超了返回 429 带 `retry_after`。要跨公网直连就加 `--tls-cert` / `--tls-key`，登记表自己起 HTTPS，再加 `--tls-ca` 则强制客户端证书；开了 TLS 之后候选链里的中继地址自动变成 `https://`。

### 4. 开机自启（Windows）

```powershell
# 默认：放一个启动文件夹快捷方式，普通用户权限即可
.\scripts\install-autostart.ps1

# 计划任务模式：要管理员，进程被杀后 1 分钟自动重启
.\scripts\install-autostart.ps1 -UseTask

# 连隧道一起装，装完立刻启动
.\scripts\install-autostart.ps1 -Relay "root@1.2.3.4" -Start

# 卸载
.\scripts\install-autostart.ps1 -Uninstall
```

第一次运行会生成 48 位十六进制令牌写到 `%USERPROFILE%\.pcbridge-token`，已存在就不动。想走隧道再额外放一个 `%USERPROFILE%\.pcbridge-registry-token` 放登记令牌。

`-UseTask` 里的自动重启只对进程崩溃有效；手动 `Stop-Process` 之后要等下一次登录。

注意别在 SSH 会话里用 `Start-Process` 拉 agent，SSH 一断进程就被回收，看起来像“agent 自己死了”。真要远端拉起，用 `schtasks /run` 或 `Register-ScheduledTask`。

## 安全模型

- **默认不开公网**：agent 绑回环，外面碰不到，只能经隧道。
- **直连要自己清楚代价**：`-Bind 0.0.0.0` 等于把端口开在局域网上，靠 `X-Device-Token` 挡，别在不可信网络里这么跑。
- **令牌鉴权**：操作接口要 `X-Device-Token`，登记表要 `X-Registry-Token`，两套分开。
- **私钥不出电脑**：隧道用本机 SSH 私钥，中继只转发字节。
- **能力可裁剪**：关掉命令执行后，即使令牌泄露也只是截屏和读写。

## 已知限制

- 中继转发本身还是纯字节搬运；登记表已内置 TLS（`--tls-cert` / `--tls-key`），SSH 隧道那段靠 sshd 的加密。
- 直连候选只有 agent 真的绑到那个网卡上才通，绑回环时客户端会退到中继。
- 截屏在无图形会话的环境（纯 SSH、无桌面）下会失败，这是系统限制。
- Windows 用 `scripts/install-autostart.ps1` 装自启（见上）；macOS 需要授权「辅助功能」和「屏幕录制」。
- mDNS 广播与 UDP 打洞还没做，2.0 走的是「地址自报 + 候选链 + 中继兜底」这条最稳的路。

## 文档
- [快速开始](docs/quickstart.md)
- [接口说明](docs/api.md)
- [部署](docs/deploy.md)
- [排障](docs/troubleshooting.md)

## 客户端 SDK
Python 客户端只用标准库，按候选链逐个试，连不上就换下一个：

```python
from pcbridge_client import PCBridge

pc = PCBridge(device="home-pc", registry="http://1.2.3.4:8770")
pc.info()
pc.exec("whoami")
```

Python 版在 [sdk/python/pcbridge_client.py](sdk/python/pcbridge_client.py)。
Node 18+ 用 [sdk/js/pcbridge.js](sdk/js/pcbridge.js)，零依赖，方法同名：
```js
const { PCBridge } = require('pcbridge-client');
const pc = new PCBridge({ device: "home-pc", registry: "http://1.2.3.4:8770" });
await pc.exec("whoami");
```
令牌顺序两边一致：构造参数 > 环境变量 > `~/.pcbridge-token`。

## 测试
不用装任何依赖：

```bash
python3 tests/test_registry.py   # 登记表：鉴权、候选链排序、TTL、限速
python3 tests/test_sdk.py        # 客户端：候选链回退、令牌、错误码
bash tests/test_tunnel.sh        # 隧道脚本：转发参数、中继回退、心跳登记
node tests/test_sdk_js.mjs       # JS 客户端：候选链回退、令牌、超时归类
```

## 日志
两个版本各写各的：

- Python 版：默认 `agent/agent.log`，2 MB 滚动，留 3 份。`--log-file ""` 只打 stderr，`--log-level debug` 看握手与请求细节。
- PowerShell 版：默认 `%LOCALAPPDATA%\pcbridge\agent.log`，5 MB 滚动，留 1 份。`-LogFile` 换路径，传空串就不写文件。

启动时一行横幅，每个请求一行：`时间 方法 路径 -> 状态码 耗时ms`。

## 许可证
MIT
