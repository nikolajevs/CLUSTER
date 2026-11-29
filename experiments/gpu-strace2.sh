S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===STRACE-FULL===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; VK_ICD_FILENAMES=/data/local/tmp/vk/bin/mali_icd.json LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so strace -f -e trace=openat ./llama-bench --list-devices' 2>&1 | tail -30
