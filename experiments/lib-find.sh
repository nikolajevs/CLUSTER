echo ===LIBCXX-A===
ls $PREFIX/lib/libc++.a $PREFIX/lib/libc++abi.a 2>/dev/null
echo ===CLANG-RT===
find /data/data/com.termux/files/usr/lib/clang -name '*unwind*' -o -name 'libclang_rt.builtins*aarch64*' 2>/dev/null | head
