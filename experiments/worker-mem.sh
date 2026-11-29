echo ===WORKER-PROCS===
ssh -p 8022 node@192.168.8.124 'ps -eo pid,rss,args | sort -k2 -rn | head -12'
echo ===WORKER-MEMINFO===
ssh -p 8022 node@192.168.8.124 'head -5 /proc/meminfo'
