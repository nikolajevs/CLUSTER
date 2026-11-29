pkg install -y opencl-headers ocl-icd opencl-clhpp >/dev/null 2>&1
ls $PREFIX/include/CL/cl.h $PREFIX/lib/libOpenCL.so 2>/dev/null
cd ~/llm/llama.cpp-b12845
cmake -B build-cl -DGGML_OPENCL=ON -DGGML_VULKAN=OFF -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF -DCMAKE_BUILD_TYPE=Release -DOpenCL_INCLUDE_DIR=$PREFIX/include -DOpenCL_LIBRARY=$PREFIX/lib/libOpenCL.so > ~/llm/build-cl.log 2>&1
echo CONFIG-RC=$?
nohup cmake --build build-cl -j4 --target llama-bench llama-cli llama-server >> ~/llm/build-cl.log 2>&1 &
echo BUILD-STARTED
