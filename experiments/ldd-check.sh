for f in libllama-common.so.1 libllama.so.1 libggml-vulkan.so.1; do
  echo "== $f"
  readelf -d ~/llm/vk/bin/$f 2>/dev/null | grep NEEDED | grep -vE 'libllama|libggml|libc.so|libc\+\+|libdl|libm.so|liblog|libandroid' | head -6
done
