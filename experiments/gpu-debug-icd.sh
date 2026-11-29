S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===DEBUG-VULKAN-ICD===
S lxc-attach -n android -- /system/bin/sh -c 'mkdir -p /data/local/debug/vulkan; cp /vendor/lib64/egl/libGLES_mali.so /data/local/debug/vulkan/libvulkan.so; ls -la /data/local/debug/vulkan/'
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -16
