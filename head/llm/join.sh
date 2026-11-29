#!/bin/sh
# Redmi Cluster — auto-onboarding of a new node.
# Served by head monitor at /join.sh (__HEAD__ substituted).
# Usage on the NEW device:
#   Termux (Android):  pkg install -y curl && curl -s http://HEAD:9090/join.sh | sh
#   Linux phone (UT):  wget -qO- http://HEAD:9090/join.sh | sh
# Idempotent: safe to re-run (updates monitor, restarts services, re-registers).
HEAD='__HEAD__'
LLAMA_TAG='b12845'
RPC_PORT=50100
MON_PORT=9090
LLM_DIR="$HOME/llm"

say() { printf '\n== %s\n' "$*"; }
dl() { # dl URL OUT
  if command -v curl >/dev/null 2>&1; then curl -fsSL -o "$2" "$1"
  else wget -qO "$2" "$1"; fi
}

# ---------- 1. environment ----------
TERMUX=0
[ -n "$TERMUX_VERSION" ] && TERMUX=1
[ -d /data/data/com.termux/files/usr ] && TERMUX=1
ARCH=$(uname -m)
say "device: arch=$ARCH termux=$TERMUX head=$HEAD"

if [ "$TERMUX" = 1 ]; then
  SSH_PORT=8022
  PY=python
  say "installing termux packages (python, openssh)"
  pkg install -y python openssh >/dev/null 2>&1 || pkg install -y python openssh
  command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock
else
  SSH_PORT=22
  PY=python3
  command -v python3 >/dev/null 2>&1 || { say "ERROR: python3 required"; exit 1; }
fi

mkdir -p "$LLM_DIR" "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
echo "$HEAD" > "$LLM_DIR/head.url"

if [ -f "$LLM_DIR/HEAD" ]; then
  say "this device is the cluster HEAD — nothing to install"
  exit 0
fi

# ---------- 2. monitor ----------
say "fetching monitor"
dl "$HEAD/monitor.py" "$LLM_DIR/monitor.py" || { say "ERROR: cannot reach head"; exit 1; }

# ---------- 3. ssh access for head ----------
say "authorizing head ssh key"
PUB=$(dl "$HEAD/head.pub" - 2>/dev/null || true)
[ -z "$PUB" ] && PUB=$(if command -v curl >/dev/null 2>&1; then curl -fsSL "$HEAD/head.pub"; else wget -qO- "$HEAD/head.pub"; fi)
if [ -n "$PUB" ]; then
  touch "$HOME/.ssh/authorized_keys"
  grep -qF "$PUB" "$HOME/.ssh/authorized_keys" 2>/dev/null || echo "$PUB" >> "$HOME/.ssh/authorized_keys"
  chmod 600 "$HOME/.ssh/authorized_keys"
fi
if [ "$TERMUX" = 1 ]; then
  sshd 2>/dev/null || true
else
  if ! (command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -q ':22 ') \
     && ! netstat -ltn 2>/dev/null | grep -q ':22 '; then
    say "NOTE: sshd not listening on :22 — enable SSH (UT Tweak Tool on Ubuntu Touch)"
  fi
fi

# ---------- 4. llama.cpp rpc-server ----------
BIN_DIR="$LLM_DIR/llama-$LLAMA_TAG"
if [ ! -x "$BIN_DIR/ggml-rpc-server" ] && [ ! -x "$BIN_DIR/rpc-server" ]; then
  case "$ARCH" in
    aarch64|arm64)
      if [ "$TERMUX" = 1 ]; then PKG="llama-$LLAMA_TAG-bin-android-arm64.tar.gz"
      else PKG="llama-$LLAMA_TAG-bin-ubuntu-arm64.tar.gz"; fi
      say "downloading llama.cpp ($PKG)"
      dl "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_TAG/$PKG" "$LLM_DIR/llama.tgz" \
        && tar xzf "$LLM_DIR/llama.tgz" -C "$LLM_DIR" && rm -f "$LLM_DIR/llama.tgz"
      ;;
    *) say "NOTE: arch $ARCH not supported for llama.cpp — monitor only" ;;
  esac
fi

# ---------- 5. start script + services ----------
cat > "$LLM_DIR/start-worker.sh" <<'EOS'
#!/bin/sh
LLM_DIR="$HOME/llm"
BIN_DIR="$LLM_DIR/llama-b12845"
for p in monitor rpc; do
  [ -f "$LLM_DIR/$p.pid" ] && kill "$(cat "$LLM_DIR/$p.pid")" 2>/dev/null
done
sleep 1
RPC_BIN="$BIN_DIR/ggml-rpc-server"
[ -x "$RPC_BIN" ] || RPC_BIN="$BIN_DIR/rpc-server"
if [ -f "$LLM_DIR/disabled" ]; then
  echo "node disabled — rpc not started"
elif [ -x "$RPC_BIN" ]; then
  LD_LIBRARY_PATH="$BIN_DIR" nohup "$RPC_BIN" -H 0.0.0.0 -p 50100 \
    > "$LLM_DIR/rpc.log" 2>&1 &
  echo $! > "$LLM_DIR/rpc.pid"
fi
PY=python3; [ -d /data/data/com.termux/files/usr ] && PY=python
nohup "$PY" "$LLM_DIR/monitor.py" > "$LLM_DIR/monitor.log" 2>&1 &
echo $! > "$LLM_DIR/monitor.pid"
EOS
chmod +x "$LLM_DIR/start-worker.sh"
say "starting services"
sh "$LLM_DIR/start-worker.sh"

# ---------- 6. autostart on boot ----------
if [ "$TERMUX" = 1 ]; then
  mkdir -p "$HOME/.termux/boot"
  cat > "$HOME/.termux/boot/redmi-cluster.sh" <<'EOS'
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
sshd
sh "$HOME/llm/start-worker.sh"
EOS
  chmod +x "$HOME/.termux/boot/redmi-cluster.sh"
  say "autostart: Termux:Boot script installed (install Termux:Boot app from F-Droid if absent)"
else
  if command -v systemctl >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
    sudo sh -c 'cat > /etc/systemd/system/redmi-worker.service <<EOF
[Unit]
Description=Redmi cluster worker (monitor + rpc)
After=network.target

[Service]
Type=forking
User='"$USER"'
ExecStart=/bin/sh '"$LLM_DIR"'/start-worker.sh
RemainAfterExit=yes
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload && systemctl enable redmi-worker.service' && say "autostart: systemd redmi-worker.service enabled"
  else
    say "NOTE: no passwordless sudo — services run now; for boot autostart add redmi-worker.service manually (see README)"
  fi
fi

# ---------- 7. register in cluster ----------
NAME=$(getprop ro.product.model 2>/dev/null || hostname 2>/dev/null || echo node)
NAME=$(echo "$NAME" | tr -d '"\\' | cut -c1-32)
say "registering as '$NAME'"
BODY='{"name":"'"$NAME"'","role":"worker","port":'"$MON_PORT"',"ssh_port":'"$SSH_PORT"',"rpc_port":'"$RPC_PORT"'}'
if command -v curl >/dev/null 2>&1; then
  curl -fsSL -X POST -H 'Content-Type: application/json' -d "$BODY" "$HEAD/join"
else
  wget -qO- --header='Content-Type: application/json' --post-data="$BODY" "$HEAD/join"
fi
echo
say "DONE. node monitor: http://$(hostname 2>/dev/null || echo device):$MON_PORT  (head UI shows this node)"
