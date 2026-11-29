S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===FRESH-LOGCAT===
S lxc-attach -n android -- /system/bin/sh -c 'logcat -c; cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices >/dev/null 2>&1; sleep 1; logcat -d 2>/dev/null | grep -iE "vulkan|mali|vndksupport|libEGL" | tail -20'
