#!/bin/sh
LLM_DIR="$HOME/llm"
BIN_DIR="$LLM_DIR/llama-b12845"
for p in monitor rpc; do
  [ -f "$LLM_DIR/$p.pid" ] && kill "$(cat "$LLM_DIR/$p.pid")" 2>/dev/null
done
sleep 1
RPC_BIN="$BIN_DIR/ggml-rpc-server"
[ -x "$RPC_BIN" ] || RPC_BIN="$BIN_DIR/rpc-server"
if [ -x "$RPC_BIN" ]; then
  LD_LIBRARY_PATH="$BIN_DIR" nohup "$RPC_BIN" -H 0.0.0.0 -p 50100 -t 4 \
    > "$LLM_DIR/rpc.log" 2>&1 &
  echo $! > "$LLM_DIR/rpc.pid"
fi
PY=python3; [ -d /data/data/com.termux/files/usr ] && PY=python
nohup "$PY" "$LLM_DIR/monitor.py" > "$LLM_DIR/monitor.log" 2>&1 &
echo $! > "$LLM_DIR/monitor.pid"
