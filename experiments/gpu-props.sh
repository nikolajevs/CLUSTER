S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
R=/var/lib/lxc/android/rootfs
echo ===RESTORE-SYSTEM-LOADER===
S cp $R/system/lib64/libvulkan.so $R/data/local/tmp/vk/bin/libvulkan.so.1
S chmod 755 $R/data/local/tmp/vk/bin/libvulkan.so.1
echo ===SET-PROPS===
S lxc-attach -n android -- /system/bin/sh -c 'setprop ro.hardware.vulkan mt6785; setprop vulkan.enable 1; getprop ro.hardware.vulkan; getprop vulkan.enable'
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -16
