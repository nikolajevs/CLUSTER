echo ===LOADER-SYMBOLS===
python3 - <<'EOF'
import ctypes
try:
    v = ctypes.CDLL('libvulkan.so.1')
    for sym in ('vkCreateInstance','vk_icdGetInstanceProcAddr','vkEnumerateInstanceExtensionProperties'):
        try:
            getattr(v, sym); print(sym, 'yes')
        except AttributeError:
            print(sym, 'no')
except Exception as e:
    print('load fail:', e)
EOF
echo ===TRY-MALI-ICD===
ls -la /vendor/lib64/libGLES_mali.so /vendor/lib64/libvulkan.so 2>/dev/null
echo ===LDD-VENDOR===
readelf -d /vendor/lib64/libGLES_mali.so 2>/dev/null | grep NEEDED | head -8
echo ===ANDROID-CONTAINER===
ls /var/lib/lxc/android/rootfs/system/bin/ 2>/dev/null | head -5
ls /android 2>/dev/null
