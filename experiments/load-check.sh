echo ===HEAD-PROCS-BY-CPU===
ps -eo pcpu,pmem,rss,etime,comm --sort=-pcpu | head -14
echo ===HEAD-PROCS-BY-MEM===
ps -eo pcpu,rss,comm --sort=-rss | head -10
echo ===WORKER-TOP===
ssh -p 8022 node@192.168.8.124 'top -b -n 1 -o %CPU 2>/dev/null | head -18'
