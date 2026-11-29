S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
R=/var/lib/lxc/android/rootfs
echo ===MALI-SONAME===
S lxc-attach -n android -- /system/bin/sh -c 'readelf -d /vendor/lib64/egl/libGLES_mali.so 2>/dev/null | grep -E "SONAME|NEEDED" | head'
echo ===LOADER-DEBUG===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; VK_LOADER_DEBUG=error,warn,info VK_ICD_FILENAMES=/data/local/tmp/vk/bin/mali_icd.json LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -30
