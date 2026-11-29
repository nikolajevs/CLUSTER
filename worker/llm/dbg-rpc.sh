command -v strace >/dev/null || pkg install -y strace >/dev/null 2>&1
cd llm/llama-b12845
LD_LIBRARY_PATH=. timeout 8 strace -f -e trace=socket,bind,setsockopt ./ggml-rpc-server -H 127.0.0.1 -p 50052 2>&1 | grep -E 'socket\(|bind\(|setsockopt\(' | head -12
echo ===GLIBC-CHECK===
LD_LIBRARY_PATH=. ./ggml-rpc-server --help 2>&1 | head -12
