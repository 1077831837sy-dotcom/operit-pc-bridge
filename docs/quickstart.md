# 五分钟跑通

目标：电脑上起 agent，本机拿到 `/info`，然后决定要不要接中继。

## 1. 起 agent

Windows（PowerShell 5.1 起，不装任何依赖）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File agent\agent.ps1 -Port 8765
```

Linux / macOS（Python 3.8+，标准库）：

```bash
python3 agent/agent.py --port 8765
```

默认只监听 `127.0.0.1`，外部碰不到。启动时会打印本机地址列表，日志默认写到脚本同目录的 `agent.log`（Python）或 `%LOCALAPPDATA%\pcbridge\agent.log`（PowerShell）。

## 2. 生成设备令牌

```bash
openssl rand -hex 24 > ~/.pcbridge-token
```

```powershell
$b = New-Object byte[] 24
[Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
[BitConverter]::ToString($b).Replace('-','').ToLower() |
  Set-Content "$env:USERPROFILE\.pcbridge-token" -NoNewline -Encoding utf8
```

不传令牌 agent 也能起，但所有需要鉴权的接口都会 401。令牌读取顺序：

1. 命令行 `--token` / `-Token`
2. 环境变量 `PCBRIDGE_TOKEN`
3. 令牌文件，默认 `%USERPROFILE%\.pcbridge-token` 或 `~/.pcbridge-token`，可用 `PCBRIDGE_TOKEN_FILE` 改

命令行传令牌在 Windows 上会被 `Get-CimInstance Win32_Process` 看到，能用文件就用文件。

## 3. 验证

```bash
curl -s http://127.0.0.1:8765/health
curl -s -H "X-Device-Token: $(cat ~/.pcbridge-token)" http://127.0.0.1:8765/info
```

`/health` 免鉴权，`/info` 要令牌。`/info` 返回的 `addresses[]` 里每项带 `kind`：`tailscale`、`lan`、`other`。

## 4. 起登记表（可选，换网络才需要）

`relay/registry.py` 只跑在能同时被电脑和客户端访问到的那台机器上，通常是中继 VPS。

```bash
python3 relay/registry.py --port 8770 --token <登记令牌>
```

默认绑 `127.0.0.1`，要对外就 `--host 0.0.0.0`，并配上 TLS：

```bash
python3 relay/registry.py --host 0.0.0.0 --port 8770 --token <登记令牌> \
  --tls-cert /etc/pcbridge/fullchain.pem --tls-key /etc/pcbridge/privkey.pem
```

开了 TLS 之后 `/resolve` 返回的 relay 候选会自动变成 `https://`。

## 5. 建隧道并登记

Linux / macOS：

```bash
RELAY_HOSTS=root@1.2.3.4
REGISTRY_TOKEN=<登记令牌> PCBRIDGE_TOKEN=<设备令牌> \
./agent/tunnel.sh "$RELAY_HOSTS" 9101
```

Windows：

```powershell
.\agent\tunnel.ps1 -Relay "root@1.2.3.4" -Port 9101 `
  -RegistryToken <登记令牌> -AgentToken <设备令牌> -Device home-pc
```

隧道脚本做三件事：把 `127.0.0.1:8765` 反向挂到中继的 `9101`；从本机 `/info` 取地址报给登记表；每 30 秒心跳一次。

## 6. 查询候选链

```bash
curl -s -H "X-Registry-Token: <登记令牌>" http://1.2.3.4:8770/resolve/home-pc
```

按 `candidates` 顺序试，第一个通的就是当前最优路径。客户端 SDK 已经把这个循环包好了，见 `sdk/`。

## 下一步

- 接口细节：[api.md](api.md)
- 长期部署与开机自启：[deploy.md](deploy.md)
- 连不上怎么查：[troubleshooting.md](troubleshooting.md)
