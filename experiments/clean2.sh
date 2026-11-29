echo ===SUDO-TEST===
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' id 2>&1 | head -2
echo ===JOURNAL-VACUUM===
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' journalctl --vacuum-size=50M 2>&1 | tail -3
echo ===DISK-AFTER===
df -h / | tail -1
echo ===LOG-BIG===
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' du -sh /var/log/* 2>/dev/null | sort -rh | head -8
