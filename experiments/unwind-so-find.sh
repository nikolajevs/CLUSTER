echo ===FIND-UNWIND-SO===
find /data/data/com.termux/files/usr -name '*.so*' 2>/dev/null | while read f; do
  if nm -D "$f" 2>/dev/null | grep -q ' T _Unwind_Resume'; then echo "$f"; fi
done | head -5
echo ===SYSTEM-LIBC===
grep -c '_Unwind_Resume' /system/lib64/libc.so 2>/dev/null || echo none
