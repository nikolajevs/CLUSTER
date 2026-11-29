S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
R=/var/lib/lxc/android/rootfs
echo ===OPENCL-ICD===
S lxc-attach -n android -- /system/bin/sh -c 'ls /vendor/etc/OpenCL/vendors/ 2>/dev/null; cat /vendor/etc/OpenCL/vendors/*.icd 2>/dev/null; ls -la /vendor/lib64/libOpenCL.so /vendor/lib64/egl/libGLES_mali.so'
echo ===COPY-OPENCL===
S cp $R/vendor/lib64/libOpenCL.so $R/data/local/tmp/vk/bin/libOpenCL.so.1 2>/dev/null && echo copied
S chmod 755 $R/data/local/tmp/vk/bin/libOpenCL.so.1 2>/dev/null
echo ===CL-PROBE===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head
