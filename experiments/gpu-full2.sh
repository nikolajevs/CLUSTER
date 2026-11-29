S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
S sh -c 'lxc-attach -n android -- /system/bin/sh -c "cd /data/local/tmp/vk/bin; VK_LOADER_DEBUG=all VK_ICD_FILENAMES=/data/local/tmp/vk/bin/mali_icd.json LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices" > /home/phablet/llm/vk-debug.txt 2>&1'
S chmod 644 /home/phablet/llm/vk-debug.txt
wc -l /home/phablet/llm/vk-debug.txt
grep -iE 'icd|mali|driver|manifest|json|error|fail|load' /home/phablet/llm/vk-debug.txt | head -30
