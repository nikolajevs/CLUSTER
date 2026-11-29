S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===OPENCL-TEST===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; LD_LIBRARY_PATH=.:/vendor/lib64:/system/lib64:/vendor/lib64/egl LD_PRELOAD=./libandroid-support.so ./llama-bench --list-devices' 2>&1 | head
echo ===CL-PLATFORMS===
S lxc-attach -n android -- /system/bin/sh -c 'ls /vendor/lib64/libOpenCL.so /system/lib64/libOpenCL.so 2>/dev/null; ls /vendor/etc/OpenCL 2>/dev/null'
