S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===BUILD-SHIM-WITH-UNWIND===
ssh -p 8022 node@192.168.8.124 'cd llm; clang -shared -fPIC -o libclshim.so cl-shim.c -Wl,--whole-archive $PREFIX/lib/libunwind.a -Wl,--no-whole-archive -L$PREFIX/lib -lOpenCL 2>&1 | head -5; echo rc=$?; nm -D libclshim.so | grep -c "_Unwind_Resume"'
scp -P 8022 node@192.168.8.124:llm/libclshim.so /home/phablet/llm/cl/
echo ===REMOVE-ANDROID-SUPPORT-NEEDED===
ssh -p 8022 node@192.168.8.124 'cd llm/clbin; for f in llama-bench libllama-bench-impl.so libllama-common.so.1 libllama.so.1 libggml-opencl.so.1 libggml.so.1 libggml-base.so.1 libggml-cpu.so.1 libclshim.so; do patchelf --remove-needed libandroid-support.so $f 2>/dev/null; done; echo removed'
scp -P 8022 -r node@192.168.8.124:llm/clbin /home/phablet/llm/cl/bin3 2>&1 | tail -1
R=/var/lib/lxc/android/rootfs
B=$R/data/local/tmp/cl/bin
S cp /home/phablet/llm/cl/bin3/llama-bench /home/phablet/llm/cl/bin3/libllama-bench-impl.so /home/phablet/llm/cl/bin3/libllama-common.so.1 /home/phablet/llm/cl/bin3/libllama.so.1 /home/phablet/llm/cl/bin3/libggml-opencl.so.1 /home/phablet/llm/cl/bin3/libggml.so.1 /home/phablet/llm/cl/bin3/libggml-base.so.1 /home/phablet/llm/cl/bin3/libggml-cpu.so.1 $B/
S cp /home/phablet/llm/cl/libclshim.so $B/
S chmod -R 755 $B
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/cl/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libclshim.so ./llama-bench --list-devices' 2>&1 | head -16
