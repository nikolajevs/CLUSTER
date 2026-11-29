cd ~/llm/llama.cpp-b12845
cmake -B build-cl -DGGML_OPENCL=ON -DGGML_VULKAN=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release > ~/llm/build-cl.log 2>&1
echo CONFIG-RC=$?
tail -3 ~/llm/build-cl.log
nohup cmake --build build-cl -j4 --target llama-bench llama-cli llama-server >> ~/llm/build-cl.log 2>&1 &
echo BUILD-STARTED
