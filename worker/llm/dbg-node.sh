echo ===MONITOR-LOG===
tail -4 llm/monitor.log
echo ===RPC-LOG===
tail -6 llm/rpc.log
echo ===PROCS===
ps -eo pid,rss,args | grep -E 'monitor.py|ggml-rpc' | grep -v grep
echo ===TOP-TEST===
python - <<'EOF'
import subprocess, re
o = subprocess.run(['top','-b','-n','1'], capture_output=True, text=True, timeout=6).stdout
for line in o.split('\n'):
    if '%idle' in line and '%cpu' in line:
        print('LINE:', line)
        f = dict(re.findall(r'([\d.]+)%(\w+)', line))
        inv = {v: float(k) for k, v in f.items()}
        print('parsed:', inv)
        break
else:
    print('NO CPU LINE')
EOF
