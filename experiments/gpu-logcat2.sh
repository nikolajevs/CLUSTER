S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===LOADER-NEEDED===
S lxc-attach -n android -- /system/bin/sh -c 'readelf -d /system/lib64/libvulkan.so 2>/dev/null | grep NEEDED'
echo ===LOGCAT-ALL===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices >/dev/null 2>&1; logcat -d 2>/dev/null | grep -iE "vulkan|mali|libvulkan" | tail -15'
