S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===REFETCH-LIBCXX===
scp -P 8022 node@192.168.8.124:/data/data/com.termux/files/usr/lib/libc++_shared.so ~/llm/vk/bin/libcxx-termux.so 2>&1 | tail -1
R=/var/lib/lxc/android/rootfs
S cp ~/llm/vk/bin/libcxx-termux.so $R/data/local/tmp/vk/bin/libc++_shared.so
S chmod 755 $R/data/local/tmp/vk/bin/libc++_shared.so
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl ./llama-bench --list-devices' 2>&1 | head -16
