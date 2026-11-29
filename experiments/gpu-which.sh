S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===WHICH-VULKAN===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so LD_DEBUG=libs ./llama-bench --list-devices' 2>&1 | grep -i vulkan | head
echo ===MALI-API-VERSION===
S lxc-attach -n android -- /system/bin/sh -c 'strings /vendor/lib64/egl/libGLES_mali.so 2>/dev/null | grep -iE "vulkan.*1\.[0-9]|api.*1\.[0-9]" | head'
