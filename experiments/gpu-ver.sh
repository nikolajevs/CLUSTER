S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===VULKAN-INFO===
S lxc-attach -n android -- /system/bin/sh -c 'command -v vulkaninfo || ls /system/bin/vulkaninfo /vendor/bin/hw/*vulkan* 2>/dev/null; getprop ro.hardware.vulkan; getprop ro.board.platform'
echo ===MALI-STRINGS===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "VK_API_VERSION_1_[0-9]|apiVersion.*1\.[0-9]|Mali.*r[0-9]+p[0-9]+" /vendor/lib64/egl/libGLES_mali.so 2>/dev/null | head'
