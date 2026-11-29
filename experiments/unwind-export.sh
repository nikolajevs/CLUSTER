python3 - <<'EOF'
import subprocess
for p in ('/var/lib/lxc/android/rootfs/system/lib64/libc.so',
          '/var/lib/lxc/android/rootfs/system/lib64/libc++.so',
          '/var/lib/lxc/android/rootfs/system/lib64/libdl.so',
          '/var/lib/lxc/android/rootfs/apex/com.android.runtime/lib64/bionic/libc.so'):
    out = subprocess.run(['readelf','-Ws',p],capture_output=True,text=True).stdout
    hits = [l.strip()[:120] for l in out.split('\n') if '_Unwind_Resume' in l and 'UND' not in l]
    print(p, '->', hits if hits else 'NOT EXPORTED')
EOF
