S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
scp -P 8022 node@192.168.8.124:llm/cltest /home/phablet/llm/vk/bin/ 2>&1 | tail -1
R=/var/lib/lxc/android/rootfs
S cp /home/phablet/llm/vk/bin/cltest $R/data/local/tmp/vk/bin/
S chmod 755 $R/data/local/tmp/vk/bin/cltest
echo ===CL-TEST===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./cltest' 2>&1 | head
