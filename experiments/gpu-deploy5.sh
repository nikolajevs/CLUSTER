S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
R=/var/lib/lxc/android/rootfs
echo ===REMOVE-SYMLINK-COPY===
S rm -f $R/data/local/tmp/vk/bin/libvulkan.so.1
S cp $R/system/lib64/libvulkan.so $R/data/local/tmp/vk/bin/libvulkan.so.1
S chmod 755 $R/data/local/tmp/vk/bin/libvulkan.so.1
S ls -la $R/data/local/tmp/vk/bin/libvulkan.so.1
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl ./llama-bench --list-devices' 2>&1 | head -14
