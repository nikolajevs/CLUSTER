#!/usr/bin/env python3
"""Redmi monitor v2: extended dashboard with history graphs, LLM & network stats."""
import json, os, re, shlex, shutil, subprocess, tempfile, threading, time, socket, urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT = 9090
HIST_MAX = 1200          # 1 hour at 3s
SAMPLE_S = 3
_lock = threading.Lock()
LAST = {}
HIST = {'t': [], 'cpu': [], 'tmax': [], 'mem': [], 'rx': [], 'tx': [], 'tg': []}
NODES = []            # remote cluster nodes, polled in background
NODES_CFG = os.path.expanduser('~/llm/nodes.json')

def head_pubkey():
    """Ensure head node has an ssh keypair to reach workers; return pubkey text."""
    ssh = os.path.expanduser('~/.ssh')
    key = f'{ssh}/id_ed25519'
    if not os.path.exists(key + '.pub'):
        os.makedirs(ssh, exist_ok=True)
        subprocess.run(['ssh-keygen', '-t', 'ed25519', '-N', '', '-f', key,
                        '-C', 'redmi-cluster-head'], capture_output=True, timeout=30)
    return read(key + '.pub') or ''

def nodes_save(cfg):
    tmp = NODES_CFG + '.tmp'
    with open(tmp, 'w') as f: json.dump(cfg, f, indent=1)
    os.replace(tmp, NODES_CFG)

def nodes_load():
    try:
        with open(NODES_CFG) as f:
            c = json.load(f)
            return c if isinstance(c, list) else []
    except Exception: return []

# ---------- remote install over ssh ----------
INSTALL = {'state': 'idle', 'log': [], 'rc': None, 'host': None}
NODE_ACTION = {'state': 'idle', 'log': [], 'rc': None, 'host': None, 'action': None}

def ssh_run(host, port, script, logfn, timeout=120):
    cmd = ['ssh', '-p', str(port),
           '-o', 'StrictHostKeyChecking=accept-new',
           '-o', 'UserKnownHostsFile=' + os.path.expanduser('~/.ssh/known_hosts_cluster'),
           '-o', 'ConnectTimeout=10', '-o', 'BatchMode=yes',
           f'node@{host}', script]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    for line in p.stdout:
        logfn(line.rstrip('\n'))
    return p.wait(timeout=timeout)

# ---------- head llama-server control (systemd on Linux head, Termux on Android head) ----------
SVC = '/etc/systemd/system/llama-server.service'
SERVER_ARGS = os.path.expanduser('~/llm/server.args')     # Termux head: llama-server args, one line
START_HEAD = os.path.expanduser('~/llm/start-head.sh')    # Termux head: starts llama-server (+monitor)
DEFAULT_ARGS = ('-m $HOME/llm/qwen3b.gguf --host 0.0.0.0 --port 8080 -t 2 -c 4096 --metrics')

def head_mode():
    return 'systemd' if os.path.exists(SVC) and shutil.which('systemctl') else 'termux'

def head_args_get():
    if head_mode() == 'systemd':
        return read(SVC) or ''
    return read(SERVER_ARGS) or DEFAULT_ARGS

def head_args_set(txt):
    """Persist new llama-server args (systemd unit text or server.args line). True on success."""
    if head_mode() == 'systemd':
        tmp = os.path.expanduser('~/llm/llama-server.service.tmp')
        with open(tmp, 'w') as f: f.write(txt)
        try:
            r = subprocess.run(['sudo', '-n', 'sh', '-c', f'cp {tmp} {SVC} && systemctl daemon-reload'],
                               capture_output=True, text=True, timeout=15)
            return r.returncode == 0, (r.stderr or '').strip()[-120:]
        finally:
            os.unlink(tmp)
    tmp = SERVER_ARGS + '.tmp'
    with open(tmp, 'w') as f: f.write(txt.strip() + '\n')
    os.replace(tmp, SERVER_ARGS)
    return True, ''

def head_server(cmd):
    """cmd: 'restart' | 'stop'. Returns (ok, err)."""
    if head_mode() == 'systemd':
        r = subprocess.run(['sudo', '-n', 'systemctl', cmd, 'llama-server'],
                           capture_output=True, text=True, timeout=30)
        return r.returncode == 0, (r.stderr or '').strip()[-120:]
    if cmd == 'stop':
        pid = read(os.path.expanduser('~/llm/server.pid'))
        try:
            if pid: os.kill(int(pid), 15)
        except Exception: pass
        try: os.unlink(os.path.expanduser('~/llm/server.pid'))
        except Exception: pass
        subprocess.run(['pkill', '-x', 'llama-server'], capture_output=True, timeout=5)
        return True, ''
    if not os.path.exists(START_HEAD):
        return False, 'нет ~/llm/start-head.sh'
    if not os.path.exists(SERVER_ARGS):
        head_args_set(head_args_get())
    r = subprocess.run(['sh', START_HEAD, 'server'], capture_output=True, text=True, timeout=30)
    return r.returncode == 0, ((r.stderr or '') + (r.stdout or '')).strip()[-120:]

def rpc_list(txt):
    m = re.search(r'--rpc\s+(\S+)', txt)
    return [e for e in (m.group(1).split(',') if m else []) if e]

def rpc_edit(txt, add=None, remove=None):
    """Add/remove one host:port in the --rpc list of an args/unit text."""
    eps = rpc_list(txt)
    if remove: eps = [e for e in eps if e != remove]
    if add and add not in eps: eps.append(add)
    txt = re.sub(r'\s*--rpc\s+\S+', '', txt)
    if not eps: return txt
    flag = ' --rpc ' + ','.join(eps)
    if 'ExecStart=' in txt:
        return re.sub(r'(ExecStart=[^\n]*)', lambda mm: mm.group(1) + flag, txt, count=1)
    return txt.rstrip() + flag

def head_rpc_update(log, add=None, remove=None):
    try:
        txt = head_args_get()
        new = rpc_edit(txt, add=add, remove=remove)
        if new == txt:
            log('head llama-server: rpc list unchanged')
            return
        ok, err = head_args_set(new)
        if not ok:
            log('head args not saved: ' + err); return
        ok, err = head_server('restart')
        log(f'head llama-server ({head_mode()}): restarted, rpc ' + ('+' + add if add else '-' + str(remove))
            if ok else 'head restart failed: ' + err)
    except Exception as e:
        log('head restart error: ' + str(e))

def node_action_worker(node, action):
    global NODE_ACTION
    def log(s):
        with _lock:
            NODE_ACTION['log'].append(s)
            del NODE_ACTION['log'][:-200]
    host = node['host']; port = node.get('ssh_port', 22)
    try:
        log(f'== {action} {node.get("name", host)} ({host})')
        ep = f"{host}:{node.get('rpc_port', 50100)}"
        if action == 'stop':
            rc = ssh_run(host, port,
                "touch llm/disabled; "
                "[ -f llm/rpc.pid ] && kill $(cat llm/rpc.pid) 2>/dev/null; "
                "rm -f llm/rpc.pid; echo RPC-STOPPED", log)
            # head keeps serving on its own (or remaining workers)
            head_rpc_update(log, remove=ep)
        elif action == 'start':
            rc = ssh_run(host, port,
                "rm -f llm/disabled; "
                "[ -f llm/rpc.pid ] && kill $(cat llm/rpc.pid) 2>/dev/null; sleep 1; "
                "B=llm/llama-b12845; R=$B/ggml-rpc-server; [ -x $R ] || R=$B/rpc-server; "
                "LD_LIBRARY_PATH=$B nohup $R -H 0.0.0.0 -p 50100 -t 4 > llm/rpc.log 2>&1 & "
                "echo $! > llm/rpc.pid; sleep 2; echo RPC-STARTED", log)
            # (re)attach node; a restarted rpc-server always needs a head restart
            if rc == 0:
                if ep in rpc_list(head_args_get()):
                    ok, err = head_server('restart')
                    log('head llama-server: restarted to reconnect rpc' if ok else 'head restart failed: ' + err)
                else:
                    head_rpc_update(log, add=ep)
        elif action == 'promote':
            # copy model head -> worker, then flip roles
            log('copying model to new head (may take minutes)...')
            scp = ['scp', '-P', str(port), '-o', 'StrictHostKeyChecking=accept-new',
                   '-o', 'UserKnownHostsFile=' + os.path.expanduser('~/.ssh/known_hosts_cluster'),
                   '-o', 'BatchMode=yes',
                   os.path.expanduser('~/llm/qwen3b.gguf'), f'node@{host}:llm/qwen3b.gguf']
            p = subprocess.run(scp, capture_output=True, text=True, timeout=900)
            if p.returncode != 0:
                log('scp failed: ' + (p.stderr or '').strip()[-300:])
                with _lock: NODE_ACTION.update(state='failed', rc=p.returncode)
                return
            log('model copied; starting llama-server on new head...')
            scp2 = scp[:-2] + [START_HEAD, f'node@{host}:llm/start-head.sh']
            subprocess.run(scp2, capture_output=True, text=True, timeout=60)
            args = shlex.quote(re.sub(r'\s*--rpc\s+\S+', '', DEFAULT_ARGS))
            rc = ssh_run(host, port,
                "rm -f llm/disabled HEAD; touch llm/HEAD; "
                "[ -f llm/rpc.pid ] && kill $(cat llm/rpc.pid) 2>/dev/null; rm -f llm/rpc.pid; "
                f"[ -f llm/server.args ] || echo {args} > llm/server.args; "
                "if [ -f llm/start-head.sh ]; then sh llm/start-head.sh server; else "
                "B=llm/llama-b12845; pkill -x llama-server 2>/dev/null; sleep 1; "
                "LD_LIBRARY_PATH=$B nohup $B/llama-server $(cat llm/server.args) > llm/server.log 2>&1 & "
                "echo $! > llm/server.pid; fi; "
                "echo NEW-HEAD-STARTED", log, timeout=120)
            if rc == 0:
                # demote self: remove HEAD marker, strip rpc flag, stop own llama-server
                try: os.unlink(os.path.expanduser('~/llm/HEAD'))
                except Exception: pass
                try:
                    txt = head_args_get()
                    new = re.sub(r'\s*--rpc\s+\S+', '', txt)
                    if new != txt: head_args_set(new)
                except Exception: pass
                head_server('stop')
                myip = lan_ip_to(host)
                body = json.dumps({'name': device_name(), 'host': myip, 'port': PORT,
                                   'role': 'worker', 'ssh_port': 22}).encode()
                try:
                    req = urllib.request.Request(f'http://{host}:9090/join', data=body,
                                                 headers={'Content-Type': 'application/json'})
                    urllib.request.urlopen(req, timeout=5).read()
                except Exception as e:
                    log('register on new head failed: ' + str(e))
                with _lock:
                    nodes_save([x for x in nodes_load() if x.get('host') != host])
                log('roles swapped; new head: http://%s:9090' % host)
        else:
            rc = 1
        with _lock:
            NODE_ACTION['rc'] = rc
            NODE_ACTION['state'] = 'done' if rc == 0 else 'failed'
        log(f'== exit code {rc}')
    except Exception as e:
        log('ERROR: ' + str(e))
        with _lock: NODE_ACTION.update(state='failed', rc=-1)

def lan_ip_to(host):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((host, 9)); ip = s.getsockname()[0]; s.close()
        return ip
    except Exception: return '192.168.8.123'

def install_worker(host, port, user, password):
    global INSTALL
    def log(s):
        with _lock:
            INSTALL['log'].extend(s.rstrip('\n').split('\n'))
            del INSTALL['log'][:-200]
    askpass = None
    try:
        head_url = f'http://{lan_ip_to(host)}:{PORT}/join.sh'
        remote = (f"U='{head_url}'; "
                  "if command -v curl >/dev/null 2>&1; then curl -fsSL \"$U\" | sh; "
                  "elif command -v wget >/dev/null 2>&1; then wget -qO- \"$U\" | sh; "
                  "elif command -v pkg >/dev/null 2>&1; then pkg install -y curl >/dev/null 2>&1 && curl -fsSL \"$U\" | sh; "
                  "else echo NO-DOWNLOADER-ON-DEVICE; exit 1; fi")
        env = dict(os.environ)
        if password:
            fd, askpass = tempfile.mkstemp(prefix='askpass-', dir=os.path.expanduser('~/llm'))
            with os.fdopen(fd, 'w') as f:
                f.write('#!/bin/sh\nprintf \'%s\\n\' ' + shlex.quote(password) + '\n')
            os.chmod(askpass, 0o700)
            env['SSH_ASKPASS'] = askpass
            env['SSH_ASKPASS_REQUIRE'] = 'force'
        cmd = ['ssh', '-p', str(port),
               '-o', 'StrictHostKeyChecking=accept-new',
               '-o', 'UserKnownHostsFile=' + os.path.expanduser('~/.ssh/known_hosts_cluster'),
               '-o', 'ConnectTimeout=10', '-o', 'NumberOfPasswordPrompts=1',
               f'{user}@{host}', remote]
        log(f'$ ssh -p {port} {user}@{host} (install via {head_url})')
        p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)
        for line in p.stdout:
            log(line)
        rc = p.wait(timeout=900)
        with _lock:
            INSTALL['rc'] = rc
            INSTALL['state'] = 'done' if rc == 0 else 'failed'
        log(f'== exit code {rc}')
    except Exception as e:
        log(f'ERROR: {e}')
        with _lock: INSTALL['state'] = 'failed'; INSTALL['rc'] = -1
    finally:
        if askpass:
            try: os.unlink(askpass)
            except Exception: pass

def poll_node(n):
    url = f"http://{n['host']}:{n.get('port', 9090)}/api"
    try:
        with urllib.request.urlopen(url, timeout=4) as r:
            d = json.loads(r.read().decode())
        tp = d.get('temps') or []
        m = d.get('mem') or {}
        b = d.get('bat') or {}
        ll = d.get('llama') or {}
        return {**n, 'online': True, 'ts': d.get('ts'),
                'tmax': tp[0]['c'] if tp else None,
                'cpu': d.get('cpu'),
                'mem_pct': round(100 * m.get('used', 0) / max(m.get('total', 1), 1)),
                'mem_used': m.get('used'), 'mem_total': m.get('total'),
                'bat': b.get('pct'), 'bat_status': b.get('status'),
                'llama': ll.get('state', '?'), 'rpc': d.get('rpc', '?'),
                'enabled': d.get('enabled', True), 'ssh_port': n.get('ssh_port', 22),
                'tg': (d.get('hist', {}).get('tg') or [0])[-1],
                'uptime_h': d.get('uptime_h'), 'gpu': d.get('gpu'),
                'url': node_url(n)}
    except Exception:
        return {**n, 'online': False, 'url': node_url(n)}

def node_url(n):
    # PC behind an ssh reverse tunnel (127.0.0.1 on the head) has no page a browser can open
    if n.get('kind') == 'pc' or n.get('host') in ('127.0.0.1', 'localhost'): return '#'
    return f"http://{n['host']}:{n.get('port', 9090)}/"

def nodes_loop():
    global NODES
    while True:
        cfg = []
        try:
            with open(NODES_CFG) as f: cfg = json.load(f)
            if not isinstance(cfg, list): cfg = []
        except Exception: pass
        if cfg:
            with ThreadPoolExecutor(max_workers=8) as ex:
                res = list(ex.map(poll_node, cfg))
        else:
            res = []
        with _lock: NODES = res
        time.sleep(5)

def read(p):
    try:
        with open(p) as f: return f.read().strip()
    except Exception: return None

def http_json(url, timeout=2):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception: return None

def http_text(url, timeout=2):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.read().decode()
    except Exception: return None

# ---------- sysinfo(2): uptime + load without /proc (closed by SELinux on Android 10+) ----------
import ctypes
class _SysInfo(ctypes.Structure):
    _fields_ = [('uptime', ctypes.c_long), ('loads', ctypes.c_ulong * 3),
                ('totalram', ctypes.c_ulong), ('freeram', ctypes.c_ulong),
                ('sharedram', ctypes.c_ulong), ('bufferram', ctypes.c_ulong),
                ('totalswap', ctypes.c_ulong), ('freeswap', ctypes.c_ulong),
                ('procs', ctypes.c_ushort), ('pad', ctypes.c_ushort),
                ('totalhigh', ctypes.c_ulong), ('freehigh', ctypes.c_ulong),
                ('mem_unit', ctypes.c_uint), ('_f', ctypes.c_char * 8)]
def sysinfo():
    try:
        si = _SysInfo()
        if ctypes.CDLL(None, use_errno=True).sysinfo(ctypes.byref(si)) == 0:
            return {'uptime': si.uptime, 'load': [f'{x / 65536:.2f}' for x in si.loads]}
    except Exception: pass
    return None

def uptime_h():
    up = read('/proc/uptime')
    if up: return round(float(up.split()[0]) / 3600, 1)
    try: return round(time.clock_gettime(time.CLOCK_BOOTTIME) / 3600, 1)
    except Exception: pass
    si = sysinfo()
    return round(si['uptime'] / 3600, 1) if si else None

def loadavg():
    l = (read('/proc/loadavg') or '').split()[:3]
    if l: return l
    si = sysinfo()
    return si['load'] if si else []

def core_freq_pct():
    """No /proc/stat: per-core frequency as % of max — a rough activity indicator."""
    out = []
    for c in range(16):
        b = f'/sys/devices/system/cpu/cpu{c}/cpufreq'
        cur = read(f'{b}/scaling_cur_freq'); mx = read(f'{b}/cpuinfo_max_freq')
        if cur is None and mx is None:
            if not os.path.exists(f'/sys/devices/system/cpu/cpu{c}'): break
            continue
        try: out.append(round(100 * int(cur) / int(mx), 1))
        except Exception: out.append(0.0)
    return out

# ---------- cpu ----------
def cpuidle_times():
    """Android 10+: /proc/stat closed, but per-core cpuidle residency (µs) in sysfs is readable.
    Returns [(total, idle)] like cpu_times(): [aggregate, core0, core1, ...]; [] if unavailable."""
    wall = time.monotonic() * 1e6
    cores = []
    for c in range(16):
        base = f'/sys/devices/system/cpu/cpu{c}'
        if not os.path.exists(base): break
        idle = 0; ok = False
        for st in range(10):
            v = read(f'{base}/cpuidle/state{st}/time')
            if v is None: break
            try: idle += int(v); ok = True
            except ValueError: pass
        if not ok:
            if c == 0: return []
            continue
        if read(f'{base}/online') == '0':
            idle = None                     # offline core: count as fully idle
        cores.append([wall, idle])
    if not cores: return []
    # offline cores: keep idle advancing with wall so they read 0 % busy
    for x in cores:
        if x[1] is None: x[1] = wall - 1
    agg = (sum(x[0] for x in cores), sum(x[1] for x in cores))
    return [agg] + [tuple(x) for x in cores]

def cpu_times():
    out = []
    txt = read('/proc/stat')
    if not txt: return cpuidle_times()   # Android SELinux blocks /proc/stat
    for line in txt.split('\n'):
        if not line.startswith('cpu'): break
        p = [int(x) for x in line.split()[1:]]
        out.append((sum(p), p[3] + p[4]))
    return out

_top_cpu = {'val': None, 'ts': 0}
def cpu_from_top():
    """Android SELinux blocks /proc/stat; toybox top still reports cpu line."""
    if time.time() - _top_cpu['ts'] < 10:
        return _top_cpu['val']
    val = None
    try:
        o = subprocess.run(['top', '-b', '-n', '1'], capture_output=True,
                           text=True, timeout=6).stdout
        for line in o.split('\n'):
            if '%idle' in line and '%cpu' in line:
                inv = {word: float(num) for num, word in re.findall(r'([\d.]+)%(\w+)', line)}
                total = inv.get('cpu'); idle = inv.get('idle')
                if total and idle is not None and idle < total:
                    val = round(100 * (1 - idle / total), 1)   # idle==total: /proc/stat closed
                break
    except Exception: pass
    _top_cpu.update(val=val, ts=time.time())
    return val

def cpu_pct(prev, cur):
    res = []
    for (t0, i0), (t1, i1) in zip(prev, cur):
        dt = t1 - t0
        res.append(round(min(100.0, max(0.0, 100 * (1 - (i1 - i0) / dt))), 1) if dt > 0 else 0.0)
    return res

def freqs():
    out = []
    for c in (0, 6):
        v = read(f'/sys/devices/system/cpu/cpu{c}/cpufreq/scaling_cur_freq')
        out.append(int(v) // 1000 if v and v.isdigit() else None)
    return out

# ---------- sensors ----------
def temps():
    out = []
    base = '/sys/class/thermal'
    try: zones = sorted(os.listdir(base))
    except Exception: zones = []      # MIUI: /sys/class/thermal closed -> battery fallback below
    for z in zones:
        if not z.startswith('thermal_zone'): continue
        t = read(f'{base}/{z}/temp'); ty = read(f'{base}/{z}/type')
        if t is None: continue
        try: v = int(t) / 1000
        except ValueError: continue
        if 15 < v < 110: out.append({'zone': ty or z, 'c': round(v, 1)})
    out.sort(key=lambda x: -x['c'])
    if not out:   # thermal zones hidden on some MIUI builds: at least the battery sensor
        t = termux_api('termux-battery-status')
        if t and t.get('temperature'): out.append({'zone': 'battery', 'c': round(t['temperature'], 1)})
    return out

def mem():
    m = {}
    for line in (read('/proc/meminfo') or '').split('\n'):
        k, _, v = line.partition(':')
        if v: m[k] = int(v.split()[0]) // 1024
    tot = m.get('MemTotal', 0); avail = m.get('MemAvailable', 0)
    st = m.get('SwapTotal', 0); sf = m.get('SwapFree', 0)
    return {'total': tot, 'used': tot - avail, 'avail': avail,
            'swap_total': st, 'swap_used': st - sf}

_tapi = {}
def termux_api(cmd, ttl=30):
    """Cached Termux:API call (slow, and hangs without the Termux:API app). None if unavailable."""
    c = _tapi.get(cmd)
    if c and time.time() - c['ts'] < (600 if c['val'] is None else ttl):
        return c['val']
    val = None
    if shutil.which(cmd):
        try:
            val = json.loads(subprocess.run([cmd], capture_output=True, text=True, timeout=8).stdout)
        except Exception: val = None
    _tapi[cmd] = {'val': val, 'ts': time.time()}
    return val

def batt_path():
    for name in ('battery', 'bms', 'Battery', 'BAT0'):
        p = f'/sys/class/power_supply/{name}'
        if os.path.isdir(p): return p
    return '/sys/class/power_supply/battery'
BATT = batt_path()
def battery():
    g = lambda k: read(f'{BATT}/{k}')
    gi = lambda k: (lambda v: int(v) if v and v.lstrip('-').isdigit() else None)(g(k))
    cap = gi('capacity'); volt = gi('voltage_now'); cur = gi('current_now')
    full = gi('charge_full'); design = gi('charge_full_design')
    d = {'pct': cap, 'status': g('status'), 'cycles': gi('cycle_count'),
         'temp': (gi('temp') or 0) / 10,
         'v': round(volt / 1e6, 2) if volt else None,
         'ma': round(cur / 1000) if cur is not None else None,
         'w': round(abs(volt * cur) / 1e12, 2) if volt and cur is not None else None,
         'health': round(100 * full / design, 1) if full and design else None}
    if cap is None:
        # Android blocks sysfs battery; try Termux:API
        t = termux_api('termux-battery-status')
        if t:
            ma = round(t['current'] / 1000) if t.get('current') is not None else None
            v = round(t['voltage'] / 1000, 2) if t.get('voltage') is not None else None
            d.update(pct=t.get('percentage'), status=t.get('status'),
                     temp=t.get('temperature'), ma=ma, v=v,
                     w=round(abs(v * ma) / 1000, 2) if v and ma else None)
        else:
            d['hint'] = 'нужны приложение Termux:API и pkg install termux-api'
    return d

def procs():
    try:
        o = subprocess.run(['ps', '-eo', 'pmem,rss,comm', '--sort=-rss'],
                           capture_output=True, text=True, timeout=5).stdout
        if len(o.split('\n')) < 3:   # toybox ps (Android) has -k instead of --sort
            o = subprocess.run(['/system/bin/ps', '-A', '-o', '%MEM,RSS,NAME', '-k', '-RSS'],
                               capture_output=True, text=True, timeout=5).stdout
        out = []
        for line in o.split('\n')[1:7]:
            f = line.split()
            if len(f) >= 3: out.append({'mem': f[0], 'mb': int(f[1]) // 1024, 'name': f[2]})
        return out
    except Exception: return []

def disk():
    out = {}
    for name, path in (('root', '/'), ('home', os.path.expanduser('~'))):
        try:
            st = os.statvfs(path)
            out[name] = {'free_mb': st.f_bavail * st.f_frsize // 2**20,
                         'total_mb': st.f_blocks * st.f_frsize // 2**20}
        except Exception: pass
    return out

# ---------- network ----------
IFACES = ('wlan0', 'ccmni0', 'rndis0')
def net_counters():
    out = {}
    for line in (read('/proc/net/dev') or '').split('\n'):
        name, _, data = line.partition(':')
        name = name.strip()
        if name in IFACES:
            f = data.split()
            out[name] = {'rx': int(f[0]), 'tx': int(f[8])}
    if not out:   # Android 10+: /proc/net/dev closed by SELinux, sysfs counters usually readable
        for name in IFACES:
            rx = read(f'/sys/class/net/{name}/statistics/rx_bytes')
            tx = read(f'/sys/class/net/{name}/statistics/tx_bytes')
            if rx and tx and rx.isdigit() and tx.isdigit():
                out[name] = {'rx': int(rx), 'tx': int(tx)}
    if not out and shutil.which('ip'):   # pkg install iproute2: netlink still works for Termux
        try:
            o = subprocess.run(['ip', '-s', 'link', 'show', 'wlan0'], capture_output=True,
                               text=True, timeout=3).stdout.split('\n')
            for i, line in enumerate(o):
                if line.strip().startswith('RX:') and i + 1 < len(o):
                    rx = int(o[i + 1].split()[0])
                if line.strip().startswith('TX:') and i + 1 < len(o):
                    out['wlan0'] = {'rx': rx, 'tx': int(o[i + 1].split()[0])}
        except Exception: pass
    return out

def wifi_link():
    for line in (read('/proc/net/wireless') or '').split('\n'):
        if line.strip().startswith('wlan0:'):
            f = line.split()
            try: return float(f[2].rstrip('.'))
            except Exception: return None
    w = termux_api('termux-wifi-connectioninfo', ttl=15)   # Android: /proc/net/wireless closed
    if w and isinstance(w.get('rssi'), (int, float)) and w['rssi'] < 0:
        return max(0, min(70, w['rssi'] + 110))   # dBm -> 0..70 like /proc/net/wireless
    return None

# ---------- llama ----------
def rpc_state(port=50100):
    # TCP probes disturb the single-threaded rpc-server (backlog=1), check pid instead
    pidf = os.path.expanduser('~/llm/rpc.pid')
    try:
        pid = int(read(pidf) or 0)
        if pid > 0:
            os.kill(pid, 0)
            return 'up'
    except (ProcessLookupError, ValueError):
        return 'down'
    except PermissionError:
        return 'up'
    except Exception: pass
    try:
        s = socket.create_connection(('127.0.0.1', port), timeout=1); s.close()
        return 'up'
    except Exception: return 'down'

def llama_stats():
    d = {'state': 'down'}
    try:
        s = socket.create_connection(('127.0.0.1', 8080), timeout=1); s.close()
        d['state'] = 'up'
    except Exception:
        return d
    slots = http_json('http://127.0.0.1:8080/slots')
    if slots is not None:
        d['slots_total'] = len(slots)
        d['slots_busy'] = sum(1 for x in slots if x.get('is_processing'))
    met = http_text('http://127.0.0.1:8080/metrics')
    if met and 'llamacpp:' in met:
        vals = {}
        for line in met.split('\n'):
            if line.startswith('llamacpp:'):
                k, _, v = line[9:].partition(' ')
                try: vals[k] = float(v)
                except ValueError: pass
        d['m'] = vals
    return d

# ---------- sampler ----------
def safe(fn, default):
    try: return fn()
    except Exception: return default

def device_name():
    n = None
    try:
        n = subprocess.run(['getprop', 'ro.product.model'], capture_output=True,
                           text=True, timeout=3).stdout.strip()
    except Exception: pass
    return n or socket.gethostname()

def sample_loop():
    global LAST
    prev_cpu = cpu_times(); prev_net = net_counters(); prev_t = time.time()
    prev_gen = None; prev_gen_t = None
    while True:
        time.sleep(SAMPLE_S)
        try:
            now = time.time(); dt = now - prev_t
            cur_cpu = cpu_times(); cores = cpu_pct(prev_cpu, cur_cpu)
            cpu_total = cores[0] if cores else cpu_from_top()
            cur_net = net_counters()
            net = {}
            for i, c in cur_net.items():
                p = prev_net.get(i, c)
                net[i] = {'rx_kbs': round((c['rx'] - p['rx']) / 1024 / dt, 1),
                          'tx_kbs': round((c['tx'] - p['tx']) / 1024 / dt, 1),
                          'rx_mb': c['rx'] // 2**20, 'tx_mb': c['tx'] // 2**20}
            tp = safe(temps, []); m = safe(mem, {}); ll = safe(llama_stats, {'state': '?'})
            tg = None
            mm = ll.get('m') or {}
            gen = mm.get('tokens_predicted_total'); gsec = mm.get('tokens_predicted_seconds_total')
            if gen is not None and prev_gen is not None and gsec is not None and prev_gen_t is not None:
                dg = gen - prev_gen; ds = gsec - prev_gen_t
                tg = round(dg / ds, 1) if ds > 0.05 else 0.0
            if gen is not None: prev_gen, prev_gen_t = gen, gsec
            d = {'ts': time.strftime('%H:%M:%S'),
                 'cpu': cpu_total, 'cores': cores[1:] or safe(core_freq_pct, []),
                 'cores_kind': 'load' if cores else 'freq',
                 'freq': safe(freqs, [None, None]),
                 'load': safe(loadavg, []), 'uptime_h': safe(uptime_h, None),
                 'temps': tp, 'mem': m, 'bat': safe(battery, {}), 'procs': safe(procs, []),
                 'llama': ll, 'rpc': safe(rpc_state, '?'), 'net': net,
                 'wifi_link': safe(wifi_link, None), 'disk': safe(disk, {}),
                 'enabled': not os.path.exists(os.path.expanduser('~/llm/disabled')),
                 'self': {'name': device_name(), 'role': 'head' if os.path.exists(os.path.expanduser('~/llm/HEAD')) else 'worker', 'host': '127.0.0.1', 'mode': head_mode()},
                 'head_url': read(os.path.expanduser('~/llm/head.url'))}
        except Exception as e:
            d = {'ts': time.strftime('%H:%M:%S'), 'error': str(e),
                 'temps': [], 'mem': {}, 'bat': {}, 'procs': [], 'llama': {'state': '?'},
                 'net': {}, 'disk': {}, 'load': [], 'cores': [], 'freq': [None, None],
                 'self': {'name': socket.gethostname(), 'role': 'head', 'host': '127.0.0.1'}}
            prev_t = time.time(); prev_cpu = cpu_times(); prev_net = net_counters()
            with _lock: LAST = d
            continue
        with _lock:
            LAST = d
            HIST['t'].append(d['ts']); HIST['cpu'].append(d['cpu'] or 0)
            HIST['tmax'].append(tp[0]['c'] if tp else 0)
            HIST['mem'].append(round(100 * m.get('used', 0) / max(m.get('total', 1), 1), 1))
            w = net.get('wlan0', {})
            HIST['rx'].append(w.get('rx_kbs', 0)); HIST['tx'].append(w.get('tx_kbs', 0))
            HIST['tg'].append(tg if tg is not None else 0)
            for k in HIST:
                if len(HIST[k]) > HIST_MAX: del HIST[k][:len(HIST[k]) - HIST_MAX]
        prev_cpu, prev_net, prev_t = cur_cpu, cur_net, now

PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Redmi Monitor</title><style>
:root{color-scheme:dark}body{background:#0d1117;color:#e6edf3;font:14px/1.45 system-ui,sans-serif;margin:0;padding:14px}
h1{font-size:17px;margin:0 0 10px;display:flex;align-items:center;gap:12px;flex-wrap:wrap}h1 span{color:#7d8590;font-weight:400;font-size:12px}
.chatlink{font-size:13px;font-weight:600;text-decoration:none;color:#58a6ff;border:1px solid #30363d;border-radius:8px;padding:4px 12px;background:#161b22}
.chatlink:hover{border-color:#58a6ff}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:10px}
.card{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:12px}
.card h2{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:#7d8590;margin:0 0 6px}
.big{font-size:26px;font-weight:600}.unit{font-size:13px;color:#7d8590}
.bar{height:7px;background:#21262d;border-radius:4px;margin:6px 0;overflow:hidden}
.bar i{display:block;height:100%;background:#3fb950;border-radius:4px;transition:width .5s}
.warn{background:#d29922!important}.hot{background:#f85149!important}
table{width:100%;border-collapse:collapse;font-size:12px}td{padding:1px 0}
td:last-child{text-align:right;color:#7d8590}
.ok{color:#3fb950}.bad{color:#f85149}.muted{color:#7d8590;font-size:11px}
.card svg{width:100%;height:44px;display:block;margin:4px 0}
.cores{display:flex;gap:3px;align-items:flex-end;height:34px;margin:6px 0}
.cores div{flex:1;background:#21262d;border-radius:2px;position:relative;height:100%}
.cores i{position:absolute;bottom:0;left:0;right:0;background:#58a6ff;border-radius:2px}
.row{display:flex;justify-content:space-between;font-size:12px;margin:2px 0}
.row b{font-weight:600}.row span{color:#7d8590}
.nodes{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 10px}
.chip{display:flex;align-items:center;gap:8px;background:#161b22;border:1px solid #30363d;border-radius:8px;padding:5px 12px;font-size:12px;text-decoration:none;color:#e6edf3}
.chip:hover{border-color:#58a6ff}
.dot{width:8px;height:8px;border-radius:50%;background:#f85149;flex:none}
.dot.on{background:#3fb950}
.chip .role{color:#7d8590;font-size:10px;text-transform:uppercase}
.chip .stat{color:#7d8590}
.nodetable{width:100%;border-collapse:collapse;font-size:12px}
.nodetable th{color:#7d8590;font-weight:400;text-align:left;padding:2px 6px 4px 0;font-size:11px}
.nodetable td{padding:3px 6px 3px 0;border-top:1px solid #21262d}
.nodetable a{color:#58a6ff;text-decoration:none}
.nact{background:#21262d;border:1px solid #30363d;color:#e6edf3;border-radius:6px;padding:2px 7px;font-size:12px;cursor:pointer;margin-right:4px}
.nact:hover{border-color:#58a6ff}
.nact.danger:hover{border-color:#f85149}
.off{opacity:.45}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.6);display:none;align-items:flex-start;justify-content:center;z-index:10;padding:30px 12px;overflow:auto}
.modal.open{display:flex}
.mbox{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:18px;max-width:560px;width:100%}
.mbox h3{margin:0 0 10px;font-size:16px}
.mbox h4{margin:14px 0 6px;font-size:12px;text-transform:uppercase;color:#7d8590;letter-spacing:.06em}
.mbox label{display:block;font-size:12px;color:#7d8590;margin:6px 0 2px}
.mbox input{width:100%;box-sizing:border-box;background:#0d1117;border:1px solid #30363d;border-radius:6px;color:#e6edf3;padding:7px 9px;font-size:14px}
.mbox input:focus{outline:none;border-color:#58a6ff}
.frow{display:flex;gap:8px}.frow>div{flex:1}
.btn{display:inline-block;background:#238636;color:#fff;border:none;border-radius:8px;padding:8px 16px;font-size:14px;font-weight:600;cursor:pointer;margin-top:12px}
.btn:disabled{opacity:.5;cursor:default}
.btn2{background:#21262d;border:1px solid #30363d;color:#e6edf3}
.cmd{background:#0d1117;border:1px solid #30363d;border-radius:6px;padding:8px 10px;font:12px/1.5 ui-monospace,monospace;word-break:break-all;margin:6px 0}
#installlog{background:#0d1117;border:1px solid #30363d;border-radius:6px;padding:8px;font:11px/1.4 ui-monospace,monospace;max-height:180px;overflow:auto;white-space:pre-wrap;display:none;margin-top:10px}
#qrbox{background:#fff;border-radius:10px;padding:10px;display:table;margin:10px auto}
#qrbox svg{display:block}
</style><script src="/qr.js"></script></head><body>
<h1>📱 Redmi Cluster <a class="chatlink" id="backlink" style="display:none" href="#">⬅ Кластер</a> <a class="chatlink" id="chatlink" href="#">💬 LLM-чат</a> <button class="chatlink" id="addbtn" style="cursor:pointer" onclick="openAdd()">➕ Устройство</button> <span id="ts"></span></h1>
<div class="modal" id="addmodal"><div class="mbox">
<h3>➕ Добавить устройство в кластер</h3>
<h4>Способ 1 — установка по SSH (всё автоматически)</h4>
<div class="muted">На телефоне должен быть запущен SSH с паролем: Termux → команда <b>passwd</b> (задать пароль) и <b>sshd</b>. Телефон в той же Wi-Fi сети.</div>
<div class="frow"><div><label>IP телефона</label><input id="i_host" placeholder="192.168.8.xxx"></div>
<div style="max-width:90px"><label>SSH-порт</label><input id="i_port" value="8022"></div></div>
<div class="frow"><div><label>Пользователь</label><input id="i_user" placeholder="u0_a123 (Termux: whoami)"></div>
<div><label>Пароль SSH</label><input id="i_pass" type="password"></div></div>
<button class="btn" id="i_btn" onclick="doInstall()">Установить</button>
<pre id="installlog"></pre>
<h4>Способ 2 — одной командой на телефоне</h4>
<div class="muted">Отсканируй QR камерой → скопируй текст → вставь в Termux (или набери вручную):</div>
<div id="qrbox"></div>
<div class="cmd" id="joincmd"></div>
<button class="btn btn2" onclick="copyCmd()">📋 Копировать команду</button>
<button class="btn btn2" onclick="closeAdd()">Закрыть</button>
</div></div>
<div class="nodes" id="chips"></div>
<div class="grid">
<div class="card" style="grid-column:1/-1"><h2>🖧 Кластер</h2><div id="cluster"></div><div class="muted" id="clinfo"></div></div>
<div class="card"><h2>🌡 Температура</h2><div class="big" id="tmax">–</div><svg id="g_t" viewBox="0 0 300 44" preserveAspectRatio="none"></svg><table id="temps"></table></div>
<div class="card"><h2>⚙ CPU</h2><div class="big" id="cpu">–</div><svg id="g_cpu" viewBox="0 0 300 44" preserveAspectRatio="none"></svg><div class="cores" id="cores"></div><div class="muted" id="freq"></div><div class="muted" id="load"></div></div>
<div class="card"><h2>🧠 Память</h2><div class="big" id="mem">–</div><div class="bar"><i id="membar"></i></div><svg id="g_mem" viewBox="0 0 300 44" preserveAspectRatio="none"></svg><div class="muted" id="swap"></div><table id="procs"></table></div>
<div class="card"><h2>🤖 LLM-сервер</h2><div class="big" id="llama">–</div><svg id="g_tg" viewBox="0 0 300 44" preserveAspectRatio="none"></svg><div id="llrows"></div></div>
<div class="card"><h2>📶 Сеть</h2><div class="big" id="netrate">–</div><svg id="g_net" viewBox="0 0 300 44" preserveAspectRatio="none"></svg><div id="netrows"></div></div>
<div class="card"><h2>🔋 Батарея</h2><div class="big" id="bat">–</div><div id="batrows"></div></div>
<div class="card"><h2>💾 Диски / система</h2><div id="disks"></div><div class="muted" id="uptime"></div></div>
</div>
<script>
const $=id=>document.getElementById(id);
$('chatlink').href=location.protocol+'//'+location.hostname+':8080/';
const JOINCMD='pkg install -y curl;curl -s '+location.protocol+'//'+location.host+'/j|sh';
$('joincmd').textContent=JOINCMD;
function openAdd(){$('addmodal').classList.add('open');
try{const q=qrcode(0,'M');q.addData(JOINCMD);q.make();$('qrbox').innerHTML=q.createSvgTag(8,2);}catch(e){$('qrbox').style.display='none';}}
function closeAdd(){$('addmodal').classList.remove('open');}
function copyCmd(){navigator.clipboard&&navigator.clipboard.writeText(JOINCMD);}
let pollTimer=null;
async function doInstall(){
const body={host:$('i_host').value.trim(),port:+$('i_port').value||22,user:$('i_user').value.trim(),password:$('i_pass').value};
if(!body.host||!body.user){alert('Укажи IP и пользователя');return;}
$('i_btn').disabled=true;$('installlog').style.display='block';$('installlog').textContent='запуск…';
const r=await (await fetch('/install',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();
if(!r.ok){$('installlog').textContent='Ошибка: '+r.error;$('i_btn').disabled=false;return;}
if(pollTimer)clearInterval(pollTimer);
pollTimer=setInterval(async()=>{try{
const s=await (await fetch('/install-status')).json();
$('installlog').textContent=s.log.join('\\n');$('installlog').scrollTop=1e6;
if(s.state!=='running'){clearInterval(pollTimer);pollTimer=null;$('i_btn').disabled=false;
$('installlog').textContent+='\\n\\n'+(s.state==='done'?'✅ ГОТОВО — нода появится в таблице кластера':'❌ ОШИБКА — см. лог выше');}
}catch(e){}},2000);}
function svg(id,arr,color,max){const el=$(id);if(!arr||arr.length<2){el.innerHTML='';return}
const mx=max||Math.max(...arr,1);const n=arr.length;
const pts=arr.map((v,i)=>(i*300/(n-1)).toFixed(1)+','+(42-40*Math.min(v,mx)/mx).toFixed(1)).join(' ');
el.innerHTML=`<polyline points="${pts}" fill="none" stroke="${color}" stroke-width="1.5"/>`;}
function svg2(id,a,b,c1,c2){const el=$(id);const arr=a.concat(b);if(arr.length<2){el.innerHTML='';return}
const mx=Math.max(...arr,1);const mk=(arr)=>{const n=arr.length;return arr.map((v,i)=>(i*300/(n-1)).toFixed(1)+','+(42-40*v/mx).toFixed(1)).join(' ')};
el.innerHTML=`<polyline points="${mk(a)}" fill="none" stroke="${c1}" stroke-width="1.5"/><polyline points="${mk(b)}" fill="none" stroke="${c2}" stroke-width="1.5"/>`;}
const row=(k,v)=>`<div class="row"><span>${k}</span><b>${v}</b></div>`;
function cluster(d){
const h=d.hist||{};
const isHead=!d.self||d.self.role==='head';
if(!isHead){let url=d.head_url;
if(!url&&d.nodes&&d.nodes.length){const hd=d.nodes.find(n=>n.role==='head')||d.nodes[0];url='http://'+hd.host+':'+(hd.port||9090);}
if(url){const bl=$('backlink');bl.style.display='';bl.href=url.replace(/\\/$/,'')+'/';}
if((d.llama||{}).state!=='up')$('chatlink').style.display='none';
const ab=document.getElementById('addbtn');if(ab)ab.style.display='none';}
const self={name:(d.self&&d.self.name)||'head',role:(d.self&&d.self.role)||'head',online:true,tmax:(d.temps[0]||{}).c,cpu:d.cpu,
mem_pct:Math.round(100*d.mem.used/d.mem.total),bat:(d.bat||{}).pct,llama:(d.llama||{}).state,rpc:d.rpc||'?',url:'#',tg:(h.tg||[]).slice(-1)[0]||0};
const nodes=isHead?[self,...(d.nodes||[])]:[self];
$('chips').innerHTML=nodes.map(n=>`<a class="chip" href="${n.url}"><span class="dot ${n.online?'on':''}"></span><b>${n.name}</b><span class="role">${n.role||'worker'}</span>${n.online?`<span class="stat">${n.tmax??'?'}° · ${n.mem_pct??'?'}% · 🔋${n.bat??'?'}</span>`:'<span class="stat bad">offline</span>'}</a>`).join('');
const on=nodes.filter(n=>n.online).length;
$('clinfo').textContent=isHead?`нод: ${nodes.length} · онлайн: ${on}`+(nodes.length===1?' · добавь ноды в ~/llm/nodes.json на головной ноде':''):'это воркер · полная таблица кластера — на головной ноде (⬅ Кластер)';
const acts=n=>{if(n.role==='head'||!isHead||n.kind==='pc')return '';
const h=n.host;
return `<button class="nact" onclick="nodeAct('${h}','${n.rpc==='up'?'stop':'start'}')" title="${n.rpc==='up'?'остановить RPC':'запустить RPC'}">${n.rpc==='up'?'⏸':'▶'}</button>`+
`<button class="nact" onclick="promote('${h}','${n.name}')" title="сделать головой">👑</button>`+
`<button class="nact danger" onclick="removeNode('${h}','${n.name}')" title="убрать из кластера">🗑</button>`;};
$('cluster').innerHTML='<table class="nodetable"><tr><th>нода</th><th>роль</th><th>🌡</th><th>CPU</th><th>RAM</th><th>🔋</th><th>GPU</th><th>LLM</th><th>RPC</th><th>т/с</th><th></th></tr>'+nodes.map(n=>`<tr class="${n.enabled===false?'off':''}"><td><a href="${n.url}">${n.name}</a></td><td>${n.role||'worker'}</td><td>${n.online?(n.tmax??'?')+'°':'—'}</td><td>${n.online?(n.cpu??'?')+'%':'—'}</td><td>${n.online?(n.mem_pct??'?')+'%':'—'}</td><td>${n.online?(n.bat??'?'):'—'}</td><td>${n.online&&n.gpu?(n.gpu.temp??'?')+'° '+(n.gpu.util??'?')+'% '+((n.gpu.mem_used??0)/1024).toFixed(1)+'/'+((n.gpu.mem_total??0)/1024).toFixed(1)+' ГБ':'—'}</td><td class="${n.llama==='up'?'ok':'bad'}">${n.online?(n.llama==='up'?'✓':'✗'):'offline'}</td><td class="${n.rpc==='up'?'ok':'muted'}">${n.online?(n.rpc==='up'?'✓':'—'):'—'}</td><td>${n.online?(n.tg??0):'—'}</td><td>${acts(n)}</td></tr>`).join('')+'</table>';}
let actTimer=null;
async function nodeAct(host,action){
const r=await (await fetch('/node-action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({host,action})})).json();
if(!r.ok){alert(r.error||'ошибка');return;}
$('clinfo').textContent='выполняется '+action+'…';
if(actTimer)clearInterval(actTimer);
actTimer=setInterval(async()=>{try{const s=await (await fetch('/node-action-status')).json();
if(s.state!=='running'){clearInterval(actTimer);actTimer=null;
$('clinfo').textContent=(s.state==='done'?'✅ ':'❌ ')+s.action+': '+(s.log.slice(-2).join(' | '));}}catch(e){}},2000);}
function promote(host,name){if(confirm('Сделать '+name+' головой кластера? Модель будет скопирована на неё, текущая голова станет воркером.'))nodeAct(host,'promote');}
function removeNode(host,name){if(confirm('Убрать '+name+' из кластера?'))fetch('/node-action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({host,action:'remove'})});}
async function tick(){try{
const d=await (await fetch('/api')).json();
const h=d.hist||{};
$('ts').textContent='обновлено '+d.ts+' · история 1 ч';
const t=(d.temps||[])[0]||{c:0,zone:''};
$('tmax').innerHTML=(d.temps||[]).length?t.c+'<span class="unit"> °C max ('+t.zone+')</span>':'н/д<span class="unit"> · Android закрыл датчики, нужен Termux:API</span>';
$('tmax').style.color=t.c>60?'#f85149':t.c>45?'#d29922':'#3fb950';
svg('g_t',h.tmax,'#d29922',80);
$('temps').innerHTML=(d.temps||[]).slice(1).map(x=>`<tr><td>${x.zone}</td><td>${x.c} °C</td></tr>`).join('');
$('cpu').innerHTML=d.cpu==null?(d.cores_kind==='freq'?'н/д<span class="unit"> · Android закрыл /proc/stat; столбики = частота ядер</span>':'…'):d.cpu+'<span class="unit"> %</span>';
svg('g_cpu',h.cpu,'#58a6ff',100);
$('cores').innerHTML=(d.cores||[]).map(v=>`<div><i style="height:${Math.max(v,2)}%"></i></div>`).join('');
$('freq').textContent='частоты: A55 '+(d.freq?.[0]??'?')+' МГц · A76 '+(d.freq?.[1]??'?')+' МГц';
$('load').textContent=(d.load||[]).length?'load: '+d.load.join(' ')+' (MTK-фикция)':'';
const m=d.mem,p=Math.round(100*m.used/m.total);
$('mem').innerHTML=(m.used/1024).toFixed(1)+'<span class="unit"> / '+(m.total/1024).toFixed(1)+' ГБ ('+p+'%)</span>';
$('membar').style.width=p+'%';$('membar').className=p>85?'hot':p>65?'warn':'';
svg('g_mem',h.mem,'#bc8cff',100);
$('swap').textContent='swap: '+m.swap_used+' / '+m.swap_total+' МБ';
$('procs').innerHTML=(d.procs||[]).map(x=>`<tr><td>${x.name}</td><td>${x.mb} МБ</td></tr>`).join('');
const ll=d.llama||{};const up=ll.state==='up';
$('llama').innerHTML=up?'<span class="ok">работает ✓</span>':'<span class="bad">лежит ✗</span>';
svg('g_tg',h.tg,'#3fb950');
let lr='';
if(up){lr+=row('слоты заняты',(ll.slots_busy??'?')+' / '+(ll.slots_total??'?'));
const mm=ll.m||{};
if(mm.tokens_predicted_total!=null){
lr+=row('сгенерировано токенов',Math.round(mm.tokens_predicted_total).toLocaleString('ru'));
lr+=row('обработано токенов промпта',Math.round(mm.prompt_tokens_total||0).toLocaleString('ru'));
const avg=mm.tokens_predicted_seconds_total>0?(mm.tokens_predicted_total/mm.tokens_predicted_seconds_total):0;
lr+=row('средняя скорость',avg.toFixed(1)+' т/с');
if(mm.requests_processing!=null)lr+=row('запросов в работе',mm.requests_processing);}
else lr+='<div class="muted">метрики выключены</div>';}
$('llrows').innerHTML=lr;
const w=(d.net||{}).wlan0||{};
$('netrate').innerHTML='↓'+(w.rx_kbs??0)+' <span class="unit">КБ/с</span> ↑'+(w.tx_kbs??0)+' <span class="unit">КБ/с</span>';
svg2('g_net',h.rx||[],h.tx||[],'#58a6ff','#f0883e');
let nr=row('Wi-Fi всего','↓'+(w.rx_mb??0)+' / ↑'+(w.tx_mb??0)+' МБ');
nr+=row('сигнал Wi-Fi',(d.wifi_link??'?')+' / 70');
const lte=(d.net||{}).ccmni0;if(lte)nr+=row('LTE (Tele2)','↓'+lte.rx_mb+' / ↑'+lte.tx_mb+' МБ');
const u=(d.net||{}).rndis0;if(u)nr+=row('USB','↓'+u.rx_mb+' / ↑'+u.tx_mb+' МБ');
$('netrows').innerHTML=nr;
const b=d.bat||{};
$('bat').innerHTML=(b.pct??'–')+'<span class="unit"> % · '+(b.status||'')+'</span>';
$('batrows').innerHTML=row('мощность',(b.w??'?')+' Вт')+row('напряжение',(b.v??'?')+' В')+row('ток',(b.ma??'?')+' мА')+row('циклов заряда',b.cycles??'?')+row('здоровье',(b.health??'?')+' %')+row('температура',(b.temp??'?')+' °C')+(b.hint?'<div class="muted">'+b.hint+'</div>':'');
let dk='';for(const[k,v]of Object.entries(d.disk||{})){const used=Math.round(100*(1-v.free_mb/v.total_mb));
dk+=`<div class="row"><span>${k}</span><b>${(v.free_mb/1024).toFixed(1)} ГБ своб. из ${(v.total_mb/1024).toFixed(1)}</b></div><div class="bar"><i class="${used>85?'hot':used>70?'warn':''}" style="width:${used}%"></i></div>`;}
$('disks').innerHTML=dk;
$('uptime').textContent='uptime: '+(d.uptime_h??'?')+' ч';
cluster(d);
}catch(e){$('ts').textContent='нет связи…';}}
tick();setInterval(tick,3000);
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, body, ct, code=200):
        if isinstance(body, str): body = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ct)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        try: self.wfile.write(body)
        except Exception: pass
    def do_GET(self):
        p = self.path.split('?')[0]
        if p == '/api':
            with _lock:
                body = json.dumps({**LAST, 'hist': HIST, 'nodes': NODES}).encode()
            self._send(body, 'application/json')
        elif p == '/monitor.py':
            self._send(read(os.path.abspath(__file__)) or '', 'text/plain; charset=utf-8')
        elif p == '/head.pub':
            self._send(head_pubkey() + '\n', 'text/plain; charset=utf-8')
        elif p in ('/join.sh', '/j'):
            tpl = read(os.path.expanduser('~/llm/join.sh')) or ''
            head = 'http://' + (self.headers.get('Host') or f'127.0.0.1:{PORT}')
            self._send(tpl.replace('__HEAD__', head), 'text/plain; charset=utf-8')
        elif p == '/qr.js':
            self._send(read(os.path.expanduser('~/llm/qr.js')) or '', 'application/javascript')
        elif p == '/install-status':
            with _lock: body = json.dumps(INSTALL)
            self._send(body, 'application/json')
        elif p == '/node-action-status':
            with _lock: body = json.dumps(NODE_ACTION)
            self._send(body, 'application/json')
        else:
            self._send(PAGE, 'text/html; charset=utf-8')
    def do_POST(self):
        p = self.path.split('?')[0]
        try:
            n = int(self.headers.get('Content-Length') or 0)
            d = json.loads(self.rfile.read(n).decode() or '{}')
        except Exception:
            d = {}
        client = self.client_address[0]
        if p == '/join':
            host = d.get('host') or client
            entry = {'name': d.get('name') or host, 'host': host,
                     'port': int(d.get('port') or 9090), 'role': d.get('role') or 'worker',
                     'ssh_port': int(d.get('ssh_port') or 22)}
            if d.get('rpc_port'): entry['rpc_port'] = int(d['rpc_port'])
            with _lock:
                cfg = [x for x in nodes_load() if x.get('host') != host]
                cfg.append(entry); nodes_save(cfg)
            self._send(json.dumps({'ok': True, 'node': entry}), 'application/json')
        elif p == '/install':
            with _lock:
                if INSTALL['state'] == 'running':
                    self._send(json.dumps({'ok': False, 'error': 'install already running'}), 'application/json')
                    return
            host = (d.get('host') or '').strip()
            if not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', host):
                self._send(json.dumps({'ok': False, 'error': 'bad host'}), 'application/json')
                return
            port = int(d.get('port') or 22)
            user = (d.get('user') or 'phablet').strip()
            if not re.fullmatch(r'[A-Za-z0-9_.-]{1,32}', user):
                self._send(json.dumps({'ok': False, 'error': 'bad user'}), 'application/json')
                return
            with _lock:
                INSTALL.update(state='running', log=[], rc=None, host=host)
            threading.Thread(target=install_worker,
                             args=(host, port, user, d.get('password') or ''), daemon=True).start()
            self._send(json.dumps({'ok': True}), 'application/json')
        elif p == '/node-action':
            host = (d.get('host') or '').strip()
            action = d.get('action')
            node = next((x for x in nodes_load() if x.get('host') == host), None)
            if action == 'remove' and node:
                with _lock:
                    nodes_save([x for x in nodes_load() if x.get('host') != host])
                self._send(json.dumps({'ok': True}), 'application/json')
                return
            if not node or action not in ('stop', 'start', 'promote'):
                self._send(json.dumps({'ok': False, 'error': 'bad node/action'}), 'application/json')
                return
            with _lock:
                if NODE_ACTION['state'] == 'running':
                    self._send(json.dumps({'ok': False, 'error': 'busy'}), 'application/json')
                    return
                NODE_ACTION.update(state='running', log=[], action=action, host=host, rc=None)
            threading.Thread(target=node_action_worker, args=(node, action), daemon=True).start()
            self._send(json.dumps({'ok': True, 'action': action}), 'application/json')
        elif p == '/leave':
            host = d.get('host') or client
            with _lock:
                nodes_save([x for x in nodes_load() if x.get('host') != host])
            self._send(json.dumps({'ok': True}), 'application/json')
        else:
            self._send('not found', 'text/plain', 404)

if __name__ == '__main__':
    threading.Thread(target=sample_loop, daemon=True).start()
    threading.Thread(target=nodes_loop, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', PORT), H).serve_forever()
