S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===ANDROID-VULKAN-TEST===
S lxc-attach -n android -- /system/bin/sh -c 'ls /system/bin/vulkan* /vendor/bin/*vulkan* /system/bin/hw/*vulkan* 2>/dev/null; cmd gpu vkjson 2>&1 | head -20'
