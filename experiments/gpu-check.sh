echo ===VULKAN-LIBS===
ls -la /usr/lib/aarch64-linux-gnu/libvulkan* 2>/dev/null
echo ===OPENCL===
ls -la /usr/lib/aarch64-linux-gnu/libOpenCL* 2>/dev/null
echo ===HYBRIS===
ls /usr/lib/aarch64-linux-gnu/libhybris* 2>/dev/null | head
ls /usr/lib/aarch64-linux-gnu/hybris* 2>/dev/null | head
echo ===ANDROID-VENDOR===
ls /vendor/lib64/ 2>/dev/null | grep -iE 'vulkan|mali|GLES|opencl' | head
ls /android/system/lib64/ 2>/dev/null | grep -iE 'vulkan|mali|egl' | head
ls /android/vendor/lib64/egl/ 2>/dev/null | head
echo ===GPU-DEV===
ls -la /dev/mali0
id | tr ',' '\n' | grep -E 'graphics|video'
echo ===VULKANINFO===
command -v vulkaninfo || echo no-vulkaninfo
echo ===CLINFO===
python3 - <<'EOF'
import ctypes
try:
    cl = ctypes.CDLL('libOpenCL.so.1')
    n = ctypes.c_uint(0)
    r = cl.clGetPlatformIDs(0, None, ctypes.byref(n))
    print('clGetPlatformIDs ret:', r, 'platforms:', n.value)
except Exception as e:
    print('OpenCL load fail:', e)
EOF
