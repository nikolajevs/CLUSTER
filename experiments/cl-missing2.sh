S() { printf '%s\n' "$SUDO_PASS" | sudo -S -p '' "$@"; }
python3 - <<'EOF'
import subprocess, re
def defined(path):
    out = subprocess.run(['readelf','-Ws',path],capture_output=True,text=True).stdout
    syms = set()
    for line in out.split('\n'):
        f = line.split()
        if len(f) >= 8 and f[6] != 'UND' and f[4] in ('GLOBAL','WEAK'):
            syms.add(f[7].split('@')[0])
    return syms
def needed(path):
    out = subprocess.run(['readelf','-Ws',path],capture_output=True,text=True).stdout
    return set(re.findall(r'\bUND\s+(cl[A-Za-z0-9_]+)', out))
mali = defined('/var/lib/lxc/android/rootfs/vendor/lib64/egl/libGLES_mali.so')
oclicd = defined('/var/lib/lxc/android/rootfs/vendor/lib64/libOpenCL.so')
have = mali | oclicd
need = needed('/home/phablet/llm/cl/bin/libggml-opencl.so.1')
print('MISSING:', sorted(need - have))
EOF
