echo ===TOP===
top -b -n 1 2>/dev/null | head -6
echo ===DUMPSYS===
dumpsys cpuinfo 2>/dev/null | head -8
echo ===PROC-LOADAVG===
cat /proc/loadavg 2>/dev/null
echo ===STAT===
head -1 /proc/stat 2>/dev/null || echo blocked
