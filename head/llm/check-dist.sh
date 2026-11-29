ssh -p 8022 node@192.168.8.124 'ps -eo rss,comm | grep ggml | head -2'
journalctl -u llama-server --since '19:49' --no-pager | grep -iE 'RPC\[|buffer|assigned|device' | head -10
