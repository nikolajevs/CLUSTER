S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
R=/var/lib/lxc/android/rootfs
B=$R/data/local/tmp/cl/bin
S cp /home/phablet/llm/vk/bin/libssl.so.3 /home/phablet/llm/vk/bin/libcrypto.so.3 /home/phablet/llm/vk/bin/libcxx-termux.so /home/phablet/llm/vk/bin/libandroid-support.so $B/
S mv $B/libcxx-termux.so $B/libc++_shared.so
S cp /home/phablet/llm/cl/libclshim.so $B/
S cp $R/vendor/lib64/libOpenCL.so $B/libOpenCL.so.1
S cp $R/vendor/lib64/libOpenCL.so $B/libOpenCL.so
S chmod -R 755 $B
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/cl/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libclshim.so ./llama-bench --list-devices' 2>&1 | head -16
