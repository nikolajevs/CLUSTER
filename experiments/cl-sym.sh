S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===CL-SYMBOLS===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "clCreateBufferWithProperties|clCreateBuffer|clSetContextDestructorCallback|clGetPlatformIDs|clEnqueueNDRangeKernel" /vendor/lib64/egl/libGLES_mali.so | sort -u'
echo ===CL-VERSION===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "OpenCL [0-9]\.[0-9]|CL_API_VERSION|OpenCL C [0-9]\.[0-9]" /vendor/lib64/egl/libGLES_mali.so | sort -u | head'
