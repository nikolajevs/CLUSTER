echo ===JOURNAL-CAP===
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' mkdir -p /etc/systemd/journald.conf.d
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' bash -c 'printf "[Journal]\nSystemMaxUse=50M\n" > /etc/systemd/journald.conf.d/size-cap.conf'
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' systemctl restart systemd-journald 2>/dev/null
echo cap-set
echo ===DISK===
df -B1M / | tail -1
echo ===VAR-BIG===
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' du -xsh /var/* 2>/dev/null | sort -rh | head -6
echo ===UPDATES===
system-image-cli -i 2>/dev/null | grep -Ei 'version|channel|build' | head -6
echo ===CRASH-DIRS===
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' du -sh /var/crash /var/tmp /tmp 2>/dev/null
