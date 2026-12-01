#!/usr/bin/env python3
"""A fake cluster to run the real head/llm/monitor.py without phones or a PC.

    python3 tests/mock_cluster.py                 # dashboard on http://127.0.0.1:9190/ until Ctrl+C
    python3 tests/mock_cluster.py --history       # plus an hour of made-up charts and a journal (screenshots)

What is fake: llama-server on 127.0.0.1:8080 (and the PC one on :8081 while the PC is head), the PC agent
(monitor-pc.py) on :9091 (Wi-Fi tunnel) and :9092 (USB), start-head.sh, the model file (a sparse GGUF
header) and HOME (a temp folder). monitor.py itself is imported unchanged; only sshd_check() and
device_name() are swapped, and with trust_local=False requests from 127.0.0.1 need the password like
any other client. tests/smoke_monitor.py drives it.
Break things by hand in the printed HOME: touch llm/fake.usb-down (USB tunnel gone), llm/fake.pc-down (PC gone),
echo "$(date +%s) 3" > llm/llm.crashloop (crash-loop banner), rm llm/HEAD (worker view).
Ports 8080, 8081, 9091 and 9092 must be free: run it on a PC or in CI, not on the head itself.
"""
import argparse, importlib.util, json, math, os, random, signal, struct, subprocess, sys, tempfile, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address): pass      # ping_agent() hangs up after 64 bytes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MONITOR = os.path.join(ROOT, 'head', 'llm', 'monitor.py')
LOAD_S = 4                       # fake model load time after a (re)start

SERVER_ARGS = ('-m $HOME/llm/qwen7b.gguf --host 0.0.0.0 --port 8080 -t 2 -c 32768 -ngl 99 -fa on -ctk q8_0 -ctv q8_0 '
               '-np 1 -ts 13,7 --rpc 127.0.0.1:50111,127.0.0.1:50110 --metrics')
WARM_KEY = 'qwen7b.gguf|99|13,7|cpu+cuda'

FAKE_START_HEAD = r'''#!/bin/sh
# fake start-head.sh (tests/mock_cluster.py): "starts" llama-server = a sleep whose pid is server.pid
L="$HOME/llm"
[ -f "$L/server.pid" ] && kill "$(cat "$L/server.pid")" 2>/dev/null
link=usb; eps=127.0.0.1:50120,127.0.0.1:50121
{ [ "$(cat "$L/rpc.link" 2>/dev/null)" = wifi ] || [ -e "$L/fake.usb-down" ] || [ -e "$L/fake.pc-down" ]; } && link=wifi && eps=127.0.0.1:50111,127.0.0.1:50110
grep -q -- '--rpc' "$L/server.args" || { link=none; eps=-; }
echo "$link $eps $(date +%s) auto auto:$link ''' + WARM_KEY + r'''" > "$L/rpc.active"
date +%s > "$L/fake.restart"
echo "llama-server (fake) started $(date)" >> "$L/server.log"
sleep 86400 >/dev/null 2>&1 &
echo $! > "$L/server.pid"
'''


def gguf_header(path, size=4_683_073_536):
    """Just the header monitor.gguf_info() reads (Qwen2.5-7B shape); the rest of the file is a sparse hole."""
    s = lambda t: struct.pack('<Q', len(t.encode())) + t.encode()
    kv = [('general.architecture', 8, 'qwen2'), ('general.name', 8, 'Qwen2.5 7B Instruct'),
          ('qwen2.block_count', 4, 28), ('qwen2.embedding_length', 4, 3584), ('qwen2.attention.head_count', 4, 28),
          ('qwen2.attention.head_count_kv', 4, 4), ('qwen2.context_length', 4, 32768)]
    b = b'GGUF' + struct.pack('<IQQ', 3, 0, len(kv))
    for k, t, v in kv:
        b += s(k) + struct.pack('<I', t) + (s(v) if t == 8 else struct.pack('<I', v))
    with open(path, 'wb') as f:
        f.write(b); f.truncate(size)


def build_home(home, history=False):
    L = os.path.join(home, 'llm'); os.makedirs(L, exist_ok=True)
    w = lambda name, text: open(os.path.join(L, name), 'w').write(text)
    w('HEAD', '')
    w('nodes.json', json.dumps([{'name': 'PC', 'host': '127.0.0.1', 'port': 9091, 'role': 'worker', 'kind': 'pc', 'rpc_port': 50110}]))
    w('server.args', SERVER_ARGS + '\n')
    w('cluster.json', json.dumps({'llm_host': 'phone', 'pc_cuda': True, 'pc_cpu': True, 'phone_rpc': False, 'link': 'auto'}))
    w('cluster.good.json', json.dumps({'llm_host': 'phone', 'pc_cuda': True, 'pc_cpu': True, 'phone_rpc': False, 'ngl': '99',
                                       'ts': '13,7', 'ctx': '32768', 'threads': '2', 'model_phone': '$HOME/llm/qwen7b.gguf',
                                       'kv': 'q8_0', 'fa': 'on', 'np': '1', 'link': 'auto'}))
    w('presets.json', json.dumps([
        {'name': '7B, длинный контекст', 'cfg': {'llm_host': 'phone', 'pc_cuda': True, 'pc_cpu': True, 'phone_rpc': False, 'ngl': '99',
                                                 'ts': '13,7', 'ctx': '32768', 'threads': '2', 'kv': 'q8_0', 'fa': 'on', 'np': '1', 'link': 'auto'}},
        {'name': 'Только GPU', 'cfg': {'llm_host': 'phone', 'pc_cuda': True, 'pc_cpu': False, 'phone_rpc': False, 'ngl': '99',
                                       'ts': '', 'ctx': '4096', 'threads': '2', 'kv': 'q8_0', 'fa': 'on', 'np': '1', 'link': 'auto'}}], ensure_ascii=False))
    w('rpc.warm', WARM_KEY + '\n')
    w('start-head.sh', FAKE_START_HEAD)
    w('server.log', '\n'.join(['main: build = 6123 (b12845)', 'llama_model_loader: loaded meta data with 29 key-value pairs',
                               'load_tensors: offloading 28 repeating layers to GPU', 'load_tensors: RPC[127.0.0.1:50120] model buffer size = 2810.52 MiB',
                               'load_tensors: RPC[127.0.0.1:50121] model buffer size = 1513.36 MiB', 'main: server is listening on http://0.0.0.0:8080',
                               'srv  update_slots: all slots are idle']) + '\n')
    w('monitor.log', 'monitor started\n')
    w('join.sh', '#!/bin/sh\n# fake join.sh: HEAD=__HEAD__\n')
    w('qr.js', 'function qrcode(){return {addData(){},make(){},createSvgTag(){return "<svg></svg>"}}}\n')
    gguf_header(os.path.join(L, 'qwen7b.gguf'))
    os.makedirs(os.path.join(home, '.ssh'), exist_ok=True)   # head_pubkey() would run ssh-keygen otherwise
    open(os.path.join(home, '.ssh', 'id_ed25519.pub'), 'w').write('ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMockMockMockMockMockMockMockMockMockMockMock redmi-cluster-head\n')
    if history:
        now = time.time(); ev = []
        for dt, kind, level, msg in [
                (5 * 3600, 'system', 'info', 'Монитор 3.0 запущен на голове'),
                (5 * 3600 - 40, 'switch', 'info', 'Голова — телефон: начато'),
                (5 * 3600 - 160, 'switch', 'ok', 'Голова — телефон: готово за 2:00'),
                (3 * 3600, 'link', 'warn', 'USB: агент ПК не отвечает'),
                (3 * 3600 - 15, 'link', 'warn', 'USB пропал — llama-server перезапущен через Wi-Fi'),
                (3 * 3600 - 200, 'link', 'ok', 'USB: связь с ПК восстановлена'),
                (2 * 3600, 'link', 'info', 'USB стабилен, кэш на ПК тёплый — llama-server перезапущен через USB'),
                (95 * 60, 'config', 'info', 'Пресет «Только GPU» сохранён'),
                (70 * 60, 'watchdog', 'warn', 'Сторож: llama-server не ответил на пробу'),
                (69 * 60, 'watchdog', 'ok', 'Сторож: llama-server снова отвечает'),
                (40 * 60, 'node', 'bad', 'PC: нет связи'),
                (38 * 60, 'node', 'ok', 'PC: снова на связи'),
                (12 * 60, 'llm', 'ok', 'Модель загружена и отвечает')]:
            ev.append({'id': len(ev) + 1, 't': round(now - dt, 1), 'kind': kind, 'level': level, 'msg': msg})
        w('events.log', ''.join(json.dumps(e, ensure_ascii=False) + '\n' for e in ev))
    os.chmod(os.path.join(L, 'start-head.sh'), 0o755)
    p = subprocess.Popen(['sh', os.path.join(L, 'start-head.sh')], env={**os.environ, 'HOME': home})
    p.wait()


# ---------------- fake llama-server ----------------
class Llama:
    """A llama-server that is up while alive() says so, 503 for LOAD_S after a restart, generating in bursts."""
    def __init__(self, port, alive, restarted, model):
        self.port, self.alive, self.restarted, self.model = port, alive, restarted, model
        self.srv = None; self.tok = 0.0; self.sec = 0.0; self.ptok = 0.0; self.psec = 0.0; self.t = time.time()
        threading.Thread(target=self.loop, daemon=True).start()

    def generating(self):
        return int(time.time() // 15) % 3 == 0 and not self.loading()

    def loading(self):
        return time.time() - self.restarted() < LOAD_S

    def loop(self):
        while True:
            now = time.time(); dt = now - self.t; self.t = now
            if self.srv and self.generating():
                self.tok += 7.8 * dt * (0.85 + 0.3 * random.random()); self.sec += dt
                self.ptok += 40 * dt; self.psec += dt / 6
            up = self.alive()
            if up and not self.srv:
                try:
                    self.srv = Server(('127.0.0.1', self.port), self.handler())
                    threading.Thread(target=self.srv.serve_forever, daemon=True).start()
                except OSError: self.srv = None
            elif not up and self.srv:
                s, self.srv = self.srv, None
                s.shutdown(); s.server_close()
            time.sleep(0.3)

    def handler(self):
        me = self
        class LH(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def reply(self, obj, code=200, ct='application/json'):
                b = (obj if isinstance(obj, str) else json.dumps(obj)).encode()
                self.send_response(code); self.send_header('Content-Type', ct); self.send_header('Content-Length', str(len(b)))
                self.end_headers(); self.wfile.write(b)
            def do_GET(self):
                if me.loading(): return self.reply({'error': {'code': 503, 'message': 'Loading model'}}, 503)
                p = self.path.split('?')[0]
                if p == '/health': self.reply({'status': 'ok'})
                elif p == '/slots': self.reply([{'id': 0, 'is_processing': me.generating()}])
                elif p == '/props': self.reply({'model_path': me.model, 'build_info': 'b6123-0c1a8a4e',
                                                'default_generation_settings': {'n_ctx': 32768}})
                elif p == '/metrics':
                    self.reply(f'llamacpp:prompt_tokens_total {me.ptok:.0f}\nllamacpp:prompt_seconds_total {me.psec:.3f}\n'
                               f'llamacpp:tokens_predicted_total {me.tok:.0f}\nllamacpp:tokens_predicted_seconds_total {me.sec:.3f}\n'
                               f'llamacpp:requests_processing {int(me.generating())}\n', ct='text/plain')
                else: self.reply('chat', ct='text/html')
            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length') or 0))
                if me.loading(): return self.reply({'error': 'loading'}, 503)
                self.reply({'content': 'Hi', 'tokens_predicted': 1})
        return LH


# ---------------- fake PC agent (pc/monitor-pc.py) ----------------
class PC:
    LOG_ROLES = ('rpc-cuda', 'rpc-cpu', 'usb', 'tun-cuda', 'tun-cpu', 'tun-mon', 'mon', 'llm', 'tun-llm')

    def __init__(self, ports=(9091, 9092)):
        self.roles = {'rpc-cpu': True, 'rpc-cuda': True, 'llm': False, 'usb': True, 'llm_args': '',
                      'model': 'C:\\cluster\\llm-dl\\qwen7b.gguf', 'model_mb': 4466}
        self.old = False                     # True: answers /log with the /api JSON, like monitor-pc.py before v3
        self.llm_at = 0
        self.servers = {}
        for p in ports: self.up(p)

    def up(self, port):
        if port in self.servers: return
        s = Server(('127.0.0.1', port), self.handler())
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.servers[port] = s

    def down(self, port):
        s = self.servers.pop(port, None)
        if s: s.shutdown(); s.server_close()

    def api(self):
        t = time.time(); busy = int(t // 15) % 3 == 0
        g = {'name': 'NVIDIA GeForce RTX 3050', 'temp': 58.0 if busy else 47.0, 'util': 71.0 if busy else 3.0,
             'mem_used': 3605.0, 'mem_total': 4096.0, 'w': 38.4 if busy else 9.1}
        return {'ts': time.strftime('%H:%M:%S'), 'cpu': round(28 + 20 * busy + 6 * math.sin(t / 7), 1), 'cores': [], 'cores_kind': 'load',
                'freq': [None, None], 'load': [], 'uptime_h': 26.4, 'temps': [{'zone': 'GPU', 'c': g['temp']}],
                'mem': {'total': 16303, 'used': 11420, 'avail': 4883, 'swap_used': 1210, 'swap_total': 4096},
                'bat': {}, 'procs': [{'name': 'ggml-rpc-server', 'mb': 1890}, {'name': 'chrome', 'mb': 1312}, {'name': 'ggml-rpc-server', 'mb': 940},
                                     {'name': 'explorer', 'mb': 212}, {'name': 'pythonw', 'mb': 31}, {'name': 'ssh', 'mb': 9}],
                'llama': {'state': 'up' if self.roles['llm'] else 'down'}, 'roles': dict(self.roles),
                'links': {'usb_role': self.roles['usb'], 'adb': 'device', 'reverse': ['50120', '50121', '9092'],
                          'tunnels': ['50110', '50111', '9091'], 'rpc_cache_mb': 4318},
                'rpc': 'up', 'rpc_count': int(self.roles['rpc-cuda']) + int(self.roles['rpc-cpu']),
                'net': {'wlan0': {'rx_kbs': round(40 + 900 * busy * random.random(), 1), 'tx_kbs': round(12 + 300 * busy * random.random(), 1),
                                  'rx_mb': 81234, 'tx_mb': 20411}},
                'wifi_link': 60, 'wifi': {'pct': 86, 'speed': 433, 'band': '5 ГГц'},
                'disk': {'root': {'free_mb': 182_400, 'total_mb': 476_000}}, 'gpu': g, 'enabled': True,
                'self': {'name': 'DESKTOP-RTX', 'role': 'worker', 'host': '127.0.0.1', 'mode': 'windows'},
                'hist': {'tg': [0]}}

    def log(self, query):
        q = dict(x.split('=', 1) for x in query.split('&') if '=' in x)
        role = q.get('role')
        if not role:
            return {'ok': True, 'logs': [{'role': r, 'size': 2048 + 97 * i, 'mtime': int(time.time()) - 60 * i}
                                         for i, r in enumerate(self.LOG_ROLES) if r not in ('llm', 'tun-llm')]}
        if role not in self.LOG_ROLES: return {'ok': False, 'error': 'unknown role'}
        if role in ('llm', 'tun-llm'): return {'ok': False, 'error': 'нет файла cluster-logs\\' + role + '.log'}
        lines = {'usb': ['[30.11.2026 21:02:11,40] adb: device', '[30.11.2026 21:02:11,52] reverse 50120->50111',
                         '[30.11.2026 21:02:11,61] reverse 50121->50110', '[30.11.2026 21:02:11,70] reverse 9092->9090'],
                 'rpc-cuda': ['create_backend: using CUDA backend', 'ggml_cuda_init: found 1 CUDA devices:',
                              '  Device 0: NVIDIA GeForce RTX 3050 Laptop GPU, compute capability 8.6',
                              'Starting RPC server v2.0.0', '  endpoint       : 127.0.0.1:50111', '  local cache    : C:\\Users\\pc\\AppData\\Local\\llama.cpp\\rpc\\',
                              'Accepted client connection'] }.get(role, [f'[{role}] started', f'[{role}] connected'])
        return {'ok': True, 'lines': lines, 'size': 4096, 'mtime': int(time.time()) - 30}

    def handler(self):
        me = self
        class PH(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def reply(self, obj):
                b = (obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b)))
                self.end_headers(); self.wfile.write(b)
            def do_GET(self):
                path, _, query = self.path.partition('?')
                if path == '/ping': return self.reply('ok')
                if path == '/log' and not me.old: return self.reply(me.log(query))
                self.reply(me.api())
            def do_POST(self):
                d = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
                log = []
                for k in ('rpc-cuda', 'rpc-cpu', 'llm', 'usb'):
                    if k in d and bool(d[k]) != me.roles[k]:
                        me.roles[k] = bool(d[k]); log.append(k + (' вкл' if d[k] else ' выкл'))
                if d.get('llm_args'): me.roles['llm_args'] = d['llm_args']
                if me.roles['llm'] and (d.get('restart') or 'вкл' in ' '.join(log)): me.llm_at = time.time()
                self.reply({'ok': True, 'log': log, 'roles': dict(me.roles)})
        return PH


# ---------------- monitor.py itself ----------------
def pid_alive(path):
    try: os.kill(int(open(path).read().strip()), 0); return True
    except Exception: return False


def mtime(path):
    try: return os.path.getmtime(path)
    except OSError: return 0


def phone(mon):
    """Sensors of the Redmi head instead of the machine the mock runs on (no thermal zones, wlan0, battery here)."""
    rnd = random.Random()
    busy = lambda: int(time.time() // 15) % 3 == 0
    nc = {'rx': 9_812_000_000, 'tx': 2_310_000_000}
    def net():
        b = busy(); nc['rx'] += int((20 + 600 * b * rnd.random()) * 3 * 1024); nc['tx'] += int((8 + 250 * b * rnd.random()) * 3 * 1024)
        return {'wlan0': dict(nc)}
    mon.temps = lambda: [{'zone': 'mtktscpu', 'c': round(43 + 8 * busy() + rnd.random() * 2, 1)}, {'zone': 'battery', 'c': 33.5}]
    mon.mem = lambda: {'total': 5640, 'used': 4415 + rnd.randint(-40, 40), 'avail': 1225, 'swap_total': 2559, 'swap_used': 612}
    mon.battery = lambda: {'pct': 100, 'status': 'Full', 'temp': 33.5, 'v': 4.38, 'ma': -12, 'w': 0.05, 'cycles': None, 'health': None}
    mon.net_counters = net
    mon.wifi_info = lambda: {'rssi': -51, 'speed': 433, 'band': '5 ГГц'}
    mon.wifi_link = lambda: 59.0
    mon.procs = lambda: [{'mem': '31.2', 'mb': 1764, 'name': 'llama-server'}, {'mem': '2.1', 'mb': 118, 'name': 'python3'},
                         {'mem': '1.4', 'mb': 79, 'name': 'sshd'}, {'mem': '0.4', 'mb': 22, 'name': 'bash'}]
    mon.disk = lambda: {'home': {'free_mb': 61_870, 'total_mb': 109_240}}
    mon.freqs = lambda: [2000, 2050]
    ct = [[0, 0] for _ in range(9)]                          # 8 cores of the Helio G90T, cumulative (total, idle)
    def cpu():
        b = busy()
        for i in range(1, 9):
            load = (0.55 + 0.4 * rnd.random()) if b and i in (1, 2) else (0.05 + 0.2 * rnd.random())
            ct[i][0] += 300; ct[i][1] += int(300 * (1 - load))
        ct[0] = [sum(c[0] for c in ct[1:]), sum(c[1] for c in ct[1:])]
        return [tuple(c) for c in ct]
    mon.cpu_times = cpu
    mon.loadavg = lambda: ['2.61', '2.34', '2.10']
    mon.uptime_h = lambda: 26.3


def prefill(mon):
    """An hour of history in the shapes sample_loop / nodes_loop / links_loop keep, so charts are not empty."""
    now = time.time(); rnd = random.Random(7)
    burst = lambda t: int(t // 15) % 3 == 0 or (now - t) % 900 < 120
    with mon._lock:
        for i in range(mon.HIST_MAX):
            t = now - (mon.HIST_MAX - i) * mon.SAMPLE_S; b = burst(t)
            mon.HIST['t'].append(time.strftime('%H:%M:%S', time.localtime(t)))
            mon.HIST['cpu'].append(round(18 + 34 * b + rnd.random() * 9, 1))
            mon.HIST['tmax'].append(round(41 + 9 * b + 2 * math.sin(i / 40) + rnd.random(), 1))
            mon.HIST['mem'].append(round(78 + 4 * b + rnd.random(), 1))
            mon.HIST['rx'].append(round(rnd.random() * 30 + 620 * b * rnd.random(), 1))
            mon.HIST['tx'].append(round(rnd.random() * 12 + 240 * b * rnd.random(), 1))
            mon.HIST['tg'].append(round(7.4 + rnd.random() * 1.1, 1) if b and i % 7 else 0)
        h = mon.NODE_HIST.setdefault('127.0.0.1', {k: [] for k in mon.NODE_HIST_KEYS})
        for i in range(mon.NODE_HIST_MAX):
            t = now - (mon.NODE_HIST_MAX - i) * 5; b = burst(t)
            for k, v in (('t', time.strftime('%H:%M:%S', time.localtime(t))), ('cpu', round(24 + 22 * b + rnd.random() * 8, 1)),
                         ('mem', round(69 + 3 * b + rnd.random(), 1)), ('tmax', round(47 + 11 * b + rnd.random() * 2, 1)),
                         ('gpu', round(68 + rnd.random() * 20, 1) if b else round(rnd.random() * 4, 1)),
                         ('gtemp', round(47 + 11 * b + rnd.random() * 2, 1)),
                         ('rx', round(rnd.random() * 40 + 800 * b * rnd.random(), 1)), ('tx', round(rnd.random() * 15 + 280 * b * rnd.random(), 1))):
                h[k].append(v)
    for k, base in (('usb', 2.2), ('wifi', 9.0)):
        mon.LINKS[k]['hist'][:] = [round(base + rnd.random() * base * (0.6 if k == 'usb' else 1.4), 1) for _ in range(mon.LINK_HIST)]


def start(port=9190, history=False, trust_local=True, home=None):
    """Build the fake HOME, start the fakes and the monitor; returns (monitor module, pc agent, home)."""
    home = home or tempfile.mkdtemp(prefix='cluster-mock-')
    os.environ['HOME'] = home                     # monitor.py resolves ~/llm/... at import time
    build_home(home, history)
    L = os.path.join(home, 'llm')
    Llama(8080, lambda: pid_alive(os.path.join(L, 'server.pid')), lambda: mtime(os.path.join(L, 'fake.restart')),
          '/data/local/tmp/llm/qwen7b.gguf')
    pc = PC()
    def breaker():                                # the fake.*-down files of the docstring
        while True:
            pc_down = os.path.exists(os.path.join(L, 'fake.pc-down'))
            for port, f in ((9091, 'fake.pc-down'), (9092, 'fake.usb-down')):
                if pc_down or os.path.exists(os.path.join(L, f)): pc.down(port)
                else: pc.up(port)
            time.sleep(1)
    threading.Thread(target=breaker, daemon=True).start()
    Llama(8081, lambda: pc.roles['llm'], lambda: pc.llm_at, 'C:\\cluster\\llm-dl\\qwen7b.gguf')
    spec = importlib.util.spec_from_file_location('monitor', MONITOR)
    mon = importlib.util.module_from_spec(spec); spec.loader.exec_module(mon)
    mon.sshd_check = lambda: False
    mon.device_name = lambda: 'Redmi Note 8 Pro'
    phone(mon)
    if not trust_local: mon.trusted_client = lambda ip: False
    if history: prefill(mon)
    mon.events_boot()
    mon.event('system', f'Монитор {mon.VERSION} запущен на голове')
    for fn in (mon.watchdog_loop, mon.links_loop, mon.sample_loop, mon.nodes_loop):
        threading.Thread(target=fn, daemon=True).start()
    srv = ThreadingHTTPServer(('127.0.0.1', port), mon.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return mon, pc, home


def stop(home):
    try: os.kill(int(open(os.path.join(home, 'llm', 'server.pid')).read().strip()), signal.SIGTERM)
    except Exception: pass


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--port', type=int, default=9190)
    ap.add_argument('--history', action='store_true', help='an hour of fake charts and a journal')
    ap.add_argument('--no-trust-local', action='store_true', help='require the password from 127.0.0.1 too')
    a = ap.parse_args()
    mon, pc, home = start(a.port, a.history, not a.no_trust_local)
    print(f'mock cluster: http://127.0.0.1:{a.port}/   HOME={home}', flush=True)
    try:
        while True: time.sleep(3600)
    except KeyboardInterrupt:
        stop(home)
        sys.exit(0)
