cd ~/llm/llama.cpp-b12845
cmake -B build-cl2 -DGGML_OPENCL=ON -DGGML_VULKAN=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release -DOpenCL_INCLUDE_DIR=$PREFIX/include -DOpenCL_LIBRARY=$PREFIX/lib/libOpenCL.so -DCMAKE_CXX_FLAGS="-fno-exceptions -fno-unwind-tables -fno-asynchronous-unwind-tables" -DCMAKE_C_FLAGS="-fno-unwind-tables -fno-asynchronous-unwind-tables" > ~/llm/build-cl2.log 2>&1
echo CONFIG-RC=$?
nohup cmake --build build-cl2 -j4 --target llama-bench >> ~/llm/build-cl2.log 2>&1 &
echo BUILD-STARTED
