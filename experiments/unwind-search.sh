echo ===LIBUNWIND-CONTENT===
nm $PREFIX/lib/libunwind.a 2>/dev/null | grep -i 'unwind_resume' | head
echo ===SEARCH-ALL-A===
for a in $PREFIX/lib/*.a; do
  if nm "$a" 2>/dev/null | grep -q ' T _Unwind_Resume'; then echo "FOUND: $a"; fi
done
echo ===CLANG-RT===
ls $PREFIX/lib/clang/21/lib/linux/ | head -20
