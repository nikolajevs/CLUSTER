S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===LOADER-ENV-SUPPORT===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "VK_ICD_FILENAMES|VK_DRIVER_FILES|VK_ADD_DRIVER_FILES|VK_LOADER_DEBUG" /system/lib64/libvulkan.so | sort -u; echo ---ICD-SEARCH---; grep -aoE "/vendor/etc/vulkan[^ ]*|/system/etc/vulkan[^ ]*|icd.d" /system/lib64/libvulkan.so | sort -u'
