#!/usr/bin/env bash
# operit-pc-bridge / tunnel.sh
# Linux / macOS 版反向隧道。断线自动重连。
#   ./tunnel.sh root@1.2.3.4 9101

set -u

RELAY="${1:?用法: tunnel.sh <user@relay> [port]}"
PORT="${2:-9101}"
LOCAL_PORT="${LOCAL_PORT:-8765}"
KEY="${SSH_KEY:-$HOME/.ssh/id_ed25519}"

REMOTE="127.0.0.1:${PORT}:127.0.0.1:${LOCAL_PORT}"

KEYARG=()
[ -f "$KEY" ] && KEYARG=(-i "$KEY")

while true; do
  echo "[pcbridge] connecting $RELAY  $REMOTE"
  ssh -N \
    -o ServerAliveInterval=30 \
    -o ServerAliveCountMax=3 \
    -o ExitOnForwardFailure=yes \
    -o StrictHostKeyChecking=accept-new \
    "${KEYARG[@]}" -R "$REMOTE" "$RELAY"
  echo "[pcbridge] tunnel down, retry in 5s"
  sleep 5
done
