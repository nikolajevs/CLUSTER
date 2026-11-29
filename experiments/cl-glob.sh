S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
scp -P 8022 node@192.168.8.124:/data/data/com.termux/files/usr/lib/libandroid-glob.so /home/phablet/llm/cl/ 2>&1 | tail -1
R=/var/lib/lxc/android/rootfs
B=$R/data/local/tmp/cl/bin
S cp /home/phablet/llm/cl/libandroid-glob.so $B/
S chmod 755 $B/libandroid-glob.so
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/cl/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD="./libandroid-glob.so ./libclshim.so" ./llama-bench --list-devices' 2>&1 | head -16
