# 部署

## 中继（Linux VPS）

登记表本身无依赖，跑起来就行。用 systemd 托管：

```ini
# /etc/systemd/system/pcbridge-registry.service
[Unit]
Description=pcbridge registry
After=network-online.target

[Service]
Type=simple
User=pcbridge
WorkingDirectory=/opt/pcbridge
Environment=PCB_REGISTRY_TLS_CERT=/etc/pcbridge/fullchain.pem
Environment=PCB_REGISTRY_TLS_KEY=/etc/pcbridge/privkey.pem
ExecStart=/usr/bin/python3 /opt/pcbridge/relay/registry.py \
  --host 127.0.0.1 --port 8770 --token ${REGISTRY_TOKEN} --state /var/lib/pcbridge/registry.json
Restart=always
RestartSec=3
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
```

`registry.json` 要放在可写目录，`/var/lib/pcbridge` 记得 `chown pcbridge`。状态文件是临时缓存，丢了只会让设备在下次心跳前查不到，不丢数据。

TLS 证书建议放在反代后面，或者直接用上面的 `--host 127.0.0.1` + nginx 终止 TLS。要用内置 TLS 就把 cert/key 交给它，别两头都配。

```bash
systemctl daemon-reload && systemctl enable --now pcbridge-registry
journalctl -u pcbridge-registry -f
```

### 中继上的 SSH 账号

隧道走的是普通 SSH 反向转发，中继侧只需要一个能登录的账号：

```
# /etc/ssh/sshd_config
AllowTcpForwarding yes
GatewayPorts no
ClientAliveInterval 30
ClientAliveCountMax 3
```

`GatewayPorts no` 让反向端口只绑 `127.0.0.1`，正好是我们要的——外部不直接碰得到，只能经登记表被查到，或者由 nginx 反代。

要给隧道专用账号限制命令，可以在 `authorized_keys` 前加：

```
restrict,port-forwarding,command="/bin/false" ssh-ed25519 AAAA...
```

## 电脑端（Windows）

### 开机自启

```powershell
# 启动文件夹快捷方式，普通权限
.\scripts\install-autostart.ps1

# 计划任务，要管理员；进程崩溃后 1 分钟重启
.\scripts\install-autostart.ps1 -UseTask

# 连隧道一起装并立刻启动
.\scripts\install-autostart.ps1 -Relay "root@1.2.3.4" -Start

# 卸载
.\scripts\install-autostart.ps1 -Uninstall
```

第一次运行会生成 48 位十六进制令牌写到 `%USERPROFILE%\.pcbridge-token`，已存在就不动。走隧道再放一个 `%USERPROFILE%\.pcbridge-registry-token`。

`-UseTask` 的自动重启只对进程崩溃有效，手动 `Stop-Process` 之后要等下一次登录。

### 远端拉起

不要在 SSH 会话里用 `Start-Process` 拉 agent，SSH 一断进程就被回收，看起来像“agent 自己死了”。用：

```powershell
schtasks /run /tn pcbridge-agent
# 或
Start-ScheduledTask -TaskName pcbridge-agent
```

## 电脑端（Linux / macOS）

systemd user unit：

```ini
# ~/.config/systemd/user/pcbridge-agent.service
[Unit]
Description=pcbridge agent

[Service]
ExecStart=/usr/bin/python3 %h/pcbridge/agent/agent.py --port 8765
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now pcbridge-agent
loginctl enable-linger $USER   # 没登录也跑
```

macOS 注意：截屏要授权「屏幕录制」，`/exec` 要「辅助功能」，否则接口返回的是权限错误而不是结果。

## 端口与防火墙

| 端口 | 谁在听 | 是否对外 |
| --- | --- | --- |
| 8765 | agent | 默认只听回环 |
| 9101 | 中继上的 sshd 反向端口 | 只绑 127.0.0.1 |
| 8770 | 登记表 | 看部署，配 TLS 才对外 |

只开 22 和（可选的）8770 就够了。想彻底不暴露 8770，就把它绑回环 + nginx 反代 + 客户端证书，或者干脆只走 SSH 隧道访问。

## 升级

```bash
cd /opt/pcbridge && git pull && systemctl restart pcbridge-registry
```

电脑端同理，替换 `agent/` 后重启服务。令牌不变就不用改配置。

## 备份

要备份的只有两样：令牌文件、TLS 私钥。`registry.json` 可以不备。