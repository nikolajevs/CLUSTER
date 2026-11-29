pkg install -y strace 2>&1 | tail -1
cd llm/llama-b12845
LD_LIBRARY_PATH=. timeout 10 "$PREFIX/bin/strace" -f -e trace=socket,bind,listen ./ggml-rpc-server -H 127.0.0.1 -p 50052 2>&1 | tail -12
