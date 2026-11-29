S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===SEARCH-ICD-DRIVER===
S lxc-attach -n android -- /system/bin/sh -c 'for f in /vendor/lib64/*.so /vendor/lib64/egl/*.so /vendor/lib64/hw/*.so /system/lib64/*.so; do if grep -aq "vk_icdGetInstanceProcAddr" "$f" 2>/dev/null; then echo "$f"; fi; done'
