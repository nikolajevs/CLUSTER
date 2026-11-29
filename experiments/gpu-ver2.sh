S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===LOADER-VERSION===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "1\.[0-9]\.[0-9]+" /system/lib64/libvulkan.so | sort -u | head; echo ---; grep -aoE "VK_ICD_FILENAMES|VK_DRIVER_FILES|vkEnumerateInstanceVersion" /system/lib64/libvulkan.so | sort -u'
echo ===GGML-VK-REQ===
grep -aoE 'Vulkan 1.[0-9] required|VK_API_VERSION_1_[0-9]' /home/phablet/llm/vk/bin/libggml-vulkan.so.1 | sort -u
