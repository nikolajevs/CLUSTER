cd ~/llm/llama.cpp-b12845
RT=$PREFIX/lib/clang/21/lib/linux/libclang_rt.builtins-aarch64-android.a
cmake -B build-vk -DCMAKE_SHARED_LINKER_FLAGS="-unwindlib=libgcc $RT" -DCMAKE_EXE_LINKER_FLAGS="-unwindlib=libgcc $RT" > ~/llm/build-vk4.log 2>&1
echo CONFIG-RC=$?
nohup cmake --build build-vk -j4 --target llama-bench llama-cli llama-server >> ~/llm/build-vk4.log 2>&1 &
echo REBUILD-STARTED
