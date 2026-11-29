S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===MALI-ICD-SYMBOLS===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "vk_icdGetInstanceProcAddr|vk_icdNegotiateLoaderICDInterfaceVersion|vkGetInstanceProcAddr|vkCreateInstance|vkEnumerateInstanceExtensionProperties|vkEnumerateInstanceVersion" /vendor/lib64/egl/libGLES_mali.so | sort | uniq -c'
