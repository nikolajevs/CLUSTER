#!/usr/bin/env python3
"""Cluster monitor v3: control panel of the llama.cpp RPC cluster (phone head + PC workers), stdlib only.
Pages: overview, nodes, model, roles/config, network, journal (events + logs), settings (access, nodes).
The same file runs on a worker phone (no ~/llm/HEAD marker) and then shows only that phone."""
import gzip, hashlib, hmac, json, math, os, platform, re, secrets, shlex, shutil, subprocess, tempfile
import threading, time, socket, urllib.parse, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

VERSION = '3.0'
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
        event('action', f'{NODE_ACTION_LABELS.get(action, action)} {node.get("name", host)}: '
              + ('готово' if rc == 0 else f'ошибка (код {rc})'), 'ok' if rc == 0 else 'bad')
    except Exception as e:
        log('ERROR: ' + str(e))
        with _lock: NODE_ACTION.update(state='failed', rc=-1)
        event('action', f'{NODE_ACTION_LABELS.get(action, action)} {node.get("name", host)}: ошибка {e}', 'bad')

NODE_ACTION_LABELS = {'start': 'Запуск RPC на', 'stop': 'Остановка RPC на', 'promote': 'Перенос головы на'}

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
        event('action', f'Установка воркера на {host}: ' + ('готово' if rc == 0 else f'ошибка (код {rc})'), 'ok' if rc == 0 else 'bad')
    except Exception as e:
        log(f'ERROR: {e}')
        with _lock: INSTALL['state'] = 'failed'; INSTALL['rc'] = -1
        event('action', f'Установка воркера на {host}: ошибка {e}', 'bad')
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
        for r in res: node_seen(r)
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

_node_st = {}
def node_seen(r):
    """Journal: a node went offline (2 polls in a row, ~10 s) or came back."""
    st = _node_st.setdefault(r['host'], {'on': None, 'off': 0})
    name = r.get('name') or r['host']
    if r.get('online'):
        if st['on'] is False: event('node', f'{name}: снова на связи', 'ok')
        st.update(on=True, off=0)
    else:
        st['off'] += 1
        if st['off'] == 2:
            if st['on'] is not False: event('node', f'{name}: нет связи', 'bad')
            st['on'] = False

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

# ---------- journal: what happened in the cluster (memory ring + ~/llm/events.log, one JSON per line) ----------
EVENTS_FILE = os.path.expanduser('~/llm/events.log')
EV_MAX = 400
EV = {'seq': 0, 'list': []}
_evlock = threading.Lock()

def tail(path, n=200, max_bytes=262144):
    """Last n lines of a text file without reading all of it; None if it cannot be read."""
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2); size = f.tell()
            f.seek(max(0, size - max_bytes)); data = f.read()
    except OSError: return None
    lines = data.decode('utf-8', 'replace').splitlines()
    if size > max_bytes and lines: lines = lines[1:]          # the first line is cut in the middle
    return lines[-n:] if n else []

def event(kind, msg, level='info'):
    """kind: llm | node | link | watchdog | switch | config | action | auth | system; level: info | ok | warn | bad."""
    with _evlock:
        EV['seq'] += 1
        e = {'id': EV['seq'], 't': round(time.time(), 1), 'kind': kind, 'level': level, 'msg': str(msg)[:300]}
        EV['list'].append(e); del EV['list'][:-EV_MAX]
        try:
            if EV['seq'] % 500 == 0: events_rewrite()
            with open(EVENTS_FILE, 'a', encoding='utf-8') as f: f.write(json.dumps(e, ensure_ascii=False) + '\n')
        except OSError: pass
    return e

def events_rewrite():
    """Keep ~/llm/events.log short: only what is in memory (caller holds _evlock)."""
    with open(EVENTS_FILE + '.tmp', 'w', encoding='utf-8') as f:
        f.writelines(json.dumps(e, ensure_ascii=False) + '\n' for e in EV['list'])
    os.replace(EVENTS_FILE + '.tmp', EVENTS_FILE)

def events_boot():
    out = []
    for line in tail(EVENTS_FILE, EV_MAX) or []:
        try:
            e = json.loads(line)
            if isinstance(e, dict) and isinstance(e.get('id'), int): out.append(e)
        except ValueError: pass
    with _evlock:
        EV['list'] = out; EV['seq'] = max([e['id'] for e in out] or [0])
        try:
            if os.path.getsize(EVENTS_FILE) > 300_000: events_rewrite()
        except OSError: pass

def events_view(after=0, n=EV_MAX):
    with _evlock:
        return [e for e in EV['list'] if e['id'] > after][-n:], EV['seq']

# ---------- access: optional password for the panel ----------
# ~/llm/monitor.auth (0600): pbkdf2 hash of the password, a secret that signs session cookies and an API
# token for scripts (Authorization: Bearer <token> or ?token=). No file = open panel, as before.
# Forgot the password: rm ~/llm/monitor.auth in Termux. Open without a password in any case: the page
# itself (it holds no data), the endpoints workers and join.sh use (/join, /leave, /join.sh, /j,
# /monitor.py, /head.pub, /qr.js, /ping) and requests from the phone itself (127.0.0.1).
AUTH_FILE = os.path.expanduser('~/llm/monitor.auth')
COOKIE = 'cluster_session'
SESSION_TTL = 30 * 86400
PBKDF2_N = 100_000
_auth = {'key': None, 'val': None}
LOGIN_FAILS = {}

def auth_load():
    try: st = os.stat(AUTH_FILE)
    except OSError:
        _auth.update(key=None, val=None); return None
    key = (st.st_mtime_ns, st.st_size)
    if _auth['key'] != key:
        try:
            with open(AUTH_FILE) as f: v = json.load(f)
        except Exception: v = None
        _auth.update(key=key, val=v if isinstance(v, dict) and v.get('hash') and v.get('secret') else None)
    return _auth['val']

def auth_save(a):
    tmp = AUTH_FILE + '.tmp'
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f: json.dump(a, f)
    os.replace(tmp, AUTH_FILE)
    _auth['key'] = None

def pw_hash(pw, salt, n=PBKDF2_N):
    return hashlib.pbkdf2_hmac('sha256', pw.encode(), bytes.fromhex(salt), n).hex()

def pw_ok(a, pw):
    return bool(a and pw) and hmac.compare_digest(pw_hash(pw, a['salt'], a.get('n', PBKDF2_N)), a['hash'])

def session_new(a):
    exp = str(int(time.time()) + SESSION_TTL)
    return exp + '.' + hmac.new(bytes.fromhex(a['secret']), exp.encode(), 'sha256').hexdigest()

def session_ok(a, v):
    exp, _, sig = (v or '').partition('.')
    if not exp.isdigit() or int(exp) < time.time(): return False
    return hmac.compare_digest(sig, hmac.new(bytes.fromhex(a['secret']), exp.encode(), 'sha256').hexdigest())

def trusted_client(ip):
    """The phone itself (Termux scripts, adb forward): whoever reaches its loopback already has a shell."""
    return ip in ('127.0.0.1', '::1', '::ffff:127.0.0.1')

def login_blocked(ip):
    now = time.time()
    LOGIN_FAILS[ip] = [t for t in LOGIN_FAILS.get(ip, []) if now - t < 60]
    return len(LOGIN_FAILS[ip]) >= 5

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
            'np': opt('-np') or opt('--parallel'), 'draft': opt('-md') or opt('--model-draft'),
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
               'kv': 'f16', 'fa': 'auto', 'np': '', 'link': 'auto', 'draft': ''}
CFG_NUM = {'ngl': r'\d{1,3}', 'ctx': r'\d{3,6}', 'threads': r'\d{1,2}', 'ts': r'(\d+(\.\d+)?)(,\d+(\.\d+)?){0,7}|',
           'kv': r'f16|q8_0|q4_0', 'fa': r'on|off|auto', 'np': r'\d{1,2}|', 'link': r'auto|usb|wifi',
           'draft': r'[A-Za-z0-9_./$-]*'}
CFG_TEXT = ('ngl', 'ts', 'ctx', 'threads', 'kv', 'fa', 'np', 'link', 'draft')
# Speculative decoding: a small model of the same family (same vocab) drafts tokens, the main model
# checks several of them in one pass. The draft runs on a PC rpc-server, never in the phone's RAM:
# on the CPU worker when it is on (VRAM is full with 7B at 32k), else on the GPU one. Phone head only.
DRAFT_MODEL = '/data/local/tmp/llm/qwen0.5b.gguf'      # Qwen2.5-0.5B-Instruct Q8_0, for Qwen2.5-7B
DRAFT_ARGS = '--spec-type draft-simple -ngld 99 --spec-draft-n-max 8 --spec-draft-p-min 0.75'   # without --spec-type the draft loads but is never used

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
           'np': opt('-np', '--parallel') or '',
           'draft': opt('-md', '--model-draft', '--spec-draft-model') or ''}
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
    if c.get('draft') and eps:   # RPCn = n-th --rpc endpoint (start-head.sh keeps the order)
        a += f" -md {c['draft']} -devd RPC{len(eps) - 1} {DRAFT_ARGS}"
        kv = c.get('kv') or 'f16'
        if kv != 'f16': a += f' -ctkd {kv} -ctvd {kv}'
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
    event('switch', f'{title}: начато')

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
        sec = round(SWITCH['ended'] - (SWITCH['started'] or SWITCH['ended']))
        bad = next((x for x in SWITCH['steps'] if x['state'] == 'fail'), None)
        title = SWITCH['title']
    event('switch', f'{title}: ' + (f'готово за {sec // 60}:{sec % 60:02d}' if ok else 'не удалось'
          + (f" — {bad['label'].lower()}: {bad['detail']}" if bad and bad['detail'] else f" — {bad['label'].lower()}" if bad else '')),
          'ok' if ok else 'bad')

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
    lines = [l for l in t.splitlines()[-200:] if not l.startswith('== start')
             and re.search(r'load_tensors|offload|llama_model_load|RPC|exited|error|failed', l)]
    if not lines: return ''
    l = lines[-1].strip()
    if 'exited' in l: return 'llama-server упал, перезапуск через 10 с'
    if l.startswith('== waiting for RPC'):
        m = re.search(r'\((.*)\)', l)
        return 'ждём воркеры ПК, не отвечают: ' + (m.group(1).strip() if m else '?') + ' (модель в память телефона не грузится)'
    return re.sub(r'^\S*:\s*', '', l)[:90]

def rpc_waiting():
    """start-head.sh is holding llama-server back until the PC rpc-servers answer (last '== ' line of server.log)."""
    t = read(os.path.expanduser('~/llm/server.log')) or ''
    marks = [l for l in t.splitlines()[-200:] if l.startswith('== ')]
    return bool(marks) and marks[-1].startswith('== waiting for RPC')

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
        if local and silent and time.time() - silent > 120 and rpc_waiting():
            # not a memory problem: the loop holds llama-server back until the PC answers, nothing is
            # loaded on the phone. Keep the loop, it starts the model by itself once the PC is back.
            sw_step('load', 'fail', 'воркеры ПК (rpc-server) не отвечают 2 мин — llama-server ждёт их и запустится сам')
            return False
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
    return (f"{w}, -c {c.get('ctx')}, KV {c.get('kv') or 'f16'}, -ngl {c.get('ngl')}" + (f", -ts {c['ts']}" if c.get('ts') else '')
            + (', черновик ' + os.path.basename(c['draft']) if c.get('draft') and c.get('llm_host') != 'pc' else ''))

# user presets for the roles panel (~/llm/presets.json): the panel fields without the model
PRESETS_FILE = os.path.expanduser('~/llm/presets.json')
PRESET_KEYS = ('llm_host', 'pc_cuda', 'pc_cpu', 'phone_rpc', 'ngl', 'ts', 'ctx', 'threads', 'kv', 'fa', 'np', 'link', 'draft')

def presets_load():
    try:
        with open(PRESETS_FILE) as f: v = json.load(f)
    except Exception: return []
    return [p for p in v if isinstance(p, dict) and p.get('name') and isinstance(p.get('cfg'), dict)] if isinstance(v, list) else []

def preset_save(name, cfg):
    """Error text or None."""
    name = re.sub(r'\s+', ' ', str(name or '')).strip()[:40]
    if not name: return 'пустое имя'
    c = {**CFG_DEFAULT, **{k: cfg[k] for k in PRESET_KEYS if k in cfg}}
    for k in ('pc_cuda', 'pc_cpu', 'phone_rpc'): c[k] = bool(c[k])
    for k in CFG_TEXT: c[k] = str(c.get(k) or '').strip()
    c['kv'] = c['kv'] or 'f16'; c['fa'] = c['fa'] or 'auto'; c['link'] = c['link'] or 'auto'
    bad = cfg_check({**c, 'model_phone': 'model.gguf'})
    if bad: return 'неверное поле: ' + bad
    ps = [p for p in presets_load() if p['name'] != name][-19:]
    cfg_save(PRESETS_FILE, ps + [{'name': name, 'cfg': {k: c[k] for k in PRESET_KEYS}}])
    return None

def good_info():
    g = safe(lambda: json.load(open(CLUSTER_GOOD)), None)
    return {'desc': cfg_desc(g), 'cfg': {k: g.get(k) for k in PRESET_KEYS}} if isinstance(g, dict) else None

def start_apply(d, title_note=None):
    """Validate a roles config (or {'rollback': true}) and apply it in the background. Error text or None."""
    old = cfg_load()
    rollback = bool(d.get('rollback'))
    if rollback:                           # back to the last config that loaded and answered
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
    event('config', (title_note + ': ' if title_note else 'Откат на рабочую конфигурацию: ' if rollback else 'Применяется: ') + cfg_desc(c),
          'warn' if title_note else 'info')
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
                    prev = WATCH['state']
                    WATCH.update(last=time.strftime('%H:%M:%S'), state='ok' if ok else 'fail',
                                 ms=round(1000 * (time.time() - t0)), fails=0 if ok else WATCH['fails'] + 1)
                    if not ok: event('watchdog', f"Сторож: llama-server не ответил на пробу ({WATCH['fails']}-й раз подряд)", 'warn')
                    elif prev in ('fail', 'restarted'): event('watchdog', 'Сторож: llama-server снова отвечает', 'ok')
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
                        event('watchdog', 'Сторож перезапустил llama-server: две пробы подряд без ответа', 'bad')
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
RPC_WARM = os.path.expanduser('~/llm/rpc.warm')   # weights keys the PC rpc-servers hold in their -c cache, one per line

def warm_keys():
    """Every config fully loaded since the PC cache was last seen empty: its tensors stay in the -c cache,
    so switching the draft (or -ts) back and forth does not force a cold Wi-Fi load each time."""
    return (read(RPC_WARM) or '').split()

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

LINK_NAMES = {'usb': 'USB', 'wifi': 'Wi-Fi'}

def link_note(msg, level='warn'):
    """Something the link logic did: shown in the network page and written to the journal."""
    LINKS['event'] = time.strftime('%H:%M:%S') + ' ' + msg
    event('link', msg, level)

def sshd_check():
    """sshd carries the Wi-Fi tunnels: start it if it died. True when it had to be started."""
    if subprocess.run(['pgrep', '-x', 'sshd'], capture_output=True, timeout=5).returncode == 1:
        subprocess.run(['sshd'], capture_output=True, timeout=15)
        return True
    return False

def links_loop():
    while True:
        try:
            now = time.time()
            head = os.path.exists(os.path.expanduser('~/llm/HEAD'))
            has_pc = head and pc_node() is not None
            for k, port in PC_AGENT.items():
                L = LINKS[k]; rtt = ping_agent(port); up = rtt is not None
                if up != L['up']: L['since'] = time.strftime('%H:%M:%S')
                L.update(up=up, rtt=rtt, down_n=0 if up else L['down_n'] + 1)
                L['hist'].append(rtt); del L['hist'][:-LINK_HIST]
                if has_pc and L['down_n'] == 2 and not L.get('logged_down'):        # ~10 s without an answer
                    L['logged_down'] = True; event('link', f'{LINK_NAMES[k]}: агент ПК не отвечает', 'warn')
                elif has_pc and up and L.get('logged_down'):
                    L['logged_down'] = False; event('link', f'{LINK_NAMES[k]}: связь с ПК восстановлена', 'ok')
            if not LINKS['usb']['up']: LINKS['usb_up_at'] = None
            elif not LINKS['usb_up_at']: LINKS['usb_up_at'] = now
            c = safe(cfg_load, {}) if head else {}
            LINKS['active'] = rpc_active() if head and c.get('llm_host') == 'phone' else None
            a = LINKS['active'] or {}
            # USB died under a running llama-server while Wi-Fi still reaches the PC: restart now,
            # start-head.sh then picks the Wi-Fi tunnels (instead of waiting ~4 min for the watchdog)
            cool = LINKS['failover_at'] and now - LINKS['failover_at'] < 120
            if (a.get('link') in ('usb', 'mixed') and a.get('mode', 'auto') == 'auto' and LINKS['usb']['down_n'] >= 3
                    and LINKS['wifi']['up'] and not cool and not os.path.exists(LLM_OFF)):
                LINKS['failover_at'] = now
                link_note('USB пропал — llama-server перезапущен через Wi-Fi')
                head_server('restart')
            links_cache(a, now)
            if head and now - START_T > 30: crashloop_autofix()
            if head and head_mode() == 'termux' and now - LINKS.get('sshd_at', 0) > 60:
                LINKS['sshd_at'] = now
                if sshd_check(): link_note('sshd не работал — запущен заново')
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
    elif loaded and a['key'] not in warm_keys():
        with open(RPC_WARM, 'w') as f: f.write('\n'.join(warm_keys()[-7:] + [a['key']]) + '\n')   # full load done: the rpc-servers hold it now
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
    if (a.get('link') == 'wifi' and a.get('mode') == 'auto' and loaded and a['key'] in warm_keys()
            and LINKS['usb_up_at'] and now - LINKS['usb_up_at'] > 120 and now - LINKS['gen_at'] > 120
            and not (LAST.get('llama') or {}).get('slots_busy') and now - last > 600):
        LINKS['failover_at'] = now
        link_note('USB стабилен, кэш на ПК тёплый — llama-server перезапущен через USB', 'info')
        head_server('restart')

def links_view():
    v = {k: {kk: L[kk] for kk in ('up', 'rtt', 'since')} for k, L in ((k, LINKS[k]) for k in PC_AGENT)}
    for k in PC_AGENT:
        h = [x for x in LINKS[k]['hist'][-12:] if x is not None]
        v[k]['avg'] = round(sorted(h)[len(h) // 2], 1) if h else None        # median of the last minute
        v[k]['hist'] = LINKS[k]['hist']
    a = LINKS['active'] or {}
    return {**v, 'active': LINKS['active'], 'event': LINKS['event'],
            'warm': bool(a.get('key')) and a.get('key') in warm_keys()}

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

_llm_prev = {'s': None}
def llm_seen(ll):
    """Journal: llama-server state changes on the head (up / loading / down)."""
    s = ll.get('state')
    if s not in ('up', 'loading', 'down') or s == _llm_prev['s']: return
    if _llm_prev['s'] is not None:
        quiet = SWITCH['state'] == 'running' or os.path.exists(LLM_OFF) and s == 'down'
        event('llm', {'up': 'LLM готов: модель загружена и отвечает', 'loading': 'Модель загружается',
                      'down': 'llama-server не отвечает на :8080'}[s],
              'ok' if s == 'up' else 'info' if s == 'loading' or quiet else 'bad')
    _llm_prev['s'] = s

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
            head = os.path.exists(os.path.expanduser('~/llm/HEAD'))
            if head: safe(lambda: mark_llm_ok(ll), None); safe(lambda: llm_seen(ll), None)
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
                 'monitor': {'version': VERSION, 'started': round(START_T), 'python': platform.python_version(), 'pid': os.getpid()},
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
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="dark light">
<title>Cluster</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Cdefs%3E%3ClinearGradient id='g' x1='0' y1='0' x2='1' y2='1'%3E%3Cstop offset='0' stop-color='%234c9aff'/%3E%3Cstop offset='1' stop-color='%23a371f7'/%3E%3C/linearGradient%3E%3C/defs%3E%3Crect width='32' height='32' rx='8' fill='url(%23g)'/%3E%3Cpath d='M16 7l8 4.6v8.8L16 25l-8-4.6v-8.8z' fill='none' stroke='white' stroke-width='2.4' stroke-linejoin='round'/%3E%3C/svg%3E">
<style>
:root{--bg:#0b0f14;--side:#0d1218;--panel:#121821;--panel2:#18202b;--line:#232d3a;--line2:#33404f;--text:#e6edf3;--muted:#8b98a8;--dim:#5d6b7c;
--accent:#4c9aff;--ok:#3fb950;--warn:#d29922;--bad:#f85149;--violet:#a371f7;--orange:#f0883e;--teal:#2bc4b0;--hover:rgba(255,255,255,.045);
--shadow:0 1px 0 rgba(255,255,255,.03) inset,0 8px 24px rgba(0,0,0,.25);color-scheme:dark}
@media (prefers-color-scheme:light){:root:not([data-theme=dark]){--bg:#f4f6f9;--side:#fbfcfd;--panel:#fff;--panel2:#f6f8fb;--line:#e3e8ef;--line2:#cfd7e2;--text:#17202b;--muted:#5b6778;--dim:#8d99a8;
--accent:#1f6feb;--ok:#1a7f37;--warn:#9a6700;--bad:#cf222e;--violet:#8250df;--orange:#bc4c00;--teal:#0f8a7e;--hover:rgba(16,24,40,.045);
--shadow:0 1px 2px rgba(16,24,40,.06),0 4px 16px rgba(16,24,40,.05);color-scheme:light}}
:root[data-theme=light]{--bg:#f4f6f9;--side:#fbfcfd;--panel:#fff;--panel2:#f6f8fb;--line:#e3e8ef;--line2:#cfd7e2;--text:#17202b;--muted:#5b6778;--dim:#8d99a8;
--accent:#1f6feb;--ok:#1a7f37;--warn:#9a6700;--bad:#cf222e;--violet:#8250df;--orange:#bc4c00;--teal:#0f8a7e;--hover:rgba(16,24,40,.045);
--shadow:0 1px 2px rgba(16,24,40,.06),0 4px 16px rgba(16,24,40,.05);color-scheme:light}
[hidden]{display:none!important}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}
body.locked{overflow:hidden}
a{color:var(--accent)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.ic{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;vertical-align:-3px}
.num{font-variant-numeric:tabular-nums}
.muted{color:var(--muted)}.dim{color:var(--dim)}.small{font-size:12px}
.spacer{flex:1}

/* ---------- shell ---------- */
.app{display:grid;grid-template-columns:228px minmax(0,1fr);min-height:100vh;background:linear-gradient(90deg,var(--side) 0 227px,var(--line) 227px 228px,transparent 228px)}
.side{position:sticky;top:0;height:100vh;overflow-y:auto;background:var(--side);border-right:1px solid var(--line);display:flex;flex-direction:column;padding:16px 12px 12px}
.brand{display:flex;align-items:center;gap:10px;font-weight:700;font-size:16px;letter-spacing:-.01em;padding:0 6px 18px;color:var(--text);text-decoration:none}
.brand small{display:block;font-weight:500;font-size:11px;color:var(--muted);letter-spacing:0}
.logo{width:30px;height:30px;border-radius:8px;background:linear-gradient(135deg,var(--accent),var(--violet));display:grid;place-items:center;color:#fff;flex:none}
.logo .ic{width:17px;height:17px;stroke-width:2.2}
.nav{display:flex;flex-direction:column;gap:2px}
.nav a{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:8px;color:var(--muted);text-decoration:none;font-weight:500}
.nav a .ic{width:18px;height:18px}
.nav a:hover{background:var(--hover);color:var(--text)}
.nav a.on{background:color-mix(in srgb,var(--accent) 14%,transparent);color:var(--text)}
.nav a.on .ic{color:var(--accent)}
.cnt{margin-left:auto;min-width:18px;height:18px;padding:0 5px;border-radius:9px;background:var(--warn);color:#fff;font-size:11px;font-weight:700;display:inline-grid;place-items:center;line-height:1}
.cnt.bad{background:var(--bad)}
.worker [data-head]{display:none!important}
.sfoot{margin-top:auto;padding-top:12px;border-top:1px solid var(--line);display:grid;gap:7px;font-size:12px;color:var(--muted)}
.sfoot .r{display:flex;align-items:center;gap:8px;min-width:0}
.sfoot .r span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sfoot .btns{display:flex;gap:6px;margin-top:4px}
.main{min-width:0;display:flex;flex-direction:column}
.top{position:sticky;top:0;z-index:6;background:color-mix(in srgb,var(--bg) 86%,transparent);-webkit-backdrop-filter:saturate(1.4) blur(10px);backdrop-filter:saturate(1.4) blur(10px);border-bottom:1px solid var(--line)}
.topbar{display:flex;align-items:center;gap:10px;padding:10px 24px;min-height:56px}
.topbar h1{margin:0;font-size:18px;font-weight:650;letter-spacing:-.01em;white-space:nowrap}
.mbrand{display:none}
.mnav{display:none}
.content{width:100%;max-width:1440px;margin:0 auto;padding:20px 24px 48px}
.page{display:grid;gap:14px;align-content:start}
#swbox{margin-bottom:14px}

/* ---------- basics ---------- */
.pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:600;background:var(--panel2);border:1px solid var(--line);color:var(--muted);white-space:nowrap;max-width:100%;overflow:hidden;text-overflow:ellipsis}
.pill i{width:8px;height:8px;border-radius:50%;background:var(--dim);flex:none}
.pill.ok{color:var(--ok)}.pill.ok i{background:var(--ok);box-shadow:0 0 0 3px color-mix(in srgb,var(--ok) 25%,transparent)}
.pill.bad{color:var(--bad)}.pill.bad i{background:var(--bad)}
.pill.warn{color:var(--warn)}.pill.warn i{background:var(--warn)}
.pill .ic{width:13px;height:13px}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;background:var(--panel);border:1px solid var(--line);color:var(--text);border-radius:8px;padding:6px 12px;font:inherit;font-size:13px;font-weight:600;cursor:pointer;text-decoration:none;white-space:nowrap}
.btn:hover{border-color:var(--accent)}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.btn.primary:hover{filter:brightness(1.08)}
.btn.danger{color:var(--bad)}.btn.danger:hover{border-color:var(--bad)}
.btn.dangerbtn{background:var(--bad);border-color:var(--bad);color:#fff}
.btn.sm{padding:3px 9px;font-size:12px;font-weight:500}
.btn.ghost{background:transparent;border-style:dashed;color:var(--muted)}
.btn.icon{padding:6px;width:32px;height:32px}
.btn.icon.sm{width:26px;height:26px;padding:4px}
.btn:disabled{opacity:.5;cursor:default}
.btn.nofit{border-color:color-mix(in srgb,var(--bad) 60%,var(--line))}
.grid{display:grid;gap:14px}
.two{grid-template-columns:repeat(2,minmax(0,1fr))}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px;box-shadow:var(--shadow);min-width:0}
.card h3{margin:0 0 12px;font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);display:flex;align-items:center;gap:8px;min-height:20px}
.card h3 .ic{width:15px;height:15px}
.card h3 .x{text-transform:none;letter-spacing:0;font-weight:500}
.card h4{margin:16px 0 8px;font-size:12px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.06em}
.lnk{font-size:12px;color:var(--accent);text-decoration:none;text-transform:none;letter-spacing:0;font-weight:600;display:inline-flex;align-items:center;gap:2px}
.lnk:hover{text-decoration:underline}
.lnk .ic{width:13px;height:13px}
.empty{color:var(--dim);font-size:13px;padding:6px 0}
.badge{font-size:10px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;padding:2px 7px;border-radius:5px;background:var(--panel2);border:1px solid var(--line);color:var(--muted);white-space:nowrap}
.badge.head{color:var(--accent);border-color:color-mix(in srgb,var(--accent) 40%,var(--line))}
.badge.pc{color:var(--violet);border-color:color-mix(in srgb,var(--violet) 40%,var(--line))}
.tag{display:inline-flex;align-items:center;gap:4px;font-size:11px;font-weight:600;padding:1px 8px;border-radius:999px;border:1px solid var(--line);color:var(--muted);background:var(--panel2);white-space:nowrap}
.tag.ok{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 35%,var(--line))}
.tag.acc{color:var(--accent);border-color:color-mix(in srgb,var(--accent) 40%,var(--line))}
.tag.warn{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 40%,var(--line))}
.tag.bad{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 40%,var(--line))}
.dot{width:9px;height:9px;border-radius:50%;background:var(--bad);flex:none}.dot.on{background:var(--ok)}
.sd{width:8px;height:8px;border-radius:50%;background:var(--dim);flex:none;display:inline-block}
.sd.ok{background:var(--ok)}.sd.bad{background:var(--bad)}.sd.warn{background:var(--warn)}.sd.info{background:var(--accent)}.sd.off{background:transparent;box-shadow:inset 0 0 0 1.5px var(--dim)}
.bar{height:5px;background:var(--line);border-radius:3px;overflow:hidden;margin-top:6px}
.bar i{display:block;height:100%;background:var(--ok);border-radius:3px;transition:width .4s}
.bar i.warn{background:var(--warn)}.bar i.hot{background:var(--bad)}
.kv{display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 14px;font-size:12.5px}
.kv>span:nth-child(odd){color:var(--muted)}
.kv>span:nth-child(even){text-align:right;font-variant-numeric:tabular-nums;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
table{width:100%;border-collapse:collapse;font-size:12.5px}
td,th{padding:6px 0;border-top:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--muted);font-weight:500;border-top:0;font-size:12px}
td+td,th+th{padding-left:12px}
td.r,th.r{text-align:right;font-variant-numeric:tabular-nums}
td.nw{white-space:nowrap}
code{font:11.5px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:var(--panel2);border:1px solid var(--line);border-radius:6px;padding:7px 9px;display:block;word-break:break-all;color:var(--muted)}
code.inl{display:inline;padding:1px 5px;word-break:normal}
p{margin:0 0 10px}
.seg{display:inline-flex;background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:2px;max-width:100%;overflow-x:auto;scrollbar-width:none}
.seg::-webkit-scrollbar{display:none}
.seg button{background:none;border:0;color:var(--muted);font:inherit;font-size:12px;font-weight:600;padding:4px 10px;border-radius:6px;cursor:pointer;white-space:nowrap}
.seg button.on{background:var(--panel2);color:var(--text);box-shadow:0 0 0 1px var(--line)}
.phead{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.phead h2{margin:0;font-size:15px}
.inp,.fields input,.fields select,select.inp{width:100%;background:var(--bg);border:1px solid var(--line);border-radius:7px;color:var(--text);padding:7px 9px;font:inherit;font-size:13px}
select.inp{width:auto}
.inp:focus,.fields input:focus,.fields select:focus{outline:2px solid color-mix(in srgb,var(--accent) 45%,transparent);outline-offset:0;border-color:var(--accent)}
.form{display:grid;gap:6px;max-width:420px}
.form label{font-size:12px;color:var(--muted);margin-top:4px}
.frow{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.note{font-size:12.5px;color:var(--muted)}
.okline,.warnline{display:flex;align-items:center;gap:8px;font-weight:600;margin-bottom:8px}
.okline{color:var(--ok)}.warnline{color:var(--warn)}
.toast{position:fixed;right:16px;bottom:16px;max-width:min(420px,calc(100vw - 32px));background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:10px 14px;box-shadow:var(--shadow);font-size:13px;display:none;z-index:60}

/* ---------- overview ---------- */
.hero{display:flex;align-items:center;gap:16px;flex-wrap:wrap;padding:18px;--c:var(--dim)}
.hero.ok{--c:var(--ok)}.hero.warn,.hero.run{--c:var(--warn)}.hero.bad{--c:var(--bad)}.hero.info{--c:var(--accent)}
.hero .st{width:46px;height:46px;border-radius:12px;display:grid;place-items:center;flex:none;background:color-mix(in srgb,var(--c) 15%,transparent);color:var(--c)}
.hero .st .ic{width:24px;height:24px}
.hero.run .st .ic{animation:spin 1.6s linear infinite}
.hero .tx{min-width:0;flex:1 1 260px}
.hero h2{margin:0;font-size:20px;letter-spacing:-.01em;line-height:1.25}
.hero .meta{color:var(--muted);font-size:13px;margin-top:4px;display:flex;flex-wrap:wrap;gap:4px 14px}
.hero .meta b{color:var(--text);font-weight:600}
.hero .acts{display:flex;gap:8px;flex-wrap:wrap}
.kpis{grid-template-columns:repeat(auto-fit,minmax(180px,1fr))}
.kpi .v{font-size:28px;font-weight:700;letter-spacing:-.02em;line-height:1.1}
.kpi .u{font-size:13px;color:var(--muted);font-weight:500;margin-left:3px}
.kpi .s{font-size:12px;color:var(--muted);margin-top:4px;min-height:17px}
.kpi svg{display:block;width:100%;height:30px;margin-top:6px}
.kpi h3{margin-bottom:8px}
.ov2{grid-template-columns:minmax(0,1.55fr) minmax(0,1fr)}
.topo{display:grid;grid-template-columns:minmax(0,1fr) minmax(140px,.55fr) minmax(0,1fr);align-items:center;gap:14px}
.tbox{border:1px solid var(--line);background:var(--panel2);border-radius:10px;padding:12px;cursor:pointer;min-width:0;color:var(--text);text-align:left;font:inherit;width:100%}
.tbox:hover{border-color:var(--line2)}
.tbox.off{opacity:.6}
.tb-h{display:flex;align-items:center;gap:8px;font-size:14px;min-width:0}
.tb-h b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tb-h .ic{width:18px;height:18px;color:var(--muted)}
.tb-m{font-size:12px;margin:4px 0 8px;color:var(--muted)}
.svc{display:flex;align-items:center;gap:8px;font-size:12.5px;padding:3px 0}
.svc .dim{margin-left:auto;white-space:nowrap}
.wires{display:grid;gap:12px}
.wire{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--dim)}
.wire .wl{display:flex;align-items:center;gap:5px;font-weight:600;min-width:52px}
.wire i{flex:1;height:2px;border-radius:2px;background:currentColor;opacity:.5;min-width:20px}
.wire.ok{color:var(--ok)}.wire.bad{color:var(--bad)}
.wire.bad i{opacity:.8;background:repeating-linear-gradient(90deg,currentColor 0 4px,transparent 4px 8px)}
.wire.act i{height:4px;opacity:1;background:repeating-linear-gradient(90deg,currentColor 0 10px,color-mix(in srgb,currentColor 30%,transparent) 10px 16px);background-size:32px 100%;animation:flow 1.1s linear infinite}
.wire .wr{min-width:38px;text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.wcap{font-size:11px;text-align:center;color:var(--muted)}
@keyframes flow{to{background-position:32px 0}}
.alerts{display:grid;gap:6px}
.alert{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:8px;text-decoration:none;color:var(--text);background:color-mix(in srgb,var(--c) 9%,transparent);border:1px solid color-mix(in srgb,var(--c) 28%,transparent);font-size:13px;--c:var(--accent)}
.alert .ic{color:var(--c)}.alert .go{margin-left:auto;color:var(--muted)}
.alert.bad{--c:var(--bad)}.alert.warn{--c:var(--warn)}
.allok{display:flex;align-items:center;gap:10px;color:var(--ok);font-weight:600;padding:6px 0}
.allok .ic{width:20px;height:20px}
.nlist{display:grid}
.nrow{display:grid;grid-template-columns:minmax(0,1.5fr) repeat(3,minmax(0,1fr));gap:12px;align-items:center;padding:9px 8px;border-radius:8px;cursor:pointer;font-size:12.5px;border-top:1px solid var(--line)}
.nrow:first-child{border-top:0}
.nrow:hover{background:var(--hover)}
.nrow .nm{display:flex;align-items:center;gap:8px;min-width:0;font-weight:600}
.nrow .nm .n{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}.nrow .nm .badge,.tb-h .badge{flex:none}
.mini{font-size:11.5px;color:var(--muted)}.mini b{color:var(--text);font-weight:600}.mini .bar{margin-top:4px}
.evl{display:grid}
.ev{display:grid;grid-template-columns:auto 10px minmax(0,1fr);gap:10px;align-items:baseline;padding:7px 0;border-top:1px solid var(--line);font-size:12.5px}
.ev:first-child{border-top:0}
.ev time{color:var(--muted);font-variant-numeric:tabular-nums;white-space:nowrap;font-size:12px}
.ev .k{font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--dim);margin-right:6px}

/* ---------- nodes ---------- */
.nodes{grid-template-columns:repeat(auto-fill,minmax(330px,1fr))}
.node{cursor:pointer;transition:border-color .15s}
.node:hover{border-color:var(--line2)}
.node.sel{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent) inset,var(--shadow)}
.node .top2{display:flex;align-items:center;gap:8px;margin-bottom:12px}
.node .name{font-weight:700;font-size:15px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.node.off{opacity:.6}
.metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:10px}
.m{background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:8px}
.m .l{font-size:11px;color:var(--muted)}.m .x{font-size:17px;font-weight:700;margin-top:1px;white-space:nowrap}
.m .x small{font-size:11px;color:var(--muted);font-weight:500}
.cores{display:flex;gap:3px;align-items:flex-end;height:28px;margin:4px 0 10px}
.cores div{flex:1;height:100%;background:var(--panel2);border:1px solid var(--line);border-radius:3px;position:relative;overflow:hidden}
.cores i{position:absolute;left:0;right:0;bottom:0;background:var(--accent);transition:height .4s}
.gpu{border:1px solid color-mix(in srgb,var(--violet) 35%,var(--line));background:color-mix(in srgb,var(--violet) 6%,var(--panel));border-radius:8px;padding:8px 10px;margin-bottom:10px}
.gpu .t{font-size:12px;font-weight:600;color:var(--violet);margin-bottom:6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.gpu .row{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;font-size:12px}
.gpu b{display:block;font-size:15px}
.actions{display:flex;gap:6px;flex-wrap:wrap;margin-top:12px;padding-top:12px;border-top:1px solid var(--line)}
.charts{grid-template-columns:repeat(auto-fill,minmax(340px,1fr))}
.chart{position:relative;height:150px}
.chart svg{display:block;width:100%;height:150px;overflow:visible}
.chart .cur{font-size:20px;font-weight:700;margin:-4px 0 6px}
.cur{font-size:20px;font-weight:700;margin:-4px 0 6px}
.cur small{font-size:12px;color:var(--muted);font-weight:500}
.legend{display:flex;gap:10px;font-size:11px;color:var(--muted);text-transform:none;letter-spacing:0;font-weight:500}
.legend i{display:inline-block;width:10px;height:3px;border-radius:2px;margin-right:4px;vertical-align:middle}
.tip{position:absolute;pointer-events:none;background:var(--panel2);border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:12px;white-space:nowrap;box-shadow:var(--shadow);display:none;z-index:2}
.details{grid-template-columns:repeat(auto-fit,minmax(320px,1fr))}

/* ---------- model / network ---------- */
.lcard .lh{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}
.lcard .lh .ic{width:20px;height:20px;color:var(--muted)}
.lcard .lh b{font-size:15px}
.lbig{font-size:30px;font-weight:700;letter-spacing:-.02em;line-height:1.1}
.lbig small{font-size:13px;color:var(--muted);font-weight:500}
.lcard.act{border-color:color-mix(in srgb,var(--ok) 45%,var(--line))}
.hint{font-size:12.5px;padding:8px 10px;border-radius:8px;background:color-mix(in srgb,var(--warn) 12%,transparent);color:var(--warn);margin-top:10px}
.hint.info{background:color-mix(in srgb,var(--accent) 10%,transparent);color:var(--accent)}

/* ---------- config ---------- */
.rgrid{display:grid;grid-template-columns:minmax(260px,1.1fr) minmax(240px,1fr) minmax(260px,1fr);gap:18px}
.choice{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.opt{border:1px solid var(--line);background:var(--panel2);border-radius:10px;padding:10px;cursor:pointer;text-align:left;color:var(--text);font:inherit}
.opt b{display:block;font-size:14px}.opt span{font-size:11px;color:var(--muted)}
.opt.on{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent) inset;background:color-mix(in srgb,var(--accent) 8%,var(--panel))}
.chk{display:flex;align-items:center;gap:8px;padding:8px 10px;border:1px solid var(--line);border-radius:8px;margin-bottom:6px;cursor:pointer;font-size:13px}
.chk input{accent-color:var(--accent);width:16px;height:16px;margin:0}
.chk.dis{opacity:.4;pointer-events:none}
.fields{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.fields label{font-size:11px;color:var(--muted);display:block;margin-bottom:2px;white-space:nowrap}
.fields input:disabled{opacity:.7}
.presets{display:flex;gap:6px;flex-wrap:wrap}
.pbtn{display:inline-flex}
.pbtn .btn+.btn{margin-left:-1px;border-top-left-radius:0;border-bottom-left-radius:0;padding:3px 7px;color:var(--muted)}
.pbtn .btn:first-child:not(:last-child){border-top-right-radius:0;border-bottom-right-radius:0}
.sub{font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:0 0 8px}
.cfgdesc{font-size:15px;font-weight:600;margin-bottom:8px}
.mp{display:grid;grid-template-columns:minmax(90px,auto) 1fr auto;gap:4px 10px;align-items:center;font-size:12px;margin-top:10px}
.mp .bar{margin:0}
.mpw{margin-top:8px;padding:8px 10px;border-radius:8px;font-size:12px;background:color-mix(in srgb,var(--bad) 14%,transparent);color:var(--bad)}
.mpw.warn{background:color-mix(in srgb,var(--warn) 14%,transparent);color:var(--warn)}
#rlog{font:11px/1.5 ui-monospace,monospace;color:var(--muted);white-space:pre-wrap;margin-top:8px;max-height:140px;overflow:auto}

/* ---------- switch banner ---------- */
#swbox{border-color:color-mix(in srgb,var(--accent) 45%,var(--line))}
#swbox.ok{border-color:color-mix(in srgb,var(--ok) 45%,var(--line))}#swbox.bad{border-color:color-mix(in srgb,var(--bad) 55%,var(--line))}
#swbox h3{text-transform:none;letter-spacing:0;font-size:14px;color:var(--text);margin-bottom:6px}
.swsteps{display:grid;gap:6px;margin-top:8px}
.swstep{display:grid;grid-template-columns:22px 1fr auto;gap:8px;align-items:start;font-size:13px}
.swstep .ic2{width:18px;height:18px;border-radius:50%;display:grid;place-items:center;font-size:11px;font-weight:700;background:var(--panel2);border:1px solid var(--line);color:var(--dim)}
.swstep.ok .ic2{background:var(--ok);border-color:var(--ok);color:#fff}.swstep.fail .ic2{background:var(--bad);border-color:var(--bad);color:#fff}
.swstep.run .ic2{border:2px solid var(--accent);border-top-color:transparent;animation:spin .9s linear infinite}
.swstep.pending,.swstep.skip{color:var(--muted)}.swstep .d{color:var(--muted);font-size:12px;overflow-wrap:anywhere}
.swbar{height:4px;border-radius:2px;background:var(--panel2);overflow:hidden;margin-top:10px}.swbar i{display:block;height:100%;background:var(--accent);transition:width .4s}
@keyframes spin{to{transform:rotate(360deg)}}

/* ---------- journal ---------- */
.logbox{font:12px/1.55 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:10px 12px;height:min(64vh,680px);overflow:auto;white-space:pre-wrap;word-break:break-word;color:var(--muted);margin:0}
.logbox .e{color:var(--bad)}.logbox .w{color:var(--warn)}.logbox .s{color:var(--accent)}
.evtable td{padding:7px 14px 7px 0;vertical-align:baseline}.evtable td:last-child{padding-right:0}
.evtable td:first-child{white-space:nowrap;color:var(--muted);font-variant-numeric:tabular-nums;width:1%}
.evtable td:nth-child(2){width:1%;white-space:nowrap}

/* ---------- modal / login ---------- */
.modal{position:fixed;inset:0;background:rgba(0,0,0,.55);display:none;align-items:flex-start;justify-content:center;z-index:40;padding:40px 12px;overflow:auto}
.modal.open{display:flex}
.mbox{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px;max-width:560px;width:100%;box-shadow:var(--shadow)}
.mbox.sm{max-width:420px}
.mbox h3{margin:0 0 10px;font-size:16px}
.mbox h4{margin:16px 0 6px;font-size:12px;text-transform:uppercase;color:var(--muted);letter-spacing:.06em}
.mbox label{display:block;font-size:12px;color:var(--muted);margin:8px 0 3px}
.mbtns{display:flex;gap:8px;justify-content:flex-end;margin-top:16px;flex-wrap:wrap}
.f2{display:flex;gap:8px}.f2>div{flex:1}
#installlog{background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px;font:11px/1.4 ui-monospace,monospace;max-height:180px;overflow:auto;white-space:pre-wrap;display:none;margin-top:10px}
#qrbox{background:#fff;border-radius:10px;padding:10px;display:table;margin:10px auto}#qrbox svg{display:block}
.login{position:fixed;inset:0;z-index:50;background:var(--bg);display:grid;place-items:center;padding:16px}
.lbox{width:100%;max-width:340px;background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:28px 24px;box-shadow:var(--shadow);display:grid;gap:12px;text-align:center}
.lbox .logo{width:44px;height:44px;border-radius:12px;margin:0 auto}
.lbox .logo .ic{width:24px;height:24px}
.lbox h2{margin:0;font-size:20px}
.lbox .inp{font-size:15px;padding:10px 12px}
.lerr{color:var(--bad);font-size:13px;min-height:18px}

/* ---------- responsive ---------- */
@media (max-width:1180px){.ov2{grid-template-columns:1fr}.rgrid{grid-template-columns:1fr 1fr}.rgrid>div:last-child{grid-column:1/-1}}
@media (max-width:900px){
.app{grid-template-columns:minmax(0,1fr);background:none}.side{display:none}
.topbar{padding:8px 12px;min-height:52px;gap:8px}.topbar h1,#ts,#modelpill{display:none}
.mbrand{display:flex;padding:0;font-size:15px}.mbrand .logo{width:28px;height:28px}
.mnav{display:flex;gap:6px;overflow-x:auto;padding:0 12px 10px;scrollbar-width:none}
.mnav::-webkit-scrollbar{display:none}
.mnav a{display:flex;align-items:center;gap:6px;padding:6px 11px;border-radius:999px;color:var(--muted);text-decoration:none;font-size:13px;font-weight:600;white-space:nowrap;border:1px solid var(--line);background:var(--panel)}
.mnav a .ic{width:15px;height:15px}
.mnav a.on{color:#fff;background:var(--accent);border-color:var(--accent)}
.mnav .cnt{margin-left:0}
.content{padding:12px 12px 40px}
.two,.rgrid{grid-template-columns:1fr}.rgrid>div:last-child{grid-column:auto}
.topo{grid-template-columns:1fr;gap:10px}
}
@media (max-width:560px){
.page,.grid{gap:10px}.card{padding:13px}
.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.kpis .card:last-child:nth-child(odd){grid-column:1/-1}
.kpi .v{font-size:23px}.metrics{grid-template-columns:repeat(2,1fr)}.nodes,.charts,.details{grid-template-columns:1fr}
.gpu .row{grid-template-columns:repeat(2,1fr)}.fields{grid-template-columns:repeat(2,1fr)}
.hero{padding:14px;gap:12px}.hero h2{font-size:17px}.hero .acts{width:100%}.hero .acts .btn{flex:1}
.nrow{grid-template-columns:repeat(2,minmax(0,1fr));row-gap:6px}.nrow .nm{grid-column:1/-1}.nrow .xt{display:none}
#chatlink span{display:none}
}
@media (prefers-reduced-motion:reduce){.wire.act i,.swstep.run .ic2,.hero.run .st .ic{animation:none}}
</style><script src="/qr.js"></script></head><body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
<symbol id="i-hex" viewBox="0 0 24 24"><path d="M12 3l8 4.6v8.8L12 21l-8-4.6V7.6z"/></symbol>
<symbol id="i-grid" viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/></symbol>
<symbol id="i-server" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h.01M7 17.5h.01"/></symbol>
<symbol id="i-box" viewBox="0 0 24 24"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><path d="M3.3 7L12 12l8.7-5M12 22V12"/></symbol>
<symbol id="i-sliders" viewBox="0 0 24 24"><path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/></symbol>
<symbol id="i-link" viewBox="0 0 24 24"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></symbol>
<symbol id="i-list" viewBox="0 0 24 24"><path d="M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01"/></symbol>
<symbol id="i-gear" viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></symbol>
<symbol id="i-chat" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></symbol>
<symbol id="i-refresh" viewBox="0 0 24 24"><path d="M23 4v6h-6"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></symbol>
<symbol id="i-stop" viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="1.5"/></symbol>
<symbol id="i-plus" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></symbol>
<symbol id="i-theme" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/></symbol>
<symbol id="i-logout" viewBox="0 0 24 24"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/></symbol>
<symbol id="i-alert" viewBox="0 0 24 24"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><path d="M12 9v4M12 17h.01"/></symbol>
<symbol id="i-info" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/></symbol>
<symbol id="i-check" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><path d="M16 9.5l-5.5 5.5L8 12.5"/></symbol>
<symbol id="i-chev" viewBox="0 0 24 24"><path d="M9 18l6-6-6-6"/></symbol>
<symbol id="i-phone" viewBox="0 0 24 24"><rect x="6" y="2" width="12" height="20" rx="2.5"/><path d="M11 18h2"/></symbol>
<symbol id="i-monitor" viewBox="0 0 24 24"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/></symbol>
<symbol id="i-lock" viewBox="0 0 24 24"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></symbol>
<symbol id="i-unlock" viewBox="0 0 24 24"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 7.75-1.4"/></symbol>
<symbol id="i-usb" viewBox="0 0 24 24"><path d="M12 3v15M9 6l3-3 3 3M7 10v2.5a2 2 0 0 0 2 2h3M17 8.5v4a2 2 0 0 1-2 2h-3"/><rect x="15.5" y="6.5" width="3" height="2.5" rx=".5"/><circle cx="7" cy="9" r="1.2"/><circle cx="12" cy="19.5" r="1.6"/></symbol>
<symbol id="i-wifi" viewBox="0 0 24 24"><path d="M5 12.55a11 11 0 0 1 14.08 0M1.42 9a16 16 0 0 1 21.16 0M8.53 16.11a6 6 0 0 1 6.95 0M12 20h.01"/></symbol>
<symbol id="i-trash" viewBox="0 0 24 24"><path d="M3 6h18M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6M10 11v6M14 11v6M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></symbol>
<symbol id="i-play" viewBox="0 0 24 24"><path d="M7 4l13 8-13 8z"/></symbol>
<symbol id="i-pause" viewBox="0 0 24 24"><path d="M7 4h3v16H7zM14 4h3v16h-3z"/></symbol>
<symbol id="i-undo" viewBox="0 0 24 24"><path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-15-6.7L3 13"/></symbol>
<symbol id="i-back" viewBox="0 0 24 24"><path d="M19 12H5M12 19l-7-7 7-7"/></symbol>
<symbol id="i-zap" viewBox="0 0 24 24"><path d="M13 2L3 14h9l-1 8 10-12h-9z"/></symbol>
<symbol id="i-loader" viewBox="0 0 24 24"><path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83"/></symbol>
<symbol id="i-down" viewBox="0 0 24 24"><path d="M12 5v14M19 12l-7 7-7-7"/></symbol>
</svg>

<div class="app" id="app">
<aside class="side" aria-label="Разделы">
  <a class="brand" href="#/overview"><span class="logo"><svg class="ic"><use href="#i-hex"/></svg></span><span>Cluster<small id="bsub">управление кластером</small></span></a>
  <nav class="nav" id="nav"></nav>
  <div class="sfoot" id="sfoot"></div>
</aside>
<div class="main">
  <header class="top">
    <div class="topbar">
      <a class="brand mbrand" href="#/overview"><span class="logo"><svg class="ic"><use href="#i-hex"/></svg></span><span>Cluster</span></a>
      <h1 id="ptitle">Обзор</h1>
      <span id="llmpill"></span>
      <span id="modelpill"></span>
      <span class="spacer"></span>
      <span class="muted small num" id="ts">подключение…</span>
      <a class="btn" id="backlink" hidden href="#"><svg class="ic"><use href="#i-back"/></svg>К голове</a>
      <a class="btn primary" id="chatlink" href="#" target="_blank" rel="noopener"><svg class="ic"><use href="#i-chat"/></svg><span>Чат</span></a>
    </div>
    <nav class="mnav" id="mnav" aria-label="Разделы"></nav>
  </header>

  <main class="content" id="content">
    <section class="card" id="swbox" hidden aria-live="polite"></section>

    <!-- ===== overview ===== -->
    <section class="page" id="p-overview" hidden>
      <div class="card hero" id="ov-hero"></div>
      <div class="grid kpis" id="ov-kpis"></div>
      <div class="grid ov2">
        <div class="card"><h3>Топология<span class="spacer"></span><a class="lnk" href="#/network" data-head>Сеть<svg class="ic"><use href="#i-chev"/></svg></a></h3><div id="ov-topo"></div></div>
        <div class="card"><h3>Требует внимания<span class="spacer"></span><span id="ov-acount"></span></h3><div class="alerts" id="ov-alerts"></div></div>
      </div>
      <div class="grid two">
        <div class="card"><h3>Узлы<span class="spacer"></span><a class="lnk" href="#/nodes">Подробно<svg class="ic"><use href="#i-chev"/></svg></a></h3><div class="nlist" id="ov-nodes"></div></div>
        <div class="card"><h3>Последние события<span class="spacer"></span><a class="lnk" href="#/events">Журнал<svg class="ic"><use href="#i-chev"/></svg></a></h3><div class="evl" id="ov-events"></div></div>
      </div>
    </section>

    <!-- ===== nodes ===== -->
    <section class="page" id="p-nodes" hidden>
      <div class="phead"><span class="muted small">Нажмите на узел, чтобы открыть его графики, процессы и систему.</span><span class="spacer"></span><button class="btn" data-head onclick="openAdd()"><svg class="ic"><use href="#i-plus"/></svg>Добавить устройство</button></div>
      <div class="grid nodes" id="nd-cards"></div>
      <div class="phead"><h2 id="nd-title">История</h2><span class="spacer"></span><div class="seg winsel"><button data-w="300">5 мин</button><button data-w="900">15 мин</button><button data-w="3600">1 ч</button></div></div>
      <div class="grid charts" id="nd-charts"></div>
      <div class="grid details">
        <div class="card"><h3>Процессы <span class="dim x" id="nd-pn"></span></h3><div id="nd-procs"></div></div>
        <div class="card"><h3>Система <span class="dim x" id="nd-sn"></span></h3><div id="nd-sys"></div></div>
      </div>
    </section>

    <!-- ===== model ===== -->
    <section class="page" id="p-llm" hidden>
      <div class="grid kpis" id="llm-kpis"></div>
      <div class="grid two">
        <div class="card"><h3>llama-server<span class="spacer"></span><span class="frow" id="llm-acts"></span></h3><div id="llm-info"></div></div>
        <div class="card"><h3>Скорость генерации<span class="spacer"></span><span class="seg winsel"><button data-w="300">5 мин</button><button data-w="900">15 мин</button><button data-w="3600">1 ч</button></span></h3><div class="cur num" id="llm-tgnow"></div><div class="chart" id="llm-chart"></div></div>
      </div>
      <div class="grid two">
        <div class="card"><h3>RPC-устройства</h3><div id="llm-rpc"></div></div>
        <div class="card"><h3>Сторож</h3><div id="llm-wd"></div></div>
      </div>
      <div class="grid two">
        <div class="card"><h3>Модель</h3><div id="llm-model"></div></div>
        <div class="card"><h3>Командная строка</h3><div id="llm-args"></div></div>
      </div>
    </section>

    <!-- ===== config ===== -->
    <section class="page" id="p-config" hidden>
      <div class="grid two">
        <div class="card"><h3>Сейчас работает</h3><div id="cf-cur"></div></div>
        <div class="card"><h3>Последняя рабочая</h3><div id="cf-good"></div></div>
      </div>
      <section class="card" id="roles">
        <h3>Пресеты<span class="spacer"></span><span class="dim x" id="wdog"></span></h3>
        <div class="presets" id="presets"></div>
        <div style="height:16px"></div>
        <div class="rgrid">
          <div><div class="sub">Голова (llama-server, чат :8080)</div>
            <div class="choice">
              <button class="opt" data-h="phone" onclick="setHost('phone')"><b>📱 Телефон</b><span>Note 8 Pro, CPU</span></button>
              <button class="opt" data-h="pc" onclick="setHost('pc')"><b>💻 ПК</b><span>llama-server CUDA, RTX 3050</span></button>
            </div>
            <div class="sub" style="margin-top:16px">Параметры</div>
            <div class="fields">
              <div><label for="f_ngl">-ngl слоёв</label><input id="f_ngl" inputmode="numeric"></div>
              <div><label for="f_ts">-ts доли</label><input id="f_ts" placeholder="13,7"></div>
              <div><label for="f_ctx">-c контекст</label><input id="f_ctx" inputmode="numeric"></div>
              <div><label for="f_threads">-t потоки 📱</label><input id="f_threads" inputmode="numeric"></div>
              <div><label for="f_kv">KV-кэш</label><select id="f_kv"><option value="f16">f16 (полный)</option><option value="q8_0">q8_0 (½)</option><option value="q4_0">q4_0 (¼)</option></select></div>
              <div><label for="f_fa">flash attn</label><select id="f_fa"><option value="auto">auto</option><option value="on">on</option><option value="off">off</option></select></div>
              <div><label for="f_np">-np слоты</label><input id="f_np" inputmode="numeric" placeholder="авто"></div>
              <div><label for="f_slot">на слот</label><input id="f_slot" disabled></div>
              <div style="grid-column:1/-1" id="c_draft"><label for="f_draft">спекулятивное декодирование (📱 голова + ПК)</label><select id="f_draft"><option value="">выкл</option><option value="/data/local/tmp/llm/qwen0.5b.gguf">черновик Qwen2.5-0.5B на ПК (CPU, если включён)</option></select></div>
            </div>
            <div class="frow" style="margin-top:10px">
              <span class="muted small">контекст:</span>
              <button class="btn sm" onclick="setCtx(2048)">2k</button><button class="btn sm" onclick="setCtx(8192)">8k</button>
              <button class="btn sm" onclick="setCtx(16384)">16k</button><button class="btn sm" onclick="setCtx(32768)">32k</button>
            </div>
          </div>
          <div><div class="sub">Воркеры (RPC)</div>
            <label class="chk" id="c_pc_cuda"><input type="checkbox" id="f_pc_cuda"> 💻 ПК GPU — CUDA rpc-server</label>
            <label class="chk" id="c_pc_cpu"><input type="checkbox" id="f_pc_cpu"> 💻 ПК CPU — rpc-server</label>
            <label class="chk" id="c_phone_rpc"><input type="checkbox" id="f_phone_rpc"> 📱 Телефон — rpc-server :50100</label>
            <div class="fields" style="margin-top:12px" id="c_link"><div style="grid-column:1/-1"><label for="f_link">связь с ПК</label><select id="f_link"><option value="auto">авто: USB, при обрыве Wi-Fi</option><option value="usb">только USB</option><option value="wifi">только Wi-Fi</option></select></div></div>
            <div class="dim small" style="margin-top:8px" id="rhint"></div>
          </div>
          <div><div class="sub">Будет запущено</div>
            <code id="rprev" style="white-space:pre-wrap"></code>
            <div id="memplan"></div>
            <div class="frow" style="margin-top:12px"><button class="btn primary" id="rapply" onclick="applyRoles()">Применить</button><button class="btn" id="rreset" onclick="resetRoles()" hidden>Отменить изменения</button><span class="muted small" id="rdirty"></span></div>
            <div id="rlog"></div>
          </div>
        </div>
      </section>
    </section>

    <!-- ===== network ===== -->
    <section class="page" id="p-network" hidden>
      <div class="card empty" id="nw-none" hidden>ПК не подключён к голове — каналов связи нет.</div>
      <div id="nw-body" class="page" style="gap:inherit">
        <div class="grid two" id="nw-links"></div>
        <div class="grid two">
          <div class="card"><h3>RPC сейчас</h3><div id="nw-active"></div></div>
          <div class="card"><h3>Пинг агента ПК · 10 мин<span class="spacer"></span><span class="legend" id="nw-leg"></span></h3><div class="chart" id="nw-chart"></div></div>
        </div>
        <div class="grid two">
          <div class="card"><h3>Карта портов</h3><div id="nw-ports"></div></div>
          <div class="card"><h3>Wi-Fi и трафик</h3><div id="nw-wifi"></div></div>
        </div>
      </div>
    </section>

    <!-- ===== journal ===== -->
    <section class="page" id="p-events" hidden>
      <div class="phead">
        <div class="seg" id="ev-tabs"><button data-t="events">События</button><button data-t="server">llama-server</button><button data-t="monitor">Монитор</button><button data-t="pc" data-head>Роли ПК</button></div>
        <select class="inp" id="ev-filter" aria-label="Фильтр"><option value="">все события</option><option value="!">только проблемы</option><option value="llm">LLM</option><option value="switch">смена ролей</option><option value="config">конфигурация</option><option value="link">связь</option><option value="node">узлы</option><option value="watchdog">сторож</option><option value="action">действия</option><option value="auth">доступ</option><option value="system">система</option></select>
        <select class="inp" id="ev-pcrole" aria-label="Роль ПК" hidden></select>
        <span class="spacer"></span>
        <span class="muted small" id="ev-meta"></span>
        <button class="btn sm" id="ev-pause" onclick="evPause()"></button>
      </div>
      <div class="card" id="ev-card"><div id="ev-body"></div></div>
    </section>

    <!-- ===== settings ===== -->
    <section class="page" id="p-settings" hidden>
      <div class="grid two">
        <div class="card"><h3>Доступ к панели</h3><div id="st-auth"></div></div>
        <div class="card"><h3>Интерфейс</h3>
          <div class="kv" style="grid-template-columns:auto 1fr;align-items:center;gap:12px 14px">
            <span>Тема</span><span style="text-align:right"><span class="seg" id="st-theme"><button data-v="">как в системе</button><button data-v="dark">тёмная</button><button data-v="light">светлая</button></span></span>
            <span>Обновление</span><span style="text-align:right"><span class="seg" id="st-poll"><button data-v="2000">2 с</button><button data-v="3000">3 с</button><button data-v="5000">5 с</button><button data-v="10000">10 с</button></span></span>
            <span>Графики</span><span style="text-align:right"><span class="seg winsel"><button data-w="300">5 мин</button><button data-w="900">15 мин</button><button data-w="3600">1 ч</button></span></span>
          </div>
          <p class="note" style="margin-top:12px">Настройки интерфейса хранятся в этом браузере. Когда вкладка скрыта, панель опрашивает голову раз в 15 с.</p>
        </div>
      </div>
      <div class="grid two" data-head>
        <div class="card"><h3>Узлы кластера<span class="spacer"></span><button class="btn sm" onclick="openAdd()"><svg class="ic"><use href="#i-plus"/></svg>Добавить</button></h3><div id="st-nodes"></div></div>
        <div class="card"><h3>Роли ПК</h3><div id="st-pc"></div></div>
      </div>
      <div class="card"><h3>О системе</h3><div id="st-about"></div></div>
    </section>
  </main>
</div>
</div>

<div class="toast" id="toast" role="status"></div>

<div class="modal" id="askmodal" role="dialog" aria-modal="true" aria-labelledby="askt"><div class="mbox sm">
<h3 id="askt"></h3><div id="askb" class="note" style="white-space:pre-line"></div>
<input class="inp" id="askin" hidden style="margin-top:10px">
<div class="mbtns"><button class="btn" id="askno">Отмена</button><button class="btn primary" id="askok">OK</button></div>
</div></div>

<div class="modal" id="addmodal" role="dialog" aria-modal="true"><div class="mbox">
<h3>Добавить устройство в кластер</h3>
<h4>Способ 1 — установка по SSH</h4>
<div class="note">На телефоне в Termux: <b>passwd</b> (задать пароль) и <b>sshd</b>. Телефон в той же Wi-Fi сети.</div>
<div class="f2"><div><label for="i_host">IP телефона</label><input class="inp" id="i_host" placeholder="192.168.8.xxx"></div>
<div style="max-width:90px"><label for="i_port">SSH-порт</label><input class="inp" id="i_port" value="8022"></div></div>
<div class="f2"><div><label for="i_user">Пользователь</label><input class="inp" id="i_user" placeholder="u0_a123 (whoami)"></div>
<div><label for="i_pass">Пароль SSH</label><input class="inp" id="i_pass" type="password"></div></div>
<button class="btn primary" style="margin-top:12px" id="i_btn" onclick="doInstall()">Установить</button>
<pre id="installlog"></pre>
<h4>Способ 2 — одной командой на телефоне</h4>
<div class="note">Отсканируйте QR, скопируйте текст и вставьте в Termux:</div>
<div id="qrbox"></div>
<code id="joincmd"></code>
<div class="mbtns"><button class="btn" onclick="copyCmd()">Копировать команду</button><button class="btn" onclick="closeAdd()">Закрыть</button></div>
</div></div>

<div class="login" id="login" hidden><form class="lbox" onsubmit="doLogin(event)">
<div class="logo"><svg class="ic"><use href="#i-hex"/></svg></div>
<h2>Cluster</h2><div class="muted small">Панель защищена паролем</div>
<input class="inp" type="password" id="lpw" autocomplete="current-password" placeholder="Пароль" aria-label="Пароль">
<button class="btn primary" id="lbtn">Войти</button>
<div class="lerr" id="lerr"></div>
<div class="dim small">Забыли пароль? В Termux на голове: <code class="inl">rm ~/llm/monitor.auth</code></div>
</form></div>

<script>
'use strict';
/* ================= helpers ================= */
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const css=v=>getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const fmt=(v,d=0)=>v==null||v===''||isNaN(v)?'—':(+v).toFixed(d);
const gb=mb=>mb==null?'—':(mb/1024).toFixed(1);
const nf=v=>v==null||isNaN(v)?'—':Math.round(v).toLocaleString('ru');
const lvl=(v,w,h)=>v==null||w==null?'':v>=h?'hot':v>=w?'warn':'';
const lvlLow=v=>v==null?'':v<=15?'hot':v<=30?'warn':'';
const ic=(n,c)=>`<svg class="ic${c?' '+c:''}" aria-hidden="true"><use href="#i-${n}"/></svg>`;
const LS={get(k,d){try{const v=localStorage.getItem(k);return v==null?d:v;}catch(e){return d;}},set(k,v){try{localStorage.setItem(k,v);}catch(e){}}};
function setHTML(el,h){if(typeof el==='string')el=$(el);if(el&&el._h!==h){el.innerHTML=h;el._h=h;}}
function tstr(t){if(!t)return '';const d=new Date(t*1000),n=new Date();const tm=d.toLocaleTimeString('ru',{hour:'2-digit',minute:'2-digit',second:'2-digit'});
return d.toDateString()===n.toDateString()?tm:d.toLocaleDateString('ru',{day:'2-digit',month:'2-digit'})+' '+tm;}
function dur(s){if(s==null||isNaN(s))return '—';s=Math.max(0,Math.round(s));if(s<60)return s+' с';const m=Math.floor(s/60);if(m<60)return m+' мин';const h=Math.floor(m/60);
if(h<48)return h+' ч '+(m%60)+' мин';return Math.floor(h/24)+' дн '+(h%24)+' ч';}
function mmss(s){return s==null?'':Math.floor(s/60)+':'+String(s%60).padStart(2,'0');}
function kvh(rows){return '<div class="kv">'+rows.filter(Boolean).map(r=>`<span>${r[0]}</span><span title="${esc(String(r[1]).replace(/<[^>]*>/g,''))}">${r[1]}</span>`).join('')+'</div>';}
function toast(t,ms=4000){const el=$('toast');el.innerHTML=t;el.style.display='block';clearTimeout(el._t);el._t=setTimeout(()=>el.style.display='none',ms);}

/* ================= state ================= */
let D=null,PAGE='',SEL=LS.get('sel','self'),WIN=+LS.get('win',900)||900,POLL=+LS.get('poll',3000)||3000;
let fails=0,tickSeq=0,timer=null,NEEDLOGIN=false,actTimer=null;
const PAGES=[['overview','Обзор','grid'],['nodes','Узлы','server'],['llm','Модель','box'],['config','Конфигурация','sliders',1],
 ['network','Сеть','link',1],['events','Журнал','list'],['settings','Настройки','gear']];
const KIND={llm:'LLM',node:'узлы',link:'связь',watchdog:'сторож',switch:'роли',config:'конфиг',action:'действие',auth:'доступ',system:'система'};

/* theme: '' = like the OS */
function themeApply(v){if(v)document.documentElement.dataset.theme=v;else delete document.documentElement.dataset.theme;}
themeApply(LS.get('theme',''));
function setTheme(v){LS.set('theme',v);themeApply(v);render();}
function toggleTheme(){const cur=document.documentElement.dataset.theme||(matchMedia('(prefers-color-scheme: light)').matches?'light':'dark');setTheme(cur==='dark'?'light':'dark');}

/* ================= api ================= */
async function post(url,body){try{const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});
if(r.status===401&&url!=='/login'){needLogin(true);return {ok:false,error:'нужен вход'};}return await r.json();}catch(e){return {ok:false,error:'нет связи с головой'};}}
async function getj(url){const r=await fetch(url,{cache:'no-store'});if(r.status===401){needLogin(true);throw new Error('auth');}return r.json();}
function histN(){return PAGE==='nodes'||PAGE==='llm'?Math.ceil(WIN/3):PAGE==='overview'||PAGE==='network'?200:0;}
async function tick(){const my=++tickSeq;clearTimeout(timer);
try{const r=await fetch('/api?hist='+histN(),{cache:'no-store'});if(my!==tickSeq)return;
if(r.status===401){needLogin(true);return;}
const j=await r.json();if(my!==tickSeq)return;D=j;fails=0;needLogin(false);render();}
catch(e){if(my!==tickSeq)return;if(++fails>1){$('ts').textContent='нет связи с головой…';setHTML('llmpill','<span class="pill bad"><i></i>нет связи</span>');}}
const run=D&&D.switch&&D.switch.state==='running';
timer=setTimeout(tick,document.hidden?15000:run?1500:POLL);}
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&!NEEDLOGIN)tick();});

/* ================= login ================= */
function needLogin(on){if(on===NEEDLOGIN)return;NEEDLOGIN=on;$('login').hidden=!on;document.body.classList.toggle('locked',on);
if(on){clearTimeout(timer);setTimeout(()=>$('lpw').focus(),50);}}
async function doLogin(e){e.preventDefault();const b=$('lbtn');b.disabled=true;$('lerr').textContent='';
const r=await post('/login',{password:$('lpw').value});b.disabled=false;
if(r.ok){$('lpw').value='';needLogin(false);tick();}else $('lerr').textContent=r.error||'Ошибка входа';}
async function logout(){await post('/logout',{});location.reload();}

/* ================= dialogs ================= */
function ask(title,body,ok='Продолжить',danger=false,input=null,secret=false){return new Promise(res=>{
$('askt').textContent=title;$('askb').innerHTML=body||'';const inp=$('askin');inp.hidden=input==null;inp.type=secret?'password':'text';inp.autocomplete=secret?'current-password':'off';if(input!=null)inp.value=input;
const b=$('askok');b.textContent=ok;b.className='btn '+(danger?'dangerbtn':'primary');$('askmodal').classList.add('open');
const done=v=>{$('askmodal').classList.remove('open');b.onclick=null;$('askno').onclick=null;inp.onkeydown=null;res(v);};
b.onclick=()=>done(input!=null?(secret?inp.value:inp.value.trim()):true);$('askno').onclick=()=>done(input!=null?null:false);
inp.onkeydown=e=>{if(e.key==='Enter')b.click();};setTimeout(()=>(input!=null?inp:b).focus(),30);});}
addEventListener('keydown',e=>{if(e.key!=='Escape')return;if($('askmodal').classList.contains('open'))$('askno').click();else if($('addmodal').classList.contains('open'))closeAdd();});
const JOINCMD='pkg install -y curl;curl -s '+location.protocol+'//'+location.host+'/j|sh';
$('joincmd').textContent=JOINCMD;
function openAdd(){$('addmodal').classList.add('open');try{const q=qrcode(0,'M');q.addData(JOINCMD);q.make();$('qrbox').innerHTML=q.createSvgTag(6,2);}catch(e){$('qrbox').style.display='none';}}
function closeAdd(){$('addmodal').classList.remove('open');}
function copyCmd(){navigator.clipboard&&navigator.clipboard.writeText(JOINCMD);toast('Команда скопирована');}
let pollTimer=null;
async function doInstall(){
const body={host:$('i_host').value.trim(),port:+$('i_port').value||22,user:$('i_user').value.trim(),password:$('i_pass').value};
if(!body.host||!body.user){toast('Укажите IP и пользователя');return;}
$('i_btn').disabled=true;$('installlog').style.display='block';$('installlog').textContent='запуск…';
const r=await post('/install',body);
if(!r.ok){$('installlog').textContent='Ошибка: '+r.error;$('i_btn').disabled=false;return;}
clearInterval(pollTimer);pollTimer=setInterval(async()=>{try{const s=await getj('/install-status');
$('installlog').textContent=s.log.join('\n');$('installlog').scrollTop=1e6;
if(s.state!=='running'){clearInterval(pollTimer);$('i_btn').disabled=false;$('installlog').textContent+='\n\n'+(s.state==='done'?'✅ Готово — узел появится в кластере':'❌ Ошибка — см. лог');}}catch(e){}},2000);}

/* ================= actions ================= */
async function runAct(url,body,label){const r=await post(url,body);if(!r.ok){toast('❌ '+esc(r.error||'ошибка'));return;}
toast('⏳ '+esc(label)+'…',4000);tick();clearInterval(actTimer);actTimer=setInterval(async()=>{try{const s=await getj('/node-action-status');
if(s.state!=='running'){clearInterval(actTimer);toast((s.state==='done'?'✅ ':'❌ ')+esc(label)+'<div class="muted small">'+esc(s.log.slice(-2).join(' · '))+'</div>',8000);tick();}}catch(e){}},2000);}
async function nodeAct(h,a,name){const L={stop:'Остановить RPC на ',start:'Запустить RPC на ',promote:'Сделать головой '};
if(a==='promote'&&!await ask('Сделать '+name+' головой?','Модель будет скопирована, текущая голова станет воркером.','Сделать головой'))return;
runAct('/node-action',{host:h,action:a},L[a]+name);}
async function removeNode(h,name,kind){if(!await ask('Убрать '+name+' из кластера?',kind==='pc'?'Это ПК: без него голова не сможет управлять ролями ПК и каналами USB/Wi-Fi. Вернуть можно, дописав его в ~/llm/nodes.json.':'Узел пропадёт из панели. На самом устройстве ничего не удаляется.','Убрать',true))return;
const r=await post('/node-action',{host:h,action:'remove'});toast(r.ok?'Узел убран':'❌ '+esc(r.error||''));tick();}
async function headAct(a){const pcHead=((D||{}).cluster||{}).llm_host==='pc';
const ok=a==='restart'?await ask('Перезапустить llama-server?','Модель загрузится заново (обычно 1–3 мин). Чат на это время недоступен.','Перезапустить')
:await ask('Остановить llama-server?','Чат будет недоступен, пока модель не запустят снова'+(pcHead?' (на ПК).':'.')+' Автозапуск после перезагрузки телефона поднимет её сам.','Остановить',true);
if(ok)runAct('/head-action',{action:a},'llama-server: '+(a==='restart'?'перезапуск':'остановка'));}
async function rollback(){if(!await ask('Вернуть рабочую конфигурацию?','Последняя конфигурация, которая загрузилась и ответила:\n'+esc(((D||{}).cluster_good||{}).desc||(((D||{}).switch||{}).rollback)||'')+'\n\nМодель загрузится заново.','Вернуть'))return;
const r=await post('/cluster-config',{rollback:true});if(!r.ok){toast('❌ '+esc(r.error||'ошибка'));return;}RDIRTY=false;tick();}
function selNode(h){SEL=h;LS.set('sel',h);if(PAGE!=='nodes')location.hash='#/nodes';else render();}
function nodeClick(e,h){if(e.target.closest('button,a'))return;selNode(h);}

/* ================= model ================= */
function selfNode(d){const h=d.hist||{},m=d.mem||{},b=d.bat||{},g=(d.net||{}).wlan0||{},s=d.self||{};
return {host:'self',name:s.name||'head',role:s.role||'head',kind:s.mode==='windows'?'pc':'phone',online:true,cpu:d.cpu,cores:d.cores||[],cores_kind:d.cores_kind,
tmax:((d.temps||[])[0]||{}).c,temps:d.temps||[],mem_used:m.used,mem_total:m.total,mem_pct:m.total?Math.round(100*m.used/m.total):null,swap_used:m.swap_used,swap_total:m.swap_total,
bat:b.pct,bat_status:b.status,bat_w:b.w,bat_temp:b.temp,bat_hint:b.hint,llama:(d.llama||{}).state,rpc:d.rpc,net:g,wifi_link:d.wifi_link,wifi:d.wifi,uptime_h:d.uptime_h,load:d.load||[],
gpu:d.gpu,disk:d.disk||{},procs:d.procs||[],enabled:d.enabled,freq:d.freq,
hist:{t:h.t||[],cpu:h.cpu||[],mem:h.mem||[],tmax:h.tmax||[],rx:h.rx||[],tx:h.tx||[],tg:h.tg||[]},step:3,url:'#'};}
let _nd=null,_nc=null;
function allNodes(d){if(_nd===d)return _nc;const me=selfNode(d);_nd=d;
_nc=me.role==='head'?[me,...(d.nodes||[]).map(n=>({...n,step:5,kind:n.kind||(n.mode==='windows'?'pc':'phone')}))]:[me];return _nc;}
const isHead=d=>((d||{}).self||{}).role!=='worker';
const pcOf=d=>allNodes(d).find(n=>n.kind==='pc');
function cdesc(c){if(!c)return '—';const w=c.llm_host==='pc'?'💻 голова'+(c.phone_rpc?' + 📱 rpc':''):'📱 голова'+(c.pc_cuda?' + 💻 GPU':'')+(c.pc_cpu?' + 💻 CPU':'');
return w+', -c '+c.ctx+', KV '+(c.kv||'f16')+', -ngl '+c.ngl+(c.ts?', -ts '+c.ts:'');}
function linkName(a){return !a?null:a.link==='usb'?'USB':a.link==='wifi'?'Wi-Fi':a.link==='mixed'?'USB + Wi-Fi':a.link==='none'?'без RPC':a.link;}
function wifiText(n){const w=n.wifi||{};const pct=w.pct??(n.wifi_link!=null?Math.round(100*n.wifi_link/70):null);
if(w.rssi==null&&pct==null)return '—';
const q=w.rssi!=null?(w.rssi>=-55?'отличный':w.rssi>=-67?'хороший':w.rssi>=-75?'средний':'слабый'):(pct>=80?'отличный':pct>=60?'хороший':pct>=40?'средний':'слабый');
return [w.rssi!=null?w.rssi+' dBm':pct+' %',q,w.speed?w.speed+' Мбит/с':null,w.band||null].filter(Boolean).join(' · ');}
function speeds(d){const ll=d.llama||{},mm=ll.m||{},h=d.hist||{};const tgNow=(h.tg||[]).slice(-1)[0]||0;
return {tgNow,avg:mm.tokens_predicted_seconds_total>0?mm.tokens_predicted_total/mm.tokens_predicted_seconds_total:null,
pp:mm.prompt_seconds_total>0?mm.prompt_tokens_total/mm.prompt_seconds_total:null};}

/* problems that need attention: [{lv:'bad'|'warn'|'info', t, p:page}] */
function alerts(d){const A=[],add=(lv,t,p)=>A.push({lv,t,p});const nodes=allNodes(d),ll=d.llama||{},sw=d.switch||{},head=isHead(d);
if(d.crashloop&&sw.state!=='running')add('bad','Модель не запускается: автозапуск остановлен после '+d.crashloop.starts+' падений','config');
else if(sw.state==='failed'&&sw.ended&&Date.now()/1000-sw.ended<1800)add('bad',(sw.title||'Смена ролей')+': не удалось','config');
if(head&&sw.state!=='running'&&!d.crashloop&&ll.state==='down')add('bad','llama-server не отвечает на :8080','llm');
nodes.forEach(n=>{if(!n.online){add('bad','Нет связи с узлом '+n.name,'nodes');return;}
 if(n.mem_pct>=92)add('warn',n.name+': память занята на '+n.mem_pct+' %','nodes');
 if(n.tmax>=70)add('warn',n.name+': температура '+fmt(n.tmax)+' °C','nodes');
 const g=n.gpu||{};if(g.temp>=83)add('warn',n.name+': GPU '+fmt(g.temp)+' °C','nodes');
 if(n.bat!=null&&n.bat<=15&&!/^(charging|full|ac)$/i.test(n.bat_status||''))add('warn',n.name+': батарея '+n.bat+' %','nodes');
 Object.values(n.disk||{}).forEach(v=>{if(v.free_mb!=null&&v.free_mb<1536)add('warn',n.name+': на диске осталось '+gb(v.free_mb)+' ГБ','nodes');});});
const L=d.links;if(L){const u=(L.usb||{}).up,w=(L.wifi||{}).up;
 if(u===false&&w===false)add('bad','Нет связи с ПК: ни USB, ни Wi-Fi','network');
 else if(u===false)add('warn','USB-канал до ПК не работает, RPC идёт по Wi-Fi','network');
 else if(w===false)add('warn','Запасной канал Wi-Fi до ПК не работает','network');
 const a=L.active;if(a&&a.link==='wifi'&&u&&a.mode==='auto')add('info','RPC идёт по Wi-Fi; на USB монитор вернётся сам','network');}
if(!head&&d.rpc!=='up')add(d.enabled===false?'info':'bad',d.enabled===false?'Узел выключен с головы (~/llm/disabled)':'rpc-server не работает','nodes');
const wd=d.watchdog||{};if(wd.state==='fail')add('warn','Сторож: llama-server не ответил на пробу ('+wd.fails+' раз подряд)','llm');
if(head&&d.auth&&!d.auth.enabled)add('info','Панель открыта всем в Wi-Fi — задайте пароль','settings');
return A;}

/* ================= charts ================= */
function spark(arr,color,max){arr=(arr||[]).filter(v=>v!=null);if(arr.length<2)return '<svg></svg>';
const mx=max||Math.max(...arr,1),n=arr.length,W=200,H=30;
const p=arr.map((v,i)=>[(i*W/(n-1)).toFixed(1),(H-2-(H-4)*Math.min(v,mx)/mx).toFixed(1)]);
return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><path d="M0,${H} L${p.map(x=>x.join(',')).join(' L')} L${W},${H}Z" fill="${color}" opacity=".12"/><polyline points="${p.map(x=>x.join(',')).join(' ')}" fill="none" stroke="${color}" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>`;}
function niceMax(v){if(v<=0)return 1;const q=v/4,e=Math.pow(10,Math.floor(Math.log10(q))),f=q/e;return 4*(f<=1?1:f<=2?2:f<=2.5?2.5:f<=5?5:10)*e;}
function chart(el,o){/* o:{series:[{data,color,name}],labels,max,unit} */
if(!el)return;const W=el.clientWidth||340,H=150,L=34,R=6,T=8,B=20,iw=W-L-R,ih=H-T-B;
const all=o.series.flatMap(s=>s.data.filter(v=>v!=null));
const mx=o.max||niceMax(Math.max(...all,o.minMax||1));
const n=Math.max(...o.series.map(s=>s.data.length),2);
const X=i=>L+i*iw/(n-1),Y=v=>T+ih-ih*Math.min(v,mx)/mx;
const grid=css('--line'),dim=css('--dim');
let g='';for(let k=0;k<=4;k++){const v=mx*k/4,y=Y(v);g+=`<line x1="${L}" x2="${W-R}" y1="${y}" y2="${y}" stroke="${grid}" stroke-width="1"/><text x="${L-6}" y="${y+3}" text-anchor="end" font-size="10" fill="${dim}">${v>=100?Math.round(v):+v.toFixed(v<1?2:v<10?1:0)}</text>`;}
const lb=o.labels||[];[0,Math.floor((n-1)/2),n-1].forEach((i,j)=>{if(lb[i])g+=`<text x="${X(i)}" y="${H-4}" text-anchor="${['start','middle','end'][j]}" font-size="10" fill="${dim}">${esc(String(lb[i]).replace(/^(\d\d:\d\d):\d\d$/,'$1'))}</text>`;});
let p='';o.series.forEach(s=>{let d='',a='',first=null,last=null;s.data.forEach((v,i)=>{if(v==null)return;const pt=X(i).toFixed(1)+','+Y(v).toFixed(1);d+=(d?' L':'M')+pt;if(first==null)first=i;last=i;});
if(!d)return;if(o.series.length===1)a=`<path d="${d} L${X(last).toFixed(1)},${T+ih} L${X(first).toFixed(1)},${T+ih}Z" fill="${s.color}" opacity=".12"/>`;
p+=a+`<path d="${d}" fill="none" stroke="${s.color}" stroke-width="1.6" stroke-linejoin="round"/>`;});
if(!all.length)p+=`<text x="${L+iw/2}" y="${T+ih/2}" text-anchor="middle" font-size="12" fill="${dim}">нет данных за этот период</text>`;
el.innerHTML=`<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img">${g}${p}<line class="xh" y1="${T}" y2="${T+ih}" stroke="${dim}" stroke-dasharray="3 3" style="display:none"/></svg><div class="tip"></div>`;
const svg=el.querySelector('svg'),tip=el.querySelector('.tip'),xh=el.querySelector('.xh');
const move=e=>{const r=svg.getBoundingClientRect(),cx=(e.touches?e.touches[0].clientX:e.clientX)-r.left;
const i=Math.max(0,Math.min(n-1,Math.round((cx-L)/iw*(n-1))));xh.setAttribute('x1',X(i));xh.setAttribute('x2',X(i));xh.style.display='';
tip.innerHTML=`<span class="muted">${esc(lb[i]||'')}</span> `+o.series.map(s=>`<b style="color:${s.color}">${fmt(s.data[i],o.dec??1)}</b>`).join(' / ')+' '+esc(o.unit||'');
tip.style.display='block';tip.style.left=Math.min(Math.max(X(i)-tip.offsetWidth/2,0),W-tip.offsetWidth)+'px';tip.style.top='-6px';};
svg.addEventListener('mousemove',move);svg.addEventListener('touchmove',move,{passive:true});
svg.addEventListener('mouseleave',()=>{tip.style.display='none';xh.style.display='none';});}
function winsel(){document.querySelectorAll('.winsel button').forEach(b=>b.classList.toggle('on',+b.dataset.w===WIN));}
document.addEventListener('click',e=>{const b=e.target.closest('.winsel button');if(!b)return;WIN=+b.dataset.w;LS.set('win',WIN);winsel();tick();});

/* ================= shell ================= */
function navInit(){const h=PAGES.map(([id,t,i,hd])=>`<a href="#/${id}" data-p="${id}"${hd?' data-head':''}>${ic(i)}<span>${t}</span><b class="cnt" hidden></b></a>`).join('');
$('nav').innerHTML=h;$('mnav').innerHTML=h;}
function badge(p,n,cls){document.querySelectorAll(`[data-p="${p}"] .cnt`).forEach(b=>{b.hidden=!n;b.textContent=n>9?'9+':n;b.className='cnt'+(cls?' '+cls:'');});}
function route(){const m=location.hash.match(/^#\/?([a-z]+)/);let p=m&&PAGES.some(x=>x[0]===m[1])?m[1]:'overview';
if(D&&!isHead(D)&&PAGES.find(x=>x[0]===p)[3])p='overview';
const changed=p!==PAGE;PAGE=p;
document.querySelectorAll('.page[id^="p-"]').forEach(s=>s.hidden=s.id!=='p-'+p);
document.querySelectorAll('[data-p]').forEach(a=>{const on=a.dataset.p===p;a.classList.toggle('on',on);if(on)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});
$('ptitle').textContent=PAGES.find(x=>x[0]===p)[1];
const ma=document.querySelector('#mnav [data-p="'+p+'"]');if(ma){const nv=$('mnav');nv.scrollLeft=Math.max(0,ma.offsetLeft-nv.clientWidth/2+ma.offsetWidth/2);}
if(changed){scrollTo(0,0);if(p==='events')EVAT=0;}
render();tick();}
addEventListener('hashchange',route);

function chrome(d){const ll=d.llama||{},srv=d.server||{},head=isHead(d),me=allNodes(d)[0];
document.body.classList.toggle('worker',!head);
const st=ll.state,cl=d.crashloop,sw=d.switch||{};
const pl=sw.state==='running'?['warn','перезапуск…']:st==='up'?['ok',ll.slots_busy?'генерирует':'готов']:st==='loading'?['warn','загружается…']:cl?['bad','автозапуск остановлен']:head?['bad','не работает']:['','воркер'];
setHTML('llmpill',head?`<span class="pill ${pl[0]}"><i></i>LLM ${pl[1]}</span>`:`<span class="pill ${d.rpc==='up'?'ok':'bad'}"><i></i>RPC ${d.rpc==='up'?'работает':'остановлен'}</span>`);
const model=(ll.model||srv.model||'').replace(/\.gguf$/,'');setHTML('modelpill',model?`<span class="pill">${ic('box')}${esc(model)}</span>`:'');
$('ts').textContent='обновлено '+(d.ts||'');
document.title=(head?(st==='up'?'● ':'○ '):'')+(PAGES.find(x=>x[0]===PAGE)||['',''])[1]+' · Cluster';
$('chatlink').href=location.protocol+'//'+location.hostname+':8080/';
$('chatlink').hidden=!head&&st!=='up';
if(!head&&d.head_url){$('backlink').hidden=false;$('backlink').href=d.head_url.replace(/\/$/,'')+'/';}
const A=alerts(d).filter(a=>a.lv!=='info');badge('overview',A.length,A.some(a=>a.lv==='bad')?'bad':'');
const seen=+LS.get('evseen',0)||0;const un=(d.events||[]).filter(e=>e.id>seen&&(e.level==='bad'||e.level==='warn'));
badge('events',PAGE==='events'?0:un.length,un.some(e=>e.level==='bad')?'bad':'');
/* sidebar footer */
const a=(d.links||{}).active,sp=speeds(d),au=d.auth||{};
let f=`<div class="r"><span class="sd ${pl[0]||'off'}"></span><span>${head?'LLM '+pl[1]+(st==='up'&&(sp.tgNow||sp.avg)?' · '+fmt(sp.tgNow||sp.avg,1)+' т/с':''):'воркер · '+esc(me.name)}</span></div>`;
if(a)f+=`<div class="r">${ic(a.link==='usb'?'usb':'wifi')}<span>RPC по ${linkName(a)}${(d.links[a.link]||{}).rtt!=null?' · '+fmt(d.links[a.link].rtt)+' мс':''}</span></div>`;
f+=`<div class="r">${ic(au.enabled?'lock':'unlock')}<span>${au.enabled?'вход по паролю':'без пароля'}</span></div>`;
f+=`<div class="r dim"><span>v${esc((d.monitor||{}).version||'')} · ${esc(d.ts||'')}</span></div>`;
f+=`<div class="btns"><button class="btn icon sm" onclick="toggleTheme()" title="Светлая / тёмная тема" aria-label="Сменить тему">${ic('theme')}</button>${au.enabled?`<button class="btn icon sm" onclick="logout()" title="Выйти" aria-label="Выйти">${ic('logout')}</button>`:''}</div>`;
setHTML('sfoot',f);}

const SWIC={ok:'✓',fail:'✕',skip:'–',pending:'',run:''};let SWHIDE=+LS.get('swhide',0)||null;
function swRender(d){const w=d.switch||{},box=$('swbox'),cl=d.crashloop;
if(cl&&w.state!=='running'){box.hidden=false;box.className='card bad';
setHTML(box,`<h3>🛑 Модель не запускается — автозапуск остановлен<span class="spacer"></span><span class="muted num">${esc(cl.at)}</span></h3>
<div class="small">llama-server ${cl.starts} раза подряд погиб при загрузке (Android убивал Termux — почти наверняка не хватает памяти телефона). Чтобы телефон не зависал в цикле, модель больше не запускается сама.</div>
<div class="small muted" style="margin-top:6px">Сейчас: ${esc(cl.cfg)}</div>
<div class="frow" style="margin-top:10px">${cl.good?`<button class="btn primary sm" onclick="rollback()">${ic('undo')}Вернуть рабочую конфигурацию</button><span class="muted small">${esc(cl.good)}</span>`:''}<button class="btn sm" onclick="headAct('restart')">${ic('refresh')}Попробовать снова</button></div>`);
$('rapply').disabled=false;return;}
const show=w.state==='running'||((w.state==='done'||w.state==='failed')&&w.ended&&SWHIDE!==w.started&&Date.now()/1000-w.ended<120);
box.hidden=!show;$('rapply').disabled=w.state==='running';if(!show)return;
const st=w.steps||[],done=st.filter(x=>x.state==='ok'||x.state==='skip').length,run=w.state==='running';
box.className='card '+(run?'':w.state==='done'?'ok':'bad');
const head=run?'⏳ '+esc(w.title)+' — идёт':w.state==='done'?'✅ '+esc(w.title)+' — готово':'❌ '+esc(w.title)+' — не удалось';
let h=`<h3>${head}<span class="spacer"></span><span class="num muted">${mmss(w.sec)}</span>${run?'':`<button class="btn icon sm" style="margin-left:8px" aria-label="Скрыть" onclick="SWHIDE=${w.started};LS.set('swhide',SWHIDE);$('swbox').hidden=true">✕</button>`}</h3>`;
h+='<div class="swsteps">'+st.map(x=>`<div class="swstep ${x.state}"><span class="ic2">${SWIC[x.state]||''}</span><div>${esc(x.label)}${x.detail?`<div class="d">${esc(x.detail)}</div>`:''}</div><span class="num muted small">${x.sec!=null&&x.state!=='skip'?mmss(x.sec):''}</span></div>`).join('')+'</div>';
if(run)h+=`<div class="swbar"><i style="width:${Math.round(100*(done+0.5)/Math.max(st.length,1))}%"></i></div><div class="dim small" style="margin-top:6px">Чат вернётся, когда модель загрузится и ответит на проверочный запрос. Страницу можно закрыть — процесс идёт на телефоне.</div>`;
if(!run&&w.state==='failed'&&w.rollback)h+=`<div class="frow" style="margin-top:10px"><button class="btn primary sm" onclick="rollback()">${ic('undo')}Вернуть рабочую конфигурацию</button><span class="muted small">${esc(w.rollback)}</span></div>`;
setHTML(box,h);}

function render(){const d=D;if(!d||!PAGE)return;const c=$('content');c.style.minHeight=c.offsetHeight+'px';
try{chrome(d);swRender(d);winsel();
({overview:rOverview,nodes:rNodes,llm:rLlm,config:rConfig,network:rNetwork,events:rEvents,settings:rSettings})[PAGE](d);}
catch(e){console.error(e);}finally{requestAnimationFrame(()=>{c.style.minHeight='';});}}
addEventListener('resize',()=>{clearTimeout(window._rz);window._rz=setTimeout(render,150);});

/* ================= overview ================= */
function kpi(label,val,unit,sub,sp){return `<div class="card kpi"><h3>${label}</h3><div class="v num">${val}<span class="u">${unit||''}</span></div><div class="s">${sub||''}</div>${sp||''}</div>`;}
function rOverview(d){const nodes=allNodes(d),me=nodes[0],head=isHead(d),ll=d.llama||{},mm=ll.m||{},h=d.hist||{},srv=d.server||{},c=d.cluster||{},sw=d.switch||{},sp=speeds(d);
/* hero */
const st=ll.state,a=(d.links||{}).active,model=(ll.model||srv.model||'').replace(/\.gguf$/,'');let cls,icn,ttl,sub=[];
if(!head){cls=d.rpc==='up'?'ok':'bad';icn=d.rpc==='up'?'check':'alert';ttl='Воркер кластера';sub.push('rpc-server '+(d.rpc==='up'?'работает':'остановлен'));}
else if(sw.state==='running'){cls='run';icn='loader';ttl='Идёт смена конфигурации';sub.push(esc(sw.title||''));}
else if(d.crashloop){cls='bad';icn='alert';ttl='Модель не запускается';sub.push('автозапуск остановлен после '+d.crashloop.starts+' падений подряд');}
else if(st==='up'){cls='ok';icn='check';ttl=ll.slots_busy?'Кластер генерирует':'Кластер работает';}
else if(st==='loading'){cls='warn';icn='loader';ttl='Модель загружается';}
else{cls='bad';icn='alert';ttl='LLM не работает';sub.push('llama-server не отвечает на :8080');}
if(head&&!sub.length){if(model)sub.push('<b>'+esc(model)+'</b>');if(srv.ctx)sub.push('контекст '+nf(+srv.ctx));sub.push('KV '+esc(srv.kv||'f16'));
 sub.push(c.llm_host==='pc'?'голова — ПК':'голова — телефон');if(a)sub.push('RPC по '+linkName(a));}
let acts='';if(head){if(st==='up')acts+=`<a class="btn primary" href="${esc($('chatlink').href)}" target="_blank" rel="noopener">${ic('chat')}Открыть чат</a>`;
 acts+=`<button class="btn" onclick="headAct('restart')"${sw.state==='running'?' disabled':''}>${ic('refresh')}Перезапустить</button><a class="btn" href="#/config">${ic('sliders')}Конфигурация</a>`;}
else if(d.head_url)acts=`<a class="btn primary" href="${esc(d.head_url.replace(/\/$/,'')+'/')}">${ic('back')}К голове кластера</a>`;
$('ov-hero').className='card hero '+cls;
setHTML('ov-hero',`<div class="st">${ic(icn)}</div><div class="tx"><h2>${ttl}</h2><div class="meta">${sub.map(x=>'<span>'+x+'</span>').join('')}</div></div><div class="acts">${acts}</div>`);
/* KPIs */
const on=nodes.filter(n=>n.online),ramU=on.reduce((s,n)=>s+(n.mem_used||0),0),ramT=on.reduce((s,n)=>s+(n.mem_total||0),0);
const vU=on.reduce((s,n)=>s+((n.gpu||{}).mem_used||0),0),vT=on.reduce((s,n)=>s+((n.gpu||{}).mem_total||0),0);
let k='';
if(head){k+=kpi(ic('zap')+'Генерация',sp.tgNow?fmt(sp.tgNow,1):sp.avg?fmt(sp.avg,1):'—','т/с',sp.tgNow?'сейчас':'средняя за всё время',spark((h.tg||[]).slice(-200),css('--ok')));
 k+=kpi('Промпт',sp.pp?fmt(sp.pp,1):'—','т/с',mm.prompt_tokens_total!=null?nf(mm.prompt_tokens_total)+' токенов всего':'');
 k+=kpi('Сгенерировано',nf(mm.tokens_predicted_total),'',ll.slots_total!=null?'слоты: '+(ll.slots_busy||0)+' / '+ll.slots_total+(mm.requests_deferred?' · в очереди '+mm.requests_deferred:''):'');}
k+=kpi('Узлы',on.length+'<span class="u">/ '+nodes.length+'</span>','',nodes.map(n=>`<span style="color:var(${n.online?'--ok':'--bad'})">●</span> ${esc(n.name).slice(0,16)}`).join(' &nbsp;'));
k+=kpi('Память',gb(ramU),'/ '+gb(ramT)+' ГБ',vT?'VRAM '+gb(vU)+' / '+gb(vT)+' ГБ':'RAM всех узлов',`<div class="bar"><i class="${lvl(100*ramU/(ramT||1),75,90)}" style="width:${100*ramU/(ramT||1)}%"></i></div>`);
setHTML('ov-kpis',k);
/* topology */
setHTML('ov-topo',topo(d));
/* alerts */
const A=alerts(d);
setHTML('ov-acount',A.length?`<span class="tag ${A.some(x=>x.lv==='bad')?'bad':A.some(x=>x.lv==='warn')?'warn':'acc'}">${A.length}</span>`:'');
setHTML('ov-alerts',A.length?A.map(x=>`<a class="alert ${x.lv}" href="#/${x.p}">${ic(x.lv==='info'?'info':'alert')}<span>${esc(x.t)}</span>${ic('chev','go')}</a>`).join(''):`<div class="allok">${ic('check')}Всё в порядке</div><div class="note">${head?'Узлы на связи, модель отвечает'+(d.links?', каналы до ПК работают':''):'rpc-server работает'}.</div>`);
/* nodes */
setHTML('ov-nodes',nodes.map(n=>{const role=n.kind==='pc'?'pc':n.role;
 return `<div class="nrow" onclick="selNode('${esc(n.host)}')"><div class="nm"><span class="dot ${n.online?'on':''}"></span><span class="n">${esc(n.name)}</span><span class="badge ${role}">${role==='pc'?'ПК':role==='head'?'голова':'воркер'}</span></div>`
 +(n.online?`<div class="mini">CPU <b class="num">${fmt(n.cpu)}%</b><div class="bar"><i class="${lvl(n.cpu,70,90)}" style="width:${Math.min(100,n.cpu||0)}%"></i></div></div><div class="mini">RAM <b class="num">${gb(n.mem_used)}/${gb(n.mem_total)}</b><div class="bar"><i class="${lvl(n.mem_pct,75,90)}" style="width:${n.mem_pct||0}%"></i></div></div><div class="mini xt">${n.gpu?'GPU <b class="num">'+fmt(n.gpu.util)+'%</b> · '+fmt(n.gpu.temp)+'°':'темп. <b class="num">'+fmt(n.tmax)+'°</b>'}${n.gpu?`<div class="bar"><i style="width:${Math.min(100,n.gpu.util||0)}%;background:var(--violet)"></i></div>`:''}</div>`
 :'<div class="mini" style="grid-column:2/-1;color:var(--bad)">нет связи</div>')+'</div>';}).join(''));
/* events */
const ev=(d.events||[]).slice().reverse().slice(0,7);
setHTML('ov-events',ev.length?ev.map(evRow).join(''):'<div class="empty">Событий пока нет.</div>');}
function evRow(e){return `<div class="ev"><time>${tstr(e.t)}</time><span class="sd ${e.level==='info'?'info':e.level}"></span><span><span class="k">${esc(KIND[e.kind]||e.kind)}</span>${esc(e.msg)}</span></div>`;}

function topo(d){const nodes=allNodes(d),me=nodes[0],pc=pcOf(d),c=d.cluster||{},L=d.links||{},ll=d.llama||{},head=isHead(d);
const pcHead=c.llm_host==='pc',a=L.active,llst=ll.state==='up'?'ok':ll.state==='loading'?'warn':'bad';
const svc=(st,name,sub)=>`<div class="svc"><span class="sd ${st}"></span><span>${name}</span>${sub?`<span class="dim num">${sub}</span>`:''}</div>`;
const box=(n,isH,svcs)=>`<button class="tbox ${n.online?'':'off'}" onclick="selNode('${esc(n.host)}')"><div class="tb-h">${ic(n.kind==='pc'?'monitor':'phone')}<b>${esc(n.name)}</b>${isH?'<span class="badge head">голова</span>':'<span class="badge '+(n.kind==='pc'?'pc':'')+'">воркер</span>'}</div>`
 +`<div class="tb-m num">${n.online?'CPU '+fmt(n.cpu)+'% · RAM '+gb(n.mem_used)+'/'+gb(n.mem_total)+' ГБ'+(n.gpu?' · VRAM '+gb(n.gpu.mem_used)+'/'+gb(n.gpu.mem_total):''):'нет связи'}</div>${svcs}</button>`;
if(!head)return box(me,false,svc(d.rpc==='up'?'ok':'bad','rpc-server',':50100'));
const ph=[],pcs=[];
if(!pcHead){ph.push(svc(llst,'llama-server',':8080'),svc('ok','монитор',':9090'));}
else{ph.push(svc(llst==='ok'?'ok':llst,'чат → ПК',':8080'));if(c.phone_rpc)ph.push(svc(me.rpc==='up'?'ok':'bad','rpc-server',':50100'));ph.push(svc('ok','монитор',':9090'));}
if(!pc)return `<div class="topo" style="grid-template-columns:1fr">${box(me,true,ph.join(''))}</div>`;
const r=pc.roles||{},run=pc.online&&(pc.rpc_count||0)>0;
const rst=(k,use)=>!use?'off':!pc.online?'bad':r[k]===false?'bad':run?'ok':'bad';
if(!pcHead){pcs.push(svc(rst('rpc-cuda',c.pc_cuda),'rpc-server CUDA',c.pc_cuda?':50111':'не используется'),svc(rst('rpc-cpu',c.pc_cpu),'rpc-server CPU',c.pc_cpu?':50110':'не используется'));}
else pcs.push(svc(pc.online?llst:'bad','llama-server CUDA',':8080'));
pcs.push(svc(pc.online?'ok':'bad','агент ПК',':9090'));
const wire=(k,name,icn)=>{const x=L[k]||{};const st=x.up==null?'':x.up?'ok':'bad';const act=a&&(a.link===k||a.link==='mixed');
 return `<div class="wire ${st}${act?' act':''}" title="${name}: ${x.up?'работает':x.up===false?'нет связи':'…'}"><span class="wl">${ic(icn)}${name}</span><i></i><span class="wr">${x.up?fmt(x.rtt)+' мс':x.up===false?'нет':'…'}</span></div>`;};
const cap=pcHead?'llama-server на ПК':a?'RPC идёт по '+linkName(a):'';
return `<div class="topo">${box(me,!pcHead,ph.join(''))}<div class="wires">${wire('usb','USB','usb')}${wire('wifi','Wi-Fi','wifi')}${cap?`<div class="wcap">${cap}</div>`:''}</div>${box(pc,pcHead,pcs.join(''))}</div>`;}

/* ================= nodes ================= */
function metric(label,val,unit,pct,w,h,cls){return `<div class="m"><div class="l">${label}</div><div class="x num">${val}<small> ${unit||''}</small></div>${pct!=null?`<div class="bar"><i class="${cls??lvl(pct,w,h)}" style="width:${Math.max(0,Math.min(100,pct))}%"></i></div>`:''}</div>`;}
function nodeCard(n,isH,sel){
const role=n.kind==='pc'?'pc':n.role,on=n.online;
let h=`<div class="card node ${on&&n.enabled!==false?'':'off'}${sel?' sel':''}" onclick="nodeClick(event,'${esc(n.host)}')"><div class="top2"><span class="dot ${on?'on':''}"></span><span class="name" title="${esc(n.name)}">${esc(n.name)}</span><span class="badge ${role}">${role==='pc'?'ПК':role==='head'?'голова':'воркер'}</span><span class="spacer"></span>`;
h+=on?`<span class="pill ${(n.role==='head'?n.llama==='up':n.rpc==='up')?'ok':''}">${n.role==='head'?(n.llama==='up'?'LLM ✓':'LLM ✗'):'RPC '+(n.rpc==='up'?'✓'+(n.rpc_count>1?' ×'+n.rpc_count:''):'—')}</span>`:'<span class="pill bad"><i></i>нет связи</span>';
h+='</div>';
if(!on)return h+`<div class="empty">Узел не отвечает${n.kind==='pc'?': проверьте, что ПК включён и запущен cluster-pc.ps1':''}.</div>`+nodeActs(n,isH)+'</div>';
h+='<div class="metrics">'+metric('CPU',fmt(n.cpu,0),'%',n.cpu,70,90)+metric('RAM',gb(n.mem_used),'/ '+gb(n.mem_total)+' ГБ',n.mem_pct,75,90)
+metric('Темп.',fmt(n.tmax,0),'°C',n.tmax==null?null:n.tmax,55,70)+metric(n.bat!=null?'Батарея':'Сеть',n.bat!=null?fmt(n.bat):fmt((n.net||{}).rx_kbs,0),n.bat!=null?'%':'КБ/с',n.bat,null,null,lvlLow(n.bat))+'</div>';
if((n.cores||[]).length)h+=`<div class="cores" title="${n.cores_kind==='freq'?'частота ядер':'загрузка ядер'}">${n.cores.map(v=>`<div><i style="height:${Math.max(2,Math.min(100,v))}%"></i></div>`).join('')}</div>`;
const g=n.gpu;if(g)h+=`<div class="gpu"><div class="t">${esc(g.name||'GPU')}</div><div class="row num"><div><span class="muted">загрузка</span><b>${fmt(g.util)}%</b></div><div><span class="muted">VRAM</span><b>${gb(g.mem_used)}/${gb(g.mem_total)}</b></div><div><span class="muted">темп.</span><b>${fmt(g.temp)}°</b></div><div><span class="muted">мощн.</span><b>${g.w!=null?fmt(g.w,0)+' Вт':'—'}</b></div></div><div class="bar"><i style="width:${g.mem_total?100*g.mem_used/g.mem_total:0}%;background:var(--violet)"></i></div></div>`;
const net=n.net||{};
h+=kvh([['Сеть ↓/↑',fmt(net.rx_kbs,1)+' / '+fmt(net.tx_kbs,1)+' КБ/с'],['Wi-Fi',wifiText(n)],n.bat!=null?['Питание',esc(n.bat_status||'')+(n.bat_w!=null?' · '+fmt(n.bat_w,1)+' Вт':'')]:null,
(n.load||[]).length?['Load',n.load.join(' ')]:null,['Uptime',n.uptime_h!=null?dur(n.uptime_h*3600):'—']]);
return h+nodeActs(n,isH)+'</div>';}
function nodeActs(n,isH){if(!isH||n.host==='self')return '';
if(n.kind==='pc')return '';
const a=n.rpc==='up'?'stop':'start',q=s=>esc(s).replace(/&#39;/g,"\\'");
return `<div class="actions"><button class="btn sm" onclick="nodeAct('${q(n.host)}','${a}','${q(n.name)}')">${ic(a==='stop'?'pause':'play')}${a==='stop'?'Остановить RPC':'Запустить RPC'}</button><button class="btn sm" onclick="nodeAct('${q(n.host)}','promote','${q(n.name)}')">👑 Сделать головой</button><span class="spacer"></span><button class="btn sm danger" aria-label="Убрать узел" onclick="removeNode('${q(n.host)}','${q(n.name)}','${n.kind}')">${ic('trash')}</button></div>`;}
function rNodes(d){const nodes=allNodes(d),me=nodes[0],head=isHead(d);
if(!nodes.find(n=>n.host===SEL))SEL='self';
setHTML('nd-cards',nodes.map(n=>nodeCard(n,head,nodes.length>1&&n.host===SEL)).join(''));
const sn=nodes.find(n=>n.host===SEL)||me,hs=sn.hist||{},cnt=Math.max(2,Math.round(WIN/(sn.step||3))),sl=a=>(a||[]).slice(-cnt),lbl=sl(hs.t);
$('nd-title').textContent='История · '+sn.name;
const C=[];
if(sn.host==='self'&&sn.role==='head')C.push({t:'Скорость генерации',u:'т/с',s:[{data:sl(hs.tg),color:css('--ok')}],cur:fmt((hs.tg||[]).slice(-1)[0],1)});
C.push({t:'CPU',u:'%',max:100,s:[{data:sl(hs.cpu),color:css('--accent')}],cur:fmt(sn.cpu,0)});
C.push({t:'RAM',u:'%',max:100,s:[{data:sl(hs.mem),color:css('--violet')}],cur:fmt(sn.mem_pct,0)});
if(sn.gpu||(hs.gpu||[]).some(v=>v!=null))C.push({t:'GPU',u:'%',max:100,s:[{data:sl(hs.gpu),color:css('--violet')}],cur:fmt((sn.gpu||{}).util,0)});
C.push({t:'Температура',u:'°C',minMax:50,s:[{data:sl(hs.tmax).map(v=>v||null),color:css('--orange')}].concat((hs.gtemp||[]).some(v=>v!=null)?[{data:sl(hs.gtemp),color:css('--violet')}]:[]),cur:fmt(sn.tmax,0),
 legend:(hs.gtemp||[]).some(v=>v!=null)?[['CPU/датчик',css('--orange')],['GPU',css('--violet')]]:null});
C.push({t:'Сеть',u:'КБ/с',legend:[['↓ приём',css('--accent')],['↑ отдача',css('--orange')]],s:[{data:sl(hs.rx),color:css('--accent')},{data:sl(hs.tx),color:css('--orange')}],cur:fmt((sn.net||{}).rx_kbs,1)+' / '+fmt((sn.net||{}).tx_kbs,1)});
const key=C.map(c=>c.t).join('|')+'|'+sn.host;
if($('nd-charts')._k!==key){$('nd-charts')._k=key;$('nd-charts').innerHTML=C.map((c,i)=>`<div class="card"><h3>${c.t}<span class="spacer"></span>${c.legend?'<span class="legend">'+c.legend.map(l=>`<span><i style="background:${l[1]}"></i>${l[0]}</span>`).join('')+'</span>':''}</h3><div class="cur num" id="ndc${i}"></div><div class="chart" id="ndch${i}"></div></div>`).join('');}
C.forEach((c,i)=>{$('ndc'+i).innerHTML=c.cur+'<small> '+c.u+'</small>';chart($('ndch'+i),{series:c.s,labels:lbl,max:c.max,minMax:c.minMax,unit:c.u});});
$('nd-pn').textContent='· '+sn.name;$('nd-sn').textContent='· '+sn.name;
const pr=sn.procs||[];setHTML('nd-procs',pr.length?'<table><tr><th>процесс</th><th class="r">RAM</th></tr>'+pr.map(p=>`<tr><td>${esc(p.name)}</td><td class="r">${p.mb>=1024?gb(p.mb)+' ГБ':p.mb+' МБ'}</td></tr>`).join('')+'</table>':'<div class="empty">нет данных</div>');
let sy='';for(const[kk,v]of Object.entries(sn.disk||{})){const u=Math.round(100*(1-v.free_mb/v.total_mb));
sy+=kvh([[kk==='root'?'Система':'Данные',gb(v.free_mb)+' ГБ свободно из '+gb(v.total_mb)]])+`<div class="bar" style="margin-bottom:12px"><i class="${lvl(u,70,85)}" style="width:${u}%"></i></div>`;}
sy+=kvh([['Swap',sn.swap_total?sn.swap_used+' / '+sn.swap_total+' МБ':'—'],['Частоты',(sn.freq||[]).some(x=>x)?sn.freq.map(x=>x??'?').join(' / ')+' МГц':'—'],
['Датчики',(sn.temps||[]).slice(0,4).map(t=>esc(t.zone)+' '+fmt(t.c,0)+'°').join(', ')||'—'],sn.bat_temp?['Батарея',fmt(sn.bat_temp,1)+' °C']:null]);
if(sn.bat_hint)sy+=`<div class="dim small" style="margin-top:8px">${esc(sn.bat_hint)}</div>`;
setHTML('nd-sys',sy);}

/* ================= model ================= */
const LINKOF=p=>p===50120||p===50121?'USB':p===50110||p===50111?'Wi-Fi':'';
const PAIR=p=>({50120:'cuda',50111:'cuda',50121:'cpu',50110:'cpu'})[p]||p;
function rLlm(d){const ll=d.llama||{},mm=ll.m||{},srv=d.server||{},h=d.hist||{},sp=speeds(d),sw=d.switch||{},model=ll.model||srv.model;
const st=ll.state;
let k=kpi('Состояние',st==='up'?(ll.slots_busy?'генерирует':'готов'):st==='loading'?'загрузка':d.crashloop?'остановлен':'не работает','',st==='up'?'отвечает на :8080':st==='loading'?'веса загружаются':'llama-server не отвечает');
k+=kpi('Генерация',sp.tgNow?fmt(sp.tgNow,1):sp.avg?fmt(sp.avg,1):'—','т/с',sp.avg?'средняя '+fmt(sp.avg,2)+' т/с':'');
k+=kpi('Промпт',sp.pp?fmt(sp.pp,1):'—','т/с',mm.prompt_tokens_total!=null?nf(mm.prompt_tokens_total)+' токенов':'');
k+=kpi('Слоты',ll.slots_total!=null?(ll.slots_busy||0)+'<span class="u">/ '+ll.slots_total+'</span>':'—','',mm.requests_deferred?'в очереди '+mm.requests_deferred:'запросов в работе: '+(mm.requests_processing??'—'));
k+=kpi('Контекст',srv.ctx?nf(+srv.ctx):'—','',ll.n_ctx!=null?nf(ll.n_ctx)+' на слот':'');
setHTML('llm-kpis',k);
const busy=sw.state==='running';
setHTML('llm-acts',st==='down'&&!busy?`<button class="btn sm primary" onclick="headAct('restart')">${ic('play')}Запустить</button>`
:`<button class="btn sm" onclick="headAct('restart')"${busy?' disabled':''}>${ic('refresh')}Перезапуск</button><button class="btn sm danger" onclick="headAct('stop')"${busy||st==='down'?' disabled':''}>${ic('stop')}Стоп</button>`);
setHTML('llm-info',kvh([['Модель',esc(model||'—')],['Где работает',srv.mode==='pc'?'💻 ПК (llama-server CUDA)':srv.mode==='termux'?'📱 телефон · Termux (start-head.sh)':srv.mode==='systemd'?'📱 systemd':'—'],
['Контекст',(srv.ctx?nf(+srv.ctx)+' всего':'—')+(ll.n_ctx!=null?' · '+nf(ll.n_ctx)+' на слот':'')],['KV-кэш / flash attn',esc((srv.kv||'f16')+' / '+(srv.fa||'auto'))],
['-ngl / -ts',esc((srv.ngl??'—')+' / '+(srv.ts??'—'))],['Потоки',esc(srv.threads??'—')],['Средняя генерация',sp.avg?fmt(sp.avg,2)+' т/с':'—'],['Обработка промпта',sp.pp?fmt(sp.pp,1)+' т/с':'—'],
['Всего сгенерировано',nf(mm.tokens_predicted_total)+' токенов'],['Сборка',esc(ll.build||'—')]]));
const cnt=Math.max(2,Math.round(WIN/3)),tg=(h.tg||[]).slice(-cnt);
$('llm-tgnow').innerHTML=fmt(sp.tgNow,1)+'<small> т/с сейчас</small>';
chart($('llm-chart'),{series:[{data:tg,color:css('--ok')}],labels:(h.t||[]).slice(-cnt),unit:'т/с'});
/* rpc */
const act=(d.links||{}).active;const reps=act&&act.eps&&act.eps.length&&srv.mode!=='pc'?(srv.rpc||[]).map(e=>{const p=+e.split(':')[1];const x=act.eps.find(y=>LINKOF(+y.split(':')[1])&&PAIR(+y.split(':')[1])===PAIR(p));return x||e;}):(srv.rpc||[]);
setHTML('llm-rpc',`<table><tr><th>адрес</th><th>устройство</th><th class="r">статус</th></tr>`+(reps.length?reps.map(e=>{const p=+e.split(':')[1],lk=LINKOF(p);const nn=(d.nodes||[]).find(n=>e.startsWith(n.host+':')||(n.kind==='pc'&&e.startsWith('127.0.0.1')));
 const what=PAIR(p)==='cuda'?'GPU (CUDA)':PAIR(p)==='cpu'?'CPU':'';const ok=nn&&nn.online&&nn.rpc==='up';
 return `<tr><td class="num">${esc(e)}${lk?' <span class="tag">'+lk+'</span>':''}</td><td>${nn?esc(nn.name.replace(/\s*\(.*/,''))+(what?' · '+what:''):'<span class="dim">?</span>'}</td><td class="r" style="color:var(${nn?(ok?'--ok':'--bad'):'--muted'})">${nn?(ok?'✓':'✗'):'?'}</td></tr>`;}).join(''):'<tr><td colspan="3" class="dim">только голова (без --rpc)</td></tr>')+'</table>');
/* watchdog */
const w=d.watchdog||{};
setHTML('llm-wd',(w.last?`<div class="frow" style="margin-bottom:10px"><span class="pill ${w.state==='ok'?'ok':w.state==='restarted'?'warn':'bad'}"><i></i>${w.state==='ok'?'отвечает':w.state==='restarted'?'перезапустил llama-server':'не отвечает'}</span><span class="muted small">последняя проба ${esc(w.last)}${w.ms!=null?' · '+fmt(w.ms/1000,1)+' с':''}</span></div>`:'<div class="empty">Первая проба — через 2 мин после запуска монитора.</div>')
+kvh([['Неудачных проб подряд',w.fails??0],['Последний перезапуск',w.restarted?tstr(w.restarted):'не было']])
+'<p class="note" style="margin-top:10px">Раз в 2 минуты сторож просит у модели 1 токен. Если llama-server не отвечает 2 раза подряд, сторож перезапускает его (не чаще раза в 10 минут). Пробы не считаются чатом.</p>');
/* model file */
const mi=d.model_info;
setHTML('llm-model',mi?kvh([['Файл',esc(mi.name)],['Размер',gb(mi.mb)+' ГБ'],['Архитектура',esc(mi.arch)],['Слоёв',mi.n_layer],['Обучена на контексте',mi.n_ctx_train?nf(mi.n_ctx_train):'—'],['KV на токен',mi.kv_elems?nf(mi.kv_elems*mi.n_layer)+' значений':'—']])
+'<p class="note" style="margin-top:10px">Модель меняется в <code class="inl">~/llm/server.args</code> на телефоне (ключ <code class="inl">-m</code>), остальные параметры — в разделе «Конфигурация».</p>'
:'<div class="empty">Заголовок GGUF не прочитан: файл модели недоступен монитору.</div>');
setHTML('llm-args',`<code>${esc(srv.args||'—')}</code><p class="note" style="margin-top:10px">${srv.mode==='pc'?'Аргументы llama-server на ПК (llm.args).':'Из <code class="inl">~/llm/server.args</code>. Порты --rpc (USB или Wi-Fi) подставляет start-head.sh при каждом запуске.'}</p>`);}

/* ================= config (cluster roles) ================= */
let RC=null,RDIRTY=false,RAPPLY=false;
const PRESETS=[
 ['📱 + 💻 GPU + CPU',{llm_host:'phone',pc_cuda:true,pc_cpu:true,phone_rpc:false,ngl:'99',ts:'13,7'}],
 ['📱 + 💻 GPU',{llm_host:'phone',pc_cuda:true,pc_cpu:false,phone_rpc:false,ngl:'99',ts:''}],
 ['📱 один',{llm_host:'phone',pc_cuda:false,pc_cpu:false,phone_rpc:false,ngl:'0',ts:''}],
 ['💻 один (CUDA)',{llm_host:'pc',phone_rpc:false,ngl:'20',ts:''}],
 ['💻 + 📱',{llm_host:'pc',phone_rpc:true,ngl:'99',ts:'3,1'}]];
const FKEYS=['ngl','ts','ctx','threads','kv','fa','np','link','draft'],CKEYS=['pc_cuda','pc_cpu','phone_rpc'];
function presetList(){return PRESETS.map(p=>({name:p[0],cfg:p[1],builtin:true})).concat(((D||{}).presets||[]).map(p=>({name:p.name,cfg:p.cfg})));}
function formSet(c){const sd=$('f_draft');if(c.draft&&![...sd.options].some(o=>o.value===c.draft))sd.add(new Option(c.draft.split('/').pop(),c.draft));
FKEYS.forEach(k=>{if(k in c)$('f_'+k).value=c[k]??'';});if(!$('f_link').value)$('f_link').value='auto';if(!$('f_kv').value)$('f_kv').value='f16';if(!$('f_fa').value)$('f_fa').value='auto';
CKEYS.forEach(k=>{if(k in c)$('f_'+k).checked=!!c[k];});}
function rolesInit(c){if(RDIRTY||!c)return;RC={...c};formSet(RC);rolesView();}
function rolesRead(){FKEYS.forEach(k=>RC[k]=$('f_'+k).value.trim());CKEYS.forEach(k=>RC[k]=$('f_'+k).checked);}
function setCtx(v){$('f_ctx').value=v;if(v>8192&&$('f_kv').value==='f16')$('f_kv').value='q8_0';if(v>8192&&!$('f_np').value)$('f_np').value='1';RDIRTY=true;rolesView();}
function kvTxt(){const fa=RC.kv!=='f16'?'on':RC.fa;return (fa!=='auto'?' -fa '+fa:'')+(RC.kv!=='f16'?' -ctk '+RC.kv+' -ctv '+RC.kv:'')+(RC.np?' -np '+RC.np:'');}
function setHost(h){if(!RC)return;RC.llm_host=h;RDIRTY=true;rolesView();}
function preset(i){const p=presetList()[i];if(!p||!RC)return;Object.assign(RC,p.cfg);RDIRTY=true;formSet(p.cfg);rolesView();}
function resetRoles(){RDIRTY=false;rolesInit((D||{}).cluster);}
function rolesView(){if(!RC)return;const ph=RC.llm_host==='phone';
document.querySelectorAll('#roles .opt').forEach(b=>b.classList.toggle('on',b.dataset.h===RC.llm_host));
$('c_pc_cuda').classList.toggle('dis',!ph);$('c_pc_cpu').classList.toggle('dis',!ph);$('c_phone_rpc').classList.toggle('dis',ph);$('c_link').classList.toggle('dis',!ph);$('c_draft').classList.toggle('dis',!ph);
rolesRead();
const LK={auto:'USB или Wi-Fi',usb:'USB',wifi:'Wi-Fi'}[RC.link||'auto'];
const eps=[RC.pc_cuda&&'ПК GPU ('+LK+')',RC.pc_cpu&&'ПК CPU ('+LK+')'].filter(Boolean);
const np=+RC.np||(RC.np===''?4:1);$('f_slot').value=RC.ctx?Math.floor(+RC.ctx/np).toLocaleString('ru')+(RC.np?'':' (np=4?)'):'';
if(RC.kv!=='f16'){$('f_fa').value='on';RC.fa='on';}
let pv;if(ph){pv='📱 llama-server -t '+RC.threads+' -c '+RC.ctx+' -ngl '+RC.ngl+kvTxt()+(RC.ts&&eps.length?' -ts '+RC.ts:'')+(eps.length?'\n   --rpc '+eps.join(', '):'\n   (без RPC, только телефон)');
if(RC.draft)pv+=eps.length?'\n   -md '+RC.draft.split('/').pop()+' → '+(RC.pc_cpu?'ПК CPU':'ПК GPU'):'\n   (черновик -md только с ПК-воркером — выключен)';
pv+='\n💻 '+([RC.pc_cuda&&'rpc-cuda',RC.pc_cpu&&'rpc-cpu'].filter(Boolean).join(' + ')||'ничего');}
else{pv='💻 llama-server (CUDA) -c '+RC.ctx+' -ngl '+RC.ngl+kvTxt()+(RC.phone_rpc&&RC.ts?' -ts '+RC.ts:'')+(RC.phone_rpc?'\n   --rpc телефон:50100':'')+'\n📱 '+(RC.phone_rpc?'rpc-server :50100 -t '+RC.threads:'только монитор')+', чат :8080 → ПК';}
$('rprev').textContent=pv;
$('rhint').textContent=ph?'-ts делит слои между: '+[...(RC.pc_cuda?['ПК GPU']:[]),...(RC.pc_cpu?['ПК CPU']:[]),'телефон'].join(' : '):'-ts делит слои между: ПК GPU'+(RC.phone_rpc?' : телефон':'')+' · модель 4.7 ГБ, VRAM 4 ГБ — без телефона ставьте -ngl ~20';
$('rdirty').textContent=RAPPLY?'применяется…':RDIRTY?'есть несохранённые изменения':'';$('rreset').hidden=!RDIRTY||RAPPLY;memRender();presetsRender();}
/* memory fit: weights share + KV cache + buffers per device vs what it has. Rough (±10%), but it
   catches configs that cannot load (7B on the phone alone kills Termux). */
const KVB={f16:2,q8_0:34/32,q4_0:18/32};
function memPlan(c){const d=D||{},mi=d.model_info;if(!mi||!mi.n_layer||!c)return null;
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
PH.share=1-off;PH.extra=emb+(off>=1?0:emb);if(rpc.length&&off>=1)rpc[rpc.length-1].extra=emb;
if(c.draft&&rpc.length){const dd=rpc[rpc.length-1];dd.extra=(dd.extra||0)+830+Math.round(6144*ctx*(KVB[c.kv]||2)/2**20);}  /* 0.5B Q8_0 draft: weights + compute + its own KV */
devs=[...rpc,PH];}
else{const gp=[GPU,...(c.phone_rpc?[PH]:[])];split(gp,ngl);PCR.share=1-ngl;PCR.extra=emb+(ngl>=1?0:emb);if(ngl>=1)GPU.extra=emb;devs=[...gp,PCR];}
return devs.map(x=>({name:x.name,share:x.share,need:Math.round(lay*x.share+kv*x.share+(x.extra||0)+x.buf),budget:x.budget})).filter(x=>x.share>0||x.extra);}
function memFit(p){if(!p)return null;return {bad:p.filter(x=>x.budget&&x.need>x.budget),warn:p.filter(x=>x.budget&&x.need<=x.budget&&x.need>0.92*x.budget)};}
function memRender(){const p=memPlan(RC),el=$('memplan');if(!el)return;
if(!p){setHTML(el,'');return;}const f=memFit(p);
let h='<div class="mp">'+p.map(x=>{const pct=x.budget?Math.min(100,100*x.need/x.budget):0,cls=!x.budget?'':x.need>x.budget?'hot':x.need>0.92*x.budget?'warn':'';
return `<span>${x.name}</span><div class="bar"><i class="${cls}" style="width:${pct}%"></i></div><span class="num">${gb(x.need)} / ${x.budget?gb(x.budget):'?'} ГБ</span>`;}).join('')+'</div>';
if(f.bad.length)h+=`<div class="mpw">⚠ Не влезет в память: ${f.bad.map(x=>x.name+' — нужно ~'+gb(x.need)+' ГБ, есть ~'+gb(x.budget)+' ГБ').join('; ')}. Модель не загрузится, телефон может зависнуть. Уменьшите контекст, включите q8_0/q4_0 KV или разделите слои на ПК.</div>`;
else if(f.warn.length)h+=`<div class="mpw warn">Впритык: ${f.warn.map(x=>x.name).join(', ')} — запас меньше 8%.</div>`;
h+=`<div class="dim small" style="margin-top:4px">оценка: веса ${esc(((D||{}).model_info||{}).name||'')} по доле слоёв + KV-кэш + буферы</div>`;
setHTML(el,h);}
function presetsRender(){const ps=presetList(),el=$('presets'),key=JSON.stringify(ps.map(p=>[p.name,!!p.builtin]));
if(el._k!==key){el._k=key;el.innerHTML=ps.map((p,i)=>`<span class="pbtn"><button class="btn sm" data-i="${i}" onclick="preset(${i})"></button>${p.builtin?'':`<button class="btn sm" title="Удалить пресет" aria-label="Удалить пресет" onclick="presetDel(${i})">×</button>`}</span>`).join('')
+`<button class="btn sm ghost" onclick="presetSave()">${ic('plus')}Сохранить текущие</button>`;}
el.querySelectorAll('button[data-i]').forEach(b=>{const p=ps[+b.dataset.i];const pf=RC&&memFit(memPlan({...RC,...p.cfg}));const no=pf&&pf.bad.length;b.classList.toggle('nofit',!!no);
b.title=no?'Не влезет в память: '+pf.bad.map(x=>x.name).join(', '):(p.builtin?'':'Ваш пресет: '+cdesc({...RC,...p.cfg}));b.textContent=(p.builtin?'':'★ ')+p.name+(no?' ⚠':'');});}
async function presetSave(){if(!RC)return;rolesRead();const name=await ask('Сохранить пресет','Текущие поля панели: '+esc(cdesc(RC))+'\nМодель в пресет не входит.','Сохранить',false,'');
if(!name)return;const cfg={llm_host:RC.llm_host};CKEYS.concat(FKEYS).forEach(k=>cfg[k]=RC[k]);
const r=await post('/presets',{action:'save',name,cfg});toast(r.ok?'Пресет «'+esc(name)+'» сохранён':'❌ '+esc(r.error||'ошибка'));tick();}
async function presetDel(i){const p=presetList()[i];if(!p||!await ask('Удалить пресет?','«'+esc(p.name)+'»','Удалить',true))return;
const r=await post('/presets',{action:'delete',name:p.name});toast(r.ok?'Пресет удалён':'❌ '+esc(r.error||''));tick();}
async function applyRoles(){if(!RC)return;rolesRead();const mf=memFit(memPlan(RC));
if(mf&&mf.bad.length){if(!await ask('Эта конфигурация не влезет в память','⚠ '+mf.bad.map(x=>esc(x.name)+': нужно ~'+gb(x.need)+' ГБ, есть ~'+gb(x.budget)+' ГБ').join('\n')+'\n\nМодель не загрузится, телефон может зависнуть. Всё равно применить?','Всё равно применить',true))return;}
else if(!await ask('Применить конфигурацию?',esc(cdesc(RC))+'\n\nllama-server перезапустится, модель загрузится заново (1–3 мин).','Применить'))return;
$('rapply').disabled=true;$('rlog').textContent='…';
const r=await post('/cluster-config',RC);if(!r.ok){$('rlog').textContent='❌ '+(r.error||'ошибка');$('rapply').disabled=false;return;}
RAPPLY=true;rolesView();tick();scrollTo({top:0,behavior:'smooth'});
clearInterval(actTimer);actTimer=setInterval(async()=>{try{const s=await getj('/node-action-status');$('rlog').textContent=s.log.join('\n');
if(s.state!=='running'){clearInterval(actTimer);RDIRTY=false;RAPPLY=false;$('rlog').textContent+='\n'+(s.state==='done'?'✅ готово':'❌ ошибка');rolesView();tick();}}catch(e){}},1500);}
document.addEventListener('input',e=>{if(e.target.closest&&e.target.closest('#roles')&&RC){RDIRTY=true;rolesView();}});
function rConfig(d){if(!d.cluster){setHTML('cf-cur','<div class="empty">Нет данных о ролях (это не голова).</div>');return;}
const c=d.cluster,g=d.cluster_good,same=g&&cdesc(g.cfg)===cdesc(c),a=(d.links||{}).active;
setHTML('cf-cur',`<div class="cfgdesc">${esc(cdesc(c))}</div>`+kvh([['Связь с ПК',{auto:'авто: USB, при обрыве Wi-Fi',usb:'только USB',wifi:'только Wi-Fi'}[c.link||'auto']+(a?' · сейчас '+linkName(a):'')],
['Flash attention / слоты',esc((c.fa||'auto')+' / '+(c.np||'авто'))],['Потоки телефона',esc(c.threads)]]));
setHTML('cf-good',g?`<div class="cfgdesc">${esc(g.desc)}</div>`+(same?`<span class="tag ok">${ic('check')}совпадает с текущей</span>`:`<div class="frow"><button class="btn sm" onclick="rollback()">${ic('undo')}Вернуть её</button><span class="muted small">текущая отличается</span></div>`)
+'<p class="note" style="margin-top:10px">Последняя конфигурация, которая загрузилась и ответила на проверочный запрос. Если новая не запустится, монитор предложит вернуть её, а при цикле падений вернёт сам.</p>'
:'<div class="empty">Появится после первого успешного «Применить».</div>');
const w=d.watchdog||{};$('wdog').textContent=w.last?'сторож: '+(w.state==='ok'?'✓ отвечает':w.state==='restarted'?'↻ перезапустил':'✗ не отвечает')+' · '+w.last:'';
rolesInit(c);if(RC)presetsRender();}

/* ================= network ================= */
function rNetwork(d){const L=d.links;$('nw-none').hidden=!!L;$('nw-body').hidden=!L;if(!L)return;
const a=L.active,pc=pcOf(d)||{},pl=pc.links||{},me=allNodes(d)[0],c=d.cluster||{};
const lc=(k,name,icn,how,ports)=>{const x=L[k]||{},act=a&&(a.link===k||a.link==='mixed');const st=x.up==null?['','проверка…']:x.up?['ok','работает']:['bad','нет связи'];
 return `<div class="card lcard${act?' act':''}"><div class="lh">${ic(icn)}<b>${name}</b><span class="pill ${st[0]}"><i></i>${st[1]}</span>${act?'<span class="tag ok">RPC сейчас здесь</span>':''}<span class="spacer"></span>${k==='usb'?'<span class="tag acc">основной</span>':'<span class="tag">запасной</span>'}</div>
 <div class="lbig num">${x.rtt!=null?fmt(x.rtt):'—'}<small> мс</small></div><div class="muted small" style="margin:2px 0 10px">${x.avg!=null?'медиана за минуту ~'+fmt(x.avg)+' мс':'нет ответов за минуту'}${x.since?' · '+(x.up?'на связи':'нет связи')+' с '+esc(x.since):''}</div>`+kvh([['Как',how],['Порты RPC',ports]])+'</div>';};
setHTML('nw-links',lc('usb','USB','usb','adb reverse по кабелю','50120 → CUDA, 50121 → CPU')+lc('wifi','Wi-Fi','wifi','ssh -R туннели на sshd телефона :8022','50111 → CUDA, 50110 → CPU'));
const mode={auto:'авто: USB, при обрыве Wi-Fi',usb:'только USB',wifi:'только Wi-Fi'}[(a&&a.mode)||c.link||'auto'];
const rows=[['Режим',mode]];
if(c.llm_host==='pc')rows.push(['llama-server','на ПК, чат :8080 телефона ведёт туда']);
else if(a){rows.push(['llama-server запущен',(linkName(a)||'—')+(a.at?' · в '+a.at:'')]);rows.push(['Почему',a.why==='auto:cold'?'холодный кэш весов → Wi-Fi':a.why==='auto:usb-down'?'USB не отвечал → Wi-Fi':a.why==='auto:usb'?'USB отвечает, кэш тёплый':esc(a.why||a.mode||'—')]);
 if(a.eps&&a.eps.length)rows.push(['Адреса',esc(a.eps.join(', '))]);}
if(a&&a.key)rows.push(['Кэш весов на ПК',(L.warm?'тёплый — перезапуск пойдёт по USB':'холодный — первая загрузка по Wi-Fi')+(pl.rpc_cache_mb!=null?' · '+gb(pl.rpc_cache_mb)+' ГБ':'')]);
let h=kvh(rows);
if(a&&a.link==='wifi'&&(L.usb||{}).up&&a.mode==='auto'&&L.warm)h+=`<div class="hint">USB доступен — монитор сам вернётся на него, когда USB простоит 2 мин и модель 2 мин без запросов.<div style="margin-top:8px"><button class="btn sm" onclick="headAct('restart')">${ic('usb')}На USB сейчас</button></div></div>`;
if(L.event)h+=`<div class="hint info">${esc(L.event)}</div>`;
h+=`<p class="note" style="margin-top:10px">Холодная загрузка (гигабайты весов) всегда идёт по Wi-Fi: под такой нагрузкой adb по USB падал. Режим меняется в «Конфигурации».</p>`;
setHTML('nw-active',h);
setHTML('nw-leg',`<span><i style="background:${css('--ok')}"></i>USB</span><span><i style="background:${css('--accent')}"></i>Wi-Fi</span>`);
const n=Math.max((L.usb.hist||[]).length,(L.wifi.hist||[]).length);
chart($('nw-chart'),{series:[{data:L.usb.hist||[],color:css('--ok')},{data:L.wifi.hist||[],color:css('--accent')}],labels:Array.from({length:n},(_,i)=>i===n-1?'сейчас':'−'+mmss((n-1-i)*5)),minMax:20,unit:'мс',dec:0});
const rv=pl.reverse,tn=pl.tunnels,has=(arr,p)=>arr==null?'<span class="dim">?</span>':arr.includes(String(p))?'<span style="color:var(--ok)">✓</span>':'<span style="color:var(--bad)">✗</span>';
const P=[['rpc-server CUDA',50120,50111,'50111'],['rpc-server CPU',50121,50110,'50110'],['агент ПК (monitor-pc.py)',9092,9091,'9090']];
setHTML('nw-ports',`<table><tr><th>что</th><th class="r">USB</th><th class="r">Wi-Fi</th><th class="r">на ПК</th></tr>`+P.map(r=>`<tr><td>${r[0]}</td><td class="r num">${r[1]} ${has(rv,r[1])}</td><td class="r num">${r[2]} ${has(tn,r[2])}</td><td class="r num">${r[3]}</td></tr>`).join('')+'</table>'
+kvh([['ПК: телефон в adb',pl.adb==null?'—':pl.adb==='device'?'<span style="color:var(--ok)">подключён</span>':esc(pl.adb)],['ПК: роль usb',pl.usb_role==null?'—':pl.usb_role?'включена':'на паузе']].map(r=>r))
+'<p class="note" style="margin-top:10px">Все каналы открывает сам ПК: входящие соединения из сети ему закрыты. ✓ — канал виден со стороны ПК (обновляется раз в 30 с).</p>');
const mn=me.net||{},pn=pc.net||{};
setHTML('nw-wifi',kvh([['📱 '+esc(me.name),wifiText(me)],['💻 '+esc((pc.name||'ПК').replace(/\s*\(.*/,'')),wifiText(pc)],['📱 трафик ↓/↑',fmt(mn.rx_kbs,1)+' / '+fmt(mn.tx_kbs,1)+' КБ/с'],['💻 трафик ↓/↑',fmt(pn.rx_kbs,1)+' / '+fmt(pn.tx_kbs,1)+' КБ/с']])
+'<p class="note" style="margin-top:10px">Wi-Fi на телефоне без root не выводится из энергосбережения, поэтому пинг по Wi-Fi скачет. USB быстрее примерно в 1,4 раза.</p>');}

/* ================= journal ================= */
let EVT=LS.get('evtab','events'),EVPAUSE=false,EVAT=0,EVDATA=null,LOGD={},PCLOGS=null,PCROLE=LS.get('pcrole','rpc-cuda'),EVBUSY=false;
function evTab(t){EVT=t;LS.set('evtab',t);EVAT=0;rEvents(D);}
function evPause(){EVPAUSE=!EVPAUSE;if(!EVPAUSE)EVAT=0;rEvents(D);}
document.addEventListener('click',e=>{const b=e.target.closest('#ev-tabs button');if(b)evTab(b.dataset.t);});
document.addEventListener('change',e=>{if(e.target.id==='ev-filter')renderEv();if(e.target.id==='ev-pcrole'){PCROLE=e.target.value;LS.set('pcrole',PCROLE);EVAT=0;rEvents(D);}});
function rEvents(d){if(!d)return;if(EVT==='pc'&&!isHead(d))EVT='events';
LS.set('evseen',d.ev_last||0);badge('events',0);
document.querySelectorAll('#ev-tabs button').forEach(b=>b.classList.toggle('on',b.dataset.t===EVT));
$('ev-filter').hidden=EVT!=='events';$('ev-pcrole').hidden=EVT!=='pc';
$('ev-pause').innerHTML=EVPAUSE?ic('play')+'Продолжить':ic('pause')+'Пауза';
if(!EVPAUSE&&!EVBUSY&&Date.now()-EVAT>2500){EVAT=Date.now();loadEv();}
renderEv();}
async function loadEv(){EVBUSY=true;try{
if(EVT==='events'){const j=await getj('/api/events?n=400');EVDATA=j.events||[];}
else if(EVT==='pc'){if(!PCLOGS){const j=await getj('/api/log?name=pc');PCLOGS=j.ok?(j.logs||[]):[];if(!j.ok)LOGD['pc:'+PCROLE]=j;
 const sel=$('ev-pcrole');const roles=PCLOGS.length?PCLOGS.map(x=>x.role):['rpc-cuda','rpc-cpu','usb','tun-cuda','tun-cpu','tun-mon','mon','llm','tun-llm'];
 if(!roles.includes(PCROLE))PCROLE=roles[0];sel.innerHTML=roles.map(r=>`<option value="${r}"${r===PCROLE?' selected':''}>${r}</option>`).join('');if(!j.ok){EVBUSY=false;renderEv();return;}}
 LOGD['pc:'+PCROLE]=await getj('/api/log?name=pc:'+encodeURIComponent(PCROLE)+'&n=400');}
else LOGD[EVT]=await getj('/api/log?name='+EVT+'&n=400');}catch(e){}EVBUSY=false;if(PAGE==='events')renderEv();}
function logCls(l){return /error|fail|exited|abort|denied|refused|ошибк|не удалось|traceback/i.test(l)?'e':/warn|timeout|retry|lost|не отвеча/i.test(l)?'w':/^== |^\[.*\] start/.test(l)?'s':'';}
function renderEv(){if(PAGE!=='events')return;const body=$('ev-body');
if(EVT==='events'){const f=$('ev-filter').value;let ev=(EVDATA||(D||{}).events||[]).slice().reverse();
 if(f==='!')ev=ev.filter(e=>e.level==='bad'||e.level==='warn');else if(f)ev=ev.filter(e=>e.kind===f);
 $('ev-meta').textContent=EVDATA?ev.length+' из '+EVDATA.length:'';
 setHTML(body,ev.length?'<table class="evtable"><tr><th>время</th><th>тип</th><th>событие</th></tr>'+ev.map(e=>`<tr><td>${tstr(e.t)}</td><td><span class="sd ${e.level==='info'?'info':e.level}"></span> <span class="muted">${esc(KIND[e.kind]||e.kind)}</span></td><td>${esc(e.msg)}</td></tr>`).join('')+'</table>'
 :'<div class="empty">Событий нет'+(f?' с таким фильтром':'')+'. Монитор записывает смену состояния модели, узлов и каналов, действия сторожа, смену ролей и входы в панель.</div>');return;}
const name=EVT==='pc'?'pc:'+PCROLE:EVT,j=LOGD[name];
$('ev-meta').textContent=j&&j.ok?(j.lines.length+' строк'+(j.size!=null?' · '+(j.size>1048576?gb(j.size/1024)+' МБ':Math.round(j.size/1024)+' КБ'):'')+(j.mtime?' · изменён '+tstr(j.mtime):'')):'';
if(!j){setHTML(body,'<div class="empty">загрузка…</div>');return;}
if(!j.ok){setHTML(body,`<div class="empty">${esc(j.error||'журнал недоступен')}</div>`);return;}
let box=body.querySelector('.logbox');if(!box){body.innerHTML='<pre class="logbox" tabindex="0"></pre>';body._h=null;box=body.querySelector('.logbox');}
const atEnd=box.scrollTop+box.clientHeight>=box.scrollHeight-24||!box._filled;
const html=j.lines.length?j.lines.map(l=>{const c=logCls(l);return c?`<span class="${c}">${esc(l)}</span>`:esc(l);}).join('\n'):'<span class="dim">(пусто)</span>';
if(box._h!==html){box.innerHTML=html;box._h=html;}
if(atEnd){box.scrollTop=box.scrollHeight;box._filled=true;}}

/* ================= settings ================= */
function rSettings(d){const au=d.auth||{},head=isHead(d);
setHTML('st-auth',au.enabled?`<div class="okline">${ic('lock')}Вход по паролю включён</div>
<p class="note">Без пароля открыты только страница входа и служебные адреса для воркеров (/join, /join.sh, /monitor.py). С самого телефона (127.0.0.1) пароль не нужен. Вход запоминается на 30 дней.</p>
<form class="form" onsubmit="authSet(event)"><label for="a_cur">Текущий пароль</label><input class="inp" type="password" id="a_cur" autocomplete="current-password">
<label for="a_new">Новый пароль</label><input class="inp" type="password" id="a_new" autocomplete="new-password"><label for="a_new2">Новый пароль ещё раз</label><input class="inp" type="password" id="a_new2" autocomplete="new-password">
<div class="frow" style="margin-top:8px"><button class="btn primary">Сменить пароль</button><button type="button" class="btn danger" onclick="authOff()">Отключить пароль</button></div></form>
<h4>API-токен для скриптов</h4><p class="note">Передавайте его заголовком <code class="inl">Authorization: Bearer …</code> или параметром <code class="inl">?token=…</code>.</p>
<code id="a_tok">••••••••••••••••</code><div class="frow" style="margin-top:8px"><button class="btn sm" onclick="tokShow()">Показать</button><button class="btn sm" onclick="tokNew()">Выпустить новый</button></div>
<h4>Сеансы</h4><div class="frow"><button class="btn sm" onclick="logoutAll()">Завершить все другие входы</button><button class="btn sm" onclick="logout()">${ic('logout')}Выйти</button></div>`
:`<div class="warnline">${ic('unlock')}Панель открыта всем в Wi-Fi-сети</div>
<p class="note">Сейчас любой в сети может менять роли, перезапускать модель и добавлять устройства. Задайте пароль: вход запомнится в браузере на 30 дней, воркеры и скрипты на самом телефоне продолжат работать без него.</p>
<form class="form" onsubmit="authSet(event)"><label for="a_new">Пароль (минимум 6 символов)</label><input class="inp" type="password" id="a_new" autocomplete="new-password">
<label for="a_new2">Ещё раз</label><input class="inp" type="password" id="a_new2" autocomplete="new-password"><div style="margin-top:8px"><button class="btn primary">${ic('lock')}Включить пароль</button></div></form>
<p class="dim small" style="margin-top:10px">Забыли пароль — в Termux на голове: <code class="inl">rm ~/llm/monitor.auth</code></p>`);
document.querySelectorAll('#st-theme button').forEach(b=>b.classList.toggle('on',b.dataset.v===LS.get('theme','')));
document.querySelectorAll('#st-poll button').forEach(b=>b.classList.toggle('on',+b.dataset.v===POLL));
if(head){const nodes=d.nodes||[];
 setHTML('st-nodes',nodes.length?'<table><tr><th>узел</th><th>адрес</th><th class="r">статус</th><th></th></tr>'+nodes.map(n=>`<tr><td>${esc(n.name)} ${n.kind==='pc'?'<span class="badge pc">ПК</span>':''}</td><td class="num muted">${esc(n.host)}:${esc(n.port||9090)}</td><td class="r" style="color:var(${n.online?'--ok':'--bad'})">${n.online?'на связи':'нет связи'}</td><td class="r"><button class="btn icon sm danger" aria-label="Убрать ${esc(n.name)}" title="Убрать из кластера" onclick="removeNode('${esc(n.host)}','${esc(n.name).replace(/&#39;/g,"\\'")}','${n.kind||''}')">${ic('trash')}</button></td></tr>`).join('')+'</table>'
 +'<p class="note" style="margin-top:10px">Список хранится в <code class="inl">~/llm/nodes.json</code>. ПК доступен голове только через туннель (127.0.0.1:9091 или :9092 по USB).</p>':'<div class="empty">Других узлов нет.</div>');
 const pc=pcOf(d),r=(pc||{}).roles;
 setHTML('st-pc',r?'<table><tr><th>роль</th><th>что делает</th><th class="r">состояние</th></tr>'+[['rpc-cuda','rpc-server на RTX 3050, :50111'],['rpc-cpu','rpc-server на CPU, :50110'],['usb','держит adb reverse к телефону'],['llm','llama-server, когда голова — ПК']].map(x=>{const on=r[x[0]];
 return `<tr><td class="num nw"><b>${x[0]}</b></td><td class="muted">${x[1]}</td><td class="r" style="color:var(${on?'--ok':'--muted'})">${on==null?'—':on?'включена':'выключена'}</td></tr>`;}).join('')+'</table>'
 +kvh([['Модель на ПК',r.model?esc(r.model.split(/[\\/]/).pop())+(r.model_mb?' · '+gb(r.model_mb)+' ГБ':''):'нет (нужна, только когда голова — ПК)'],r.llm_args?['llm.args',esc(r.llm_args)]:null])
 +'<p class="note" style="margin-top:10px">Роли включаются из «Конфигурации». Логи ролей — в «Журнале», вкладка «Роли ПК».</p>':'<div class="empty">ПК не на связи или не подключён.</div>');}
const mo=d.monitor||{},srv=d.server||{},ll=d.llama||{};
setHTML('st-about',kvh([['Монитор','v'+esc(mo.version||'?')+' · PID '+esc(mo.pid||'?')+' · Python '+esc(mo.python||'?')],['Работает',mo.started?dur(Date.now()/1000-mo.started)+' (с '+tstr(mo.started)+')':'—'],
['Устройство',esc((d.self||{}).name||'')+' · '+(head?'голова':'воркер')+' · '+esc({termux:'Termux',systemd:'systemd',windows:'Windows'}[(d.self||{}).mode]||(d.self||{}).mode||'')],['llama.cpp',esc(ll.build||'—')],
head?['Состояние',`<code class="inl">~/llm/</code> server.args, cluster.json, presets.json, events.log, monitor.auth`]:null,['API',`<code class="inl">/api?hist=N</code> <code class="inl">/api/events</code> <code class="inl">/api/log?name=server</code>`]]));}
document.addEventListener('click',e=>{const t=e.target.closest('#st-theme button');if(t)setTheme(t.dataset.v);const p=e.target.closest('#st-poll button');if(p){POLL=+p.dataset.v;LS.set('poll',POLL);render();tick();}});
async function authSet(e){e.preventDefault();const n=$('a_new').value,n2=$('a_new2').value;
if(n.length<6){toast('Пароль — минимум 6 символов');return;}if(n!==n2){toast('Пароли не совпадают');return;}
const r=await post('/auth',{action:'set',password:n,current:($('a_cur')||{}).value||''});
if(r.ok){toast('✅ Пароль сохранён. Этот браузер остаётся в системе.');['a_cur','a_new','a_new2'].forEach(i=>{if($(i))$(i).value='';});tick();}else toast('❌ '+esc(r.error||'ошибка'));}
async function authOff(){const cur=await ask('Отключить пароль?','Панель снова станет доступна всем в сети. Введите текущий пароль:','Отключить',true,'',true);if(cur==null)return;
const r=await post('/auth',{action:'disable',current:cur});toast(r.ok?'Пароль отключён':'❌ '+esc(r.error||''));tick();}
async function tokShow(){const r=await post('/auth',{action:'token'});if(r.ok)$('a_tok').textContent=r.token;}
async function tokNew(){if(!await ask('Выпустить новый токен?','Старый токен перестанет работать во всех скриптах.','Выпустить',true))return;const r=await post('/auth',{action:'token-new'});if(r.ok){$('a_tok').textContent=r.token;toast('Новый токен выпущен');}}
async function logoutAll(){if(!await ask('Завершить другие входы?','Все остальные браузеры попросят пароль снова. Этот останется в системе.','Завершить'))return;const r=await post('/auth',{action:'logout-all'});toast(r.ok?'Другие входы завершены':'❌ '+esc(r.error||''));}

/* ================= start ================= */
navInit();
route();
</script></body></html>"""

PAGE_GZ = gzip.compress(PAGE.encode(), 6)
# without a password: the page (no data in it), what workers / join.sh call, the login itself
PUBLIC_GET = ('/qr.js', '/monitor.py', '/head.pub', '/join.sh', '/j', '/ping')
PUBLIC_POST = ('/join', '/leave', '/login', '/logout')
LOGS = {'server': '~/llm/server.log', 'monitor': '~/llm/monitor.log'}

def api_body(q):
    """GET /api. Without ?hist= the full v2 shape (history of 1 h); ?hist=N cuts every history to N samples
    (3 s on this device, 5 s for the other nodes) so the panel does not pull ~100 KB every 3 s."""
    sw = sw_view()                      # takes _lock itself
    ev, last = events_view(0, 8)
    extra = {'switch': sw, 'events': ev, 'ev_last': last, 'auth': {'enabled': bool(auth_load())}}
    if os.path.exists(os.path.expanduser('~/llm/HEAD')):     # small files, read per request: saved presets show at once
        extra.update(presets=safe(presets_load, []), cluster_good=safe(good_info, None))
    with _lock:
        if 'hist' not in q:
            return json.dumps({**LAST, 'hist': HIST, 'nodes': NODES, **extra}, ensure_ascii=False)
        try: k = max(0, min(HIST_MAX, int(q['hist'][0])))
        except ValueError: k = 0
        kn = math.ceil(k * SAMPLE_S / 5)
        cut = lambda h, n: {kk: (v[-n:] if n else []) for kk, v in (h or {}).items()}
        d = {**LAST, 'hist': cut(HIST, k), 'nodes': [{**x, 'hist': cut(x.get('hist'), kn)} for x in NODES], **extra}
    return json.dumps(d, ensure_ascii=False)

def log_view(name, n):
    if name in LOGS:
        path = os.path.expanduser(LOGS[name]); lines = tail(path, n)
        if lines is None: return {'ok': False, 'error': 'нет файла ' + LOGS[name]}
        st = os.stat(path)
        return {'ok': True, 'lines': lines, 'size': st.st_size, 'mtime': round(st.st_mtime)}
    if name == 'pc' or name.startswith('pc:') and re.fullmatch(r'[a-z-]{2,16}', name[3:]):
        try: r = pc_call('/log' + (f'?role={name[3:]}&n={n}' if name != 'pc' else ''), timeout=12)
        except Exception as e: return {'ok': False, 'error': 'ПК недоступен: ' + str(e)[:120]}
        if not isinstance(r, dict) or ('lines' not in r and 'logs' not in r and 'error' not in r):
            return {'ok': False, 'error': 'агент ПК старой версии: обнови pc/monitor-pc.py'}
        return r
    return {'ok': False, 'error': 'неизвестный журнал'}

class H(BaseHTTPRequestHandler):
    q = {}
    def log_message(self, *a): pass
    def _send(self, body, ct, code=200, headers=None):
        if isinstance(body, str): body = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ct)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        try: self.wfile.write(body)
        except Exception: pass
    def _json(self, obj, code=200, headers=None):
        self._send(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False), 'application/json', code, headers)
    def _cookie(self, value, age=SESSION_TTL):
        return {'Set-Cookie': f'{COOKIE}={value}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict'}
    def authed(self):
        a = auth_load()
        if not a or trusted_client(self.client_address[0]): return True
        h = self.headers.get('Authorization') or ''
        tok = h[7:].strip() if h[:7].lower() == 'bearer ' else (self.q.get('token') or [''])[0]
        if tok and a.get('token') and hmac.compare_digest(tok, a['token']): return True
        # by hand: SimpleCookie gives up on the whole header when another app on this host set an odd cookie
        m = re.search(r'(?:^|;)\s*' + COOKIE + r'=([0-9]+\.[0-9a-f]{64})\s*(?:;|$)', self.headers.get('Cookie') or '')
        return bool(m) and session_ok(a, m.group(1))
    def same_origin(self):
        """POST from a page of another site (CSRF): browsers send Origin, curl and scripts do not."""
        o = self.headers.get('Origin')
        return not o or urllib.parse.urlsplit(o).netloc == (self.headers.get('Host') or '')
    def _num(self, key, default, lo, hi):
        try: return max(lo, min(hi, int((self.q.get(key) or [default])[0])))
        except ValueError: return default

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path); p = u.path; self.q = urllib.parse.parse_qs(u.query)
        if p == '/ping': return self._send('ok', 'text/plain')
        if (p == '/api' or p.startswith('/api/') or p in ('/install-status', '/node-action-status')) and not self.authed():
            return self._json({'ok': False, 'error': 'нужен вход', 'login': True}, 401)
        if p == '/api':
            self._json(api_body(self.q))
        elif p == '/api/events':
            ev, last = events_view(self._num('after', 0, 0, 1 << 62), self._num('n', 200, 1, EV_MAX))
            self._json({'ok': True, 'events': ev, 'last': last})
        elif p == '/api/log':
            self._json(log_view((self.q.get('name') or ['server'])[0], self._num('n', 300, 10, 2000)))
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
            self._json(body)
        elif p == '/node-action-status':
            with _lock: body = json.dumps(NODE_ACTION)
            self._json(body)
        elif p == '/favicon.ico':
            self._send('', 'text/plain', 404)
        else:                                   # the panel; pages are #/hash routes inside it
            gz = 'gzip' in (self.headers.get('Accept-Encoding') or '')
            self._send(PAGE_GZ if gz else PAGE, 'text/html; charset=utf-8', headers={'Content-Encoding': 'gzip', 'Vary': 'Accept-Encoding'} if gz else {'Vary': 'Accept-Encoding'})

    def do_POST(self):
        u = urllib.parse.urlsplit(self.path); p = u.path; self.q = urllib.parse.parse_qs(u.query)
        try:
            n = int(self.headers.get('Content-Length') or 0)
            d = json.loads(self.rfile.read(min(n, 1 << 16)).decode() or '{}')
            if not isinstance(d, dict): d = {}
        except Exception:
            d = {}
        client = self.client_address[0]
        if not self.same_origin():
            return self._json({'ok': False, 'error': 'запрос с чужой страницы отклонён'}, 403)
        if p not in PUBLIC_POST and not self.authed():
            return self._json({'ok': False, 'error': 'нужен вход', 'login': True}, 401)
        if p == '/join':
            host = d.get('host') or client
            entry = {'name': d.get('name') or host, 'host': host,
                     'port': int(d.get('port') or 9090), 'role': d.get('role') or 'worker',
                     'ssh_port': int(d.get('ssh_port') or 22)}
            if d.get('rpc_port'): entry['rpc_port'] = int(d['rpc_port'])
            with _lock:
                cfg = [x for x in nodes_load() if x.get('host') != host]
                cfg.append(entry); nodes_save(cfg)
            event('node', f"Узел {entry['name']} ({host}) зарегистрирован", 'ok')
            self._json({'ok': True, 'node': entry})
        elif p == '/install':
            with _lock:
                if INSTALL['state'] == 'running':
                    return self._json({'ok': False, 'error': 'install already running'})
            host = (d.get('host') or '').strip()
            if not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', host):
                return self._json({'ok': False, 'error': 'bad host'})
            port = int(d.get('port') or 22)
            user = (d.get('user') or 'phablet').strip()
            if not re.fullmatch(r'[A-Za-z0-9_.-]{1,32}', user):
                return self._json({'ok': False, 'error': 'bad user'})
            with _lock:
                INSTALL.update(state='running', log=[], rc=None, host=host)
            event('action', f'Установка воркера на {host} начата')
            threading.Thread(target=install_worker,
                             args=(host, port, user, d.get('password') or ''), daemon=True).start()
            self._json({'ok': True})
        elif p == '/node-action':
            host = (d.get('host') or '').strip()
            action = d.get('action')
            node = next((x for x in nodes_load() if x.get('host') == host), None)
            if action == 'remove' and node:
                with _lock:
                    nodes_save([x for x in nodes_load() if x.get('host') != host])
                event('node', f"Узел {node.get('name') or host} убран из кластера", 'warn')
                return self._json({'ok': True})
            if not node or action not in ('stop', 'start', 'promote'):
                return self._json({'ok': False, 'error': 'bad node/action'})
            with _lock:
                if NODE_ACTION['state'] == 'running':
                    return self._json({'ok': False, 'error': 'busy'})
                NODE_ACTION.update(state='running', log=[], action=action, host=host, rc=None)
            threading.Thread(target=node_action_worker, args=(node, action), daemon=True).start()
            self._json({'ok': True, 'action': action})
        elif p == '/cluster-config':
            err = start_apply(d)
            self._json({'ok': not err, **({'error': err} if err else {})})
        elif p == '/head-action':
            action = d.get('action')
            if action not in ('restart', 'stop'):
                return self._json({'ok': False, 'error': 'bad action'})
            with _lock:
                if NODE_ACTION['state'] == 'running':
                    return self._json({'ok': False, 'error': 'busy'})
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
            self._json({'ok': True})
        elif p == '/leave':
            host = d.get('host') or client
            with _lock:
                nodes_save([x for x in nodes_load() if x.get('host') != host])
            event('node', f'Узел {host} покинул кластер', 'warn')
            self._json({'ok': True})
        elif p == '/presets':
            name = str(d.get('name') or '').strip()
            if d.get('action') == 'delete':
                cfg_save(PRESETS_FILE, [x for x in presets_load() if x['name'] != name])
                event('config', f'Пресет «{name}» удалён')
                return self._json({'ok': True})
            err = preset_save(name, d.get('cfg') or {})
            if not err: event('config', f'Пресет «{name[:40]}» сохранён')
            self._json({'ok': not err, **({'error': err} if err else {})})
        elif p == '/login':
            a = auth_load()
            if not a: return self._json({'ok': True, 'open': True})
            if login_blocked(client):
                return self._json({'ok': False, 'error': 'Слишком много попыток — подождите минуту'}, 429)
            if pw_ok(a, str(d.get('password') or '')):
                LOGIN_FAILS.pop(client, None)
                event('auth', f'Вход в панель с {client}')
                return self._json({'ok': True}, headers=self._cookie(session_new(a)))
            LOGIN_FAILS.setdefault(client, []).append(time.time())
            if len(LOGIN_FAILS[client]) == 1: event('auth', f'Неверный пароль с {client}', 'warn')
            time.sleep(0.5)
            self._json({'ok': False, 'error': 'Неверный пароль'}, 401)
        elif p == '/logout':
            self._json({'ok': True}, headers=self._cookie('', 0))
        elif p == '/auth':
            act = d.get('action'); a = auth_load()
            cur = str(d.get('current') or '')
            if act == 'set':                       # turn the password on, or change it
                pw = str(d.get('password') or '')
                if len(pw) < 6: return self._json({'ok': False, 'error': 'Пароль — минимум 6 символов'})
                if a and not pw_ok(a, cur): return self._json({'ok': False, 'error': 'Текущий пароль неверен'})
                salt = secrets.token_hex(16)
                na = {'salt': salt, 'n': PBKDF2_N, 'hash': pw_hash(pw, salt), 'secret': secrets.token_hex(32),
                      'token': (a or {}).get('token') or secrets.token_urlsafe(24), 'set': int(time.time())}
                auth_save(na)
                event('auth', 'Пароль панели изменён, остальные входы завершены' if a else 'Пароль панели включён', 'ok')
                return self._json({'ok': True}, headers=self._cookie(session_new(na)))
            if act == 'disable':
                if a:
                    if not pw_ok(a, cur): return self._json({'ok': False, 'error': 'Текущий пароль неверен'})
                    os.unlink(AUTH_FILE); auth_load()
                    event('auth', 'Пароль панели отключён: панель открыта всем в сети', 'warn')
                return self._json({'ok': True}, headers=self._cookie('', 0))
            if not a: return self._json({'ok': False, 'error': 'Пароль не задан'})
            if act == 'token':
                return self._json({'ok': True, 'token': a.get('token')})
            if act == 'token-new':
                a = {**a, 'token': secrets.token_urlsafe(24)}; auth_save(a)
                event('auth', 'Выпущен новый API-токен, старый больше не действует')
                return self._json({'ok': True, 'token': a['token']})
            if act == 'logout-all':
                a = {**a, 'secret': secrets.token_hex(32)}; auth_save(a)
                event('auth', 'Все входы в панель завершены')
                return self._json({'ok': True}, headers=self._cookie(session_new(a)))
            self._json({'ok': False, 'error': 'bad action'})
        else:
            self._send('not found', 'text/plain', 404)

if __name__ == '__main__':
    events_boot()
    event('system', f'Монитор {VERSION} запущен' + (' на голове' if os.path.exists(os.path.expanduser('~/llm/HEAD')) else ''))
    safe(cluster_boot, None)
    threading.Thread(target=watchdog_loop, daemon=True).start()
    threading.Thread(target=links_loop, daemon=True).start()
    threading.Thread(target=sample_loop, daemon=True).start()
    threading.Thread(target=nodes_loop, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', PORT), H).serve_forever()
