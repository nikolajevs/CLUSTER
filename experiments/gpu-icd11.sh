S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
R=/var/lib/lxc/android/rootfs
echo ===ICD-11===
S sh -c 'printf "{\"file_format_version\":\"1.0.0\",\"ICD\":{\"library_path\":\"/vendor/lib64/egl/libGLES_mali.so\",\"api_version\":\"1.1.0\"}}" > /home/phablet/llm/vk/mali_icd11.json'
S cp /home/phablet/llm/vk/mali_icd11.json $R/data/local/tmp/vk/bin/
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; VK_ICD_FILENAMES=/data/local/tmp/vk/bin/mali_icd11.json LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -14
