#!/bin/sh
# Termux head (Android/MIUI): start llama-server with args from ~/llm/server.args, plus the monitor.
#   sh start-head.sh          — llama-server + monitor (Termux:Boot)
#   sh start-head.sh server   — restart llama-server only (monitor.py uses this)
# Edit ~/llm/server.args to change model / -t / -c / -ngl; the monitor manages only --rpc.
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
RC=0
if [ -f "$LLM_DIR/llm.off" ]; then
  echo "llm.off: llama-server runs on another node (cluster roles) — skipped"
elif [ -x "$BIN_DIR/llama-server" ]; then
  eval "set -- $(cat "$ARGS_FILE")"
  : > "$LLM_DIR/server.log"
  # Supervisor loop: llama-server exits at once if an --rpc endpoint is not up yet
  # (e.g. head boots before the PC/workers), so restart it every 10 s until it stays.
  # server.pid holds the loop; killing it (TERM) also stops llama-server.
  (
    trap '' HUP
    trap 'kill $CH 2>/dev/null; exit 0' TERM INT
    while :; do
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
