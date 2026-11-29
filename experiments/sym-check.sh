echo ===BUILTINS-SYMBOLS===
RT=$PREFIX/lib/clang/21/lib/linux/libclang_rt.builtins-aarch64-android.a
nm $RT 2>/dev/null | grep -c '_Unwind_Resume' 
echo ===BENCH-NEEDED===
readelf -d llm/llama.cpp-b12845/build-vk/bin/llama-bench 2>/dev/null | grep NEEDED
echo ===IMPL-UNDEF===
nm -D llm/llama.cpp-b12845/build-vk/bin/libllama-bench-impl.so 2>/dev/null | grep -c '_Unwind_Resume'
