cd ~/llm/llama.cpp-b12845
cmake -B build-vk -DCMAKE_SHARED_LINKER_FLAGS="" -DCMAKE_EXE_LINKER_FLAGS="" > ~/llm/build-vk3.log 2>&1
echo CONFIG-RC=$?
nohup cmake --build build-vk -j4 --target llama-bench llama-cli llama-server ggml-rpc-server >> ~/llm/build-vk3.log 2>&1 &
echo REBUILD-STARTED
