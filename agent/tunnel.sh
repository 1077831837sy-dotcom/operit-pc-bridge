#!/usr/bin/env bash
# operit-pc-bridge / tunnel.sh 2.0
# Linux / macOS 版反向隧道：断线自动重连、多个中继地址依次回退、连上后自动登记心跳。
#
#   ./tunnel.sh root@1.2.3.4[,root@5.6.7.8] [远端端口]
#
# 环境变量：
#   LOCAL_PORT=8765        本机 agent 端口
#   PCBRIDGE_DEVICE       设备 ID，默认取 hostname
#   PCBRIDGE_TOKEN        设备令牌，用来向本机 agent 查地址（可不填）
#   REGISTRY_URL          中继上的登记服务，默认 http://127.0.0.1:8770
#   REGISTRY_TOKEN        登记令牌
#   PCBRIDGE_TOKEN_FILE   令牌文件路径，默认 ~/.pcbridge-token
#   PCBRIDGE_REGISTRY_TOKEN_FILE 登记令牌文件，默认 ~/.pcbridge-registry-token
#   HEARTBEAT=30          心跳间隔秒数
set -u

RELAYS="${1:-${RELAY_HOSTS:-}}"
[ -z "$RELAYS" ] && { echo "用法: tunnel.sh <user@relay[,user@relay2]> [port]  或设 RELAY_HOSTS"; exit 2; }
PORT="${2:-9101}"
LOCAL_PORT="${LOCAL_PORT:-8765}"
DEVICE="${PCBRIDGE_DEVICE:-$(hostname)}"
REGISTRY_URL="${REGISTRY_URL:-http://127.0.0.1:8770}"
REGISTRY_TOKEN="${REGISTRY_TOKEN:-}"
AGENT_TOKEN="${PCBRIDGE_TOKEN:-}"

# 令牌来源：环境变量 > 令牌文件
read_token() {
  if [ -n "$1" ]; then printf '%s' "$1"; return; fi
  [ -f "$2" ] && tr -d '\r\n' < "$2"
}
AGENT_TOKEN=$(read_token "$AGENT_TOKEN" "${PCBRIDGE_TOKEN_FILE:-$HOME/.pcbridge-token}")
REGISTRY_TOKEN=$(read_token "$REGISTRY_TOKEN" "${PCBRIDGE_REGISTRY_TOKEN_FILE:-$HOME/.pcbridge-registry-token}")
HEARTBEAT="${HEARTBEAT:-30}"
KEY="${SSH_KEY:-$HOME/.ssh/id_ed25519}"

KEYARG=()
[ -f "$KEY" ] && KEYARG=(-i "$KEY")
IFS=',' read -r -a TARGETS <<< "$RELAYS"

# 从本机 agent 拿 Tailscale / 局域网地址，让手机先试直连、不行再走中继。
collect_addresses() {
    local body
    body=$(curl -s -m 4 -H "X-Device-Token: ${AGENT_TOKEN}" \
        "http://127.0.0.1:${LOCAL_PORT}/info" 2>/dev/null) || { echo '[]'; return; }
    [ -z "$body" ] && { echo '[]'; return; }
    if command -v python3 >/dev/null 2>&1; then
        printf '%s' "$body" | python3 -c '
import json,sys
try:
    d=json.load(sys.stdin)
    print(json.dumps(d.get("addresses") or [], ensure_ascii=False))
except Exception:
    print("[]")
' 2>/dev/null || echo '[]'
    else
        echo '[]'
    fi
}

register() {
    local relay="$1" addrs="$2" payload b64
    payload=$(printf '{"device":"%s","port":%s,"agent_port":%s,"addresses":%s,"version":"2.0.0","note":"tunnel.sh"}' \
        "$DEVICE" "$PORT" "$LOCAL_PORT" "$addrs")
    b64=$(printf '%s' "$payload" | base64 | tr -d '\n')
    ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new \
        "${KEYARG[@]}" "$relay" \
        "echo $b64 | base64 -d | curl -s -m 8 -X POST '${REGISTRY_URL}/register' \
         -H 'Content-Type: application/json' -H 'X-Registry-Token: ${REGISTRY_TOKEN}' --data-binary @-" \
        2>/dev/null
}

REMOTE="127.0.0.1:${PORT}:127.0.0.1:${LOCAL_PORT}"
ADDRS="$(collect_addresses)"

while true; do
    for target in "${TARGETS[@]}"; do
        echo "[pcbridge] connecting $target  $REMOTE  device=$DEVICE"
        ssh -N \
            -o ServerAliveInterval=30 \
            -o ServerAliveCountMax=3 \
            -o ExitOnForwardFailure=yes \
            -o StrictHostKeyChecking=accept-new \
            "${KEYARG[@]}" -R "$REMOTE" "$target" &
        SSHPID=$!
        sleep 3
        if ! kill -0 "$SSHPID" 2>/dev/null; then
            echo "[pcbridge] $target failed, next"
            wait "$SSHPID" 2>/dev/null
            continue
        fi
        echo "[pcbridge] up via $target, registering"
        register "$target" "$ADDRS"
        while kill -0 "$SSHPID" 2>/dev/null; do
            sleep "$HEARTBEAT"
            kill -0 "$SSHPID" 2>/dev/null || break
            ADDRS="$(collect_addresses)"
            register "$target" "$ADDRS" >/dev/null
        done
        echo "[pcbridge] tunnel down, retry in 5s"
        sleep 5
    done
done
