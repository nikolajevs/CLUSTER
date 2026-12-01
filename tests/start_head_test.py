#!/usr/bin/env python3
"""start-head.sh: llama-server must not start while a --rpc worker does not answer (Linux / CI).

Real llama.cpp skips an --rpc worker it cannot reach and loads the model into the phone's RAM instead,
which got all of Termux killed by Android right after a reboot. Here a fake llama-server answers
--list-devices only for the workers whose port file exists in $HOME/up, so the test can bring the PC
"up" later: the loop has to wait (no '== start'), then start once both answer, with --device RPC0,RPC1.
"""
import os, shutil, signal, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAKE = r'''#!/bin/sh
# fake llama-server: --list-devices answers for workers whose port is in $HOME/up, else runs (sleeps)
case " $* " in *" --list-devices "*)
  eps=$(echo " $* " | sed -n 's/.* --rpc \([^ ]*\).*/\1/p')
  echo "Available devices:"
  i=0
  for ep in $(echo "$eps" | tr ',' ' '); do
    if [ -f "$HOME/up/${ep##*:}" ]; then echo "  RPC$i: $ep (4096 MiB, 4000 MiB free)"; i=$((i + 1))
    else echo "0.00.001.000 E Failed to connect to $ep" >&2; fi
  done
  exit 0 ;;
esac
echo "fake llama-server running: $*"
exec sleep 300
'''

def main():
    home = tempfile.mkdtemp(prefix='start-head-')
    llm = os.path.join(home, 'llm'); b = os.path.join(llm, 'llama-b12845'); shims = os.path.join(home, 'bin')
    for d in (b, shims, os.path.join(home, 'up')): os.makedirs(d)
    shutil.copy(os.path.join(ROOT, 'head', 'llm', 'start-head.sh'), llm)
    with open(os.path.join(b, 'llama-server'), 'w') as f: f.write(FAKE)
    os.chmod(os.path.join(b, 'llama-server'), 0o755)
    os.symlink(sys.executable, os.path.join(shims, 'python'))       # start-head.sh calls `python` (Termux)
    with open(os.path.join(llm, 'server.args'), 'w') as f:
        f.write('-m /x/qwen7b.gguf --host 127.0.0.1 --port 18080 -t 2 -ngl 99 -ts 13,7 --rpc 127.0.0.1:50111,127.0.0.1:50110 --metrics\n')
    with open(os.path.join(llm, 'rpc.link'), 'w') as f: f.write('wifi\n')       # no PC agent ping needed
    env = {**os.environ, 'HOME': home, 'PATH': shims + os.pathsep + os.environ['PATH']}
    log = os.path.join(llm, 'server.log')
    read = lambda: open(log).read() if os.path.exists(log) else ''
    fails = 0
    def check(ok, what):
        nonlocal fails
        print(('ok    ' if ok else 'FAIL  ') + what)
        if not ok: fails += 1
    try:
        r = subprocess.run(['sh', os.path.join(llm, 'start-head.sh'), 'server'], env=env, capture_output=True, text=True, timeout=30)
        check(r.returncode == 0, 'start-head.sh server returns 0')
        time.sleep(4)
        t = read()
        check('== waiting for RPC workers (127.0.0.1:50111 127.0.0.1:50110' in t, 'PC down: waits, names both workers')
        check('== start' not in t and 'fake llama-server running' not in t, 'PC down: llama-server not started')
        open(os.path.join(home, 'up', '50111'), 'w').close()                  # CUDA worker up, CPU still down
        time.sleep(13)
        t = read()
        check('== start' not in t, 'one worker down: still not started')
        check(t.count('== waiting for RPC') == 2 and '(127.0.0.1:50110 )' in t, 'log line only when the down list changes')
        open(os.path.join(home, 'up', '50110'), 'w').close()
        for _ in range(30):
            if 'fake llama-server running' in read(): break
            time.sleep(1)
        t = read()
        check('== RPC workers answer' in t, 'both up: logged')
        check('fake llama-server running' in t and '--device RPC0,RPC1' in t, 'both up: started with --device RPC0,RPC1')
    finally:
        try: os.kill(int(open(os.path.join(llm, 'server.pid')).read()), signal.SIGTERM)
        except Exception: pass
        time.sleep(1)
        subprocess.run(['pkill', '-f', home], capture_output=True)
        print('--- server.log\n' + read())
        shutil.rmtree(home, ignore_errors=True)
    print('PASS' if not fails else f'{fails} FAILED')
    return 1 if fails else 0

if __name__ == '__main__':
    sys.exit(main())
