S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
R=/var/lib/lxc/android/rootfs
echo ===WHERE-IS-VULKAN===
S lxc-attach -n android -- /system/bin/sh -c 'ls -la /vendor/lib64/libvulkan.so /system/lib64/libvulkan.so 2>/dev/null; readlink -f /vendor/lib64/libvulkan.so'
echo ===COPY-REAL===
S lxc-attach -n android -- /system/bin/sh -c 'cat /system/lib64/libvulkan.so > /data/local/tmp/vk/bin/libvulkan.so.1' 2>/dev/null || S lxc-attach -n android -- /system/bin/sh -c 'cat /vendor/lib64/libvulkan.so > /data/local/tmp/vk/bin/libvulkan.so.1'
S ls -la $R/data/local/tmp/vk/bin/libvulkan.so.1
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl ./llama-bench --list-devices' 2>&1 | head -14
