S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===FULL-OUTPUT===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; VK_LOADER_DEBUG=all VK_ICD_FILENAMES=/data/local/tmp/vk/bin/mali_icd.json LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' > /home/phablet/llm/vk-debug.txt 2>&1
wc -l /home/phablet/llm/vk-debug.txt
head -40 /home/phablet/llm/vk-debug.txt
