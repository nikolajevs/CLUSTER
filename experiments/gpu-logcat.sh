S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===LOADER-STRINGS===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "vulkan\.[a-z0-9_]+\.so|/vendor/lib64/hw|/system/lib64/hw|libGLES_mali|Failed to|cannot|unable" /system/lib64/libvulkan.so | sort -u | head -20'
echo ===LOGCAT-VULKAN===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices >/dev/null 2>&1; logcat -d -s vulkan:* 2>/dev/null | tail -15'
