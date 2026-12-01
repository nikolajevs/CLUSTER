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
# auto: USB only if (1) the PC agent answers through adb reverse (9092) -- a TCP connect to 5012x
# is not enough, adbd keeps a stale listener after adb drops -- and (2) the PC rpc-servers already
# hold this model in their -c cache (~/llm/rpc.warm: keys of the configs the monitor saw fully loaded).
# A cold load pushes GBs of weights and has killed adb mid-upload, so it always goes over Wi-Fi.
pick_rpc() {
  python - "$1" "$(cat "$LLM_DIR/rpc.link" 2>/dev/null || echo auto)" <<'PY'
import os, re, socket, sys, time, urllib.request
args, mode = sys.argv[1], (sys.argv[2].strip() or 'auto')
USB = {50111: 50120, 50120: 50120, 50110: 50121, 50121: 50121}
WIFI = {50111: 50111, 50120: 50111, 50110: 50110, 50121: 50110}
def agent():
    try: return urllib.request.urlopen('http://127.0.0.1:9092/ping', timeout=3).status == 200
    except Exception: return False
def weights_key(a):
    """What the rpc-servers' cache depends on: model, -ngl, -ts and which PC workers (not the link)."""
    opt = lambda *f: next((m.group(1) for x in f for m in [re.search(r'(?:^|\s)' + re.escape(x) + r'\s+(\S+)', a)] if m), '')
    m = re.search(r'--rpc\s+(\S+)', a)
    pairs = sorted({('cuda' if int(p) in (50111, 50120) else 'cpu') if h == '127.0.0.1' and p.isdigit() and int(p) in USB else ep
                    for ep in (m.group(1).split(',') if m else []) for h, _, p in [ep.rpartition(':')]})
    # a speculative draft (-md) also lives in the rpc-servers' cache: a new draft is a cold load
    md = os.path.basename(opt('-md', '--model-draft', '--spec-draft-model'))
    return '|'.join([os.path.basename(opt('-m', '--model')) + ('+' + md if md else ''), opt('-ngl', '--n-gpu-layers'),
                     opt('-ts', '--tensor-split'), '+'.join(pairs)])
key = weights_key(args)
try: warm = key in open(os.path.expanduser('~/llm/rpc.warm')).read().split()   # one key per line
except OSError: warm = False
why = mode
if mode == 'usb': usb = True
elif mode == 'wifi': usb = False
else:
    usb = warm and agent()
    why = 'auto:' + ('usb' if usb else 'cold' if not warm else 'usb-down')
def use_usb(p): return usb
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
# llama.cpp drops an --rpc worker it cannot reach and loads that worker's layers into the phone's RAM
# instead (7B: LMK then kills all of Termux). --device RPC0..N-1 makes it exit at once in that case.
m = re.search(r'--rpc\s+(\S+)', new)
eps = [e for e in m.group(1).split(',') if e] if m else []
if eps and not re.search(r'(?:^|\s)(?:--device|-dev)\s', new):
    new += ' --device ' + ','.join('RPC%d' % i for i in range(len(eps)))
link ='none' if not chosen else ('usb' if all(int(e[-5:]) >= 50120 for e in chosen) else
                                   'wifi' if all(int(e[-5:]) < 50120 for e in chosen) else 'mixed')
open(os.path.expanduser('~/llm/rpc.active'), 'w').write(
    '%s %s %d %s %s %s\n' % (link, ','.join(chosen) or '-', time.time(), mode, why, key.replace(' ', '_')))
print(new)
PY
}

# Crash-loop guard. When the model does not fit in RAM, Android's LMK kills all of Termux during
# the load; Termux is reopened (PC usb role / ensure-head.sh), llama-server starts again and is
# killed again. 3 starts within 15 min with no healthy model since (~/llm/llm.ok, touched by the
# monitor) -> llm.crashloop: llama-server is not started, only the monitor, which shows it and
# offers rollback. Restart / Apply in the monitor clears it.
crash_guard() {
  [ -f "$LLM_DIR/llm.crashloop" ] && return 1
  now=$(date +%s)
  ok=$(stat -c %Y "$LLM_DIR/llm.ok" 2>/dev/null || echo 0)
  { tail -n 4 "$LLM_DIR/llm.starts" 2>/dev/null; echo "$now"; } > "$LLM_DIR/llm.starts.tmp"
  mv "$LLM_DIR/llm.starts.tmp" "$LLM_DIR/llm.starts"
  n=$(awk -v t=$((now - 900)) -v ok="$ok" '$1 > t && $1 > ok' "$LLM_DIR/llm.starts" | wc -l)
  if [ "$n" -ge 3 ]; then
    echo "$now $n" > "$LLM_DIR/llm.crashloop"
    return 1
  fi
  return 0
}

# Every --rpc worker must answer before llama-server starts. llama.cpp skips a worker it cannot reach
# and loads the model into the phone instead: 7B + 32k KV is more than the free RAM, so Android's LMK
# kills all of Termux ~40 s later (01.12.2026: head rebooted while the PC was not reachable yet).
# --list-devices connects to each worker (hello + memory query) and exits without loading anything.
# Prints the workers that did not answer; returns 1 if any.
rpc_down() {
  eps=$(printf '%s\n' "$1" | sed -n 's/.*--rpc[[:space:]][[:space:]]*\([^[:space:]]*\).*/\1/p')
  [ -n "$eps" ] || return 0
  n=$(printf '%s\n' "$eps" | tr ',' '\n' | grep -c .)
  out=$(LD_LIBRARY_PATH="$BIN_DIR" timeout 30 "$BIN_DIR/llama-server" --rpc "$eps" --list-devices 2>&1)
  [ "$(printf '%s\n' "$out" | grep -cE '^[[:space:]]*RPC[0-9]+:')" -ge "$n" ] && return 0
  printf '%s\n' "$out" | sed -n 's/.*Failed to connect to \([^[:space:]]*\).*/\1/p' | tr '\n' ' '
  return 1
}

RC=0
if [ -f "$LLM_DIR/llm.off" ]; then
  echo "llm.off: llama-server runs on another node (cluster roles) — skipped"
elif ! crash_guard; then
  echo "llm.crashloop: llama-server died on start 3 times in 15 min (out of memory?) — skipped; see the monitor"
elif [ -x "$BIN_DIR/llama-server" ]; then
  # keep the previous run's log: after a reboot it is the only trace of what went wrong
  [ -s "$LLM_DIR/server.log" ] && mv -f "$LLM_DIR/server.log" "$LLM_DIR/server.log.prev"
  : > "$LLM_DIR/server.log"
  # Supervisor loop: wait until every --rpc worker answers (head boots before the PC, USB/Wi-Fi not
  # up yet), then run llama-server and restart it 10 s after it exits.
  # server.pid holds the loop; killing it (TERM) also stops llama-server.
  (
    trap '' HUP
    trap '[ -n "$CH" ] && kill $CH 2>/dev/null; exit 0' TERM INT
    CH= WAITING= WAITED=
    while :; do
      A=$(cat "$ARGS_FILE")
      case "$A" in *--rpc*) A=$(pick_rpc "$A" 2>>"$LLM_DIR/server.log" || cat "$ARGS_FILE") ;; esac
      if ! D=$(rpc_down "$A"); then
        D=${D:-"no answer in 30 s"}
        [ -n "$WAITING" ] && [ "$WAITED" = "$D" ] ||
          echo "== waiting for RPC workers ($D) - llama-server not started, retry every 10 s" >> "$LLM_DIR/server.log"
        WAITING=1 WAITED=$D
        sleep 10 & wait $!
        continue
      fi
      [ -n "$WAITING" ] && echo "== RPC workers answer" >> "$LLM_DIR/server.log"
      WAITING= WAITED=
      echo "== start: $A" >> "$LLM_DIR/server.log"
      eval "set -- $A"
      LD_LIBRARY_PATH="$BIN_DIR" "$BIN_DIR/llama-server" "$@" >> "$LLM_DIR/server.log" 2>&1 &
      CH=$!
      wait $CH
      echo "== llama-server exited (rc $?), restart in 10 s" >> "$LLM_DIR/server.log"
      CH=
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
