S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===OPENCL-ICD===
S lxc-attach -n android -- /system/bin/sh -c 'ls /vendor/etc/OpenCL/vendors/ 2>/dev/null; cat /vendor/etc/OpenCL/vendors/*.icd 2>/dev/null; ls -la /vendor/lib64/libOpenCL.so'
echo ===CL-TEST===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/vk/bin; cat > /data/local/tmp/cltest.c <<EOF
EOF
'
echo ===PY-CL===
S lxc-attach -n android -- /system/bin/sh -c 'ls /system/bin/python* /vendor/bin/python* 2>/dev/null || echo no-python-in-container'
