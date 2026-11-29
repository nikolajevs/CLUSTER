echo ===UNWIND-LIBS===
ls $PREFIX/lib/libunwind* $PREFIX/lib/libgcc* 2>/dev/null
find /data/data/com.termux/files/usr/lib -name 'libunwind*' -o -name 'libgcc*' 2>/dev/null | head
