S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===LIST-DEVICES-PRELOAD===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/cl/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head -16
