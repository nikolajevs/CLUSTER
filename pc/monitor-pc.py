#!/usr/bin/env python3
"""Redmi Cluster — Windows PC monitor agent (stdlib only, no admin).

Serves http://127.0.0.1:9090/api in the same JSON shape as head/llm/monitor.py so the head's
cluster table shows the PC. The PC is not reachable from the LAN (Public profile, no firewall
rule), so the head reads it through one more ssh reverse tunnel, e.g. in cluster-pc-loop.cmd:
    ssh ... -p 8022 -R 127.0.0.1:9091:127.0.0.1:9090 u@<head-ip>
and an entry in the head's ~/llm/nodes.json:
    {"name": "PC", "host": "127.0.0.1", "port": 9091, "role": "worker", "kind": "pc", "rpc_port": 50110}
Run: pythonw monitor-pc.py   (or python, to see errors)
"""
import ctypes, ctypes.wintypes as wt, json, os, re, shutil, socket, subprocess, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT = 9090
SAMPLE_S = 3
HIST_MAX = 1200
NOWIN = 0x08000000          # CREATE_NO_WINDOW: no console flashes from pythonw
_lock = threading.Lock()
LAST = {}
HIST = {'t': [], 'cpu': [], 'tmax': [], 'mem': [], 'rx': [], 'tx': [], 'tg': []}
k32 = ctypes.WinDLL('kernel32', use_last_error=True)
R = os.path.dirname(os.path.abspath(__file__))      # folder with cluster-pc-loop.cmd, llama-win*, llm-dl
ROLES = os.path.join(R, 'roles')
MODEL = os.path.join(R, 'llm-dl', 'qwen7b.gguf')

# ---------- roles (switched from the head's dashboard through the 9091 tunnel) ----------
# cluster-pc-loop.cmd skips a role while roles\<role>.off exists; llm runs only with roles\llm.on.
KILL = {'rpc-cpu': "$_.Name -eq 'ggml-rpc-server.exe' -and $_.CommandLine -match '-p 50110'",
        'rpc-cuda': "$_.Name -eq 'ggml-rpc-server.exe' -and $_.CommandLine -match '-p 50111'",
        'llm': "$_.Name -eq 'llama-server.exe'"}

def kill_role(role):
    run(['powershell', '-NoProfile', '-Command',
         'Get-CimInstance Win32_Process | Where-Object { ' + KILL[role] + ' } | '
         'ForEach-Object { Stop-Process -Id $_.ProcessId -Force }'], timeout=20)

def flag(name, on):
    os.makedirs(ROLES, exist_ok=True)
    p = os.path.join(ROLES, name)
    if on: open(p, 'w').close()
    elif os.path.exists(p): os.unlink(p)

def roles_state():
    ex = lambda n: os.path.exists(os.path.join(ROLES, n))
    try: args = open(os.path.join(R, 'llm.args')).read().strip()
    except Exception: args = ''
    return {'rpc-cpu': not ex('rpc-cpu.off'), 'rpc-cuda': not ex('rpc-cuda.off'), 'llm': ex('llm.on'), 'usb': not ex('usb.off'),
            'llm_args': args, 'model': MODEL if os.path.exists(MODEL) else None,
            'model_mb': os.path.getsize(MODEL) // 2**20 if os.path.exists(MODEL) else None}

# llama-server flags the head may send, each with the shape of its value (no --log-file etc.)
ALLOWED = {'-m': r'[A-Za-z]:\\[\w\\.-]+\.gguf', '--host': r'127\.0\.0\.1', '--port': r'8080',
           '-c': r'\d{3,6}', '-ngl': r'\d{1,3}', '-ts': r'[\d.]+(,[\d.]+){0,7}', '-t': r'\d{1,2}',
           '--rpc': r'(\d{1,3}\.){3}\d{1,3}:\d{2,5}(,(\d{1,3}\.){3}\d{1,3}:\d{2,5}){0,7}', '--metrics': None,
           '-fa': r'on|off|auto', '-ctk': r'f16|q8_0|q4_0', '-ctv': r'f16|q8_0|q4_0', '-np': r'\d{1,2}'}

def check_args(args):
    t = args.split()
    i = 0
    while i < len(t):
        f = t[i]
        if f not in ALLOWED: raise ValueError('flag not allowed: ' + f[:20])
        if ALLOWED[f] is None: i += 1; continue
        if i + 1 >= len(t) or not re.fullmatch(ALLOWED[f], t[i + 1]): raise ValueError('bad value for ' + f)
        if f == '-m' and os.path.abspath(t[i + 1]) != os.path.abspath(MODEL): raise ValueError('model must be ' + MODEL)
        i += 2

def set_roles(d):
    log = []
    for role in ('rpc-cpu', 'rpc-cuda'):
        if role in d:
            was = not os.path.exists(os.path.join(ROLES, role + '.off'))
            flag(role + '.off', not d[role])
            if was and not d[role]: kill_role(role); log.append(role + ' stopped')
            elif not was and d[role]: log.append(role + ' starts within 10 s')
    if 'llm' in d:
        args = (d.get('llm_args') or '').strip()
        check_args(args)
        old = roles_state()
        if d['llm']:
            if args and args != old['llm_args']:
                with open(os.path.join(R, 'llm.args'), 'w') as f: f.write(args + '\n')
            flag('llm.on', True)
            if old['llm'] and (args != old['llm_args'] or d.get('restart')): kill_role('llm')
            log.append('llama-server ' + ('restarting' if old['llm'] else 'starts within 10 s'))
        else:
            flag('llm.on', False)
            if old['llm']: kill_role('llm'); log.append('llama-server stopped')
    return log

# ---------- head <-> PC links (shown in the head's "Связь" card) ----------
# USB: the `usb` role keeps adb reverse 50120->50111, 50121->50110, 9092->9090 on the phone.
# Wi-Fi: ssh -R tunnels of the tun-* roles. The head pings /ping through both for RTT.
def adb_exe():
    for p in (os.path.join(R, 'platform-tools', 'adb.exe'), os.path.join(R, '..', 'platform-tools', 'adb.exe'),
              os.path.join(R, '..', 'redmi', 'platform-tools', 'adb.exe')):
        if os.path.exists(p): return os.path.abspath(p)
    return shutil.which('adb')

def links():
    out = {'usb_role': not os.path.exists(os.path.join(ROLES, 'usb.off'))}
    adb = adb_exe()
    if adb:
        devs = [l.split('\t') for l in run([adb, 'devices'], timeout=8).splitlines()[1:] if '\t' in l]
        out['adb'] = devs[0][1].strip() if devs else 'нет устройства'
        if devs and out['adb'] == 'device':
            rv = run([adb, '-s', devs[0][0], 'reverse', '--list'], timeout=8)
            out['reverse'] = sorted(set(re.findall(r'tcp:(\d+)\s+tcp:\d+', rv)))
    else:
        out['adb'] = 'adb.exe не найден'
    ps = run(['powershell', '-NoProfile', '-Command',
              "Get-CimInstance Win32_Process -Filter \"Name='ssh.exe'\" | ForEach-Object { $_.CommandLine }"], timeout=20)
    out['tunnels'] = sorted(set(re.findall(r'-R\s+127\.0\.0\.1:(\d+):', ps)))
    out['rpc_cache_mb'] = rpc_cache_mb()
    return out

def rpc_cache_mb():
    """Size of the rpc-servers' -c weight cache; ~0 means the next load uploads every weight."""
    base = os.environ.get('LLAMA_CACHE') or os.path.join(os.environ.get('LOCALAPPDATA', ''), 'llama.cpp')
    d = os.path.join(base, 'rpc')
    if not os.path.isdir(d): return None          # unknown location: the head then trusts its own marker
    tot = 0
    for root, _, files in os.walk(d):
        for f in files:
            try: tot += os.path.getsize(os.path.join(root, f))
            except OSError: pass
    return tot // 2**20

LINKS_PC = {}
def links_loop():                  # own thread: adb + powershell take seconds
    while True:
        try: LINKS_PC['v'] = links()
        except Exception: pass
        time.sleep(30)

# ---------- role logs (cluster-logs\<role>.log, written by cluster-pc-loop.cmd) for the head's journal ----------
LOGS = os.path.join(R, 'cluster-logs')
LOG_ROLES = ('rpc-cuda', 'rpc-cpu', 'usb', 'tun-cuda', 'tun-cpu', 'tun-mon', 'mon', 'llm', 'tun-llm')

def log_view(query):
    q = dict(x.split('=', 1) for x in query.split('&') if '=' in x)
    role = q.get('role')
    if not role:                       # list of the logs that exist
        out = []
        for r in LOG_ROLES:
            p = os.path.join(LOGS, r + '.log')
            if os.path.exists(p): out.append({'role': r, 'size': os.path.getsize(p), 'mtime': round(os.path.getmtime(p))})
        return {'ok': True, 'logs': out}
    if role not in LOG_ROLES: return {'ok': False, 'error': 'unknown role'}
    n = max(10, min(2000, int(q['n']) if q.get('n', '').isdigit() else 300))
    p = os.path.join(LOGS, role + '.log')
    try:
        with open(p, 'rb') as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 262144)); data = f.read()
    except OSError:
        return {'ok': False, 'error': 'нет файла cluster-logs\\' + role + '.log'}
    try: txt = data.decode('utf-8')
    except UnicodeDecodeError: txt = data.decode('cp866', 'replace')     # cmd.exe console code page
    lines = txt.splitlines()
    if size > 262144 and lines: lines = lines[1:]
    return {'ok': True, 'lines': lines[-n:], 'size': size, 'mtime': round(os.path.getmtime(p))}

def llm_state():
    try:
        s = socket.create_connection(('127.0.0.1', 8080), timeout=1); s.close(); return 'up'
    except Exception: return 'down'

def run(cmd, timeout=8):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              creationflags=NOWIN, errors='replace').stdout
    except Exception:
        return ''

# ---------- cpu: GetSystemTimes (idle/kernel/user, kernel includes idle) ----------
def sys_times():
    i, k, u = wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
    if not k32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u)): return None
    f = lambda t: (t.dwHighDateTime << 32) | t.dwLowDateTime
    return f(i), f(k) + f(u)

# ---------- memory ----------
class MEMSTAT(ctypes.Structure):
    _fields_ = [('dwLength', wt.DWORD), ('dwMemoryLoad', wt.DWORD),
                ('ullTotalPhys', ctypes.c_ulonglong), ('ullAvailPhys', ctypes.c_ulonglong),
                ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong),
                ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
def mem():
    m = MEMSTAT(); m.dwLength = ctypes.sizeof(m)
    if not k32.GlobalMemoryStatusEx(ctypes.byref(m)): return {}
    mb = lambda x: x // 2**20
    tot, av = mb(m.ullTotalPhys), mb(m.ullAvailPhys)
    st = max(0, mb(m.ullTotalPageFile) - tot); sa = max(0, mb(m.ullAvailPageFile) - av)
    return {'total': tot, 'used': tot - av, 'avail': av, 'swap_total': st, 'swap_used': max(0, st - sa)}

# ---------- battery ----------
class PWR(ctypes.Structure):
    _fields_ = [('ACLineStatus', ctypes.c_ubyte), ('BatteryFlag', ctypes.c_ubyte),
                ('BatteryLifePercent', ctypes.c_ubyte), ('SystemStatusFlag', ctypes.c_ubyte),
                ('BatteryLifeTime', wt.DWORD), ('BatteryFullLifeTime', wt.DWORD)]
def battery():
    p = PWR()
    if not k32.GetSystemPowerStatus(ctypes.byref(p)): return {}
    pct = None if p.BatteryLifePercent == 255 or p.BatteryFlag & 128 else p.BatteryLifePercent
    st = 'Charging' if p.BatteryFlag & 8 else ('AC' if p.ACLineStatus == 1 else 'Discharging')
    return {'pct': pct, 'status': st}

# ---------- gpu (nvidia-smi ships with the driver) ----------
def gpu():
    smi = shutil.which('nvidia-smi') or r'C:\Windows\System32\nvidia-smi.exe'
    if not os.path.exists(smi): return None
    o = run([smi, '--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total,power.draw',
             '--format=csv,noheader,nounits'])
    f = [x.strip() for x in (o.splitlines() or [''])[0].split(',')]
    if len(f) < 6: return None
    num = lambda x: float(x) if re.fullmatch(r'[\d.]+', x) else None
    return {'name': f[0], 'temp': num(f[1]), 'util': num(f[2]), 'mem_used': num(f[3]),
            'mem_total': num(f[4]), 'w': num(f[5])}

# ---------- processes ----------
def procs():
    out = []
    for line in run(['tasklist', '/fo', 'csv', '/nh']).splitlines():
        f = [x.strip('"') for x in line.split('","')]
        if len(f) >= 5:
            kb = int(re.sub(r'\D', '', f[4]) or 0)
            out.append({'name': f[0].removesuffix('.exe'), 'mb': kb // 1024})
    out.sort(key=lambda x: -x['mb'])
    return out

# ---------- network: netstat -e totals (all adapters), Wi-Fi signal from netsh ----------
def net_bytes():
    for line in run(['netstat', '-e']).splitlines():
        nums = re.findall(r'\d+', line)
        if len(nums) == 2 and int(nums[0]) > 1000:     # first row with two big counters = bytes
            return int(nums[0]), int(nums[1])
    return None

def wifi_info():
    """netsh in any UI language: 'Signal : 87%', 'Receive rate (Mbps) : 433', 'Band : 5 GHz'."""
    out = {}
    for line in run(['netsh', 'wlan', 'show', 'interfaces']).splitlines():
        key, _, val = line.partition(' :')
        val = val.strip()
        if 'pct' not in out and re.fullmatch(r'\d+\s*%', val): out['pct'] = int(val.rstrip('% '))
        elif 'speed' not in out and 'Mbps' in key and re.fullmatch(r'[\d.]+', val): out['speed'] = round(float(val))
        elif 'band' not in out and re.fullmatch(r'[\d.]+\s*GHz', val): out['band'] = val.replace('GHz', 'ГГц')
    return out or None

def wifi_link():
    w = wifi_info() or {}
    return round(w['pct'] * 0.7) if 'pct' in w else None   # % -> 0..70 like /proc/net/wireless

def disk():
    try:
        u = shutil.disk_usage('C:\\')
        return {'root': {'free_mb': u.free // 2**20, 'total_mb': u.total // 2**20}}
    except Exception:
        return {}

def sample_loop():
    global LAST
    prev_cpu = sys_times(); prev_net = net_bytes(); prev_t = time.time()
    slow = {'ts': 0}
    while True:
        time.sleep(SAMPLE_S)
        try:
            now = time.time(); dt = now - prev_t
            cur = sys_times(); cpu = None
            if cur and prev_cpu and cur[1] > prev_cpu[1]:
                cpu = round(100 * (1 - (cur[0] - prev_cpu[0]) / (cur[1] - prev_cpu[1])), 1)
            nb = net_bytes(); net = {}
            if nb:
                p = prev_net or nb
                net['wlan0'] = {'rx_kbs': round((nb[0] - p[0]) / 1024 / dt, 1),
                                'tx_kbs': round((nb[1] - p[1]) / 1024 / dt, 1),
                                'rx_mb': nb[0] // 2**20, 'tx_mb': nb[1] // 2**20}
            if now - slow['ts'] > 10:      # slower probes every ~10 s
                pl = procs()
                wi = wifi_info() or {}
                slow.update(ts=now, procs=pl[:6], wifi=round(wi['pct'] * 0.7) if 'pct' in wi else None,
                            wifi_info=wi or None, disk=disk(),
                            rpc=sum(1 for x in pl if x['name'].lower() in ('ggml-rpc-server', 'rpc-server')))
            g = gpu()
            temps = [{'zone': 'GPU', 'c': g['temp']}] if g and g.get('temp') is not None else []
            m = mem()
            d = {'ts': time.strftime('%H:%M:%S'), 'cpu': cpu, 'cores': [], 'cores_kind': 'load',
                 'freq': [None, None], 'load': [], 'uptime_h': round(k32.GetTickCount64() / 3.6e6, 1),
                 'temps': temps, 'mem': m, 'bat': battery(), 'procs': slow['procs'],
                 'llama': {'state': llm_state()}, 'roles': roles_state(), 'links': LINKS_PC.get('v'), 'rpc': 'up' if slow['rpc'] else 'down', 'rpc_count': slow['rpc'],
                 'net': net, 'wifi_link': slow['wifi'], 'wifi': slow['wifi_info'], 'disk': slow['disk'], 'gpu': g, 'enabled': True,
                 'self': {'name': os.environ.get('COMPUTERNAME', 'PC'), 'role': 'worker',
                          'host': '127.0.0.1', 'mode': 'windows'}}
            with _lock:
                LAST = d
                w = net.get('wlan0', {})
                for k, v in (('t', d['ts']), ('cpu', cpu or 0), ('tmax', temps[0]['c'] if temps else 0),
                             ('mem', round(100 * m.get('used', 0) / max(m.get('total', 1), 1), 1)),
                             ('rx', w.get('rx_kbs', 0)), ('tx', w.get('tx_kbs', 0)), ('tg', 0)):
                    HIST[k].append(v); del HIST[k][:-HIST_MAX]
            prev_cpu, prev_net, prev_t = cur, nb, now
        except Exception as e:
            with _lock: LAST = {**LAST, 'error': str(e)}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        try:
            n = int(self.headers.get('Content-Length') or 0)
            d = json.loads(self.rfile.read(n).decode() or '{}')
            if self.path.split('?')[0] != '/roles': raise ValueError('not found')
            res = {'ok': True, 'log': set_roles(d), 'roles': roles_state()}
        except Exception as e:
            res = {'ok': False, 'error': str(e)}
        body = json.dumps(res).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path, _, query = self.path.partition('?')
        if path == '/ping':      # the head times this through USB and Wi-Fi
            self.send_response(200)
            self.send_header('Content-Length', '2')
            self.end_headers()
            self.wfile.write(b'ok')
            return
        if path == '/log':
            try: body = json.dumps(log_view(query), ensure_ascii=False).encode()
            except Exception as e: body = json.dumps({'ok': False, 'error': str(e)}).encode()
        else:
            with _lock:
                body = json.dumps({**LAST, 'hist': HIST}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

if __name__ == '__main__':
    threading.Thread(target=sample_loop, daemon=True).start()
    threading.Thread(target=links_loop, daemon=True).start()
    ThreadingHTTPServer(('127.0.0.1', PORT), H).serve_forever()
