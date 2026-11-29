S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
ssh -p 8022 node@192.168.8.124 'command -v patchelf >/dev/null || pkg install -y patchelf >/dev/null 2>&1; command -v patchelf'
scp -P 8022 node@192.168.8.124:'$PREFIX/bin/patchelf' /home/phablet/llm/cl/ 2>/dev/null || scp -P 8022 node@192.168.8.124:/data/data/com.termux/files/usr/bin/patchelf /home/phablet/llm/cl/
R=/var/lib/lxc/android/rootfs
S cp /home/phablet/llm/cl/patchelf $R/data/local/tmp/cl/bin/
S chmod 755 $R/data/local/tmp/cl/bin/patchelf
echo ===ADD-NEEDED===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/cl/bin; for f in llama-bench libllama-bench-impl.so libllama-common.so.1 libllama.so.1 libggml-opencl.so.1 libclshim.so; do ./patchelf --add-needed libandroid-support.so $f 2>/dev/null; done; echo patched'
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/cl/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libclshim.so ./llama-bench --list-devices' 2>&1 | head -16
