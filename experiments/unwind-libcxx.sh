echo ===LIBCXX-SHARED-UNWIND===
nm -D $PREFIX/lib/libc++_shared.so 2>/dev/null | grep -E '_Unwind_Resume|_Unwind_RaiseException' | head
echo ===ANDROID-SUPPORT===
nm -D $PREFIX/lib/libandroid-support.so 2>/dev/null | grep -E '_Unwind_Resume' | head
