"""lp_resolve2 prints a count, not one line per still-unresolved row (2026-12-06 audit: ~2,360 lines a
night). --verbose restores the per-row lines. Invented rows, no legal description, q() stubbed: no network."""
import contextlib
import io
import json
import os
import sys
import tempfile

import lp_resolve2 as m

bad = []


def check(name, cond, got=None):
    print(('  PASS ' if cond else '  FAIL ') + name + ('' if cond else ' | %r' % (got,)))
    if not cond:
        bad.append(name)


m.q = lambda *a, **k: None
d = tempfile.mkdtemp()
m.ADDR = os.path.join(d, 'lp_addresses.json')
rows = {('TEST-99-%04d' % i): {'case': 'TEST-99-%04d' % i, 'confidence': 'none', 'legal': '',
                               'lpOwner': '', 'candidates': []} for i in range(50)}
json.dump(rows, open(m.ADDR, 'w', encoding='utf-8'))


def run(argv):
    sys.argv = ['lp_resolve2.py'] + argv
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        m.main()
    return buf.getvalue()


out = run(['--dry-run'])
check('default: no per-row lines', 'still unresolved (' not in out, out[:300])
check('default: the count is printed', 'resolved this pass: 0 | still needing a human: 50' in out, out)
out = run(['--dry-run', '--verbose'])
check('--verbose: one line per row', out.count('still unresolved (') == 50, out.count('still unresolved ('))

chain = open(os.path.join(os.path.dirname(os.path.abspath(m.__file__)), 'lp_refresh.py'), encoding='utf-8').read()
check('lp_refresh runs lp_resolve with --quiet', "['lp_resolve.py', '--quiet']" in chain)

print('\n==== lp_resolve2 quiet: %d failed ====' % len(bad))
sys.exit(1 if bad else 0)
