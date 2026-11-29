"""broward_resolve re-asks a stale or unreachable 'none' and never a settled row. Invented data only.
Run: python _browardretrytest.py"""
import datetime
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fl_lp import broward_resolve as B          # noqa: E402
from fl_lp.palmbeach_resolve import RESOLVER_V  # noqa: E402

fails = 0


def check(name, ok):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name)
    fails += not ok


B.time.sleep = lambda s: None

# 1. resolve_row: every query fails -> 'none' flagged unreachable (so the next run re-asks it).
real_bcpa = B.bcpa_name
B.bcpa_name = lambda q, tries=3: None
r = B.resolve_row({'owner': 'DOE, JANE'})
check('outage row is none + unreachable', r['confidence'] == 'none' and r.get('unreachable') is True)
B.bcpa_name = lambda q, tries=3: []
r = B.resolve_row({'owner': 'DOE, JANE'})
check('plain miss is not flagged unreachable', r['confidence'] == 'none' and not r.get('unreachable'))
B.bcpa_name = real_bcpa

# 2. main: which prev rows are asked again.
today = datetime.date.today()
ago = lambda d: (today - datetime.timedelta(days=d)).isoformat()  # noqa: E731
d = tempfile.mkdtemp()
src, out = os.path.join(d, 'lp.json'), os.path.join(d, 'addr.json')
cases = ['T-OLD', 'T-NEW', 'T-DOWN', 'T-HIGH', 'T-LOW', 'T-LEGACY', 'T-FRESH']
json.dump([{'case': c, 'county': 'BROWARD', 'owner': 'DOE, JANE'} for c in cases], open(src, 'w'))
json.dump({
    'T-OLD': {'confidence': 'none', 'county': 'BROWARD', 'asked': ago(31), 'v': RESOLVER_V},
    'T-NEW': {'confidence': 'none', 'county': 'BROWARD', 'asked': ago(5), 'v': RESOLVER_V},
    'T-DOWN': {'confidence': 'none', 'county': 'BROWARD', 'asked': ago(1), 'v': RESOLVER_V,
               'unreachable': True},
    'T-HIGH': {'confidence': 'high', 'county': 'BROWARD', 'rung': 'bcpa-name', 'addr': '100 NW 1st Ave'},
    'T-LOW': {'confidence': 'low', 'county': 'BROWARD', 'candidates': [{'folio': 'X1'}]},
    'T-LEGACY': {'confidence': 'none', 'county': 'BROWARD'},
}, open(out, 'w'))

asked = []


def fake_resolve(rec):
    asked.append(rec['case'])
    return {'confidence': 'none', 'evidence': 'x', 'candidates': []}


B.SRC, B.OUT, B.resolve_row = src, out, fake_resolve
B.recheck_condos = B.backfill_mail = lambda prev: 0
sys.argv = ['broward_resolve']
B.main()
got = json.load(open(out))

check('none asked 31 days ago is re-asked', 'T-OLD' in asked)
check('none asked 5 days ago is skipped', 'T-NEW' not in asked)
check('unreachable none is re-asked at once', 'T-DOWN' in asked)
check('bcpa-name high is skipped and kept', 'T-HIGH' not in asked and got['T-HIGH']['confidence'] == 'high')
check('ladder low is skipped and kept', 'T-LOW' not in asked and got['T-LOW']['confidence'] == 'low')
check('legacy none with no asked date is re-asked', 'T-LEGACY' in asked)
check('new case is asked', 'T-FRESH' in asked)
check('results stamped asked + v',
      all(got[c].get('asked') == today.isoformat() and got[c].get('v') == RESOLVER_V for c in asked))
check('re-asked outage row no longer flagged after a clean answer', not got['T-DOWN'].get('unreachable'))
print('FAILURES:', fails)
sys.exit(1 if fails else 0)
