echo ===PARENT-OF-ZOMBIES===
ps -p 3623 -o pid,ppid,user,comm,args 2>/dev/null || echo gone
echo ===GROUPS===
id
echo ===SUDO-RETRY===
printf 'kilometr32\n' | sudo -S -p '' id 2>&1 | head -3
echo ===SUDO-NOPASS===
sudo -n id 2>&1 | head -2
echo ===VAR-LOG-USER===
du -sh /var/log 2>/dev/null
ls -la /var/log/ 2>/dev/null | head -25
echo ===JOURNAL===
journalctl --disk-usage 2>&1 | head -2
echo ===SYSTEMD-FAILED===
systemctl --failed --no-pager 2>/dev/null | head -10
systemctl --user --failed --no-pager 2>/dev/null | head -10
