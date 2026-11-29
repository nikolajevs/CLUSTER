S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===ANDROID-SUPPORT-ICD===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "vk_icdGetInstanceProcAddr|vk_icdNegotiateLoaderICDInterfaceVersion" /data/local/tmp/vk/bin/libandroid-support.so | sort -u'
echo ===MALI-ALL-VK===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "vk_icd[A-Za-z]+" /vendor/lib64/egl/libGLES_mali.so | sort -u'
