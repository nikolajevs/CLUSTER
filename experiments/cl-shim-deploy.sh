S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
scp -P 8022 /home/phablet/llm/cl-shim.c node@192.168.8.124:llm/cl-shim.c
ssh -p 8022 node@192.168.8.124 'clang -shared -fPIC -o llm/libclshim.so llm/cl-shim.c -L$PREFIX/lib -lOpenCL && echo shim-built'
scp -P 8022 node@192.168.8.124:llm/libclshim.so /home/phablet/llm/cl/
R=/var/lib/lxc/android/rootfs
S cp /home/phablet/llm/cl/libclshim.so $R/data/local/tmp/cl/bin/
S chmod 755 $R/data/local/tmp/cl/bin/libclshim.so
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/cl/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD="./libandroid-support.so ./libclshim.so" ./llama-bench --list-devices' 2>&1 | head -16
