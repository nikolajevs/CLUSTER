#!/bin/sh
# Bring the head back after Termux was restarted without a reboot (MIUI kill, swipe-away):
# Termux:Boot fires only at boot, so ~/.bashrc runs this on every new Termux session.
# Idempotent: starts only what is not running (sshd, monitor, llama-server loop).
#   echo '[ -f ~/llm/ensure-head.sh ] && (sh ~/llm/ensure-head.sh >/dev/null 2>&1 &)' >> ~/.bashrc
L="$HOME/llm"
[ -f "$L/HEAD" ] || exit 0
alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }
command -v termux-wake-lock >/dev/null && termux-wake-lock
pgrep -x sshd >/dev/null || sshd
if alive "$L/monitor.pid"; then
  alive "$L/server.pid" || [ -f "$L/llm.off" ] || sh "$L/start-head.sh" server
elif alive "$L/server.pid" || [ -f "$L/llm.off" ]; then
  nohup python "$L/monitor.py" > "$L/monitor.log" 2>&1 &
  echo $! > "$L/monitor.pid"
else
  sh "$L/start-head.sh"
fi
