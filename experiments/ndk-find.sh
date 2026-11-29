echo ===NDK-LIB===
ls $PREFIX/lib/libc++_shared.so 2>/dev/null || find /data/data/com.termux -name 'libc++_shared.so' 2>/dev/null | head -2
