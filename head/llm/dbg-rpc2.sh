echo STRACE: $(command -v strace || echo missing)
if ! command -v strace >/dev/null; then pkg install -y strace 2>&1 | tail -2; fi
cd llm/llama-b12845
LD_LIBRARY_PATH=. timeout 10 strace -f -e trace=socket,bind,listen ./ggml-rpc-server -H 127.0.0.1 -p 50052 2>&1 | tail -15
