S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===MOUNTS===
mount | grep -E ' / | /var' | head -5
echo ===DELETED-HELD===
S lsof +L1 2>/dev/null | grep -i journal | head -5
echo ===RESTART-JOURNALD===
S systemctl restart systemd-journald.socket systemd-journald.service 2>&1 | head -3
sleep 2
df -B1M / | tail -1
echo ===WRITE-CAP===
S mount -o remount,rw / && echo remounted-rw
S bash -c 'mkdir -p /etc/systemd/journald.conf.d && printf "[Journal]\nSystemMaxUse=50M\n" > /etc/systemd/journald.conf.d/size-cap.conf && cat /etc/systemd/journald.conf.d/size-cap.conf'
S mount -o remount,ro / && echo remounted-ro
S systemctl restart systemd-journald 2>&1 | head -2
echo ===FINAL===
df -B1M / | tail -1
journalctl --disk-usage 2>/dev/null
