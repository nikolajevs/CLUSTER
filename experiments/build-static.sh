cd ~/llm/llama.cpp-b12845
cmake -B build-vk -DCMAKE_SHARED_LINKER_FLAGS="-static-libstdc++ -unwindlib=libgcc" -DCMAKE_EXE_LINKER_FLAGS="-static-libstdc++ -unwindlib=libgcc" > ~/llm/build-vk2.log 2>&1
echo CONFIG-RC=$?
nohup cmake --build build-vk -j4 --target llama-bench llama-cli llama-server ggml-rpc-server >> ~/llm/build-vk2.log 2>&1 &
echo REBUILD-STARTED
