# 排障

按“先分层，再定位”来。链路是：客户端 → 登记表 → 中继端口 → 隧道 → 本机 agent。

## 一眼定位

```bash
# 1. agent 活着吗
curl -s http://127.0.0.1:8765/health

# 2. 要鉴权的接口通吗
curl -s -H "X-Device-Token: $(cat ~/.pcbridge-token)" http://127.0.0.1:8765/info

# 3. 登记表里这台设备什么状态
curl -s -H "X-Registry-Token: <登记令牌>" http://127.0.0.1:8770/resolve/<device>

# 4. 中继上那条反向端口在听吗
ssh root@relay 'ss -lptn | grep 9101'
```

哪一步断，问题就在那一层。

## agent 起不来

**端口被占**：`OSError: [Errno 98] Address already in use` / `An attempt was made to access a socket in a way forbidden by its access permissions`。换端口或先杀掉旧进程。Windows 上 `netstat -ano | findstr 8765`。

**日志在哪**：Python 默认脚本同目录 `agent.log`，PowerShell 默认 `%LOCALAPPDATA%\pcbridge\agent.log`。都用 `--log-file` / `-LogFile` 改。日志写不进去会退回 stderr，不会让服务起不来。

**看日志确认真的起来了**：

```
2026-12-10 10:31:02 INFO pcbridge agent 2.0.0 listening on 127.0.0.1:8765 exec=True pid=1234
```

有这一行就是起来了。以前靠 `run.log` 判断，容易把“SSH 会话回收”误判成“agent 死了”，现在直接看 agent.log。

## 401

`{"error": "unauthorized"}` 只有一个原因：请求头里的 `X-Device-Token` 和 agent 实际用的令牌不一致。

```bash
# 看 agent 到底用了哪个令牌来源（日志里不打令牌内容，只看来源）
# 按顺序确认：命令行 > 环境变量 > 文件
echo $PCBRIDGE_TOKEN
cat ~/.pcbridge-token
```

PowerShell 上常见坑：`Set-Content` 默认带 BOM 或换行，导致令牌多了 `\r\n` 或 `\ufeff`。用 `-NoNewline -Encoding utf8`，或者干脆 `[IO.File]::WriteAllText`。隧道脚本读令牌时会 `tr -d '\r\n'`，但 agent 自己读文件时也做了 strip，唯一会出问题的是手工用 curl 拼头。

## 登记表查不到设备

`/resolve` 返回 404 说明表里没有这条记录。

1. 隧道脚本有没有报登记失败：`Registry 401` 是登记令牌错，`Connection refused` 是中继上登记表没起，`404` 是路径写错（注意 `/register` 是 POST）。
2. `registry.json` 是否有内容，说明状态在写。
3. 90 秒 TTL：超过没心跳 `online` 变 `false`，但条目还在。如果连条目都没有，说明压根没登记成功过。

## 候选链第一个不通

`best` 是排序结果，不是连通性结果。Tailscale 候选排在前面，但如果这台机器 Tailscale 掉了，直连就是死的。

客户端 SDK 会按 `candidates` 顺序试，全试完才报错。手动排查：

```bash
curl -s -m 3 http://100.73.99.22:8765/health   # 直连
curl -s -m 3 http://1.2.3.4:9101/health        # 中继
```

中继候选能通、直连不通，就是正常退到中继，不用管。两个都不通，看下一节。

## 中继端口不通

```bash
# 中继上
ss -lptn | grep 9101          # 端口在听吗
journalctl -u ssh -n 50       # sshd 有没有报错

# 本机
ps aux | grep 'ssh -N -R'     # 隧道进程在不在
ssh -v root@relay             # 能不能登
```

`ss` 里有 `127.0.0.1:9101` 而外部连不上，是正常的——`GatewayPorts no` 就是这么设计的，外部只能经登记表或反代。

## 429 限速

默认写 60 次/分钟。心跳 30 秒一次远远够，真撞上 429 通常是：

- 客户端在死循环重试 `/register`（检查退避有没有生效）。
- 多个隧道进程同时跑，各发一份心跳。`ps aux | grep tunnel` 看一下，留一个。
- 公网暴露了 8770 又没做限制，被扫了。加 TLS + 防火墙，或绑回环。

响应里的 `retry_after` 就是该等几秒。要放宽就调 `--rate-limit` / `--rate-read`，填 0 关闭。

## TLS 握手失败

- `--tls-cert` / `--tls-key` 只给一个 → 启动就退出，日志里有提示。
- 客户端报 `certificate verify failed`：自签证书要 `-k` 或把 CA 加进信任链，别在生产上长期用 `-k`。
- 给了 `--tls-ca` 之后客户端必须带证书，否则握手直接断，表现为“连上了但立刻断开”。
- 证书过期：`openssl x509 -in fullchain.pem -noout -dates`。

开了 TLS 记得 `/resolve` 返回的是 `https://`，客户端如果写死了 `http://` 要改。

## 首次请求很慢
PowerShell 版 agent 刚起来时的第一个请求可能要几秒到十几秒，之后就是毫秒级，属于一次性运行时初始化，不是挂了。
- 探活超时别卡在 2 秒，留 15 秒，或者起来先打一次预热。
- 第二个请求还没回到毫秒级，才是真问题，去看日志里那一行的耗时。
## 截屏失败

无图形会话（纯 SSH、没有登录桌面）截不到屏，这是系统限制，不是 bug。Windows 上服务账号和交互式会话不是同一个桌面，计划任务里跑 agent 时要注意勾选“不管用户是否登录都运行”会导致截屏拿到黑图或失败。

## 已知限制

- 中继端口是纯字节转发，加密靠 SSH 或登记表的 TLS。
- 直连候选只在 agent 真的绑到那个网卡上时才通，绑回环时客户端会退到中继。
- 没做 mDNS 广播，也没做 UDP 打洞。2.0 走的是“地址自报 + 候选链 + 中继兜底”。