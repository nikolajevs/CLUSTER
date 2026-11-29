S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===LOADER-HW-VULKAN===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "vulkan\.[a-z0-9]+|ro\.hardware\.vulkan|libvulkan|hw_get_module|vulkan_module" /system/lib64/libvulkan.so | sort -u | head'
echo ===TRY-HAL-AS-LOADER===
R=/var/lib/lxc/android/rootfs
S cp $R/vendor/lib64/egl/libGLES_mali.so $R/data/local/tmp/vk/bin/libvulkan.so.1
S chmod 755 $R/data/local/tmp/vk/bin/libvulkan.so.1
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -14
