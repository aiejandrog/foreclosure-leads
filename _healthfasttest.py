"""/health answers fast from cached display counts, and never caches a hold (2026-12-28)."""
import os, sys, tempfile, threading, time
import send_server as S

fails = 0
def check(name, ok):
    global fails
    print(('PASS ' if ok else 'FAIL ') + name); fails += (not ok)

tmp = tempfile.mkdtemp()
S.SENT_LEDGER = os.path.join(tmp, 'mail_sent.json')
open(S.SENT_LEDGER, 'w').write('[]')
S._load_credentials = lambda: ('t@example.com', 'x')
builds = [0]; delay = [0.0]
real = S._health_counts_build
def build(user):
    builds[0] += 1; n = builds[0]; time.sleep(delay[0])
    v = dict(real(user)); v['sent_today'] = n; return v
S._health_counts_build = build
S._sync_verdict = lambda: {'ok': True, 'status': {}}
hold = [False]
S._text_hold = lambda: (hold[0], 'stale list' if hold[0] else '')

class H(S.Handler):
    def __init__(self): self.path = '/health'
    def _auth(self, open_ok=False): return True
    def _json(self, st, obj): self.out = obj
def get():
    h = H(); h.do_GET(); return h.out

a = get(); b = get()
check('second /health reuses the counts', builds[0] == 1 and a['sent_today'] == b['sent_today'] == 1)
hold[0] = True
check('a texting hold shows at once, counts still cached', get()['text_hold'] is True and builds[0] == 1)
hold[0] = False
S._sync_verdict = lambda: {'ok': False, 'reason': 'HOLD', 'status': {}}
check('a sync hold shows at once', get()['sync_ok'] is False and builds[0] == 1)
open(S.SENT_LEDGER, 'w').write('[ ]  ')
check('a changed ledger rebuilds the counts', get()['sent_today'] == 2)

open(S.SENT_LEDGER, 'w').write('[   ]    '); delay[0] = 1.5
t = threading.Thread(target=get); t.start(); time.sleep(0.4)
t0 = time.perf_counter(); r = get(); took = time.perf_counter() - t0; t.join()
check('a request during a rebuild does not queue behind it', took < 0.8 and r['sent_today'] == 2)
delay[0] = 0
check('and the new counts are served after it', get()['sent_today'] == 3)
S._HC['at'] -= S._HC_TTL_S + 1
check('counts expire on their own', get()['sent_today'] == 4)

src = open('tracker_template.html', encoding='utf-8').read()
i = src.index("function probeBridge(){'"); body = src[i:i + 2600]
check('worker probe waits 12s', '}, 12000)' in body and '}, 1500)' not in body)
check('worker probes never overlap and always release', 'if(_pbBusy) return' in body and body.count('_pbBusy=false') == 2)
check('auto-start keeps checking for ~60s', '_bt<20)' in src)
print('%d failed' % fails); sys.exit(1 if fails else 0)
