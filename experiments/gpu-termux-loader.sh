S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===TERMUX-LOADER===
scp -P 8022 node@192.168.8.124:/data/data/com.termux/files/usr/lib/libvulkan.so /home/phablet/llm/vk/bin/libvulkan-termux.so 2>&1 | tail -1
R=/var/lib/lxc/android/rootfs
S cp /home/phablet/llm/vk/bin/libvulkan-termux.so $R/data/local/tmp/vk/bin/libvulkan.so.1
S chmod 755 $R/data/local/tmp/vk/bin/libvulkan.so.1
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; VK_ICD_FILENAMES=/data/local/tmp/vk/bin/mali_icd.json LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -16
