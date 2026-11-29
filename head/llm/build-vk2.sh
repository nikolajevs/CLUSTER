pkg install -y git shaderc >/dev/null 2>&1
command -v glslc git
cd ~/llm/llama.cpp-b12845
rm -rf build-vk
cmake -B build-vk -DGGML_VULKAN=ON -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release > ~/llm/build-vk.log 2>&1
echo CONFIG-RC=$?
nohup cmake --build build-vk -j4 --target llama-bench llama-cli llama-server ggml-rpc-server >> ~/llm/build-vk.log 2>&1 &
echo BUILD-STARTED
