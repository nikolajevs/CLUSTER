S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===LOADER-FILE===
S lxc-attach -n android -- /system/bin/sh -c 'ls -la /system/lib64/libvulkan.so; head -c 20 /system/lib64/libvulkan.so | od -c | head -2'
echo ===MALI-VK-SYMBOLS===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "vk_icdGetInstanceProcAddr|vkGetInstanceProcAddr|vkCreateInstance|vkEnumerateInstanceVersion|vk_icdNegotiateLoaderICDInterfaceVersion" /vendor/lib64/egl/libGLES_mali.so | sort -u'
