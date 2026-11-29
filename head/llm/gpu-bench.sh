S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===VULKAN-LIB===
ls ~/llm/android/llama-b12845/ | grep -i vulkan
echo ===BENCH-GPU===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/llm/llama-b12845; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl ./llama-bench -m ../qwen3b.gguf -ngl 99 -p 64 -n 32 -r 1' 2>&1 | tail -12
