S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
S mount -o remount,rw / || exit 1
S bash -c 'cat > /etc/sudoers.d/cluster-monitor <<EOF
Cmnd_Alias CLUSTER_SVC = /bin/sh -c cp /home/phablet/llm/llama-server.service.tmp /etc/systemd/system/llama-server.service && systemctl daemon-reload && systemctl restart llama-server
phablet ALL=(root) NOPASSWD: /usr/bin/systemctl restart llama-server, /usr/bin/systemctl stop llama-server, /usr/bin/systemctl daemon-reload, CLUSTER_SVC
EOF
chmod 440 /etc/sudoers.d/cluster-monitor
visudo -cf /etc/sudoers.d/cluster-monitor'
S mount -o remount,ro /
echo ===TEST===
sudo -n -l | tail -5
