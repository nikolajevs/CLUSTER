S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===PATCHELF-VERBOSE===
S lxc-attach -n android -- /system/bin/sh -c 'cd /data/local/tmp/cl/bin; ./patchelf --add-needed libandroid-support.so libllama-bench-impl.so; echo rc=$?; readelf -d libllama-bench-impl.so | grep NEEDED | head'
