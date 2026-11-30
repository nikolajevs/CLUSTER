#!/usr/bin/env python3
"""Redmi monitor v2: extended dashboard with history graphs, LLM & network stats."""
import json, os, re, shlex, shutil, subprocess, tempfile, threading, time, socket, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT = 9090
HIST_MAX = 1200          # 1 hour at 3s
SAMPLE_S = 3
_lock = threading.Lock()
LAST = {}
HIST = {'t': [], 'cpu': [], 'tmax': [], 'mem': [], 'rx': [], 'tx': [], 'tg': []}
NODES = []            # remote cluster nodes, polled in background
NODE_HIST = {}        # host -> {key: [values]} sampled by the head every 5 s
NODE_HIST_KEYS = ('t', 'cpu', 'mem', 'tmax', 'gpu', 'gtemp', 'rx', 'tx')
NODE_HIST_MAX = 720   # 1 hour at 5 s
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
    for f in ('llm.crashloop', 'llm.starts'):         # an explicit restart / Apply overrides the crash-loop guard
        try: os.unlink(os.path.expanduser('~/llm/' + f))
        except OSError: pass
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
    url = f"http://{n['host']}:{pc_port(n) if n.get('kind') == 'pc' else n.get('port', 9090)}/api"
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
                'cores': d.get('cores') or [], 'temps': tp[:6], 'load': d.get('load') or [],
                'net': (d.get('net') or {}).get('wlan0') or {}, 'wifi_link': d.get('wifi_link'), 'wifi': d.get('wifi'),
                'swap_used': m.get('swap_used'), 'swap_total': m.get('swap_total'),
                'disk': d.get('disk') or {}, 'procs': (d.get('procs') or [])[:6],
                'rpc_count': d.get('rpc_count'), 'roles': d.get('roles'), 'links': d.get('links'), 'mode': (d.get('self') or {}).get('mode'),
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
        with _lock:
            now = time.strftime('%H:%M:%S')
            for r in res:
                h = NODE_HIST.setdefault(r['host'], {k: [] for k in NODE_HIST_KEYS})
                g = r.get('gpu') or {}; net = r.get('net') or {}
                vals = {'t': now, 'cpu': r.get('cpu'), 'mem': r.get('mem_pct'), 'tmax': r.get('tmax'),
                        'gpu': g.get('util'), 'gtemp': g.get('temp'),
                        'rx': net.get('rx_kbs'), 'tx': net.get('tx_kbs')} if r.get('online') else {'t': now}
                for k in NODE_HIST_KEYS:
                    h[k].append(vals.get(k)); del h[k][:-NODE_HIST_MAX]
                r['hist'] = h
            for host in list(NODE_HIST):
                if host not in {r['host'] for r in res}: del NODE_HIST[host]
            NODES = res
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
    android = os.path.isdir('/data/data/com.termux')   # '/' is the read-only system image there, always full
    for name, path in ((('home', os.path.expanduser('~')),) if android else (('root', '/'), ('home', os.path.expanduser('~')))):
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

def wifi_info():
    """Wi-Fi details for the UI: rssi dBm, link speed, band (Termux:API on Android)."""
    w = termux_api('termux-wifi-connectioninfo', ttl=15) or {}
    out = {}
    if isinstance(w.get('rssi'), (int, float)) and w['rssi'] < 0: out['rssi'] = w['rssi']
    if w.get('link_speed_mbps'): out['speed'] = w['link_speed_mbps']
    f = w.get('frequency_mhz')
    if f: out['band'] = '5 ГГц' if f > 4900 else '2.4 ГГц'
    return out or None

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
    try: urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2).close()
    except urllib.error.HTTPError as e:
        if e.code == 503: d['state'] = 'loading'; return d          # port open, weights still loading
    except Exception: pass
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
    d.update(llama_props())
    return d

_props = {'ts': 0, 'val': {}}
def llama_props():
    if time.time() - _props['ts'] < 30: return _props['val']
    v = {}
    pr = http_json('http://127.0.0.1:8080/props', timeout=2) or {}
    if pr:
        mp = pr.get('model_path') or ''
        v['model'] = re.split(r'[\\/]', mp)[-1] or None
        gs = pr.get('default_generation_settings') or {}
        v['n_ctx'] = gs.get('n_ctx') or pr.get('n_ctx')
        v['build'] = pr.get('build_info')
    _props.update(ts=time.time(), val=v)
    return v

def server_info():
    """Head only: how llama-server is configured (args file / systemd unit)."""
    if not os.path.exists(os.path.expanduser('~/llm/HEAD')): return None
    c = safe(cfg_load, {}) or {}
    if c.get('llm_host') == 'pc':
        pc = next((n for n in NODES if n.get('kind') == 'pc'), {})
        line = ((pc.get('roles') or {}).get('llm_args') or '')
    else:
        txt = head_args_get()
        m = re.search(r'ExecStart=(.*)', txt); line = m.group(1) if m else txt
    opt = lambda f: (lambda mm: mm.group(1) if mm else None)(re.search(r'(?:^|\s)' + f + r'\s+(\S+)', line))
    model = opt('-m') or opt('--model')
    return {'mode': 'pc' if c.get('llm_host') == 'pc' else head_mode(),
            'model': re.split(r'[\\/]', model)[-1] if model else None,
            'ngl': opt('-ngl') or opt('--n-gpu-layers'), 'ts': opt('-ts') or opt('--tensor-split'),
            'ctx': opt('-c') or opt('--ctx-size'), 'threads': opt('-t') or opt('--threads'),
            'kv': opt('-ctk') or opt('--cache-type-k') or 'f16', 'fa': opt('-fa') or opt('--flash-attn'),
            'np': opt('-np') or opt('--parallel'),
            'rpc': rpc_list(line), 'args': line.strip()[-400:]}

# ---------- cluster roles: who runs llama-server (head) and who serves RPC (workers) ----------
# The phone's monitor is the control plane. The PC is reached only through the ssh -R tunnels it
# opens to the phone: 9091 -> PC agent (monitor-pc.py), 50110/50111 -> PC rpc-servers,
# 8081 -> PC llama-server. When the PC is head, this monitor relays phone:8080 -> 127.0.0.1:8081,
# so the chat URL stays http://<phone>:8080/.
CLUSTER_CFG = os.path.expanduser('~/llm/cluster.json')
LLM_OFF = os.path.expanduser('~/llm/llm.off')         # start-head.sh skips llama-server while it exists
PHONE_RPC_PORT = 50100                                 # MIUI blocks 50052-50053
PC_RPC = {'pc_cuda': '127.0.0.1:50111', 'pc_cpu': '127.0.0.1:50110'}      # Wi-Fi ssh -R (canonical)
PC_RPC_USB = {'pc_cuda': '127.0.0.1:50120', 'pc_cpu': '127.0.0.1:50121'}  # USB adb reverse
RPC_LINK = os.path.expanduser('~/llm/rpc.link')       # auto | usb | wifi, read by start-head.sh
CFG_DEFAULT = {'llm_host': 'phone', 'pc_cuda': True, 'pc_cpu': True, 'phone_rpc': False,
               'ngl': '99', 'ts': '13,7', 'ctx': '2048', 'threads': '2', 'model_phone': None,
               'kv': 'f16', 'fa': 'auto', 'np': '', 'link': 'auto'}
CFG_NUM = {'ngl': r'\d{1,3}', 'ctx': r'\d{3,6}', 'threads': r'\d{1,2}', 'ts': r'(\d+(\.\d+)?)(,\d+(\.\d+)?){0,7}|',
           'kv': r'f16|q8_0|q4_0', 'fa': r'on|off|auto', 'np': r'\d{1,2}|', 'link': r'auto|usb|wifi'}
CFG_TEXT = ('ngl', 'ts', 'ctx', 'threads', 'kv', 'fa', 'np', 'link')

def args_to_cfg(line):
    """llama-server args -> the cfg fields they set (short or long flag forms)."""
    def opt(*fl):
        for f in fl:
            m = re.search(r'(?:^|\s)' + re.escape(f) + r'\s+(\S+)', line)
            if m: return m.group(1)
        return None
    eps = rpc_list(line)
    has = lambda k: PC_RPC[k] in eps or PC_RPC_USB[k] in eps     # either link means the worker is on
    out = {'pc_cuda': has('pc_cuda'), 'pc_cpu': has('pc_cpu'),
           'ngl': opt('-ngl', '--n-gpu-layers', '--gpu-layers'), 'ts': opt('-ts', '--tensor-split') or '',
           'ctx': opt('-c', '--ctx-size'), 'threads': opt('-t', '--threads'), 'model_phone': opt('-m', '--model'),
           'kv': opt('-ctk', '--cache-type-k') or 'f16', 'fa': opt('-fa', '--flash-attn') or 'auto',
           'np': opt('-np', '--parallel') or ''}
    if re.search(r'(?:^|\s)(-fa|--flash-attn)(\s+-|\s*$)', line): out['fa'] = 'on'   # bare -fa (old syntax)
    return {k: v for k, v in out.items() if v is not None}

def cfg_load():
    c = dict(CFG_DEFAULT)
    try:
        with open(CLUSTER_CFG) as f: c.update(json.load(f))
    except Exception: pass
    # phone head: server.args is the truth (it may be edited by hand), so the panel shows what runs
    if c['llm_host'] == 'phone' and os.path.exists(os.path.expanduser('~/llm/HEAD')):
        c.update(args_to_cfg(head_args_get()))
    if not c.get('model_phone'): c['model_phone'] = '$HOME/llm/qwen3b.gguf'
    lk = (read(RPC_LINK) or '').strip()
    if lk in ('auto', 'usb', 'wifi'): c['link'] = lk
    return c

def cfg_check(c):
    if c.get('llm_host') not in ('phone', 'pc'): return 'llm_host'
    for k, rx in CFG_NUM.items():
        if not re.fullmatch(rx, str(c.get(k, '')).strip()): return k
    if not re.fullmatch(r'[A-Za-z0-9_./$-]+', c.get('model_phone') or ''): return 'model_phone'
    return None

def pc_node():
    return next((n for n in nodes_load() if n.get('kind') == 'pc'), None)

def pc_call(path, body=None, timeout=30):
    n = pc_node()
    if not n: raise RuntimeError('ПК нет в nodes.json')
    url = f"http://{n['host']}:{pc_port(n)}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

def phone_args(c):
    eps = [PC_RPC[k] for k in ('pc_cuda', 'pc_cpu') if c.get(k)]
    a = f"-m {c['model_phone']} --host 0.0.0.0 --port 8080 -t {c['threads']} -c {c['ctx']} -ngl {c['ngl']}"
    a += kv_args(c)
    if c.get('ts') and eps: a += f" -ts {c['ts']}"
    if eps: a += ' --rpc ' + ','.join(eps)
    return a + ' --metrics'

def kv_args(c):
    """Context memory flags. A quantized V cache needs flash attention, so it forces -fa on."""
    kv = c.get('kv') or 'f16'; fa = c.get('fa') or 'auto'
    if kv != 'f16': fa = 'on'
    a = f' -fa {fa}' if fa != 'auto' else ''
    if kv != 'f16': a += f' -ctk {kv} -ctv {kv}'
    if c.get('np'): a += f" -np {c['np']}"
    return a

def pc_args(c, model):
    a = f'-m {model} --host 127.0.0.1 --port 8080 -c {c["ctx"]} -ngl {c["ngl"]}' + kv_args(c)
    if c.get('phone_rpc'):
        if c.get('ts'): a += f" -ts {c['ts']}"
        a += f' --rpc {lan_ip_to("192.168.8.1")}:{PHONE_RPC_PORT}'
    return a + ' --metrics'

def phone_rpc(on, threads='2'):
    pidf = os.path.expanduser('~/llm/rpc.pid')
    pid = read(pidf)
    try:
        if pid: os.kill(int(pid), 15)
    except Exception: pass
    try: os.unlink(pidf)
    except Exception: pass
    if not on: return True
    b = os.path.expanduser('~/llm/llama-b12845')
    exe = next((f'{b}/{x}' for x in ('ggml-rpc-server', 'rpc-server') if os.access(f'{b}/{x}', os.X_OK)), None)
    if not exe: return False
    time.sleep(1)
    p = subprocess.Popen([exe, '-H', '0.0.0.0', '-p', str(PHONE_RPC_PORT), '-t', str(threads), '-c'],
                         stdout=open(os.path.expanduser('~/llm/rpc.log'), 'w'), stderr=subprocess.STDOUT,
                         env={**os.environ, 'LD_LIBRARY_PATH': b}, start_new_session=True)
    with open(pidf, 'w') as f: f.write(str(p.pid))
    return True

# phone:8080 -> 127.0.0.1:8081 (PC llama-server tunnel) while the PC is head
_relay = {'sock': None}
def relay(on):
    if not on:
        s = _relay['sock']; _relay['sock'] = None
        if s:
            try: s.close()
            except Exception: pass
        return
    if _relay['sock']: return
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    for _ in range(10):          # llama-server may still be releasing :8080
        try: srv.bind(('0.0.0.0', 8080)); break
        except OSError: time.sleep(1)
    else:
        srv.close(); raise RuntimeError(':8080 занят')
    srv.listen(16); _relay['sock'] = srv
    def pipe(a, b):
        try:
            while True:
                x = a.recv(65536)
                if not x: break
                b.sendall(x)
        except Exception: pass
        finally:
            for s in (a, b):          # shutdown wakes the opposite pipe thread blocked in recv
                try: s.shutdown(socket.SHUT_RDWR)
                except Exception: pass
                try: s.close()
                except Exception: pass
    def accept():
        while _relay['sock'] is srv:
            try: c, _ = srv.accept()
            except Exception: break
            try: u = socket.create_connection(('127.0.0.1', 8081), timeout=5); u.settimeout(None)
            except Exception: c.close(); continue
            threading.Thread(target=pipe, args=(c, u), daemon=True).start()
            threading.Thread(target=pipe, args=(u, c), daemon=True).start()
    threading.Thread(target=accept, daemon=True).start()

# ---------- model shape from the GGUF header: for the memory-fit estimate in the roles panel ----------
_gguf = {}
def gguf_info(path):
    """Layers / KV heads / sizes of a GGUF model (header only, cached by path+mtime). None if unreadable."""
    import struct
    path = os.path.expandvars(os.path.expanduser(path or ''))
    try: st = os.stat(path)
    except OSError: return None
    ck = (path, st.st_mtime)
    if ck in _gguf: return _gguf[ck]
    SZ = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    FMT = {0: '<B', 1: '<b', 2: '<H', 3: '<h', 4: '<I', 5: '<i', 6: '<f', 7: '<?', 10: '<Q', 11: '<q', 12: '<d'}
    kv = {}
    try:
        with open(path, 'rb') as f:
            if f.read(4) != b'GGUF': return None
            ver, = struct.unpack('<I', f.read(4)); _, n_kv = struct.unpack('<QQ', f.read(16))
            rstr = lambda: f.read(struct.unpack('<Q', f.read(8))[0]).decode('utf-8', 'replace')
            for _ in range(n_kv):
                k = rstr(); t, = struct.unpack('<I', f.read(4))
                if t == 8: v = rstr()
                elif t == 9:
                    et, n = struct.unpack('<IQ', f.read(12)); v = None
                    if et == 8:
                        for _ in range(n): f.seek(struct.unpack('<Q', f.read(8))[0], 1)
                    else: f.seek(SZ[et] * n, 1)
                else: v, = struct.unpack(FMT[t], f.read(SZ[t]))
                if v is not None and (k.startswith('general.') or re.search(r'\.(block_count|embedding_length|attention\.(head_count|head_count_kv|key_length|value_length)|vocab_size|context_length)$', k)):
                    kv[k] = v
    except Exception:
        return None
    arch = kv.get('general.architecture', '')
    g = lambda k, d=None: kv.get(f'{arch}.{k}', d)
    n_layer, n_embd, n_head = g('block_count'), g('embedding_length'), g('attention.head_count')
    if not (n_layer and n_embd and n_head): return None
    n_kv = g('attention.head_count_kv', n_head); hd = n_embd // n_head
    info = {'name': os.path.basename(path), 'mb': st.st_size // 2**20, 'arch': arch, 'n_layer': n_layer,
            'kv_elems': n_kv * (g('attention.key_length', hd) + g('attention.value_length', hd)),  # per layer per token
            'n_ctx_train': g('context_length')}
    _gguf.clear(); _gguf[ck] = info
    return info

# ---------- role switch progress: every step of Apply / restart, until the model really answers ----------
START_T = time.time()
SWITCH = {'state': 'idle', 'title': None, 'steps': [], 'started': None, 'ended': None, 'rollback': None}
STEP_LABELS = {'pc': 'ПК: rpc-server', 'stop': 'Остановка старого llama-server', 'start': 'Запуск llama-server',
               'p_stop': 'Телефон: остановка llama-server', 'p_rpc': 'Телефон: rpc-server', 'pc_llm': 'ПК: запуск llama-server (CUDA)',
               'relay': 'Чат :8080 → ПК', 'load': 'Загрузка модели', 'check': 'Проверочный запрос'}

def sw_begin(title, keys):
    with _lock:
        SWITCH.update(state='running', title=title, started=time.time(), ended=None, rollback=None,
                      steps=[{'key': k, 'label': STEP_LABELS[k], 'state': 'pending', 'detail': '', 't0': None, 't1': None} for k in keys])

def sw_step(key, state=None, detail=None):
    """state: run | ok | fail | skip; detail: short text shown next to the step."""
    with _lock:
        st = next((x for x in SWITCH['steps'] if x['key'] == key), None)
        if not st: return
        if state:
            if state == 'run' and not st['t0']: st['t0'] = time.time()
            if state in ('ok', 'fail', 'skip'): st['t1'] = time.time()
            st['state'] = state
        if detail is not None: st['detail'] = detail

def sw_end(ok):
    with _lock:
        for x in SWITCH['steps']:
            if x['state'] == 'pending': x['state'] = 'skip' if ok else 'pending'
        SWITCH.update(state='done' if ok else 'failed', ended=time.time())

def sw_view():
    with _lock: v = json.loads(json.dumps(SWITCH))
    now = time.time()
    for x in v['steps']:
        x['sec'] = round((x['t1'] or now) - x['t0']) if x['t0'] else None
    v['sec'] = round((v['ended'] or now) - v['started']) if v['started'] else None
    return v

def link_detail(t0):
    """After start-head.sh: which link it picked (rpc.active newer than t0)."""
    for _ in range(15):
        a = rpc_active()
        if a and a.get('start', 0) >= int(t0) - 1:
            if a['link'] == 'none': return 'без RPC'
            name = {'usb': 'USB', 'wifi': 'Wi-Fi', 'mixed': 'USB + Wi-Fi'}.get(a['link'], a['link'])
            why = {'auto:cold': ' (холодный кэш весов на ПК)', 'auto:usb-down': ' (USB не отвечает)'}.get(a.get('why'), '')
            return 'канал ' + name + why
        time.sleep(1)
    return ''

def server_log_hint():
    """Last meaningful line of the head's server.log while the model loads."""
    t = read(os.path.expanduser('~/llm/server.log')) or ''
    lines = [l for l in t.splitlines()[-200:] if re.search(r'load_tensors|offload|llama_model_load|RPC|exited|error|failed', l)]
    if not lines: return ''
    l = lines[-1].strip()
    if 'exited' in l: return 'llama-server упал, перезапуск через 10 с'
    return re.sub(r'^\S*:\s*', '', l)[:90]

def wait_ready(local, timeout=420):
    """Poll :8080 until the model answers: /health 503 = loading, 200 = loaded; then 1 test token."""
    sw_step('load', 'run'); t0 = time.time(); seen_exit = (read(os.path.expanduser('~/llm/server.log')) or '').count('exited')
    silent = None                                  # since when :8080 does not answer at all
    while time.time() - t0 < timeout:
        code = None
        try:
            with urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3) as r: code = r.status
        except urllib.error.HTTPError as e: code = e.code
        except Exception: code = None
        el = int(time.time() - t0)
        if code == 200:
            sw_step('load', 'ok', f'{el} с'); break
        hint = server_log_hint() if local else ''
        crashes = (read(os.path.expanduser('~/llm/server.log')) or '').count('exited') - seen_exit if local else 0
        if crashes: hint = f'llama-server упал ×{crashes}, цикл перезапускает его'
        silent = None if code else (silent or time.time())
        why = ('llama-server падает при загрузке (×%d)' % crashes if crashes >= 2 else
               'llama-server не отвечает уже 2 мин' if silent and time.time() - silent > 120 else None)
        if why:                                    # typically out of memory: stop the loop so the phone is usable
            if local: head_server('stop'); why += ' — скорее всего не хватает памяти; llama-server остановлен'
            sw_step('load', 'fail', why); return False
        sw_step('load', None, (f'{el} с · ' if el else '') + ('загружается' if code == 503 else 'ждём llama-server') + (' · ' + hint if hint else ''))
        time.sleep(2)
    else:
        sw_step('load', 'fail', f'не загрузилась за {timeout // 60} мин'); return False
    sw_step('check', 'run'); t1 = time.time()
    try:
        req = urllib.request.Request('http://127.0.0.1:8080/completion',
              data=json.dumps({'prompt': 'Hi', 'n_predict': 1, 'cache_prompt': False}).encode(),
              headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=120) as r: ok = r.status == 200
    except Exception: ok = False
    if ok: WATCH['tokens'] += 1                       # not chat activity (see links_cache)
    sw_step('check', 'ok' if ok else 'fail', f'{time.time() - t1:.1f} с' if ok else 'нет ответа')
    return ok

CLUSTER_GOOD = os.path.expanduser('~/llm/cluster.good.json')   # last config that loaded and answered

def cfg_save(path, c):
    with open(path + '.tmp', 'w') as f: json.dump(c, f, indent=1)
    os.replace(path + '.tmp', path)

def cfg_desc(c):
    if c.get('llm_host') == 'pc': w = '💻 голова' + (' + 📱 rpc' if c.get('phone_rpc') else '')
    else: w = '📱 голова' + ''.join(x for k, x in (('pc_cuda', ' + 💻 GPU'), ('pc_cpu', ' + 💻 CPU')) if c.get(k))
    return f"{w}, -c {c.get('ctx')}, KV {c.get('kv') or 'f16'}, -ngl {c.get('ngl')}" + (f", -ts {c['ts']}" if c.get('ts') else '')

def start_apply(d, title_note=None):
    """Validate a roles config (or {'rollback': true}) and apply it in the background. Error text or None."""
    old = cfg_load()
    if d.get('rollback'):                  # back to the last config that loaded and answered
        try:
            with open(CLUSTER_GOOD) as f: d = json.load(f)
        except Exception: return 'нет сохранённой рабочей конфигурации'
    c = {**old, **{k: d[k] for k in CFG_DEFAULT if k in d}}
    for k in ('pc_cuda', 'pc_cpu', 'phone_rpc'): c[k] = bool(c[k])
    for k in CFG_TEXT: c[k] = str(c.get(k) or '').strip()
    if not c['kv']: c['kv'] = 'f16'
    if not c['fa']: c['fa'] = 'auto'
    bad = cfg_check(c)
    if bad: return 'неверное поле: ' + bad
    with _lock:
        if NODE_ACTION['state'] == 'running': return 'busy'
        NODE_ACTION.update(state='running', log=[], action='roles', host='cluster', rc=None)
    if not os.path.exists(CLUSTER_GOOD) and SWITCH['state'] != 'failed' and not os.path.exists(os.path.expanduser('~/llm/llm.crashloop')):
        cfg_save(CLUSTER_GOOD, old)            # first Apply: what runs now is the known-good one
    cfg_save(CLUSTER_CFG, c)
    def work():
        def log(x):
            with _lock: NODE_ACTION['log'].append(x)
        if title_note: log(title_note)
        try: rc = apply_config(c, log, title_note)
        except Exception as e: log('ошибка: ' + str(e)); rc = 1
        if rc == 0: cfg_save(CLUSTER_GOOD, c)
        else:
            good = safe(lambda: json.load(open(CLUSTER_GOOD)), None)
            if good and cfg_desc(good) != cfg_desc(c): SWITCH['rollback'] = cfg_desc(good)
        sw_end(rc == 0)
        with _lock: NODE_ACTION.update(state='done' if rc == 0 else 'failed', rc=rc)
    threading.Thread(target=work, daemon=True).start()
    return None

def crashloop_autofix():
    """llm.crashloop with a different known-good config: switch back to it on its own, once per crash loop
    (nobody may be watching, and the phone is useless meanwhile)."""
    p = os.path.expanduser('~/llm/llm.crashloop')
    t = read(p) or ''
    if not t or 'auto' in t: return
    info = crashloop_info() or {}
    if not info.get('good'): return
    with open(p, 'a') as f: f.write(' auto\n')
    start_apply({'rollback': True}, 'Автооткат: модель падала при запуске — вернул рабочую конфигурацию')

def apply_config(c, log, title=None):
    """Bring phone + PC to the roles in c. Returns 0 on success (model loaded and answering)."""
    pc_ok = pc_node() is not None
    if c['llm_host'] == 'phone':
        sw_begin(title or 'Голова — телефон', (['pc'] if pc_ok else []) + ['stop', 'start', 'load', 'check'])
        if pc_ok:
            sw_step('pc', 'run', ', '.join(k for k, f in (('rpc-cuda', 'pc_cuda'), ('rpc-cpu', 'pc_cpu')) if c[f]) or 'rpc-server не нужны')
            try:
                # only switch needed rpc-servers on, never off: an unused one costs nothing (memory is
                # allocated per client) and keeps rollback fast and the weight cache warm
                r = pc_call('/roles', {'llm': False, **{k: True for k, f in (('rpc-cuda', 'pc_cuda'), ('rpc-cpu', 'pc_cpu')) if c[f]}})
                log('ПК: ' + (', '.join(r.get('log') or []) or 'без изменений') if r.get('ok') else 'ПК: ' + r.get('error', '?'))
                if not r.get('ok'): sw_step('pc', 'fail', r.get('error', '?')); return 1
                if c['pc_cuda'] or c['pc_cpu']:
                    sw_step('pc', None, 'ждём перезапуска rpc-server (12 с)'); time.sleep(12)   # loops restart rpc-servers every 10 s
                sw_step('pc', 'ok', ', '.join(r.get('log') or []) or 'без изменений')
            except Exception as e:
                log('ПК недоступен: ' + str(e)); sw_step('pc', 'fail', 'ПК недоступен'); return 1
        sw_step('stop', 'run')
        relay(False); phone_rpc(False)
        try: os.unlink(LLM_OFF)
        except Exception: pass
        head_args_set(phone_args(c))
        with open(RPC_LINK, 'w') as f: f.write((c.get('link') or 'auto') + '\n')
        sw_step('stop', 'ok'); sw_step('start', 'run'); t0 = time.time()
        ok, err = head_server('restart')
        log('телефон: llama-server ' + ('перезапущен — модель загружается' if ok else 'ошибка: ' + err))
        if not ok: sw_step('start', 'fail', err); return 1
        sw_step('start', 'ok', link_detail(t0) if c.get('pc_cuda') or c.get('pc_cpu') else 'без RPC')
        ok = wait_ready(True)
        log('модель ' + ('загружена и отвечает' if ok else 'не готова'))
        return 0 if ok else 1
    # PC is head
    sw_begin(title or 'Голова — ПК', ['p_stop', 'p_rpc', 'pc_llm', 'relay', 'load', 'check'])
    if not pc_ok: log('ПК нет в nodes.json'); sw_step('p_stop', 'fail', 'ПК нет в nodes.json'); return 1
    sw_step('p_stop', 'run')
    open(LLM_OFF, 'w').close()
    head_server('stop'); log('телефон: llama-server остановлен'); sw_step('p_stop', 'ok')
    sw_step('p_rpc', 'run')
    if c['phone_rpc']:
        started = phone_rpc(True, c['threads'])
        log('телефон: rpc-server :%d ' % PHONE_RPC_PORT + ('запущен' if started else 'нет бинарника'))
        sw_step('p_rpc', 'ok' if started else 'fail', ':%d, -t %s' % (PHONE_RPC_PORT, c['threads']) if started else 'нет бинарника')
    else:
        phone_rpc(False); sw_step('p_rpc', 'skip', 'не нужен')
    sw_step('pc_llm', 'run')
    try:
        st = pc_call('/api', timeout=10).get('roles') or {}
        if not st.get('model'): log('на ПК нет модели llm-dl\\qwen7b.gguf'); sw_step('pc_llm', 'fail', 'нет модели на ПК'); return 1
        r = pc_call('/roles', {'rpc-cuda': False, 'rpc-cpu': False, 'llm': True,
                               'llm_args': pc_args(c, st['model']), 'restart': True})
        if not r.get('ok'): log('ПК: ' + r.get('error', '?')); sw_step('pc_llm', 'fail', r.get('error', '?')); return 1
        log('ПК: ' + ', '.join(r.get('log') or [])); sw_step('pc_llm', 'ok', ', '.join(r.get('log') or []))
    except Exception as e:
        log('ПК недоступен: ' + str(e)); sw_step('pc_llm', 'fail', 'ПК недоступен'); return 1
    sw_step('relay', 'run')
    try: relay(True); log('чат :8080 на телефоне → llama-server на ПК'); sw_step('relay', 'ok')
    except Exception as e: log('relay: ' + str(e)); sw_step('relay', 'fail', str(e)); return 1
    ok = wait_ready(False)
    log('модель ' + ('загружена и отвечает' if ok else 'не готова'))
    return 0 if ok else 1

def cluster_boot():
    """Monitor start: restore relay / phone rpc for a saved PC-head config."""
    if not os.path.exists(os.path.expanduser('~/llm/HEAD')) or not os.path.exists(CLUSTER_CFG): return
    c = cfg_load()
    if c['llm_host'] == 'pc':
        if c['phone_rpc'] and rpc_state() != 'up': phone_rpc(True, c['threads'])
        try: relay(True)
        except Exception: pass

# ---------- watchdog: llama-server can hang with /health=200 when an RPC tunnel dies ----------
WATCH = {'state': 'idle', 'fails': 0, 'last': None, 'restarted': None, 'tokens': 0}   # tokens: generated by the probe itself
def watchdog_loop():
    time.sleep(120)
    while True:
        try:
            if os.path.exists(os.path.expanduser('~/llm/HEAD')):
                ll = LAST.get('llama') or {}
                if ll.get('state') == 'up' and not ll.get('slots_busy'):
                    t0 = time.time(); ok = False
                    try:
                        req = urllib.request.Request('http://127.0.0.1:8080/completion',
                              data=json.dumps({'prompt': 'Hi', 'n_predict': 1, 'cache_prompt': False}).encode(),
                              headers={'Content-Type': 'application/json'})
                        with urllib.request.urlopen(req, timeout=180) as r: ok = r.status == 200
                    except Exception: ok = False
                    if ok: WATCH['tokens'] += 1          # links_cache must not count the probe as chat activity
                    WATCH.update(last=time.strftime('%H:%M:%S'), state='ok' if ok else 'fail',
                                 ms=round(1000 * (time.time() - t0)), fails=0 if ok else WATCH['fails'] + 1)
                    cool = WATCH['restarted'] and time.time() - WATCH['restarted'] < 600
                    if WATCH['fails'] >= 2 and not cool:
                        c = cfg_load()
                        if c['llm_host'] == 'pc':
                            try: pc_call('/roles', {'llm': True, 'restart': True,
                                                    'llm_args': (pc_call('/api').get('roles') or {}).get('llm_args')})
                            except Exception: pass
                        else:
                            head_server('restart')
                        WATCH.update(restarted=time.time(), fails=0, state='restarted')
        except Exception: pass
        time.sleep(120)

# ---------- head <-> PC links: USB (adb reverse) is primary, Wi-Fi (ssh -R) is the fallback ----------
# The PC agent is reachable through both: 9091 = Wi-Fi tunnel, 9092 = adb reverse. Pinging it gives
# each link's up/down and round trip without touching the single-client rpc-server ports.
PC_AGENT = {'usb': 9092, 'wifi': 9091}
LINK_HIST = 120                                       # 5 s samples -> 10 min
LINKS = {'usb': {'up': None, 'rtt': None, 'down_n': 0, 'since': None, 'hist': []},
         'wifi': {'up': None, 'rtt': None, 'down_n': 0, 'since': None, 'hist': []},
         'active': None, 'event': None, 'failover_at': None, 'usb_up_at': None, 'gen': None, 'gen_at': 0}
RPC_WARM = os.path.expanduser('~/llm/rpc.warm')   # weights key the PC rpc-servers hold in their -c cache

def ping_agent(port, timeout=3):
    """Round trip of GET /ping through a tunnel, ms; None if the PC agent did not answer."""
    t0 = time.time()
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b'GET /ping HTTP/1.0\r\nHost: pc\r\n\r\n')
            r = s.recv(64)
        return round(1000 * (time.time() - t0), 1) if r.startswith(b'HTTP/1.') and b' 200' in r[:13] else None
    except Exception:
        return None

def rpc_active():
    """What start-head.sh chose at the last llama-server start (~/llm/rpc.active)."""
    t = (read(os.path.expanduser('~/llm/rpc.active')) or '').split()
    if len(t) < 3: return None
    try: at = time.strftime('%H:%M:%S', time.localtime(int(t[2])))
    except Exception: at = None
    return {'link': t[0], 'eps': [] if t[1] == '-' else t[1].split(','), 'at': at, 'start': int(t[2]) if t[2].isdigit() else 0,
            'mode': t[3] if len(t) > 3 else 'auto', 'why': t[4] if len(t) > 4 else None, 'key': t[5] if len(t) > 5 else None}

def pc_port(n):
    """Port of the PC agent: its own (Wi-Fi tunnel) unless only USB answers."""
    p = n.get('port', 9091)
    if p == PC_AGENT['wifi'] and LINKS['wifi']['up'] is False and LINKS['usb']['up']: return PC_AGENT['usb']
    return p

def links_loop():
    while True:
        try:
            now = time.time()
            for k, port in PC_AGENT.items():
                L = LINKS[k]; rtt = ping_agent(port); up = rtt is not None
                if up != L['up']: L['since'] = time.strftime('%H:%M:%S')
                L.update(up=up, rtt=rtt, down_n=0 if up else L['down_n'] + 1)
                L['hist'].append(rtt); del L['hist'][:-LINK_HIST]
            if not LINKS['usb']['up']: LINKS['usb_up_at'] = None
            elif not LINKS['usb_up_at']: LINKS['usb_up_at'] = now
            head = os.path.exists(os.path.expanduser('~/llm/HEAD'))
            c = safe(cfg_load, {}) if head else {}
            LINKS['active'] = rpc_active() if head and c.get('llm_host') == 'phone' else None
            a = LINKS['active'] or {}
            # USB died under a running llama-server while Wi-Fi still reaches the PC: restart now,
            # start-head.sh then picks the Wi-Fi tunnels (instead of waiting ~4 min for the watchdog)
            cool = LINKS['failover_at'] and now - LINKS['failover_at'] < 120
            if (a.get('link') in ('usb', 'mixed') and a.get('mode', 'auto') == 'auto' and LINKS['usb']['down_n'] >= 3
                    and LINKS['wifi']['up'] and not cool and not os.path.exists(LLM_OFF)):
                LINKS['failover_at'] = now
                LINKS['event'] = time.strftime('%H:%M:%S') + ' USB пропал — llama-server перезапущен через Wi-Fi'
                head_server('restart')
            links_cache(a, now)
            if head and now - START_T > 30: crashloop_autofix()
            if head and head_mode() == 'termux' and now - LINKS.get('sshd_at', 0) > 60:
                LINKS['sshd_at'] = now        # sshd carries the Wi-Fi tunnels; bring it back if it died
                if subprocess.run(['pgrep', '-x', 'sshd'], capture_output=True, timeout=5).returncode == 1:
                    subprocess.run(['sshd'], capture_output=True, timeout=15)
                    LINKS['event'] = time.strftime('%H:%M:%S') + ' sshd не работал — запущен заново'
        except Exception: pass
        time.sleep(5)

def links_cache(a, now):
    """Warm-cache bookkeeping and the automatic return from Wi-Fi to USB."""
    if not a or not a.get('key') or os.path.exists(LLM_OFF): return
    loaded = (http_json('http://127.0.0.1:8080/health', timeout=3) or {}).get('status') == 'ok'
    pc = pc_node() and next((n for n in NODES if n.get('kind') == 'pc'), {})
    cache = ((pc or {}).get('links') or {}).get('rpc_cache_mb')
    if cache is not None and cache < 500:                   # PC cache emptied: next load is cold again
        try: os.unlink(RPC_WARM)
        except OSError: pass
    elif loaded and (read(RPC_WARM) or '').strip() != a['key']:
        with open(RPC_WARM, 'w') as f: f.write(a['key'] + '\n')   # full load done: the rpc-servers hold it now
    # back to USB: loaded over Wi-Fi with a warm cache, USB up for 2 min, nobody generating for 2 min
    # chat activity = generated tokens beyond the watchdog's 1-token probes. gen - probes only grows on
    # real requests (a probe counted by the watchdog before the next sample only dips it for a moment)
    gen = (LAST.get('llama') or {}).get('m', {}).get('tokens_predicted_total')
    if gen is not None:
        v = gen - WATCH['tokens']
        if LINKS['gen'] is None or gen < LINKS.get('gen_raw', 0): LINKS.update(gen=v, gen_at=now)   # llama-server restarted
        elif v > LINKS['gen']: LINKS.update(gen=v, gen_at=now)
        LINKS['gen_raw'] = gen
    last = max(LINKS['failover_at'] or 0, a.get('start') or 0)
    if (a.get('link') == 'wifi' and a.get('mode') == 'auto' and loaded and (read(RPC_WARM) or '').strip() == a['key']
            and LINKS['usb_up_at'] and now - LINKS['usb_up_at'] > 120 and now - LINKS['gen_at'] > 120
            and not (LAST.get('llama') or {}).get('slots_busy') and now - last > 600):
        LINKS['failover_at'] = now
        LINKS['event'] = time.strftime('%H:%M:%S') + ' USB стабилен, кэш на ПК тёплый — llama-server перезапущен через USB'
        head_server('restart')

def links_view():
    v = {k: {kk: L[kk] for kk in ('up', 'rtt', 'since')} for k, L in ((k, LINKS[k]) for k in PC_AGENT)}
    for k in PC_AGENT:
        h = [x for x in LINKS[k]['hist'][-12:] if x is not None]
        v[k]['avg'] = round(sorted(h)[len(h) // 2], 1) if h else None        # median of the last minute
        v[k]['hist'] = LINKS[k]['hist']
    a = LINKS['active'] or {}
    return {**v, 'active': LINKS['active'], 'event': LINKS['event'],
            'warm': bool(a.get('key')) and (read(RPC_WARM) or '').strip() == a.get('key')}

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

def crashloop_info():
    t = (read(os.path.expanduser('~/llm/llm.crashloop')) or '').split()
    if not t: return None
    good = safe(lambda: json.load(open(CLUSTER_GOOD)), None)
    cur = safe(cfg_load, {}) or {}
    return {'at': time.strftime('%H:%M', time.localtime(int(t[0]))), 'starts': int(t[1]) if len(t) > 1 else 3,
            'cfg': cfg_desc(cur), 'good': cfg_desc(good) if good and cfg_desc(good) != cfg_desc(cur) else None}

_ok = {'t': 0}
def mark_llm_ok(ll):
    """Touch ~/llm/llm.ok while the model answers: start-head.sh's crash-loop guard counts from it."""
    if ll.get('state') == 'up' and time.time() - _ok['t'] > 60:
        _ok['t'] = time.time()
        with open(os.path.expanduser('~/llm/llm.ok'), 'w') as f: f.write(str(int(_ok['t'])))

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
            if os.path.exists(os.path.expanduser('~/llm/HEAD')): safe(lambda: mark_llm_ok(ll), None)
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
                 'wifi_link': safe(wifi_link, None), 'wifi': safe(wifi_info, None), 'disk': safe(disk, {}),
                 'enabled': not os.path.exists(os.path.expanduser('~/llm/disabled')),
                 'self': {'name': device_name(), 'role': 'head' if os.path.exists(os.path.expanduser('~/llm/HEAD')) else 'worker', 'host': '127.0.0.1', 'mode': head_mode()},
                 'head_url': read(os.path.expanduser('~/llm/head.url')),
                 'server': safe(server_info, None),
                 'cluster': safe(cfg_load, None) if os.path.exists(os.path.expanduser('~/llm/HEAD')) else None,
                 'watchdog': dict(WATCH),
                 'crashloop': safe(crashloop_info, None),
                 'model_info': safe(lambda: gguf_info((cfg_load() or {}).get('model_phone')), None) if os.path.exists(os.path.expanduser('~/llm/HEAD')) else None,
                 'links': links_view() if os.path.exists(os.path.expanduser('~/llm/HEAD')) and pc_node() else None}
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

PAGE = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Redmi Cluster</title>
<style>
:root{--bg:#0b0f14;--panel:#121821;--panel2:#18202b;--line:#232d3a;--text:#e6edf3;--muted:#8b98a8;--dim:#5d6b7c;
--accent:#4c9aff;--ok:#3fb950;--warn:#d29922;--bad:#f85149;--violet:#a371f7;--orange:#f0883e;--teal:#2bc4b0;
--shadow:0 1px 0 rgba(255,255,255,.03) inset,0 8px 24px rgba(0,0,0,.25);color-scheme:dark}
@media (prefers-color-scheme:light){:root:not([data-theme=dark]){--bg:#f4f6f9;--panel:#fff;--panel2:#f7f9fc;--line:#e3e8ef;--text:#17202b;--muted:#5b6778;--dim:#8d99a8;
--accent:#1f6feb;--shadow:0 1px 2px rgba(16,24,40,.06),0 4px 16px rgba(16,24,40,.05);color-scheme:light}}
:root[data-theme=light]{--bg:#f4f6f9;--panel:#fff;--panel2:#f7f9fc;--line:#e3e8ef;--text:#17202b;--muted:#5b6778;--dim:#8d99a8;
--accent:#1f6feb;--shadow:0 1px 2px rgba(16,24,40,.06),0 4px 16px rgba(16,24,40,.05);color-scheme:light}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:1440px;margin:0 auto;padding:16px}
.num{font-variant-numeric:tabular-nums}
header{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:16px}
.brand{display:flex;align-items:center;gap:10px;font-weight:700;font-size:18px;letter-spacing:-.01em}
.logo{width:30px;height:30px;border-radius:8px;background:linear-gradient(135deg,var(--accent),var(--violet));display:grid;place-items:center;color:#fff;font-size:15px}
.pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:600;background:var(--panel2);border:1px solid var(--line);color:var(--muted);white-space:nowrap}
.pill i{width:8px;height:8px;border-radius:50%;background:var(--dim)}
.pill.ok{color:var(--ok)}.pill.ok i{background:var(--ok);box-shadow:0 0 0 3px color-mix(in srgb,var(--ok) 25%,transparent)}
.pill.bad{color:var(--bad)}.pill.bad i{background:var(--bad)}
.pill.warn{color:var(--warn)}.pill.warn i{background:var(--warn)}
.spacer{flex:1}
.btn{display:inline-flex;align-items:center;gap:6px;background:var(--panel);border:1px solid var(--line);color:var(--text);border-radius:8px;padding:6px 12px;font:inherit;font-size:13px;font-weight:600;cursor:pointer;text-decoration:none}
.btn:hover{border-color:var(--accent)}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.danger:hover{border-color:var(--bad);color:var(--bad)}
.btn.sm{padding:3px 8px;font-size:12px;font-weight:500}
.btn:disabled{opacity:.5;cursor:default}
.muted{color:var(--muted)}.dim{color:var(--dim)}.small{font-size:12px}
.grid{display:grid;gap:12px}
.kpis{grid-template-columns:repeat(auto-fit,minmax(190px,1fr));margin-bottom:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px;box-shadow:var(--shadow);min-width:0}
.card h3{margin:0 0 10px;font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);display:flex;align-items:center;gap:8px}
.card h3 .spacer{flex:1}
.kpi .v{font-size:28px;font-weight:700;letter-spacing:-.02em;line-height:1.1}
.kpi .u{font-size:13px;color:var(--muted);font-weight:500;margin-left:3px}
.kpi .s{font-size:12px;color:var(--muted);margin-top:4px;min-height:17px}
.kpi svg{display:block;width:100%;height:30px;margin-top:6px}
.nodes{grid-template-columns:repeat(auto-fill,minmax(330px,1fr));margin-bottom:12px}
.node .top{display:flex;align-items:center;gap:8px;margin-bottom:12px}
.node .name{font-weight:700;font-size:15px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.badge{font-size:10px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;padding:2px 7px;border-radius:5px;background:var(--panel2);border:1px solid var(--line);color:var(--muted)}
.badge.head{color:var(--accent);border-color:color-mix(in srgb,var(--accent) 40%,var(--line))}
.badge.pc{color:var(--violet);border-color:color-mix(in srgb,var(--violet) 40%,var(--line))}
.dot{width:9px;height:9px;border-radius:50%;background:var(--bad);flex:none}.dot.on{background:var(--ok)}
.node.off{opacity:.55}
.metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:10px}
.m{background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:8px}
.m .l{font-size:11px;color:var(--muted)}.m .x{font-size:17px;font-weight:700;margin-top:1px}
.m .x small{font-size:11px;color:var(--muted);font-weight:500}
.bar{height:5px;background:var(--line);border-radius:3px;overflow:hidden;margin-top:6px}
.bar i{display:block;height:100%;background:var(--ok);border-radius:3px;transition:width .4s}
.bar i.warn{background:var(--warn)}.bar i.hot{background:var(--bad)}
.cores{display:flex;gap:3px;align-items:flex-end;height:28px;margin:4px 0 10px}
.cores div{flex:1;height:100%;background:var(--panel2);border:1px solid var(--line);border-radius:3px;position:relative;overflow:hidden}
.cores i{position:absolute;left:0;right:0;bottom:0;background:var(--accent);transition:height .4s}
.kv{display:grid;grid-template-columns:auto 1fr;gap:3px 12px;font-size:12px}
.kv span:nth-child(odd){color:var(--muted)}.kv span:nth-child(even){text-align:right;font-variant-numeric:tabular-nums;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.gpu{border:1px solid color-mix(in srgb,var(--violet) 35%,var(--line));background:color-mix(in srgb,var(--violet) 6%,var(--panel));border-radius:8px;padding:8px 10px;margin-bottom:10px}
.gpu .t{font-size:12px;font-weight:600;color:var(--violet);margin-bottom:6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.gpu .row{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;font-size:12px}
.gpu b{display:block;font-size:15px}
.actions{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px;padding-top:10px;border-top:1px solid var(--line)}
.charts-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:18px 0 10px}
.charts-head h2{margin:0;font-size:15px}
.seg{display:inline-flex;background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:2px}
.seg button{background:none;border:0;color:var(--muted);font:inherit;font-size:12px;font-weight:600;padding:4px 10px;border-radius:6px;cursor:pointer}
.seg button.on{background:var(--panel2);color:var(--text);box-shadow:0 0 0 1px var(--line)}
.charts{grid-template-columns:repeat(auto-fill,minmax(340px,1fr));margin-bottom:12px}
.chart{position:relative;height:150px}
.chart svg{display:block;width:100%;height:150px;overflow:visible}
.chart .cur{font-size:20px;font-weight:700;margin:-4px 0 6px}
.chart .cur small{font-size:12px;color:var(--muted);font-weight:500}
.legend{display:flex;gap:10px;font-size:11px;color:var(--muted)}.legend i{display:inline-block;width:10px;height:3px;border-radius:2px;margin-right:4px;vertical-align:middle}
.tip{position:absolute;pointer-events:none;background:var(--panel2);border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:12px;white-space:nowrap;box-shadow:var(--shadow);display:none;z-index:2}
.details{grid-template-columns:repeat(auto-fit,minmax(320px,1fr))}
table{width:100%;border-collapse:collapse;font-size:12px}
td,th{padding:4px 0;border-top:1px solid var(--line);text-align:left}
th{color:var(--muted);font-weight:500;border-top:0}
td.r,th.r{text-align:right;font-variant-numeric:tabular-nums}
code{font:11px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--panel2);border:1px solid var(--line);border-radius:6px;padding:6px 8px;display:block;word-break:break-all;color:var(--muted)}
.toast{position:fixed;right:16px;bottom:16px;max-width:420px;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 14px;box-shadow:var(--shadow);font-size:13px;display:none;z-index:20}
.modal{position:fixed;inset:0;background:rgba(0,0,0,.55);display:none;align-items:flex-start;justify-content:center;z-index:10;padding:30px 12px;overflow:auto}
.modal.open{display:flex}
.mbox{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px;max-width:560px;width:100%}
.mbox h3{margin:0 0 10px;font-size:16px}
.mbox h4{margin:14px 0 6px;font-size:12px;text-transform:uppercase;color:var(--muted);letter-spacing:.06em}
.mbox label{display:block;font-size:12px;color:var(--muted);margin:6px 0 2px}
.mbox input{width:100%;background:var(--bg);border:1px solid var(--line);border-radius:6px;color:var(--text);padding:7px 9px;font-size:14px}
.frow{display:flex;gap:8px}.frow>div{flex:1}
#installlog{background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px;font:11px/1.4 ui-monospace,monospace;max-height:180px;overflow:auto;white-space:pre-wrap;display:none;margin-top:10px}
#qrbox{background:#fff;border-radius:10px;padding:10px;display:table;margin:10px auto}#qrbox svg{display:block}
.empty{color:var(--dim);font-size:12px;padding:6px 0}
#roles{margin-bottom:12px}
.rgrid{display:grid;grid-template-columns:minmax(260px,1.1fr) minmax(240px,1fr) minmax(240px,1fr);gap:14px}
.choice{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.opt{border:1px solid var(--line);background:var(--panel2);border-radius:10px;padding:10px;cursor:pointer;text-align:left;color:var(--text);font:inherit}
.opt b{display:block;font-size:14px}.opt span{font-size:11px;color:var(--muted)}
.opt.on{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent) inset;background:color-mix(in srgb,var(--accent) 8%,var(--panel))}
.chk{display:flex;align-items:center;gap:8px;padding:7px 9px;border:1px solid var(--line);border-radius:8px;margin-bottom:6px;cursor:pointer;font-size:13px}
.chk input{accent-color:var(--accent);width:16px;height:16px}
.chk.dis{opacity:.4;pointer-events:none}
.fields{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.fields label{font-size:11px;color:var(--muted)}
.fields select{width:100%;background:var(--bg);border:1px solid var(--line);border-radius:6px;color:var(--text);padding:6px 4px;font:inherit;font-size:13px}
.fields input:disabled{opacity:.7}
.fields input{width:100%;background:var(--bg);border:1px solid var(--line);border-radius:6px;color:var(--text);padding:6px 8px;font:inherit;font-size:13px}
.presets{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}
.sub{font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:0 0 6px}
#swbox{margin-bottom:14px;border-color:color-mix(in srgb,var(--accent) 45%,var(--line))}
#swbox.ok{border-color:color-mix(in srgb,var(--ok) 45%,var(--line))}#swbox.bad{border-color:color-mix(in srgb,var(--bad) 55%,var(--line))}
.swsteps{display:grid;gap:6px;margin-top:8px}
.swstep{display:grid;grid-template-columns:22px 1fr auto;gap:8px;align-items:start;font-size:13px}
.swstep .ic{width:18px;height:18px;border-radius:50%;display:grid;place-items:center;font-size:11px;font-weight:700;background:var(--panel2);border:1px solid var(--line);color:var(--dim)}
.swstep.ok .ic{background:var(--ok);border-color:var(--ok);color:#fff}.swstep.fail .ic{background:var(--bad);border-color:var(--bad);color:#fff}
.swstep.run .ic{border:2px solid var(--accent);border-top-color:transparent;animation:spin .9s linear infinite}
.swstep.pending,.swstep.skip{color:var(--muted)}.swstep .d{color:var(--muted);font-size:12px;overflow-wrap:anywhere}
.swbar{height:4px;border-radius:2px;background:var(--panel2);overflow:hidden;margin-top:10px}.swbar i{display:block;height:100%;background:var(--accent);transition:width .4s}
@keyframes spin{to{transform:rotate(360deg)}}
.mp{display:grid;grid-template-columns:minmax(90px,auto) 1fr auto;gap:4px 10px;align-items:center;font-size:12px;margin-top:10px}
.mp .bar{margin:0}.mpw{margin-top:8px;padding:8px 10px;border-radius:8px;font-size:12px;background:color-mix(in srgb,var(--bad) 14%,transparent);color:var(--bad)}
.mpw.warn{background:color-mix(in srgb,var(--warn) 14%,transparent);color:var(--warn)}
.btn.nofit{border-color:color-mix(in srgb,var(--bad) 60%,var(--line))}
#rlog{font:11px/1.5 ui-monospace,monospace;color:var(--muted);white-space:pre-wrap;margin-top:8px;max-height:120px;overflow:auto}
@media (max-width:900px){.rgrid{grid-template-columns:1fr}}
@media (max-width:560px){.wrap{padding:12px}.kpis{grid-template-columns:repeat(2,1fr)}.kpis .card:last-child{grid-column:1/-1}.kpi .v{font-size:22px}.metrics{grid-template-columns:repeat(2,1fr)}.nodes,.charts,.details{grid-template-columns:1fr}.kpi .v{font-size:24px}.gpu .row{grid-template-columns:repeat(2,1fr)}}
</style><script src="/qr.js"></script></head><body><div class="wrap">

<header>
  <div class="brand"><div class="logo">⬡</div><span id="title">Redmi Cluster</span></div>
  <span class="pill" id="llmpill"><i></i><span>LLM …</span></span>
  <span class="pill" id="modelpill" style="display:none"></span>
  <span class="spacer"></span>
  <span class="muted small num" id="ts">подключение…</span>
  <a class="btn" id="backlink" style="display:none" href="#">⬅ Кластер</a>
  <a class="btn primary" id="chatlink" href="#">💬 Чат</a>
  <button class="btn" id="addbtn" onclick="openAdd()">＋ Устройство</button>
  <button class="btn" onclick="toggleTheme()" title="Светлая / тёмная тема">🌓</button>
</header>

<section class="card" id="swbox" style="display:none"></section>
<section class="grid kpis" id="kpis"></section>
<section class="grid nodes" id="nodes"></section>

<section class="card" id="roles" style="display:none">
  <h3>🎛 Роли кластера<span class="spacer"></span><span class="dim" id="wdog" style="text-transform:none;letter-spacing:0;font-weight:500"></span></h3>
  <div class="presets" id="presets"></div>
  <div class="rgrid">
    <div><div class="sub">Голова (llama-server, чат :8080)</div>
      <div class="choice">
        <button class="opt" data-h="phone" onclick="setHost('phone')"><b>📱 Телефон</b><span>Note 8 Pro, CPU</span></button>
        <button class="opt" data-h="pc" onclick="setHost('pc')"><b>💻 ПК</b><span>llama-server CUDA, RTX 3050</span></button>
      </div>
      <div class="sub" style="margin-top:12px">Параметры</div>
      <div class="fields">
        <div><label>-ngl слоёв</label><input id="f_ngl" inputmode="numeric"></div>
        <div><label>-ts доли</label><input id="f_ts" placeholder="13,7"></div>
        <div><label>-c контекст</label><input id="f_ctx" inputmode="numeric"></div>
        <div><label>-t потоки 📱</label><input id="f_threads" inputmode="numeric"></div>
        <div><label>KV-кэш</label><select id="f_kv"><option value="f16">f16 (полный)</option><option value="q8_0">q8_0 (½)</option><option value="q4_0">q4_0 (¼)</option></select></div>
        <div><label>flash attn</label><select id="f_fa"><option value="auto">auto</option><option value="on">on</option><option value="off">off</option></select></div>
        <div><label>-np слоты</label><input id="f_np" inputmode="numeric" placeholder="авто"></div>
        <div><label>на слот</label><input id="f_slot" disabled></div>
      </div>
      <div class="presets" style="margin:8px 0 0">
        <span class="muted small" style="align-self:center">контекст:</span>
        <button class="btn sm" onclick="setCtx(2048)">2k</button><button class="btn sm" onclick="setCtx(8192)">8k</button>
        <button class="btn sm" onclick="setCtx(16384)">16k</button><button class="btn sm" onclick="setCtx(32768)">32k</button>
      </div>
    </div>
    <div><div class="sub">Воркеры (RPC)</div>
      <label class="chk" id="c_pc_cuda"><input type="checkbox" id="f_pc_cuda"> 💻 ПК GPU — CUDA rpc-server</label>
      <label class="chk" id="c_pc_cpu"><input type="checkbox" id="f_pc_cpu"> 💻 ПК CPU — rpc-server</label>
      <label class="chk" id="c_phone_rpc"><input type="checkbox" id="f_phone_rpc"> 📱 Телефон — rpc-server :50100</label>
      <div class="fields" style="margin-top:8px" id="c_link"><div style="grid-column:1/-1"><label>связь с ПК</label><select id="f_link"><option value="auto">авто: USB, при обрыве Wi-Fi</option><option value="usb">только USB</option><option value="wifi">только Wi-Fi</option></select></div></div>
      <div class="dim small" id="rhint"></div>
    </div>
    <div><div class="sub">Будет запущено</div>
      <code id="rprev" style="white-space:pre-wrap"></code>
      <div id="memplan"></div>
      <div style="display:flex;gap:8px;align-items:center;margin-top:10px"><button class="btn primary" id="rapply" onclick="applyRoles()">Применить</button><span class="muted small" id="rdirty"></span></div>
      <div id="rlog"></div>
    </div>
  </div>
</section>

<div class="charts-head">
  <h2>История</h2>
  <div class="seg" id="nodesel"></div>
  <span class="spacer"></span>
  <div class="seg" id="winsel"><button data-w="300">5 мин</button><button data-w="900" class="on">15 мин</button><button data-w="3600">1 ч</button></div>
</div>
<section class="grid charts" id="charts"></section>

<section class="grid details">
  <div class="card" id="llmcard"><h3>🤖 LLM-сервер<span class="spacer"></span><span id="llmacts"></span></h3><div id="llm"></div></div>
  <div class="card" id="linkcard" style="display:none"><h3>🔌 Связь с ПК<span class="spacer"></span><span id="linkpill"></span></h3><div id="links"></div></div>
  <div class="card"><h3>📋 Процессы <span class="dim" id="procnode" style="text-transform:none;letter-spacing:0"></span></h3><div id="procs"></div></div>
  <div class="card"><h3>💾 Система <span class="dim" id="sysnode" style="text-transform:none;letter-spacing:0"></span></h3><div id="sys"></div></div>
</section>
</div>

<div class="toast" id="toast"></div>

<div class="modal" id="addmodal"><div class="mbox">
<h3>＋ Добавить устройство в кластер</h3>
<h4>Способ 1 — установка по SSH</h4>
<div class="muted small">На телефоне в Termux: <b>passwd</b> (задать пароль) и <b>sshd</b>. Телефон в той же Wi-Fi сети.</div>
<div class="frow"><div><label>IP телефона</label><input id="i_host" placeholder="192.168.8.xxx"></div>
<div style="max-width:90px"><label>SSH-порт</label><input id="i_port" value="8022"></div></div>
<div class="frow"><div><label>Пользователь</label><input id="i_user" placeholder="u0_a123 (whoami)"></div>
<div><label>Пароль SSH</label><input id="i_pass" type="password"></div></div>
<button class="btn primary" style="margin-top:12px" id="i_btn" onclick="doInstall()">Установить</button>
<pre id="installlog"></pre>
<h4>Способ 2 — одной командой на телефоне</h4>
<div class="muted small">Отсканируй QR → скопируй текст → вставь в Termux:</div>
<div id="qrbox"></div>
<code id="joincmd"></code>
<div style="display:flex;gap:8px;margin-top:12px"><button class="btn" onclick="copyCmd()">📋 Копировать</button><button class="btn" onclick="closeAdd()">Закрыть</button></div>
</div></div>

<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const fmt=(v,d=0)=>v==null||isNaN(v)?'—':(+v).toFixed(d);
const gb=mb=>mb==null?'—':(mb/1024).toFixed(1);
const lvl=(v,w,h)=>v==null||w==null?'':v>=h?'hot':v>=w?'warn':'';
const lvlLow=v=>v==null?'':v<=15?'hot':v<=30?'warn':'';
let D=null,SEL='self',WIN=900,themeOverride=null;
try{themeOverride=localStorage.getItem('theme');if(themeOverride)document.documentElement.dataset.theme=themeOverride;}catch(e){}
function toggleTheme(){const cur=document.documentElement.dataset.theme||(matchMedia('(prefers-color-scheme: light)').matches?'light':'dark');
const nx=cur==='dark'?'light':'dark';document.documentElement.dataset.theme=nx;try{localStorage.setItem('theme',nx)}catch(e){};render();}
try{const w=+localStorage.getItem('win');if(w)WIN=w;}catch(e){}
$('chatlink').href=location.protocol+'//'+location.hostname+':8080/';
const JOINCMD='pkg install -y curl;curl -s '+location.protocol+'//'+location.host+'/j|sh';
$('joincmd').textContent=JOINCMD;
function openAdd(){$('addmodal').classList.add('open');try{const q=qrcode(0,'M');q.addData(JOINCMD);q.make();$('qrbox').innerHTML=q.createSvgTag(7,2);}catch(e){$('qrbox').style.display='none';}}
function closeAdd(){$('addmodal').classList.remove('open');}
function copyCmd(){navigator.clipboard&&navigator.clipboard.writeText(JOINCMD);toast('Команда скопирована');}
function toast(t,ms=4000){const el=$('toast');el.innerHTML=t;el.style.display='block';clearTimeout(el._t);el._t=setTimeout(()=>el.style.display='none',ms);}
let pollTimer=null;
async function doInstall(){
const body={host:$('i_host').value.trim(),port:+$('i_port').value||22,user:$('i_user').value.trim(),password:$('i_pass').value};
if(!body.host||!body.user){toast('Укажи IP и пользователя');return;}
$('i_btn').disabled=true;$('installlog').style.display='block';$('installlog').textContent='запуск…';
const r=await (await fetch('/install',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();
if(!r.ok){$('installlog').textContent='Ошибка: '+r.error;$('i_btn').disabled=false;return;}
clearInterval(pollTimer);pollTimer=setInterval(async()=>{try{const s=await (await fetch('/install-status')).json();
$('installlog').textContent=s.log.join('\n');$('installlog').scrollTop=1e6;
if(s.state!=='running'){clearInterval(pollTimer);$('i_btn').disabled=false;$('installlog').textContent+='\n\n'+(s.state==='done'?'✅ Готово — нода появится в кластере':'❌ Ошибка — см. лог');}}catch(e){}},2000);}

/* ---------- actions ---------- */
let actTimer=null;
async function post(url,body){return (await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})).json();}
async function runAct(url,body,label){const r=await post(url,body);if(!r.ok){toast('❌ '+esc(r.error||'ошибка'));return;}
toast('⏳ '+esc(label)+'…',4000);tick();clearInterval(actTimer);actTimer=setInterval(async()=>{try{const s=await (await fetch('/node-action-status')).json();
if(s.state!=='running'){clearInterval(actTimer);toast((s.state==='done'?'✅ ':'❌ ')+esc(label)+'<div class="muted small">'+esc(s.log.slice(-2).join(' · '))+'</div>',8000);}}catch(e){}},2000);}
function nodeAct(h,a,name){const L={stop:'остановить RPC на ',start:'запустить RPC на ',promote:'сделать головой '};
if(a==='promote'&&!confirm('Сделать '+name+' головой кластера? Модель будет скопирована, текущая голова станет воркером.'))return;
runAct('/node-action',{host:h,action:a},L[a]+name);}
function removeNode(h,name){if(confirm('Убрать '+name+' из кластера?'))post('/node-action',{host:h,action:'remove'}).then(()=>toast('Нода убрана'));}
function headAct(a){if(confirm(a==='restart'?'Перезапустить llama-server? Модель загрузится заново (до пары минут).':'Остановить llama-server?'))runAct('/head-action',{action:a},'llama-server '+(a==='restart'?'перезапуск':'стоп'));}

/* ---------- charts ---------- */
function spark(arr,color,max){arr=(arr||[]).filter(v=>v!=null);if(arr.length<2)return '<svg></svg>';
const mx=max||Math.max(...arr,1),n=arr.length,W=200,H=30;
const p=arr.map((v,i)=>[(i*W/(n-1)).toFixed(1),(H-2-(H-4)*Math.min(v,mx)/mx).toFixed(1)]);
return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><path d="M0,${H} L${p.map(x=>x.join(',')).join(' L')} L${W},${H}Z" fill="${color}" opacity=".12"/><polyline points="${p.map(x=>x.join(',')).join(' ')}" fill="none" stroke="${color}" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>`;}
function niceMax(v){if(v<=0)return 1;const q=v/4,e=Math.pow(10,Math.floor(Math.log10(q))),f=q/e;return 4*(f<=1?1:f<=2?2:f<=2.5?2.5:f<=5?5:10)*e;}
function chart(el,o){/* o:{series:[{data,color,name}],labels,max,unit} */
const W=el.clientWidth||340,H=150,L=34,R=6,T=8,B=20,iw=W-L-R,ih=H-T-B;
const all=o.series.flatMap(s=>s.data.filter(v=>v!=null));
const mx=o.max||niceMax(Math.max(...all,o.minMax||1));
const n=Math.max(...o.series.map(s=>s.data.length),2);
const X=i=>L+i*iw/(n-1),Y=v=>T+ih-ih*Math.min(v,mx)/mx;
const grid=css('--line'),dim=css('--dim');
let g='';for(let k=0;k<=4;k++){const v=mx*k/4,y=Y(v);g+=`<line x1="${L}" x2="${W-R}" y1="${y}" y2="${y}" stroke="${grid}" stroke-width="1"/><text x="${L-6}" y="${y+3}" text-anchor="end" font-size="10" fill="${dim}">${v>=100?Math.round(v):+v.toFixed(v<1?2:v<10?1:0)}</text>`;}
const lb=o.labels||[];[0,Math.floor((n-1)/2),n-1].forEach((i,j)=>{if(lb[i])g+=`<text x="${X(i)}" y="${H-4}" text-anchor="${['start','middle','end'][j]}" font-size="10" fill="${dim}">${lb[i].slice(0,5)}</text>`;});
let p='';o.series.forEach(s=>{let d='',a='',first=null,last=null;s.data.forEach((v,i)=>{if(v==null)return;const pt=X(i).toFixed(1)+','+Y(v).toFixed(1);d+=(d?' L':'M')+pt;if(first==null)first=i;last=i;});
if(!d)return;if(o.series.length===1)a=`<path d="${d} L${X(last).toFixed(1)},${T+ih} L${X(first).toFixed(1)},${T+ih}Z" fill="${s.color}" opacity=".12"/>`;
p+=a+`<path d="${d}" fill="none" stroke="${s.color}" stroke-width="1.6" stroke-linejoin="round"/>`;});
el.innerHTML=`<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}">${g}${p}<line class="xh" y1="${T}" y2="${T+ih}" stroke="${dim}" stroke-dasharray="3 3" style="display:none"/></svg><div class="tip"></div>`;
const svg=el.querySelector('svg'),tip=el.querySelector('.tip'),xh=el.querySelector('.xh');
const move=e=>{const r=svg.getBoundingClientRect(),cx=(e.touches?e.touches[0].clientX:e.clientX)-r.left;
const i=Math.max(0,Math.min(n-1,Math.round((cx-L)/iw*(n-1))));xh.setAttribute('x1',X(i));xh.setAttribute('x2',X(i));xh.style.display='';
tip.innerHTML=`<span class="muted">${esc(lb[i]||'')}</span> `+o.series.map(s=>`<b style="color:${s.color}">${fmt(s.data[i],o.dec??1)}</b>`).join(' / ')+' '+esc(o.unit||'');
tip.style.display='block';tip.style.left=Math.min(Math.max(X(i)-tip.offsetWidth/2,0),W-tip.offsetWidth)+'px';tip.style.top='-6px';};
svg.addEventListener('mousemove',move);svg.addEventListener('touchmove',move,{passive:true});
svg.addEventListener('mouseleave',()=>{tip.style.display='none';xh.style.display='none';});}

/* ---------- model ---------- */
function selfNode(d){const h=d.hist||{},m=d.mem||{},b=d.bat||{},g=(d.net||{}).wlan0||{},s=d.self||{};
return {host:'self',name:s.name||'head',role:s.role||'head',kind:s.mode==='windows'?'pc':'phone',online:true,cpu:d.cpu,cores:d.cores||[],cores_kind:d.cores_kind,
tmax:(d.temps||[])[0]?.c,temps:d.temps||[],mem_used:m.used,mem_total:m.total,mem_pct:m.total?Math.round(100*m.used/m.total):null,swap_used:m.swap_used,swap_total:m.swap_total,
bat:b.pct,bat_status:b.status,bat_w:b.w,bat_temp:b.temp,bat_hint:b.hint,llama:(d.llama||{}).state,rpc:d.rpc,net:g,wifi_link:d.wifi_link,wifi:d.wifi,uptime_h:d.uptime_h,load:d.load||[],
gpu:d.gpu,disk:d.disk||{},procs:d.procs||[],enabled:d.enabled,freq:d.freq,
hist:{t:h.t||[],cpu:h.cpu||[],mem:h.mem||[],tmax:h.tmax||[],rx:h.rx||[],tx:h.tx||[],tg:h.tg||[]},step:3,url:'#'};}
function allNodes(d){const me=selfNode(d);const isHead=me.role==='head';return isHead?[me,...(d.nodes||[]).map(n=>({...n,step:5,kind:n.kind||(n.mode==='windows'?'pc':'phone')}))]:[me];}

/* ---------- cluster roles ---------- */
let RC=null,RDIRTY=false;
const PRESETS=[
 ['📱 + 💻 GPU + CPU',{llm_host:'phone',pc_cuda:true,pc_cpu:true,phone_rpc:false,ngl:'99',ts:'13,7'}],
 ['📱 + 💻 GPU',{llm_host:'phone',pc_cuda:true,pc_cpu:false,phone_rpc:false,ngl:'99',ts:''}],
 ['📱 один',{llm_host:'phone',pc_cuda:false,pc_cpu:false,phone_rpc:false,ngl:'0',ts:''}],
 ['💻 один (CUDA)',{llm_host:'pc',phone_rpc:false,ngl:'20',ts:''}],
 ['💻 + 📱',{llm_host:'pc',phone_rpc:true,ngl:'99',ts:'3,1'}]];
function rolesInit(c){if(RDIRTY||!c)return;RC={...c};
['ngl','ts','ctx','threads','kv','fa','np','link'].forEach(k=>$('f_'+k).value=RC[k]??'');if(!RC.link)$('f_link').value='auto';['pc_cuda','pc_cpu','phone_rpc'].forEach(k=>$('f_'+k).checked=!!RC[k]);rolesView();}
function rolesRead(){['ngl','ts','ctx','threads','kv','fa','np','link'].forEach(k=>RC[k]=$('f_'+k).value.trim());['pc_cuda','pc_cpu','phone_rpc'].forEach(k=>RC[k]=$('f_'+k).checked);}
function setCtx(v){$('f_ctx').value=v;if(v>8192&&$('f_kv').value==='f16')$('f_kv').value='q8_0';if(v>8192&&!$('f_np').value)$('f_np').value='1';RDIRTY=true;rolesView();}
function kvTxt(){const fa=RC.kv!=='f16'?'on':RC.fa;return (fa!=='auto'?' -fa '+fa:'')+(RC.kv!=='f16'?' -ctk '+RC.kv+' -ctv '+RC.kv:'')+(RC.np?' -np '+RC.np:'');}
function setHost(h){RC.llm_host=h;RDIRTY=true;rolesView();}
function preset(i){Object.assign(RC,PRESETS[i][1]);RDIRTY=true;['ngl','ts'].forEach(k=>$('f_'+k).value=RC[k]);['pc_cuda','pc_cpu','phone_rpc'].forEach(k=>{if(k in PRESETS[i][1])$('f_'+k).checked=!!RC[k]});rolesView();}
function rolesView(){if(!RC)return;const ph=RC.llm_host==='phone';
document.querySelectorAll('#roles .opt').forEach(b=>b.classList.toggle('on',b.dataset.h===RC.llm_host));
$('c_pc_cuda').classList.toggle('dis',!ph);$('c_pc_cpu').classList.toggle('dis',!ph);$('c_phone_rpc').classList.toggle('dis',ph);$('c_link').classList.toggle('dis',!ph);
rolesRead();
const LK={auto:'USB или Wi-Fi',usb:'USB',wifi:'Wi-Fi'}[RC.link||'auto'];
const eps=[RC.pc_cuda&&'ПК GPU ('+LK+')',RC.pc_cpu&&'ПК CPU ('+LK+')'].filter(Boolean);
const np=+RC.np||(RC.np===''?4:1);$('f_slot').value=RC.ctx?Math.floor(+RC.ctx/np).toLocaleString('ru')+(RC.np?'':' (np=4?)'):'';
if(RC.kv!=='f16')$('f_fa').value='on';
let pv;if(ph){pv='📱 llama-server -t '+RC.threads+' -c '+RC.ctx+' -ngl '+RC.ngl+kvTxt()+(RC.ts&&eps.length?' -ts '+RC.ts:'')+(eps.length?'\n   --rpc '+eps.join(', '):'\n   (без RPC, только телефон)');
pv+='\n💻 '+([RC.pc_cuda&&'rpc-cuda',RC.pc_cpu&&'rpc-cpu'].filter(Boolean).join(' + ')||'ничего');}
else{pv='💻 llama-server (CUDA) -c '+RC.ctx+' -ngl '+RC.ngl+kvTxt()+(RC.phone_rpc&&RC.ts?' -ts '+RC.ts:'')+(RC.phone_rpc?'\n   --rpc телефон:50100':'')+'\n📱 '+(RC.phone_rpc?'rpc-server :50100 -t '+RC.threads:'только монитор')+', чат :8080 → ПК';}
$('rprev').textContent=pv;
$('rhint').textContent=ph?'-ts делит слои между: '+[...(RC.pc_cuda?['ПК GPU']:[]),...(RC.pc_cpu?['ПК CPU']:[]),'телефон'].join(' : '):'-ts делит слои между: ПК GPU'+(RC.phone_rpc?' : телефон':'')+' · модель 4.7 ГБ, VRAM 4 ГБ — без телефона ставь -ngl ~20';
$('rdirty').textContent=RDIRTY?'есть несохранённые изменения':'';memRender();}
/* memory fit: weights share + KV cache + buffers per device vs what it has. Rough (±10%), but it
   catches configs that cannot load (7B on the phone alone hangs the phone). */
const KVB={f16:2,q8_0:34/32,q4_0:18/32};
function memPlan(c){const d=D||{},mi=d.model_info;if(!mi||!mi.n_layer)return null;
const nodes=allNodes(d),me=nodes[0],pc=nodes.find(n=>n.kind==='pc')||{},g=pc.gpu||{};
const n=mi.n_layer,ctx=+c.ctx||2048,kv=n*mi.kv_elems*ctx*(KVB[c.kv]||2)/2**20;
const mb=c.llm_host==='pc'&&(pc.roles||{}).model_mb||mi.mb,lay=mb*0.86,emb=mb*0.07;
const PH={name:'📱 телефон',budget:me.mem_total?me.mem_total-1900:null,buf:400},  /* Note 8: ~3.8 GB MemAvailable idle, LMK kills Termux near that */
GPU={name:'💻 ПК GPU (VRAM)',budget:g.mem_total?g.mem_total-150:null,buf:450+Math.round(0.006*ctx)},  /* CUDA context + compute buffer, calibrated on 32k: ~3.85 GB real */
PCR={name:'💻 ПК RAM',budget:pc.mem_total?Math.round(pc.mem_total*0.6):null,buf:300};
const ngl=Math.min(+c.ngl||0,n)/n,ts=(c.ts||'').split(',').map(Number).filter(x=>x>=0&&!isNaN(x));
const split=(devs,off)=>{let w=devs.map((x,i)=>ts.length?(ts[i]||0):(x.budget||1));const sw=w.reduce((a,b)=>a+b,0)||1;devs.forEach((x,i)=>x.share=off*w[i]/sw);};
let devs;
if(c.llm_host!=='pc'){const rpc=[c.pc_cuda&&GPU,c.pc_cpu&&PCR].filter(Boolean);const off=rpc.length?ngl:0;split(rpc,off);
PH.share=1-off;PH.extra=emb+(off>=1?0:emb);if(rpc.length&&off>=1)rpc[rpc.length-1].extra=emb;devs=[...rpc,PH];}
else{const gp=[GPU,...(c.phone_rpc?[PH]:[])];split(gp,ngl);PCR.share=1-ngl;PCR.extra=emb+(ngl>=1?0:emb);if(ngl>=1)GPU.extra=emb;devs=[...gp,PCR];}
return devs.map(x=>({name:x.name,share:x.share,need:Math.round(lay*x.share+kv*x.share+(x.extra||0)+x.buf),budget:x.budget})).filter(x=>x.share>0||x.extra);}
function memFit(p){if(!p)return null;let bad=p.filter(x=>x.budget&&x.need>x.budget),warn=p.filter(x=>x.budget&&x.need<=x.budget&&x.need>0.92*x.budget);return {bad,warn};}
function memRender(){const p=memPlan(RC),el=$('memplan');if(!el)return;
if(!p){el.innerHTML='';return;}const f=memFit(p);
let h='<div class="mp">'+p.map(x=>{const pct=x.budget?Math.min(100,100*x.need/x.budget):0,cls=!x.budget?'':x.need>x.budget?'hot':x.need>0.92*x.budget?'warn':'';
return `<span>${x.name}</span><div class="bar"><i class="${cls}" style="width:${pct}%"></i></div><span class="num">${gb(x.need)} / ${x.budget?gb(x.budget):'?'} ГБ</span>`;}).join('')+'</div>';
if(f.bad.length)h+=`<div class="mpw">⚠ Не влезет в память: ${f.bad.map(x=>x.name+' — нужно ~'+gb(x.need)+' ГБ, есть ~'+gb(x.budget)+' ГБ').join('; ')}. Модель не загрузится, телефон может зависнуть. Уменьши контекст, включи q8_0/q4_0 KV или раздели слои на ПК.</div>`;
else if(f.warn.length)h+=`<div class="mpw warn">Впритык: ${f.warn.map(x=>x.name).join(', ')} — запас меньше 8%.</div>`;
h+=`<div class="dim small" style="margin-top:4px">оценка: веса ${esc((D.model_info||{}).name||'')} по доле слоёв + KV-кэш + буферы</div>`;
el.innerHTML=h;
document.querySelectorAll('#presets button').forEach((b,i)=>{const pf=memFit(memPlan({...RC,...PRESETS[i][1]}));const no=pf&&pf.bad.length;b.classList.toggle('nofit',!!no);
b.title=no?'Не влезет в память: '+pf.bad.map(x=>x.name).join(', '):'';b.textContent=PRESETS[i][0]+(no?' ⚠':'');});}
async function applyRoles(){rolesRead();const mf=memFit(memPlan(RC));
if(mf&&mf.bad.length){if(!confirm('⚠ Эта конфигурация НЕ влезет в память:\n'+mf.bad.map(x=>x.name+': нужно ~'+gb(x.need)+' ГБ, есть ~'+gb(x.budget)+' ГБ').join('\n')+'\n\nМодель не загрузится, телефон может зависнуть. Всё равно применить?'))return;}
else if(!confirm('Применить роли? llama-server перезапустится, модель загрузится заново (1–3 мин).'))return;
$('rapply').disabled=true;$('rlog').textContent='…';
const r=await post('/cluster-config',RC);if(!r.ok){$('rlog').textContent='❌ '+(r.error||'ошибка');$('rapply').disabled=false;return;}
tick();scrollTo({top:0,behavior:'smooth'});
clearInterval(actTimer);actTimer=setInterval(async()=>{try{const s=await (await fetch('/node-action-status')).json();$('rlog').textContent=s.log.join('\n');
if(s.state!=='running'){clearInterval(actTimer);$('rapply').disabled=false;RDIRTY=false;$('rlog').textContent+='\n'+(s.state==='done'?'✅ готово':'❌ ошибка');rolesView();}}catch(e){}},1500);}
document.addEventListener('input',e=>{if(e.target.closest&&e.target.closest('#roles')){RDIRTY=true;rolesView();}});

/* ---------- render ---------- */
function kpi(label,val,unit,sub,sp){return `<div class="card kpi"><h3>${label}</h3><div class="v num">${val}<span class="u">${unit||''}</span></div><div class="s">${sub||''}</div>${sp||''}</div>`;}
function metric(label,val,unit,pct,w,h,cls){return `<div class="m"><div class="l">${label}</div><div class="x num">${val}<small> ${unit||''}</small></div>${pct!=null?`<div class="bar"><i class="${cls??lvl(pct,w,h)}" style="width:${Math.max(0,Math.min(100,pct))}%"></i></div>`:''}</div>`;}
function wifiText(n){const w=n.wifi||{};const pct=w.pct??(n.wifi_link!=null?Math.round(100*n.wifi_link/70):null);
if(w.rssi==null&&pct==null)return '—';
const q=w.rssi!=null?(w.rssi>=-55?'отличный':w.rssi>=-67?'хороший':w.rssi>=-75?'средний':'слабый'):(pct>=80?'отличный':pct>=60?'хороший':pct>=40?'средний':'слабый');
return [w.rssi!=null?w.rssi+' dBm':pct+' %',q,w.speed?w.speed+' Мбит/с':null,w.band||null].filter(Boolean).join(' · ');}
function nodeCard(n,isHead){
const role=n.kind==='pc'?'pc':n.role;const on=n.online;
let h=`<div class="card node ${on&&n.enabled!==false?'':'off'}"><div class="top"><span class="dot ${on?'on':''}"></span><span class="name" title="${esc(n.name)}">${esc(n.name)}</span><span class="badge ${role}">${role==='pc'?'ПК':role==='head'?'голова':'воркер'}</span><span class="spacer"></span>`;
h+=on?`<span class="pill ${n.rpc==='up'?'ok':''}" title="RPC">${n.role==='head'?(n.llama==='up'?'LLM ✓':'LLM ✗'):'RPC '+(n.rpc==='up'?'✓'+(n.rpc_count>1?' ×'+n.rpc_count:''):'—')}</span>`:'<span class="pill bad"><i></i>offline</span>';
h+='</div>';
if(!on)return h+'<div class="empty">нет связи с нодой</div></div>';
h+='<div class="metrics">'+metric('CPU',fmt(n.cpu,0),'%',n.cpu,70,90)+metric('RAM',gb(n.mem_used),'/ '+gb(n.mem_total)+' ГБ',n.mem_pct,75,90)
+metric('Темп.',fmt(n.tmax,0),'°C',n.tmax==null?null:n.tmax,55,70)+metric(n.bat!=null?'Батарея':'Сеть',n.bat!=null?fmt(n.bat):fmt((n.net||{}).rx_kbs,0),n.bat!=null?'%':'КБ/с',n.bat,null,null,lvlLow(n.bat))+'</div>';
if((n.cores||[]).length)h+=`<div class="cores" title="${n.cores_kind==='freq'?'частота ядер':'загрузка ядер'}">${n.cores.map(v=>`<div><i style="height:${Math.max(2,Math.min(100,v))}%"></i></div>`).join('')}</div>`;
const g=n.gpu;if(g)h+=`<div class="gpu"><div class="t">🎮 ${esc(g.name||'GPU')}</div><div class="row num"><div><span class="muted">загрузка</span><b>${fmt(g.util)}%</b></div><div><span class="muted">VRAM</span><b>${gb(g.mem_used)}/${gb(g.mem_total)}</b></div><div><span class="muted">темп.</span><b>${fmt(g.temp)}°</b></div><div><span class="muted">мощн.</span><b>${g.w!=null?fmt(g.w,0)+' Вт':'—'}</b></div></div><div class="bar"><i style="width:${g.mem_total?100*g.mem_used/g.mem_total:0}%;background:var(--violet)"></i></div></div>`;
const net=n.net||{};
h+=`<div class="kv"><span>Сеть ↓/↑</span><span>${fmt(net.rx_kbs,1)} / ${fmt(net.tx_kbs,1)} КБ/с</span><span>Wi-Fi сигнал</span><span title="уровень приёма Wi-Fi">${wifiText(n)}</span>`
+(n.bat!=null?`<span>Батарея</span><span>${esc(n.bat_status||'')}${n.bat_w!=null?' · '+fmt(n.bat_w,1)+' Вт':''}</span>`:'')
+((n.load||[]).length?`<span>Load</span><span>${n.load.join(' ')}</span>`:'')+`<span>Uptime</span><span>${n.uptime_h!=null?(n.uptime_h>=48?fmt(n.uptime_h/24,1)+' дн':fmt(n.uptime_h,1)+' ч'):'—'}</span></div>`;
if(isHead&&n.role!=='head'&&n.kind!=='pc'&&n.host!=='self'){const a=n.rpc==='up'?'stop':'start';
h+=`<div class="actions"><button class="btn sm" onclick="nodeAct('${esc(n.host)}','${a}','${esc(n.name)}')">${a==='stop'?'⏸ Остановить RPC':'▶ Запустить RPC'}</button><button class="btn sm" onclick="nodeAct('${esc(n.host)}','promote','${esc(n.name)}')">👑 Сделать головой</button><button class="btn sm danger" onclick="removeNode('${esc(n.host)}','${esc(n.name)}')">🗑</button></div>`;}
return h+'</div>';}

function render(){const d=D;if(!d)return;
const wrap=document.querySelector('.wrap');wrap.style.minHeight=wrap.offsetHeight+'px';   /* no height dip -> no scroll jump */
try{render2(d);}finally{requestAnimationFrame(()=>{wrap.style.minHeight='';});}}
const LINKOF=p=>p===50120||p===50121?'USB':p===50110||p===50111?'Wi-Fi':'';
const PAIR=p=>({50120:'cuda',50111:'cuda',50121:'cpu',50110:'cpu'})[p]||p;
function linksRender(d){const L=d.links;$('linkcard').style.display=L?'':'none';if(!L)return;
const a=L.active,pc=(allNodes(d).find(n=>n.kind==='pc')||{}),pl=pc.links||{};
const cur=a&&a.link==='usb'?'USB':a&&a.link==='wifi'?'Wi-Fi':a&&a.link==='mixed'?'USB + Wi-Fi':null;
$('linkpill').innerHTML=cur?`<span class="pill ${a.link==='usb'?'ok':'warn'}"><i></i>RPC по ${cur}</span>`:(d.cluster&&d.cluster.llm_host==='pc'?'<span class="pill">голова — ПК</span>':'');
const row=(k,name,how)=>{const x=L[k]||{};const st=x.up==null?['','…']:x.up?['ok','работает']:['bad','нет связи'];
return `<tr><td><b>${name}</b><div class="dim small">${how}</div></td><td class="r"><span class="pill ${st[0]}"><i></i>${st[1]}</span>${x.since?'<div class="dim small">с '+esc(x.since)+'</div>':''}</td><td class="r num">${x.rtt!=null?fmt(x.rtt,0)+' мс':'—'}<div class="dim small">${x.avg!=null?'~'+fmt(x.avg,0)+' за мин':''}</div></td></tr>`;};
let h=`<table><tr><th>канал</th><th class="r">состояние</th><th class="r" style="padding-left:12px">пинг</th></tr>`+row('usb','🔌 USB','adb reverse · RPC :50120/:50121')+row('wifi','📶 Wi-Fi','ssh-туннели · RPC :50111/:50110')+'</table>';
const mode={auto:'авто: USB, при обрыве Wi-Fi',usb:'только USB',wifi:'только Wi-Fi'}[(a&&a.mode)||(d.cluster||{}).link||'auto'];
const kv=[['Режим',mode]];
if(a)kv.push(['Сейчас llama-server',(cur||'без ПК')+(a.at?' · запущен '+a.at:'')+(a.why==='auto:cold'?' · холодный кэш → Wi-Fi':a.why==='auto:usb-down'?' · USB не отвечал':'')]);
if(a&&a.key)kv.push(['Кэш весов на ПК',(L.warm?'тёплый — перезапуск пойдёт по USB':'холодный — первая загрузка по Wi-Fi')+(pl.rpc_cache_mb!=null?' · '+gb(pl.rpc_cache_mb)+' ГБ':'')]);
if(pl.adb!=null)kv.push(['ПК: USB-телефон',pl.adb==='device'?'подключён'+(pl.reverse&&pl.reverse.length?' · reverse '+pl.reverse.join(', '):''):esc(pl.adb||'нет')]);
if(pl.tunnels)kv.push(['ПК: ssh-туннели',pl.tunnels.length?pl.tunnels.join(', '):'нет']);
h+='<div class="kv" style="margin-top:10px">'+kv.map(r=>`<span>${r[0]}</span><span title="${esc(r[1])}">${r[1]}</span>`).join('')+'</div>';
if(a&&a.link==='wifi'&&(L.usb||{}).up&&a.mode==='auto'&&L.warm)h+=`<div class="small" style="margin-top:8px;color:var(--warn)">USB доступен — монитор сам вернётся на него, когда USB простоит 2 мин и модель 2 мин без запросов. <button class="btn sm" onclick="headAct('restart')">↻ На USB сейчас</button></div>`;
if(L.event)h+=`<div class="small" style="margin-top:6px;color:var(--warn)">${esc(L.event)}</div>`;
h+=`<div class="chart" id="linkch" style="margin-top:10px"></div><div class="dim small legend"><span><i style="background:${css('--ok')}"></i>USB</span><span><i style="background:${css('--accent')}"></i>Wi-Fi</span> пинг агента ПК, последние 10 мин</div>`;
$('links').innerHTML=h;const n=Math.max((L.usb.hist||[]).length,(L.wifi.hist||[]).length);
chart($('linkch'),{series:[{data:L.usb.hist||[],color:css('--ok'),name:'USB'},{data:L.wifi.hist||[],color:css('--accent'),name:'Wi-Fi'}],labels:Array.from({length:n},(_,i)=>'−'+((n-1-i)*5)+' с'),minMax:20,unit:'мс'});}
const SWIC={ok:'✓',fail:'✕',skip:'–',pending:'',run:''};let SWHIDE=null;
function mmss(s){return s==null?'':Math.floor(s/60)+':'+String(s%60).padStart(2,'0');}
function swRender(d){const w=d.switch||{},box=$('swbox'),cl=d.crashloop;
if(cl&&w.state!=='running'){box.style.display='';box.className='card bad';
box.innerHTML=`<h3 style="text-transform:none;letter-spacing:0;font-size:14px">🛑 Модель не запускается — автозапуск остановлен<span class="spacer"></span><span class="muted num">${esc(cl.at)}</span></h3>
<div class="small">llama-server ${cl.starts} раза подряд погиб при загрузке (Android убивал Termux — почти наверняка не хватает памяти телефона). Чтобы телефон не зависал в цикле, модель больше не запускается сама.</div>
<div class="small muted" style="margin-top:6px">Сейчас: ${esc(cl.cfg)}</div>
<div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">${cl.good?`<button class="btn primary sm" onclick="rollback()">↩ Вернуть рабочую конфигурацию</button><span class="muted small">${esc(cl.good)}</span>`:''}<button class="btn sm" onclick="headAct('restart')">↻ Попробовать снова</button></div>`;
$('rapply').disabled=false;return;}
const show=w.state==='running'||((w.state==='done'||w.state==='failed')&&w.ended&&SWHIDE!==w.started&&Date.now()/1000-w.ended<120);
box.style.display=show?'':'none';if(!show)return;
const st=w.steps||[],done=st.filter(x=>x.state==='ok'||x.state==='skip').length,run=w.state==='running';
box.className='card '+(run?'':w.state==='done'?'ok':'bad');
const head=run?'⏳ '+esc(w.title)+' — идёт':w.state==='done'?'✅ '+esc(w.title)+' — готово':'❌ '+esc(w.title)+' — не удалось';
let h=`<h3 style="text-transform:none;letter-spacing:0;font-size:14px">${head}<span class="spacer"></span><span class="num muted">${mmss(w.sec)}</span>${run?'':`<button class="btn sm" style="margin-left:8px" onclick="SWHIDE=${w.started};$('swbox').style.display='none'">✕</button>`}</h3>`;
h+='<div class="swsteps">'+st.map(x=>`<div class="swstep ${x.state}"><span class="ic">${SWIC[x.state]||''}</span><div>${esc(x.label)}${x.detail?`<div class="d">${esc(x.detail)}</div>`:''}</div><span class="num muted small">${x.sec!=null&&x.state!=='skip'?mmss(x.sec):''}</span></div>`).join('')+'</div>';
if(run)h+=`<div class="swbar"><i style="width:${Math.round(100*(done+0.5)/Math.max(st.length,1))}%"></i></div><div class="dim small" style="margin-top:6px">Чат вернётся, когда модель загрузится и ответит на проверочный запрос. Страницу можно закрыть — процесс идёт на телефоне.</div>`;
if(!run&&w.state==='failed'&&w.rollback)h+=`<div style="margin-top:10px;display:flex;gap:8px;align-items:center;flex-wrap:wrap"><button class="btn primary sm" onclick="rollback()">↩ Вернуть рабочую конфигурацию</button><span class="muted small">${esc(w.rollback)}</span></div>`;
box.innerHTML=h;if(run!==window._swRun){window._swRun=run;clearInterval(window._swT);if(run)window._swT=setInterval(tick,1500);}
$('rapply').disabled=run;}
async function rollback(){if(!confirm('Вернуть последнюю рабочую конфигурацию? Модель загрузится заново.'))return;
const r=await post('/cluster-config',{rollback:true});if(!r.ok){toast('❌ '+esc(r.error||'ошибка'));return;}RDIRTY=false;tick();}
function render2(d){swRender(d);
const nodes=allNodes(d),me=nodes[0],isHead=me.role==='head',ll=d.llama||{},mm=ll.m||{},h=d.hist||{},srv=d.server||{};
$('ts').textContent='обновлено '+d.ts;
document.title=(ll.state==='up'?'● ':'○ ')+'Redmi Cluster';
const lp=$('llmpill');lp.className='pill '+(ll.state==='up'?'ok':ll.state==='loading'?'warn':'bad');lp.querySelector('span').textContent=ll.state==='up'?(ll.slots_busy?'LLM генерирует':'LLM готов'):ll.state==='loading'?'LLM загружается…':'LLM не работает';
const model=ll.model||srv.model;if(model){$('modelpill').style.display='';$('modelpill').textContent=model.replace(/\.gguf$/,'');}
if(!isHead){$('addbtn').style.display='none';let url=d.head_url;if(url){$('backlink').style.display='';$('backlink').href=url.replace(/\/$/,'')+'/';}if(ll.state!=='up')$('chatlink').style.display='none';}
/* KPIs */
const tg=(h.tg||[]).filter(v=>v>0);const tgNow=(h.tg||[]).slice(-1)[0]||0;
const avg=mm.tokens_predicted_seconds_total>0?mm.tokens_predicted_total/mm.tokens_predicted_seconds_total:null;
const pp=mm.prompt_seconds_total>0?mm.prompt_tokens_total/mm.prompt_seconds_total:null;
const on=nodes.filter(n=>n.online);
const ramU=on.reduce((a,n)=>a+(n.mem_used||0),0),ramT=on.reduce((a,n)=>a+(n.mem_total||0),0);
const vU=on.reduce((a,n)=>a+((n.gpu||{}).mem_used||0),0),vT=on.reduce((a,n)=>a+((n.gpu||{}).mem_total||0),0);
let k='';
k+=kpi('⚡ Генерация',tgNow?fmt(tgNow,1):(avg?fmt(avg,1):'—'),'т/с',tgNow?'сейчас':'средняя за всё время',spark((h.tg||[]).slice(-200),css('--ok')));
k+=kpi('📥 Промпт',pp?fmt(pp,1):'—','т/с',mm.prompt_tokens_total!=null?Math.round(mm.prompt_tokens_total).toLocaleString('ru')+' токенов всего':'');
k+=kpi('🧮 Сгенерировано',mm.tokens_predicted_total!=null?Math.round(mm.tokens_predicted_total).toLocaleString('ru'):'—','',ll.slots_total!=null?'слоты: '+(ll.slots_busy||0)+' / '+ll.slots_total+(mm.requests_deferred?' · в очереди '+mm.requests_deferred:''):'');
k+=kpi('🖧 Ноды',on.length+'<span class="u">/ '+nodes.length+'</span>','',nodes.map(n=>`<span style="color:var(${n.online?'--ok':'--bad'})">●</span> ${esc(n.name).slice(0,14)}`).join(' &nbsp;'));
k+=kpi('🧠 Память кластера',gb(ramU),'/ '+gb(ramT)+' ГБ',vT?'VRAM '+gb(vU)+' / '+gb(vT)+' ГБ':'',`<div class="bar"><i class="${lvl(100*ramU/(ramT||1),75,90)}" style="width:${100*ramU/(ramT||1)}%"></i></div>`);
$('kpis').innerHTML=k;
if(d.cluster&&isHead){$('roles').style.display='';if(!$('presets').innerHTML)$('presets').innerHTML=PRESETS.map((p,i)=>`<button class="btn sm" onclick="preset(${i})">${p[0]}</button>`).join('');rolesInit(d.cluster);
const w=d.watchdog||{};$('wdog').textContent=w.last?'сторож: '+(w.state==='ok'?'✓ отвечает':w.state==='restarted'?'↻ перезапустил':'✗ не отвечает')+' · '+w.last:'';}
$('nodes').innerHTML=nodes.map(n=>nodeCard(n,isHead)).join('');
/* chart node selector */
if(!nodes.find(n=>n.host===SEL))SEL='self';
$('nodesel').innerHTML=nodes.map(n=>`<button class="${n.host===SEL?'on':''}" onclick="SEL='${esc(n.host)}';render()">${esc(n.name).slice(0,16)}</button>`).join('');
const sn=nodes.find(n=>n.host===SEL)||me;const hs=sn.hist||{};const cnt=Math.max(2,Math.round(WIN/(sn.step||3)));
const sl=a=>(a||[]).slice(-cnt);const lbl=sl(hs.t);
const C=[];
if(sn.host==='self'&&sn.role==='head')C.push({t:'⚡ Скорость генерации',u:'т/с',s:[{data:sl(hs.tg),color:css('--ok'),name:'т/с'}],cur:fmt(tgNow,1)});
C.push({t:'⚙ CPU',u:'%',max:100,s:[{data:sl(hs.cpu),color:css('--accent'),name:'CPU'}],cur:fmt(sn.cpu,0)});
C.push({t:'🧠 RAM',u:'%',max:100,s:[{data:sl(hs.mem),color:css('--violet'),name:'RAM'}],cur:fmt(sn.mem_pct,0)});
if(sn.gpu||(hs.gpu||[]).some(v=>v!=null))C.push({t:'🎮 GPU',u:'%',max:100,s:[{data:sl(hs.gpu),color:css('--violet'),name:'GPU'}],cur:fmt((sn.gpu||{}).util,0)});
C.push({t:'🌡 Температура',u:'°C',minMax:50,s:[{data:sl(hs.tmax).map(v=>v||null),color:css('--orange'),name:'max'}].concat((hs.gtemp||[]).some(v=>v!=null)?[{data:sl(hs.gtemp),color:css('--violet'),name:'GPU'}]:[]),cur:fmt(sn.tmax,0)});
C.push({t:'📶 Сеть',u:'КБ/с',legend:[['↓ приём',css('--accent')],['↑ отдача',css('--orange')]],s:[{data:sl(hs.rx),color:css('--accent')},{data:sl(hs.tx),color:css('--orange')}],cur:fmt((sn.net||{}).rx_kbs,1)+' / '+fmt((sn.net||{}).tx_kbs,1)});
$('charts').innerHTML=C.map((c,i)=>`<div class="card"><h3>${c.t}<span class="spacer"></span>${c.legend?'<span class="legend">'+c.legend.map(l=>`<span><i style="background:${l[1]}"></i>${l[0]}</span>`).join('')+'</span>':''}</h3><div class="cur num">${c.cur}<small> ${c.u}</small></div><div class="chart" id="ch${i}"></div></div>`).join('');
C.forEach((c,i)=>chart($('ch'+i),{series:c.s,labels:lbl,max:c.max,minMax:c.minMax,unit:c.u}));
/* LLM details */
let l='';
if(ll.state==='up'){l+=`<div class="kv">`+[['Модель',esc(model||'—')],['Контекст',(srv.ctx?(+srv.ctx).toLocaleString('ru')+' всего · ':'')+(ll.n_ctx!=null?(+ll.n_ctx).toLocaleString('ru')+' на слот':'—')],['KV-кэш / flash attn',(srv.kv||'f16')+' / '+(srv.fa||'auto')],['Слоты',(ll.slots_busy||0)+' / '+(ll.slots_total??'?')],
['Средняя генерация',avg?fmt(avg,2)+' т/с':'—'],['Обработка промпта',pp?fmt(pp,1)+' т/с':'—'],['Запросов в работе',mm.requests_processing??'—'],['Сборка',esc(ll.build||'—')]].map(r=>`<span>${r[0]}</span><span>${r[1]}</span>`).join('')+'</div>';}
else l+=ll.state==='loading'?'<div class="empty">⏳ модель загружается…</div>':'<div class="empty">llama-server не отвечает на :8080</div>';
if(d.server){l+=`<div style="margin-top:12px" class="kv">`+[['Запуск',srv.mode==='termux'?'Termux (start-head.sh)':'systemd'],['-ngl / -ts',(srv.ngl??'—')+' / '+(srv.ts??'—')],['Потоки / ctx',(srv.threads??'—')+' / '+(srv.ctx??'—')]].map(r=>`<span>${r[0]}</span><span>${esc(r[1])}</span>`).join('')+'</div>';
const act=(d.links||{}).active;const reps=act&&act.eps&&act.eps.length&&srv.mode!=='pc'?srv.rpc.map(e=>{const p=+e.split(':')[1];const a=act.eps.find(x=>LINKOF(+x.split(':')[1])&&PAIR(+x.split(':')[1])===PAIR(p));return a||e;}):(srv.rpc||[]);
l+=`<table style="margin-top:10px"><tr><th>RPC-устройство</th><th class="r">статус</th></tr>`+(reps.length?reps.map(e=>{const lk=LINKOF(+e.split(':')[1]);const nn=(d.nodes||[]).find(n=>e.startsWith(n.host+':')||(n.kind==='pc'&&e.startsWith('127.0.0.1')));
return `<tr><td class="num">${esc(e)}${lk?' <span class="pill" style="padding:1px 7px;font-size:11px">'+lk+'</span>':''}${nn?' <span class="dim">· '+esc(nn.name)+'</span>':''}</td><td class="r" style="color:var(${nn?(nn.online&&nn.rpc==='up'?'--ok':'--bad'):'--muted'})">${nn?(nn.online&&nn.rpc==='up'?'✓':'✗'):'?'}</td></tr>`;}).join(''):'<tr><td colspan="2" class="dim">только голова (без --rpc)</td></tr>')+'</table>';
l+=`<details id="argsbox" ${window._argsOpen?'open':''} ontoggle="window._argsOpen=this.open" style="margin-top:10px"><summary class="muted small" style="cursor:pointer">аргументы llama-server</summary><code style="margin-top:6px">${esc(srv.args||'')}</code></details>`;
$('llmacts').innerHTML=`<button class="btn sm" onclick="headAct('restart')">↻ Перезапуск</button>`;}
$('llm').innerHTML=l;
linksRender(d);
/* procs + system of selected node */
$('procnode').textContent='· '+sn.name;$('sysnode').textContent='· '+sn.name;
const pr=sn.procs||[];$('procs').innerHTML=pr.length?'<table><tr><th>процесс</th><th class="r">RAM</th></tr>'+pr.map(p=>`<tr><td>${esc(p.name)}</td><td class="r">${p.mb>=1024?gb(p.mb)+' ГБ':p.mb+' МБ'}</td></tr>`).join('')+'</table>':'<div class="empty">нет данных</div>';
let sy='';for(const[kk,v]of Object.entries(sn.disk||{})){const u=Math.round(100*(1-v.free_mb/v.total_mb));
sy+=`<div class="kv"><span>${kk==='root'?'Система':'Данные'}</span><span>${gb(v.free_mb)} ГБ свободно из ${gb(v.total_mb)}</span></div><div class="bar" style="margin-bottom:10px"><i class="${lvl(u,70,85)}" style="width:${u}%"></i></div>`;}
sy+='<div class="kv">'+[['Swap',sn.swap_total?sn.swap_used+' / '+sn.swap_total+' МБ':'—'],['Частоты',(sn.freq||[]).some(x=>x)?sn.freq.map(x=>x??'?').join(' / ')+' МГц':'—'],
['Датчики',(sn.temps||[]).slice(0,4).map(t=>esc(t.zone)+' '+fmt(t.c,0)+'°').join(', ')||'—']].map(r=>`<span>${r[0]}</span><span title="${esc(r[1])}">${r[1]}</span>`).join('')+'</div>';
if(sn.bat_hint)sy+=`<div class="dim small" style="margin-top:8px">${esc(sn.bat_hint)}</div>`;
$('sys').innerHTML=sy;}

document.querySelectorAll('#winsel button').forEach(b=>{b.classList.toggle('on',+b.dataset.w===WIN);b.onclick=()=>{WIN=+b.dataset.w;try{localStorage.setItem('win',WIN)}catch(e){}
document.querySelectorAll('#winsel button').forEach(x=>x.classList.toggle('on',x===b));render();};});
let fails=0;
async function tick(){try{D=await (await fetch('/api',{cache:'no-store'})).json();fails=0;render();}catch(e){if(++fails>1)$('ts').textContent='нет связи…';}}
addEventListener('resize',()=>{clearTimeout(window._rz);window._rz=setTimeout(render,150);});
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
            sw = sw_view()                      # takes _lock itself
            with _lock:
                body = json.dumps({**LAST, 'hist': HIST, 'nodes': NODES, 'switch': sw}).encode()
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
        elif p == '/cluster-config':
            err = start_apply(d)
            self._send(json.dumps({'ok': not err, **({'error': err} if err else {})}), 'application/json')
        elif p == '/head-action':
            action = d.get('action')
            if action not in ('restart', 'stop'):
                self._send(json.dumps({'ok': False, 'error': 'bad action'}), 'application/json')
                return
            with _lock:
                if NODE_ACTION['state'] == 'running':
                    self._send(json.dumps({'ok': False, 'error': 'busy'}), 'application/json')
                    return
                NODE_ACTION.update(state='running', log=[], action='llama-' + action, host='head', rc=None)
            def work():
                c = safe(cfg_load, {}) or {}
                sw_begin('Перезапуск llama-server' if action == 'restart' else 'Остановка llama-server',
                         ['start', 'load', 'check'] if action == 'restart' else ['stop'])
                k = 'start' if action == 'restart' else 'stop'; sw_step(k, 'run'); t0 = time.time()
                if c.get('llm_host') == 'pc':          # llama-server lives on the PC
                    try:
                        st = (pc_call('/api', timeout=10).get('roles') or {})
                        r = pc_call('/roles', {'llm': action == 'restart', 'restart': True, 'llm_args': st.get('llm_args')})
                        ok, err = bool(r.get('ok')), r.get('error', '')
                    except Exception as e: ok, err = False, str(e)
                else:
                    ok, err = head_server(action)
                sw_step(k, 'ok' if ok else 'fail', (link_detail(t0) if ok and action == 'restart' and c.get('llm_host') != 'pc' else err))
                if ok and action == 'restart': ok = wait_ready(c.get('llm_host') != 'pc'); err = 'модель не готова'
                sw_end(ok)
                with _lock:
                    NODE_ACTION['log'].append(f'llama-server {action}: ' + ('ok' if ok else err))
                    NODE_ACTION.update(state='done' if ok else 'failed', rc=0 if ok else 1)
            threading.Thread(target=work, daemon=True).start()
            self._send(json.dumps({'ok': True}), 'application/json')
        elif p == '/leave':
            host = d.get('host') or client
            with _lock:
                nodes_save([x for x in nodes_load() if x.get('host') != host])
            self._send(json.dumps({'ok': True}), 'application/json')
        else:
            self._send('not found', 'text/plain', 404)

if __name__ == '__main__':
    safe(cluster_boot, None)
    threading.Thread(target=watchdog_loop, daemon=True).start()
    threading.Thread(target=links_loop, daemon=True).start()
    threading.Thread(target=sample_loop, daemon=True).start()
    threading.Thread(target=nodes_loop, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', PORT), H).serve_forever()
