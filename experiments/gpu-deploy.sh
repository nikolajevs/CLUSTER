S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===WAIT-BUILD===
for i in $(seq 1 30); do
  ssh -p 8022 node@192.168.8.124 'test -x llm/llama.cpp-b12845/build-vk/bin/llama-bench && test -f llm/llama.cpp-b12845/build-vk/bin/libggml-vulkan.so' && break
  sleep 5
done
echo ===FETCH-VK-BUILD===
mkdir -p ~/llm/vk
scp -P 8022 -r node@192.168.8.124:llm/llama.cpp-b12845/build-vk/bin ~/llm/vk/ 2>&1 | tail -1
ls ~/llm/vk/bin | head
echo ===INTO-CONTAINER===
R=/var/lib/lxc/android/rootfs
S mkdir -p $R/data/local/tmp/vk
S cp -r ~/llm/vk/bin $R/data/local/tmp/vk/
S chmod -R 755 $R/data/local/tmp/vk
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl ./llama-bench --list-devices' 2>&1 | head -10
