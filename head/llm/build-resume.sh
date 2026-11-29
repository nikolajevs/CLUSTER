termux-wake-lock 2>/dev/null
cd ~/llm/llama.cpp-b12845
nohup cmake --build build-vk -j4 --target llama-bench llama-cli llama-server ggml-rpc-server >> ~/llm/build-vk.log 2>&1 &
echo BUILD-RESUMED
