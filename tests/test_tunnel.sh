#!/usr/bin/env bash
# operit-pc-bridge / tests/test_tunnel.sh
# tunnel.sh 黑盒烟测：用 ssh 桩验证参数拼装、中继回退、登记心跳，不依赖真实 sshd。
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
TUNNEL="$ROOT/agent/tunnel.sh"

PASS=0
FAIL=0
TMP="$(mktemp -d)"

cleanup() {
  [ -n "${REG_PID:-}" ] && kill "$REG_PID" 2>/dev/null
  [ -n "${TUN_PID:-}" ] && kill "$TUN_PID" 2>/dev/null
  rm -rf "$TMP"
}
trap cleanup EXIT

ok() { PASS=$((PASS + 1)); echo "  ok   $1"; }
no() { FAIL=$((FAIL + 1)); echo "  FAIL $1"; }
has() { grep -q -- "$2" "$3" 2>/dev/null; }

echo "== 1. 语法与用法 =="
if bash -n "$TUNNEL"; then ok "bash -n agent/tunnel.sh"; else no "bash -n agent/tunnel.sh"; fi

bash "$TUNNEL" >"$TMP/usage.txt" 2>&1
if [ $? -eq 2 ]; then ok "无参数时退出码 2"; else no "无参数时退出码 2"; fi

echo "== 2. 假登记表 =="
PORT_REG=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')
cat >"$TMP/reg.py" <<'PY'
import json
import socketserver
import sys
from http.server import BaseHTTPRequestHandler

OUT = sys.argv[2]


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode("utf-8", "replace")
        rec = {
            "path": self.path,
            "token": self.headers.get("X-Registry-Token") or "",
            "body": body,
        }
        with open(OUT, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        b = b'{"ok":true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


socketserver.TCPServer.allow_reuse_address = True
socketserver.TCPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PY

python3 "$TMP/reg.py" "$PORT_REG" "$TMP/reg.log" &
REG_PID=$!
sleep 0.6
if kill -0 "$REG_PID" 2>/dev/null; then ok "假登记表起在 $PORT_REG"; else no "假登记表启动"; fi

echo "== 3. ssh 桩 =="
mkdir -p "$TMP/bin"
cat >"$TMP/bin/ssh" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$SSH_LOG"
isfwd=0
for a in "$@"; do
  [ "$a" = "-N" ] && isfwd=1
done
last="${*: -1}"
if [ "$isfwd" = "1" ]; then
  case " ${FAIL_TARGETS:-} " in
    *" $last "*) echo "[stub] refuse $last" >&2; exit 255 ;;
  esac
  echo "[stub] forward up $last"
  sleep 60
  exit 0
fi
bash -c "$last"
SH
chmod +x "$TMP/bin/ssh"
ok "ssh 桩就位"

echo "== 4. 跑 tunnel.sh（首个中继失败，回退第二个） =="
: >"$TMP/ssh.log"
: >"$TMP/reg.log"
PATH="$TMP/bin:$PATH" \
SSH_LOG="$TMP/ssh.log" \
FAIL_TARGETS="user@relay1" \
HEARTBEAT=1 \
LOCAL_PORT=8765 \
PCBRIDGE_DEVICE=testbox \
PCBRIDGE_TOKEN=devtok \
PCBRIDGE_TOKEN_FILE="$TMP/no-dev-token" \
PCBRIDGE_REGISTRY_TOKEN_FILE="$TMP/no-reg-token" \
REGISTRY_TOKEN=regtok \
REGISTRY_URL="http://127.0.0.1:$PORT_REG" \
SSH_KEY="$TMP/no-key" \
timeout 9 bash "$TUNNEL" "user@relay1,user@relay2" 9101 >"$TMP/tun.log" 2>&1 &
TUN_PID=$!
wait "$TUN_PID"
TUN_PID=""

if has "反向端口 9101 -> 8765" "-R 127.0.0.1:9101:127.0.0.1:8765" "$TMP/ssh.log"; then
  ok "反向转发参数正确"
else
  no "反向转发参数正确"
fi

if has "试过 relay1" "user@relay1" "$TMP/ssh.log"; then ok "尝试了第一个中继"; else no "尝试了第一个中继"; fi
if has "回退到 relay2" "user@relay2" "$TMP/ssh.log"; then ok "回退到第二个中继"; else no "回退到第二个中继"; fi
if has "打印 failed, next" "failed, next" "$TMP/tun.log"; then ok "失败后继续下一个"; else no "失败后继续下一个"; fi

REG_COUNT=$(grep -c . "$TMP/reg.log" 2>/dev/null || echo 0)
if [ "$REG_COUNT" -ge 2 ]; then
  ok "登记+心跳共 $REG_COUNT 次"
else
  no "登记+心跳次数（实际 $REG_COUNT）"
fi

echo "== 5. 登记内容 =="
if python3 - "$TMP/reg.log" <<'PY'
import json
import sys

lines = [l for l in open(sys.argv[1], encoding="utf-8").read().splitlines() if l.strip()]
if not lines:
    print("  FAIL 登记日志为空")
    raise SystemExit(0)

bad = 0
no = lambda m: (print("  FAIL " + m), globals().__setitem__("bad", 1))

last = json.loads(lines[-1])
body = json.loads(last["body"])
if last["path"] != "/register":
    no("登记路径 %s" % last["path"])
if last["token"] != "regtok":
    no("登记令牌 %r" % last["token"])
if body.get("device") != "testbox":
    no("device=%r" % body.get("device"))
if body.get("port") != 9101:
    no("port=%r" % body.get("port"))
if body.get("agent_port") != 8765:
    no("agent_port=%r" % body.get("agent_port"))
if not isinstance(body.get("addresses"), list):
    no("addresses 不是数组")
raise SystemExit(1 if bad else 0)
PY
then
  ok "登记体字段与期望一致"
else
  no "登记体字段与期望不一致"
fi

echo
echo "通过 $PASS 项，失败 $FAIL 项"
[ "$FAIL" -eq 0 ] || exit 1
