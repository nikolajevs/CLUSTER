pkg install -y cmake vulkan-loader >/dev/null 2>&1
cd ~/llm/llama.cpp-b12845
cmake -B build-vk -DGGML_VULKAN=ON -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release > ~/llm/build-vk.log 2>&1
nohup cmake --build build-vk -j4 --target llama-bench llama-cli llama-server ggml-rpc-server >> ~/llm/build-vk.log 2>&1 &
echo BUILD-STARTED
