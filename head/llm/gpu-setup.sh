S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===FETCH-ANDROID-BUILD===
mkdir -p ~/llm/android
scp -P 8022 -r node@192.168.8.124:llm/llama-b12845 ~/llm/android/ 2>&1 | tail -1
ls ~/llm/android/llama-b12845/ | head -6
echo ===INTO-CONTAINER===
R=/var/lib/lxc/android/rootfs
S mkdir -p $R/data/local/tmp/llm
S cp -r ~/llm/android/llama-b12845 $R/data/local/tmp/llm/
S cp ~/llm/qwen3b.gguf $R/data/local/tmp/llm/
S chmod -R 755 $R/data/local/tmp/llm
echo ===RUN-VULKAN-BENCH===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/llm/llama-b12845; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl ./llama-cli --version' 2>&1 | head -6
