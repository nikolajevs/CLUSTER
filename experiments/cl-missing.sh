S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
echo ===REQUIRED-CL-SYMS===
python3 - <<'EOF'
import subprocess, re
# undefined cl symbols in libggml-opencl
out = subprocess.run(['readelf','-Ws','/home/phablet/llm/cl/bin/libggml-opencl.so.1'],capture_output=True,text=True).stdout
need = set(re.findall(r'\bUND\s+(cl[A-Za-z0-9_]+)', out))
# exported by mali driver
mali = open('/var/lib/lxc/android/rootfs/vendor/lib64/egl/libGLES_mali.so','rb').read()
have = set(m.decode() for m in re.findall(rb'\b(cl[A-Za-z0-9_]+)\b', mali))
missing = sorted(need - have)
print('required:', len(need))
print('MISSING:', missing)
EOF
