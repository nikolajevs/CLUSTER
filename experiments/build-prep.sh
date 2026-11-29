echo ===TOOLCHAIN===
command -v clang cmake git || pkg install -y clang cmake git 2>&1 | tail -1
command -v clang cmake
echo ===VULKAN-HEADERS===
ls $PREFIX/include/vulkan/vulkan.h 2>/dev/null || pkg install -y vulkan-headers 2>&1 | tail -1
ls $PREFIX/include/vulkan/vulkan.h 2>/dev/null
echo ===SRC===
cd ~/llm
if [ ! -d llama.cpp-b12845 ]; then
  curl -fsSL -o src.tgz https://github.com/ggml-org/llama.cpp/archive/refs/tags/b12845.tar.gz && tar xzf src.tgz && rm src.tgz
fi
ls -d llama.cpp-b12845 2>/dev/null && echo SRC-OK
