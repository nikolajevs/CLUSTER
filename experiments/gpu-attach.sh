S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===LXC-LS===
S lxc-ls -f 2>/dev/null || S lxc-info -n android 2>/dev/null | head -5
echo ===ATTACH-TEST===
S lxc-attach -n android -- /system/bin/sh -c 'getprop ro.hardware; getprop ro.hardware.vulkan; getprop ro.hardware.egl; ls /dev/mali0 2>/dev/null || echo no-mali; ls /vendor/lib64/hw/vulkan* 2>/dev/null' 2>&1 | head -10
