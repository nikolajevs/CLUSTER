python3 - <<'EOF'
import subprocess
for p in ('/var/lib/lxc/android/rootfs/vendor/lib64/libOpenCL.so',
          '/var/lib/lxc/android/rootfs/vendor/lib64/egl/libGLES_mali.so'):
    out = subprocess.run(['readelf','-Ws',p],capture_output=True,text=True).stdout
    hits = [l for l in out.split('\n') if 'clGetKernelSubGroupInfo' in l or 'clCreateBufferWithProperties' in l]
    print(p)
    for h in hits: print('  ', h.strip()[:150])
    total = len([l for l in out.split('\n') if ' GLOBAL ' in l or ' WEAK ' in l])
    print('  total global/weak:', total)
EOF
