"""The 'lp' lane and the Find-a-number line must not call every lis pendens row a fresh/new filing.

Audit 2026-11-29: the lane labelled 'Fresh filings' had predicate `!!r.lp && !isBalloon(r)` with no
filing-age test; on the 11-29 build every LP row in it was 15-180 days old. The label now names what
the predicate tests (a lis pendens), and _flWhen() says "No sale date" with the filed date instead of
"New filing". Invented data only.
"""
import io
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = io.open(os.path.join(HERE, 'call_mode.py'), encoding='utf-8').read()
fails = []


def rec(name, ok, extra=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' | ' + str(extra)[:200]) if extra else ''))
    if not ok:
        fails.append(name)


m = re.search(r"\{k:'lp',\s*lbl:'([^']*)',\s*pred:function\(r\)\{([^}]*)\}", SRC)
rec('lp lane found', bool(m))
if m:
    lbl, pred = m.group(1), m.group(2)
    ages = re.search(r'_filedMs|FRESH', pred)
    rec('lp lane label does not claim freshness without an age test',
        ages or not re.search(r'fresh|new', lbl, re.I), lbl)

i = SRC.find('function _flWhen(')
j = SRC.find('\n}\n', i)
rec('_flWhen present', i >= 0 and j > 0)
js = r"""
var NO_SALE = 9999;
function esc(s){ return String(s); }
function _bView(r){ return {auction: r.auction || '', days: r.days}; }
""" + SRC[i:j + 2] + r"""
var out = [
  _flWhen({lp: 1, x: '11/26/2026'}),   // filed 3 days ago
  _flWhen({lp: 1, x: '08/01/2026'}),   // filed ~120 days ago
  _flWhen({xf: 1, x: '07/01/2026'}),
  _flWhen({}),
];
console.log(JSON.stringify(out));
"""
fd, path = tempfile.mkstemp(suffix='.js')
os.close(fd)
io.open(path, 'w', encoding='utf-8').write(js)
try:
    p = subprocess.run([os.environ.get('NODE_BIN', 'node'), path], capture_output=True, text=True, timeout=60)
finally:
    os.remove(path)
rec('node ran', p.returncode == 0, p.stderr)
if p.returncode == 0:
    import json
    out = json.loads(p.stdout.strip().splitlines()[-1])
    rec('no row is called a new filing', not any('new filing' in s.lower() for s in out), out)
    rec('filed date still shown', '11/26/2026' in out[0] and '08/01/2026' in out[1], out)
    rec('dateless row unchanged', out[3] == 'No sale date on file', out)

print('\n%d failure(s)' % len(fails))
sys.exit(1 if fails else 0)
