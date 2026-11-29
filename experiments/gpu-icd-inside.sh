S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===WRITE-ICD-INSIDE===
S lxc-attach -n android -- /system/bin/sh -c 'mkdir -p /vendor/etc/vulkan/icd.d; printf "{\"file_format_version\":\"1.0.0\",\"ICD\":{\"library_path\":\"/vendor/lib64/egl/libGLES_mali.so\",\"api_version\":\"1.1.0\"}}" > /vendor/etc/vulkan/icd.d/mali_icd.json; cat /vendor/etc/vulkan/icd.d/mali_icd.json'
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -16
