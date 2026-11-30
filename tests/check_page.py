#!/usr/bin/env python3
"""Syntax check for the dashboard: every <script> in monitor.py's PAGE goes through `node --check`.
Run: python3 tests/check_page.py   (needs node). Exit code 1 on a syntax error."""
import ast, os, re, subprocess, sys, tempfile
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = open(os.path.join(root, 'head', 'llm', 'monitor.py'), encoding='utf-8').read()
tree = ast.parse(src)
page = next(n.value.value for n in tree.body if isinstance(n, ast.Assign)
            and any(getattr(t, 'id', None) == 'PAGE' for t in n.targets))
scripts = re.findall(r'<script>(.*?)</script>', page, re.S)
if not scripts: sys.exit('no <script> in PAGE')
bad = 0
for i, js in enumerate(scripts):
    with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as f: f.write(js)
    r = subprocess.run(['node', '--check', f.name], capture_output=True, text=True)
    os.unlink(f.name)
    if r.returncode: bad = 1; print(f'script {i}:', r.stderr.strip())
for p in ('head/llm/monitor.py', 'pc/monitor-pc.py'):
    ast.parse(open(os.path.join(root, p), encoding='utf-8').read())
print('page JS: ' + ('FAIL' if bad else f'ok ({len(scripts)} script)'))
sys.exit(bad)
