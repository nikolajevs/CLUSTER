S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===LOADER-ALL-STRINGS===
S lxc-attach -n android -- /system/bin/sh -c 'grep -aoE "[a-zA-Z0-9_/.@-]{6,}" /system/lib64/libvulkan.so | grep -iE "vulkan|icd|driver|hal|json|etc|vendor|hardware|\.so" | sort -u | head -40'
