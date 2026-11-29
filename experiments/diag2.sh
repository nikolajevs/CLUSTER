echo ===D-STATE-PROCS===
ps -eo stat,pid,comm | grep '^D' | head -30
echo ===ZOMBIES===
ps -eo stat,pid,ppid,comm | grep '^Z' | head -20
echo ===SUDO-TEST===
echo 'kilometr32' | sudo -S -p '' true 2>/dev/null && echo SUDO-OK || echo SUDO-FAIL
echo ===VAR-LOG===
echo 'kilometr32' | sudo -S -p '' du -sh /var/log/* 2>/dev/null | sort -rh | head -12
echo ===JOURNAL-SIZE===
echo 'kilometr32' | sudo -S -p '' journalctl --disk-usage 2>/dev/null
echo ===USR-BIG===
du -xsh /usr/* 2>/dev/null | sort -rh | head -8
echo ===VAR-BIG===
echo 'kilometr32' | sudo -S -p '' du -xsh /var/* 2>/dev/null | sort -rh | head -8
echo ===CRASH===
ls -la /var/crash/ 2>/dev/null | head
echo ===OLD-LOGS===
echo 'kilometr32' | sudo -S -p '' find /var/log -name '*.gz' -o -name '*.1' -o -name '*.old' 2>/dev/null | head -20
echo ===THERMAL===
cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null
