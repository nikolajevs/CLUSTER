R=/var/lib/lxc/android/rootfs
echo ===CONTAINER-LIBS===
ls $R/vendor/lib64/egl/ 2>/dev/null | head
ls $R/vendor/lib64/hw/vulkan* 2>/dev/null
ls $R/system/lib64/libvulkan.so 2>/dev/null
ls $R/system/bin/linker64 2>/dev/null
echo ===ICD-CONFIG===
ls $R/vendor/etc/vulkan/icd.d/ 2>/dev/null
cat $R/vendor/etc/vulkan/icd.d/*.json 2>/dev/null
echo ===DEV-MALI-IN-CONTAINER===
ls -la $R/dev/mali0 2>/dev/null || echo no-mali-in-container
echo ===PROPS===
grep -r 'ro.hardware.vulkan\|ro.hardware.egl' $R/vendor/build.prop $R/system/build.prop 2>/dev/null | head -4
