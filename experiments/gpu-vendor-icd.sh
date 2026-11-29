S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
R=/var/lib/lxc/android/rootfs
echo ===ICD-IN-VENDOR-ETC===
S mkdir -p $R/data/local/tmp/vk/icd.d
S sh -c 'printf "{\"file_format_version\":\"1.0.0\",\"ICD\":{\"library_path\":\"/vendor/lib64/egl/libGLES_mali.so\",\"api_version\":\"1.1.0\"}}" > /home/phablet/llm/vk/mali_icd.json'
S cp /home/phablet/llm/vk/mali_icd.json $R/data/local/tmp/vk/icd.d/
S mkdir -p $R/vendor/etc/vulkan/icd.d 2>/dev/null
S cp /home/phablet/llm/vk/mali_icd.json $R/vendor/etc/vulkan/icd.d/ 2>/dev/null && echo vendor-icd-placed || echo vendor-ro
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -14
