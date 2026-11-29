S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
R=/var/lib/lxc/android/rootfs
echo ===HAL-IN-DEFAULT-PATH===
S mkdir -p $R/system/etc/vulkan/icd.d
S sh -c 'printf "{\"file_format_version\":\"1.0.0\",\"ICD\":{\"library_path\":\"/vendor/lib64/hw/vulkan.mt6785.so\",\"api_version\":\"1.1.0\"}}" > /home/phablet/llm/vk/hal_icd.json'
S cp /home/phablet/llm/vk/hal_icd.json $R/system/etc/vulkan/icd.d/
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -14
