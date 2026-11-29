S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===CONTAINER-TOOLS===
S lxc-attach -n android -- /system/bin/sh -c 'command -v readelf objdump nm strace 2>/dev/null; ls /system/bin/readelf /system/bin/objdump 2>/dev/null'
echo ===LOADER-DYNAMIC===
S lxc-attach -n android -- /system/bin/sh -c 'od -A d -t x1 /system/lib64/libvulkan.so | head -4'
