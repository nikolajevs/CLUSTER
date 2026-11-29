S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }

echo ===LLAMA-SERVICE===
S bash -c 'cat > /etc/systemd/system/llama-server.service <<EOF
[Unit]
Description=llama.cpp LLM server (qwen2.5-3b)
After=network.target

[Service]
Type=simple
User=phablet
WorkingDirectory=/home/phablet/llm/llama-b12845
Environment=LD_LIBRARY_PATH=/home/phablet/llm/llama-b12845
ExecStart=/home/phablet/llm/llama-b12845/llama-server -m /home/phablet/llm/qwen3b.gguf --host 0.0.0.0 --port 8080 -t 2 -c 4096
Restart=always
RestartSec=10
Nice=-5

[Install]
WantedBy=multi-user.target
EOF'

echo ===MONITOR-SERVICE===
S bash -c 'cat > /etc/systemd/system/redmi-monitor.service <<EOF
[Unit]
Description=Redmi phone status dashboard :9090
After=network.target

[Service]
Type=simple
User=phablet
ExecStart=/usr/bin/python3 /home/phablet/llm/monitor.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF'

echo ===STOP-MANUAL===
pkill -x llama-server 2>/dev/null
if [ -f ~/llm/monitor.pid ]; then kill "$(cat ~/llm/monitor.pid)" 2>/dev/null; fi
sleep 2

echo ===ENABLE===
S systemctl daemon-reload
S systemctl enable --now llama-server.service redmi-monitor.service 2>&1
sleep 3
systemctl is-enabled llama-server redmi-monitor
systemctl is-active llama-server redmi-monitor

echo ===STATIC-IP===
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' nmcli connection modify B535_90A3_5G ipv4.method manual ipv4.addresses 192.168.8.123/24 ipv4.gateway 192.168.8.1 ipv4.dns 192.168.8.1
echo modified-ok
