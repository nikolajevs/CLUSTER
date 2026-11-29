S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===REFETCH===
scp -P 8022 -r node@192.168.8.124:llm/llama.cpp-b12845/build-vk/bin ~/llm/vk/ 2>&1 | tail -1
R=/var/lib/lxc/android/rootfs
S cp -r ~/llm/vk/bin $R/data/local/tmp/vk/
S cp ~/llm/vk/bin/libssl.so.3 ~/llm/vk/bin/libcrypto.so.3 ~/llm/vk/bin/libcxx-termux.so $R/data/local/tmp/vk/bin/ 2>/dev/null
S mv $R/data/local/tmp/vk/bin/libcxx-termux.so $R/data/local/tmp/vk/bin/libc++_shared.so
S rm -f $R/data/local/tmp/vk/bin/libvulkan.so.1
S cp $R/system/lib64/libvulkan.so $R/data/local/tmp/vk/bin/libvulkan.so.1
S chmod -R 755 $R/data/local/tmp/vk/bin
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl ./llama-bench --list-devices' 2>&1 | head -16
