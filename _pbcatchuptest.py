"""pb_lp_catchup: runs only when Palm Beach failed, the repo is free and the portal is up. Offline; no network."""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pb_lp_catchup as C
F = []
def ck(n, c, extra=None):
    print(('  ok   ' if c else '  FAIL ') + n)
    if not c: F.append(n)
d = tempfile.mkdtemp(prefix='pbc_')
def st(counties):
    p = os.path.join(d, 's.json'); json.dump({'counties': counties}, open(p, 'w')); return p
ck('PB failed -> needs a sweep', C.pb_needs_sweep(st({'PALM BEACH': 'failed', 'BROWARD': 'ok'})))
ck('PB ok -> nothing to do', not C.pb_needs_sweep(st({'PALM BEACH': 'ok'})))
ck('PB partial -> nothing to do (it ran)', not C.pb_needs_sweep(st({'PALM BEACH': 'partial'})))
ck('no PB entry -> needs a sweep', C.pb_needs_sweep(st({'BROWARD': 'ok'})))
ck('missing file -> needs a sweep', C.pb_needs_sweep(os.path.join(d, 'nope.json')))
calls = []
C.run = lambda a: calls.append(a) or 0
C.pb_needs_sweep = lambda path=None: True
import pipeline_alerts, palmbeach_liens as P
pipeline_alerts.git_blocked = lambda here: 'refresh-running'
C.main(); ck('a running refresh blocks it', calls == [])
pipeline_alerts.git_blocked = lambda here: ''
P.portal_state = lambda timeout=30: ('offline', 503)
C.main(); ck('portal offline -> no sweep', calls == [])
P.portal_state = lambda timeout=30: ('up', 200)
seq = iter([True, False])
C.pb_needs_sweep = lambda path=None: next(seq)
C.main()
ck('portal up -> sweep PB only, resolve, lp_leads, publish',
   [c[0] for c in calls] == ['lis_pendens.py', os.path.join('fl_lp', 'palmbeach_resolve.py'), 'lp_leads.py', 'quick_publish.py']
   and calls[0][-1] == 'palm-beach', calls)
print('all passed' if not F else '%d FAILED' % len(F)); sys.exit(1 if F else 0)
