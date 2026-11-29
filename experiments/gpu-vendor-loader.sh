S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===VENDOR-LOADER-SYMBOLS===
R=/var/lib/lxc/android/rootfs
S lxc-attach -n android -- /system/bin/sh -c 'ls -la /vendor/lib64/libvulkan.so; readelf -d /vendor/lib64/libvulkan.so 2>/dev/null | grep SONAME'
echo ===USE-VENDOR-LOADER===
S cp $R/vendor/lib64/libvulkan.so $R/data/local/tmp/vk/bin/libvulkan.so.1
S chmod 755 $R/data/local/tmp/vk/bin/libvulkan.so.1
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -16
