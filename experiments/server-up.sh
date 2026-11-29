cd ~/llm/llama-b12845
pkill -f llama-server 2>/dev/null
sleep 1
LD_LIBRARY_PATH=. nohup ./llama-server -m ../qwen3b.gguf --host 0.0.0.0 --port 8080 -t 2 -c 4096 --no-webui > ~/llm/server.log 2>&1 &
echo started
sleep 20
tail -5 ~/llm/server.log
echo ===HEALTH===
wget -qO- http://127.0.0.1:8080/health || echo not-ready-yet
