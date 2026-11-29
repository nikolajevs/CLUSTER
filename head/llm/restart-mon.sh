scp -P 8022 ~/llm/monitor.py node@192.168.8.124:llm/monitor.py
ssh -p 8022 node@192.168.8.124 'kill $(cat llm/monitor.pid) 2>/dev/null; sleep 1; nohup python llm/monitor.py > llm/monitor.log 2>&1 & echo $! > llm/monitor.pid; sleep 4; echo restarted'
