#!/bin/sh
# Termux head (Android/MIUI): start llama-server with args from ~/llm/server.args, plus the monitor.
#   sh start-head.sh          — llama-server + monitor (Termux:Boot)
#   sh start-head.sh server   — restart llama-server only (monitor.py uses this)
# Edit ~/llm/server.args to change model / -t / -c / -ngl; the monitor manages only --rpc.
# PC rpc-servers have two links: USB (adb reverse, 127.0.0.1:50120 CUDA / 50121 CPU) and Wi-Fi
# (ssh -R tunnels, 50111 / 50110). Before every llama-server (re)start pick_rpc() rewrites --rpc to
# USB when it is up, else Wi-Fi; ~/llm/rpc.link = auto | usb | wifi pins it. The choice goes to
# ~/llm/rpc.active for the monitor.
MODE="$1"
LLM_DIR="$HOME/llm"
BIN_DIR="$LLM_DIR/llama-b12845"
ARGS_FILE="$LLM_DIR/server.args"
[ -f "$ARGS_FILE" ] || echo '-m $HOME/llm/qwen3b.gguf --host 0.0.0.0 --port 8080 -t 2 -c 4096 --metrics' > "$ARGS_FILE"
touch "$LLM_DIR/HEAD"

# ---- llama-server ----
[ -f "$LLM_DIR/server.pid" ] && kill "$(cat "$LLM_DIR/server.pid")" 2>/dev/null && sleep 2
pkill -x llama-server 2>/dev/null   # never pkill -f: it matches our own shell
sleep 1
# USB is up if the PC agent answers through adb reverse (9092) or the USB rpc port accepts.
# The rpc port is probed only here, while our llama-server is down, so it disturbs nobody.
pick_rpc() {
  python - "$1" "$(cat "$LLM_DIR/rpc.link" 2>/dev/null || echo auto)" <<'PY'
import os, re, socket, sys, time, urllib.request
args, mode = sys.argv[1], (sys.argv[2].strip() or 'auto')
USB = {50111: 50120, 50120: 50120, 50110: 50121, 50121: 50121}
WIFI = {50111: 50111, 50120: 50111, 50110: 50110, 50121: 50110}
def tcp(p):
    try: socket.create_connection(('127.0.0.1', p), 2).close(); return True
    except OSError: return False
def agent():
    try: return urllib.request.urlopen('http://127.0.0.1:9092/ping', timeout=3).status == 200
    except Exception: return False
usb_up = None
def use_usb(p):
    global usb_up
    if mode == 'usb': return True
    if mode == 'wifi': return False
    if usb_up is None: usb_up = agent()
    return usb_up or tcp(p)
chosen = []
def fix(m):
    out = []
    for ep in m.group(1).split(','):
        h, _, p = ep.rpartition(':')
        if h == '127.0.0.1' and p.isdigit() and int(p) in USB:
            u = USB[int(p)]
            ep = '127.0.0.1:%d' % (u if use_usb(u) else WIFI[int(p)])
            chosen.append(ep)
        out.append(ep)
    return '--rpc ' + ','.join(out)
new = re.sub(r'--rpc\s+(\S+)', fix, args)
link = 'none' if not chosen else ('usb' if all(int(e[-5:]) >= 50120 for e in chosen) else
                                   'wifi' if all(int(e[-5:]) < 50120 for e in chosen) else 'mixed')
open(os.path.expanduser('~/llm/rpc.active'), 'w').write(
    '%s %s %d %s\n' % (link, ','.join(chosen) or '-', time.time(), mode))
print(new)
PY
}

RC=0
if [ -f "$LLM_DIR/llm.off" ]; then
  echo "llm.off: llama-server runs on another node (cluster roles) — skipped"
elif [ -x "$BIN_DIR/llama-server" ]; then
  : > "$LLM_DIR/server.log"
  # Supervisor loop: llama-server exits at once if an --rpc endpoint is not up yet
  # (e.g. head boots before the PC/workers), so restart it every 10 s until it stays.
  # server.pid holds the loop; killing it (TERM) also stops llama-server.
  (
    trap '' HUP
    trap 'kill $CH 2>/dev/null; exit 0' TERM INT
    while :; do
      A=$(cat "$ARGS_FILE")
      case "$A" in *--rpc*) A=$(pick_rpc "$A" 2>>"$LLM_DIR/server.log" || cat "$ARGS_FILE") ;; esac
      echo "== start: $A" >> "$LLM_DIR/server.log"
      eval "set -- $A"
      LD_LIBRARY_PATH="$BIN_DIR" "$BIN_DIR/llama-server" "$@" >> "$LLM_DIR/server.log" 2>&1 &
      CH=$!
      wait $CH
      echo "== llama-server exited (rc $?), restart in 10 s" >> "$LLM_DIR/server.log"
      sleep 10 & wait $!
    done
  ) > /dev/null 2>&1 &
  echo $! > "$LLM_DIR/server.pid"
  echo "llama-server started under restart loop, pid $(cat "$LLM_DIR/server.pid")"
else
  echo "no $BIN_DIR/llama-server — llama-server skipped"
  RC=1
fi
[ "$MODE" = server ] && exit $RC

# ---- monitor ----
[ -f "$LLM_DIR/monitor.pid" ] && kill "$(cat "$LLM_DIR/monitor.pid")" 2>/dev/null && sleep 1
nohup python "$LLM_DIR/monitor.py" > "$LLM_DIR/monitor.log" 2>&1 &
echo $! > "$LLM_DIR/monitor.pid"
echo "monitor started, pid $(cat "$LLM_DIR/monitor.pid") — http://<head-ip>:9090"
