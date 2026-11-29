S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===ADD-RPC-FLAG===
S sed -i 's/--port 8080 -t 2 -c 4096 --metrics/--port 8080 -t 2 -c 4096 --metrics --rpc 192.168.8.124:50100/' /etc/systemd/system/llama-server.service
S grep ExecStart /etc/systemd/system/llama-server.service
S systemctl daemon-reload
S systemctl restart llama-server
sleep 20
echo ===LOG===
journalctl -u llama-server -n 40 --no-pager | grep -E 'RPC|rpc|device|model|listening|err|fail' | tail -15
echo ===HEALTH===
wget -qO- -T 5 http://127.0.0.1:8080/health || echo not-ready
