"""gen_tax_links: a missing/short Algolia 'results' must count as failed and exit non-zero.
Invented data only; requests.post is stubbed (no network)."""
import io, json, os, sys, tempfile, contextlib
import gen_tax_links as g


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._b = status, body
    def json(self):
        return self._b


def _run(resp, n=3):
    d = tempfile.mkdtemp()
    g.LEADS, g.OUT = os.path.join(d, 'leads.json'), os.path.join(d, 'out.json')
    with open(g.LEADS, 'w') as f:
        json.dump([{'case': 'CACE-99-%06d' % i, 'folio': '5140000000%02d' % i} for i in range(n)], f)
    g.requests.post = lambda *a, **k: resp
    g.time.sleep = lambda s: None
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = g.main([])
    return rc, buf.getvalue()


fails = 0
def check(name, cond, out=''):
    global fails
    print(('ok   ' if cond else 'FAIL ') + name)
    if not cond:
        fails += 1
        print(out)

# 1. Algolia refuses the request: 403 + message, no 'results'
rc, out = _run(_Resp(403, {'message': 'Invalid Application-ID or API key', 'status': 403}))
check('403 exits non-zero', rc != 0, out)
check('403 counts all 3 as unresolved', '0 new, 3 unresolved' in out, out)
check('403 prints status + message', '403' in out and 'Invalid Application-ID' in out, out)

# 2. short results (1 of 3)
rc, out = _run(_Resp(200, {'results': [{'hits': [{'objectID': 'a/b/c/d/514000000000'}]}]}))
check('short results exits non-zero', rc != 0, out)
check('short results: 1 linked, 2 unresolved', '1 new, 2 unresolved' in out, out)

# 3. full results, genuine misses: not an API failure, exit 0
rc, out = _run(_Resp(200, {'results': [{'hits': []}] * 3}))
check('genuine misses exit 0', rc == 0, out)
check('genuine misses counted', '0 new, 3 unresolved' in out, out)

print('ALL PASS' if not fails else '%d FAILED' % fails)
sys.exit(1 if fails else 0)
