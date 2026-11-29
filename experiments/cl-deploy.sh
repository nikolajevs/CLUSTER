S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===FETCH-CL-BUILD===
mkdir -p ~/llm/cl
scp -P 8022 -r node@192.168.8.124:llm/llama.cpp-b12845/build-cl/bin ~/llm/cl/ 2>&1 | tail -1
ls ~/llm/cl/bin | grep -E 'opencl|llama-bench'
echo ===INTO-CONTAINER===
R=/var/lib/lxc/android/rootfs
S mkdir -p $R/data/local/tmp/cl
S cp -r ~/llm/cl/bin $R/data/local/tmp/cl/
S cp ~/llm/vk/bin/libssl.so.3 ~/llm/vk/bin/libcrypto.so.3 ~/llm/vk/bin/libc++_shared.so ~/llm/vk/bin/libandroid-support.so $R/data/local/tmp/cl/bin/ 2>/dev/null
S cp $R/vendor/lib64/libOpenCL.so $R/data/local/tmp/cl/bin/libOpenCL.so.1
S chmod -R 755 $R/data/local/tmp/cl/bin
echo ===LIST-DEVICES===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/cl/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl ./llama-bench --list-devices' 2>&1 | head -16
