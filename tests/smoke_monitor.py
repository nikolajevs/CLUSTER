#!/usr/bin/env python3
"""Smoke test of head/llm/monitor.py against the fake cluster in tests/mock_cluster.py (~40 s).

    python3 tests/smoke_monitor.py

Covers every endpoint the old dashboard had (workers, join.sh and scripts still call them), the lite
/api?hist=N, the journal and logs, presets, llama-server restart, a roles switch and rollback, and the
password: set -> 401 -> login -> cookie / bearer / ?token= -> CSRF origin check -> rate limit -> disable.
Needs free ports 8080, 8081, 9091, 9092 and 9190.
"""
import gzip, http.client, json, os, sys, time, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mock_cluster

PORT = 9190
FAILS = []


def check(cond, what):
    print(('ok    ' if cond else 'FAIL  ') + what, flush=True)
    if not cond: FAILS.append(what)
    return cond


def req(method, path, body=None, headers=None):
    c = http.client.HTTPConnection('127.0.0.1', PORT, timeout=30)
    h = {'Host': f'127.0.0.1:{PORT}', **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode(); h['Content-Type'] = 'application/json'
    c.request(method, path, data, h)
    r = c.getresponse(); raw = r.read(); hdr = {k.lower(): v for k, v in r.getheaders()}
    c.close()
    if hdr.get('content-encoding') == 'gzip': raw = gzip.decompress(raw)
    try: js = json.loads(raw)
    except ValueError: js = None
    return r.status, hdr, raw, js


def get(path, **kw): return req('GET', path, **kw)
def post(path, body=None, **kw): return req('POST', path, body if body is not None else {}, **kw)


def wait(cond, timeout, step=0.5):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = cond()
        if v: return v
        time.sleep(step)
    return None


def cookie_of(hdr):
    c = hdr.get('set-cookie') or ''
    return c.split(';')[0] if c.startswith('cluster_session=') else None


def wait_action(timeout=90):
    return wait(lambda: (lambda s: s if s['state'] != 'running' else None)(get('/node-action-status')[3]), timeout)


def events():
    return [e['msg'] for e in get('/api/events')[3]['events']]


def main():
    mon, pc, home = mock_cluster.start(PORT, trust_local=False)
    L = os.path.join(home, 'llm')
    try:
        ready = wait(lambda: (lambda d: d if d.get('ts') and d.get('nodes') and d['nodes'][0].get('online')
                              and (d.get('llama') or {}).get('state') == 'up' else None)(get('/api?hist=1')[3]), 40)
        if not check(bool(ready), 'mock cluster is up: /api has a sample, the PC is online, llama-server is up'): return

        print('--- open panel (no password), every old endpoint')
        st, h, raw, _ = get('/', headers={'Accept-Encoding': 'gzip'})
        check(st == 200 and h.get('content-encoding') == 'gzip' and b'<title>' in raw, 'GET / -> gzipped page')
        check(h.get('x-frame-options') == 'DENY' and h.get('x-content-type-options') == 'nosniff', 'security headers')
        st, h, raw, _ = get('/nodes')
        check(st == 200 and 'content-encoding' not in h and b'id="p-overview"' in raw, 'GET /<anything> -> the page (old behaviour)')
        check(get('/ping')[2] == b'ok', 'GET /ping')
        st, _, _, d = get('/api')
        check(st == 200 and len(d['hist']['cpu']) >= 1 and isinstance(d['nodes'], list) and 'cluster' in d and 'server' in d,
              'GET /api full v2 shape')
        check({'switch', 'events', 'ev_last', 'auth', 'monitor', 'presets', 'cluster_good'} <= set(d), 'GET /api new v3 fields')
        time.sleep(7)
        d = get('/api?hist=2')[3]
        check(len(d['hist']['cpu']) <= 2 and all(len(v) <= 2 for n in d['nodes'] for v in n['hist'].values()),
              'GET /api?hist=2 cuts every history')
        check(len(get('/api')[3]['hist']['cpu']) >= 3, 'GET /api without hist keeps the full history')
        j = get('/api/events')[3]
        check(j['ok'] and any('Монитор' in e['msg'] for e in j['events']), 'GET /api/events')
        check(get(f"/api/events?after={j['last']}")[3]['events'] == [], 'GET /api/events?after=last -> nothing new')
        j = get('/api/log?name=server&n=50')[3]
        check(j['ok'] and any('llama' in l for l in j['lines']), 'GET /api/log?name=server')
        check(get('/api/log?name=monitor')[3]['ok'], 'GET /api/log?name=monitor')
        j = get('/api/log?name=pc')[3]
        check(j.get('ok') and any(x['role'] == 'rpc-cuda' for x in j['logs']), 'GET /api/log?name=pc lists the PC role logs')
        j = get('/api/log?name=pc:rpc-cuda')[3]
        check(j.get('ok') and any('RPC' in l for l in j['lines']), 'GET /api/log?name=pc:rpc-cuda proxies the PC agent')
        check(not get('/api/log?name=pc:llm')[3]['ok'], 'missing PC log -> ok:false')
        check('неизвестный' in get('/api/log?name=../../etc/passwd')[3]['error'], 'unknown log name refused')
        pc.old = True
        check('старой версии' in get('/api/log?name=pc:usb')[3]['error'], 'old PC agent -> "update monitor-pc.py"')
        pc.old = False
        for p in ('/install-status', '/node-action-status'):
            check(get(p)[3]['state'] in ('idle', 'done', 'failed'), 'GET ' + p)
        check(b'VERSION' in get('/monitor.py')[2], 'GET /monitor.py serves itself (join.sh downloads it)')
        check(get('/head.pub')[2].startswith(b'ssh-ed25519'), 'GET /head.pub')
        check(f'http://127.0.0.1:{PORT}'.encode() in get('/join.sh')[2] and get('/j')[0] == 200, 'GET /join.sh and /j')
        check(b'qrcode' in get('/qr.js')[2], 'GET /qr.js')

        print('--- presets, validation, CSRF')
        cfg = {'llm_host': 'phone', 'pc_cuda': True, 'pc_cpu': False, 'phone_rpc': False, 'ngl': '99', 'ts': '',
               'ctx': '8192', 'threads': '2', 'kv': 'q8_0', 'fa': 'on', 'np': '1', 'link': 'auto'}
        check(post('/presets', {'name': 'Тест', 'cfg': cfg})[3]['ok'], 'POST /presets save')
        check(any(x['name'] == 'Тест' for x in get('/api?hist=0')[3]['presets']), '/api lists the preset')
        check(not post('/presets', {'name': 'Плохой', 'cfg': {**cfg, 'ngl': 'abc'}})[3]['ok'], 'POST /presets refuses a bad field')
        check(post('/presets', {'name': 'Тест', 'action': 'delete'})[3]['ok']
              and not any(x['name'] == 'Тест' for x in get('/api?hist=0')[3]['presets']), 'POST /presets delete')
        j = post('/cluster-config', {**cfg, 'ctx': '12'})[3]
        check(not j['ok'] and 'ctx' in j['error'], 'POST /cluster-config refuses a bad field')
        check(not post('/node-action', {'host': 'nope', 'action': 'stop'})[3]['ok'], 'POST /node-action unknown node')
        st = post('/presets', {'name': 'x', 'cfg': cfg}, headers={'Origin': 'http://evil.example'})[0]
        check(st == 403, 'POST from another site (Origin) -> 403')
        st, _, _, j = post('/presets', {'name': 'x', 'action': 'delete'}, headers={'Origin': f'http://127.0.0.1:{PORT}'})
        check(st == 200 and j['ok'], 'POST from the panel itself (same Origin) passes')

        print('--- nodes join / remove / leave')
        check(post('/join', {'host': '10.9.9.9', 'name': 'Тестовый', 'port': 9090})[3]['ok'], 'POST /join')
        check(any(n['host'] == '10.9.9.9' for n in json.load(open(os.path.join(L, 'nodes.json')))), 'nodes.json has the node')
        check(post('/node-action', {'host': '10.9.9.9', 'action': 'remove'})[3]['ok'], 'POST /node-action remove')
        check(post('/join', {'host': '10.9.9.8'})[3]['ok'] and post('/leave', {'host': '10.9.9.8'})[3]['ok'], 'POST /leave')
        check(not any(n['host'].startswith('10.9.9') for n in json.load(open(os.path.join(L, 'nodes.json')))), 'nodes.json is clean again')

        print('--- llama-server restart, roles switch, rollback')
        check(post('/head-action', {'action': 'restart'})[3]['ok'], 'POST /head-action restart')
        check(post('/head-action', {'action': 'restart'})[3].get('error') == 'busy', 'second action while one runs -> busy')
        s = wait_action()
        check(s and s['state'] == 'done', 'restart finished: model loaded and answered')
        sw = get('/api?hist=0')[3]['switch']
        check(sw['state'] == 'done' and [x['state'] for x in sw['steps']] == ['ok', 'ok', 'ok'], 'switch progress: start / load / check ok')
        check(any('Перезапуск llama-server: готово' in m for m in events()), 'journal: restart done')
        new = {**cfg, 'pc_cuda': False, 'pc_cpu': False, 'ctx': '4096'}
        check(post('/cluster-config', new)[3]['ok'], 'POST /cluster-config phone-only, -c 4096')
        s = wait_action()
        args = open(os.path.join(L, 'server.args')).read()
        check(s and s['state'] == 'done' and '-c 4096' in args and '--rpc' not in args, 'server.args rewritten, switch done')
        check(json.load(open(os.path.join(L, 'cluster.good.json')))['ctx'] == '4096', 'cluster.good.json = the config that answered')
        check(any(m.startswith('Применяется:') for m in events()), 'journal: config applied')
        check(post('/cluster-config', {'rollback': True})[3]['ok'], 'POST /cluster-config {rollback:true}')
        s = wait_action()
        check(s and s['state'] == 'done' and any('Откат на рабочую' in m for m in events()), 'rollback done and journaled')

        print('--- password')
        check('минимум' in post('/auth', {'action': 'set', 'password': '123'})[3]['error'], 'short password refused')
        st, h, _, j = post('/auth', {'action': 'set', 'password': 'secret-pass'})
        ck = cookie_of(h)
        check(j['ok'] and ck and 'HttpOnly' in h['set-cookie'] and 'SameSite=Strict' in h['set-cookie'], 'set password -> session cookie')
        check(oct(os.stat(os.path.join(L, 'monitor.auth')).st_mode & 0o777) == '0o600', 'monitor.auth is 0600')
        st, _, _, j = get('/api')
        check(st == 401 and j.get('login'), 'GET /api without login -> 401')
        for p in ('/api/events', '/api/log?name=server', '/node-action-status', '/install-status'):
            check(get(p)[0] == 401, 'GET ' + p.split('?')[0] + ' without login -> 401')
        for p in ('/', '/ping', '/monitor.py', '/join.sh', '/j', '/qr.js', '/head.pub'):
            check(get(p)[0] == 200, 'GET ' + p + ' stays public')
        check(post('/head-action', {'action': 'stop'})[0] == 401, 'POST /head-action without login -> 401')
        check(post('/auth', {'action': 'token'})[0] == 401, 'POST /auth without login -> 401')
        check(post('/join', {'host': '10.9.9.7'})[3]['ok'] and post('/leave', {'host': '10.9.9.7'})[3]['ok'],
              'POST /join and /leave stay public (workers)')
        auth = {'Cookie': ck}
        check(get('/api?hist=1', headers=auth)[0] == 200, 'cookie from "set" works')
        st, h, _, j = post('/login', {'password': 'wrong'})
        check(st == 401 and not j['ok'], 'wrong password -> 401')
        st, h, _, j = post('/login', {'password': 'secret-pass'})
        ck2 = cookie_of(h)
        check(st == 200 and ck2, 'right password -> cookie')
        check(get('/api?hist=1', headers={'Cookie': ck2})[0] == 200, 'login cookie works')
        check(get('/api?hist=1', headers={'Cookie': 'x="a b\\"; theme=dark; ' + ck2})[0] == 200, 'cookie found next to odd cookies of other apps')
        exp = ck2.split('=', 1)[1].split('.')[0]
        check(get('/api', headers={'Cookie': f'cluster_session={exp}.{"0" * 64}'})[0] == 401, 'forged cookie -> 401')
        check(get('/api', headers={'Cookie': 'cluster_session=1.' + ck2.split('.', 1)[1]})[0] == 401, 'expired cookie -> 401')
        tok = post('/auth', {'action': 'token'}, headers=auth)[3]['token']
        check(get('/api?hist=1', headers={'Authorization': 'Bearer ' + tok})[0] == 200, 'Authorization: Bearer <token>')
        check(get('/api?hist=1&token=' + urllib.parse.quote(tok))[0] == 200, '?token=<token>')
        check(get('/api', headers={'Authorization': 'Bearer nope'})[0] == 401, 'wrong token -> 401')
        tok2 = post('/auth', {'action': 'token-new'}, headers=auth)[3]['token']
        check(tok2 != tok and get('/api', headers={'Authorization': 'Bearer ' + tok})[0] == 401
              and get('/api?hist=1', headers={'Authorization': 'Bearer ' + tok2})[0] == 200, 'new token replaces the old one')
        st, h, _, j = post('/auth', {'action': 'logout-all'}, headers=auth)
        ck3 = cookie_of(h)
        check(j['ok'] and get('/api', headers={'Cookie': ck2})[0] == 401 and get('/api?hist=1', headers={'Cookie': ck3})[0] == 200,
              'logout-all: old sessions end, this one continues')
        auth = {'Cookie': ck3}
        check('Текущий пароль неверен' in post('/auth', {'action': 'set', 'password': 'other-pass', 'current': 'bad'}, headers=auth)[3]['error'],
              'change password needs the current one')
        codes = [post('/login', {'password': 'bad'})[0] for _ in range(5)]
        check(codes == [401] * 5 and post('/login', {'password': 'secret-pass'})[0] == 429,
              'login rate limit: after 5 wrong tries even the right password waits a minute (429)')
        check('max-age=0' in post('/logout')[1].get('set-cookie', '').lower(), 'POST /logout clears the cookie')
        check(not post('/auth', {'action': 'disable', 'current': 'bad'}, headers=auth)[3]['ok'], 'disable needs the current password')
        check(post('/auth', {'action': 'disable', 'current': 'secret-pass'}, headers=auth)[3]['ok']
              and not os.path.exists(os.path.join(L, 'monitor.auth')), 'disable password')
        check(get('/api?hist=1')[0] == 200, 'panel open again')
        ev = events()
        check(any('Пароль панели включён' in m for m in ev) and any('Неверный пароль' in m for m in ev)
              and any('отключён' in m for m in ev), 'journal: password on / wrong password / off')
    finally:
        mock_cluster.stop(home)
    print(f'\n{len(FAILS)} failed' if FAILS else '\nall ok')


if __name__ == '__main__':
    t0 = time.time()
    main()
    print(f'{time.time() - t0:.0f} s')
    os._exit(1 if FAILS else 0)
