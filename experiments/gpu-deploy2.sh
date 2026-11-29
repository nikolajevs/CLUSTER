S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===FETCH-TERMUX-LIBS===
scp -P 8022 node@192.168.8.124:/data/data/com.termux/files/usr/lib/libssl.so.3 node@192.168.8.124:/data/data/com.termux/files/usr/lib/libcrypto.so.3 ~/llm/vk/bin/ 2>&1 | tail -1
echo ===VULKAN-SYMLINK===
ln -sf /vendor/lib64/libvulkan.so ~/llm/vk/bin/libvulkan.so.1
ls -la ~/llm/vk/bin/libvulkan.so.1 ~/llm/vk/bin/libssl.so.3
echo ===INTO-CONTAINER===
R=/var/lib/lxc/android/rootfs
S cp ~/llm/vk/bin/libssl.so.3 ~/llm/vk/bin/libcrypto.so.3 $R/data/local/tmp/vk/bin/
S ln -sf /vendor/lib64/libvulkan.so $R/data/local/tmp/vk/bin/libvulkan.so.1
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl ./llama-bench --list-devices' 2>&1 | head -12
