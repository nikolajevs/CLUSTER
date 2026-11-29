S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===TERMUX-LOADER-INFO===
python3 /home/phablet/llm/elf-needed.py /home/phablet/llm/vk/bin/libvulkan-termux.so
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "VK_ICD_FILENAMES|VK_DRIVER_FILES|VK_LOADER_DEBUG|vk_icdGetInstanceProcAddr|1\.[0-9]\.[0-9]+" /data/local/tmp/vk/bin/libvulkan.so.1 | sort -u | head'
echo ===ICD-FILE===
S lxc-attach -n android -- /system/bin/sh -c 'cat /data/local/tmp/vk/bin/mali_icd.json'
