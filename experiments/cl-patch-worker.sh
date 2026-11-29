S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===COPY-TO-WORKER===
scp -P 8022 -r /home/phablet/llm/cl/bin node@192.168.8.124:llm/clbin 2>&1 | tail -1
echo ===PATCH-ON-WORKER===
ssh -p 8022 node@192.168.8.124 'cd llm/clbin; for f in llama-bench libllama-bench-impl.so libllama-common.so.1 libllama.so.1 libggml-opencl.so.1 libggml.so.1 libggml-base.so.1 libggml-cpu.so.1 libclshim.so; do patchelf --add-needed libandroid-support.so $f 2>/dev/null; done; echo patched; readelf -d libllama-bench-impl.so | grep -c android-support'
echo ===COPY-BACK===
scp -P 8022 -r node@192.168.8.124:llm/clbin /home/phablet/llm/cl/bin2 2>&1 | tail -1
R=/var/lib/lxc/android/rootfs
S rm -rf $R/data/local/tmp/cl/bin
S cp -r /home/phablet/llm/cl/bin2 $R/data/local/tmp/cl/bin
S chmod -R 755 $R/data/local/tmp/cl/bin
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/cl/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libclshim.so ./llama-bench --list-devices' 2>&1 | head -16
