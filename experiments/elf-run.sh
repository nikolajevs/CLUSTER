S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
S python3 /home/phablet/llm/elf-needed.py /var/lib/lxc/android/rootfs/system/lib64/libvulkan.so /var/lib/lxc/android/rootfs/vendor/lib64/libOpenCL.so
