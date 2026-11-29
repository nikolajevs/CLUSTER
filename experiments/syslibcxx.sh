echo ===SYS-LIBCXX===
R=/var/lib/lxc/android/rootfs
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' ls $R/system/lib64/libc++.so $R/system/lib64/libc++_shared.so 2>/dev/null
printf '%s\n' "$SUDO_PASS" | sudo -S -p '' lxc-attach -n android -- /system/bin/sh -c 'ls -la /system/lib64/libc++.so /apex/com.android.runtime/lib64/bionic/libc.so 2>/dev/null'
