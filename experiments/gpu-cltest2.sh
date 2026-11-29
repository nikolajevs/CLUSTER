S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===CL-NO-PRELOAD===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl ./cltest' 2>&1 | head
echo ===CL-VENDOR-ONLY===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64 ./cltest' 2>&1 | head
