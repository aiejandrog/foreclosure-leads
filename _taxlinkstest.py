"""gen_tax_links: a missing/short Algolia 'results' must count as failed and exit non-zero.
Invented data only; requests.post is stubbed (no network)."""
import io, json, os, sys, tempfile, contextlib
import gen_tax_links as g


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._b = status, body
    def json(self):
        return self._b


SRC = '/payhub/data-pub/settings/broward/broward/payableSources/payableSources/value'


def _cfg(entries):
    """Invented payhub config in the real envelope shape: {path: {'value': [{'value': {...}}]}}."""
    out = []
    for dt, app, key, idx, on in entries:
        sa = {'enableAlgolia': {'value': on}, 'prodAlgoliaAppId': {'value': app},
              'prodAlgoliaApiKey': {'value': key}, 'prodIndex': {'value': idx}}
        out.append({'value': {'displayType': {'value': dt}, 'searchApi': {'value': sa}}})
    return {SRC: {'source': 'x', 'value': out}}


GOOD_CFG = _cfg([('rex-vehicle-registration', '', '', '', False),
                 ('business-tax', 'APPB', 'keybusiness', 'fl-x.business_tax', True),
                 ('property-tax', 'APPNEW', 'keynewpublic', 'fl-x.property_tax', True)])
SENT = []


def _run(resp, n=3, cfg=GOOD_CFG):
    d = tempfile.mkdtemp()
    g.LEADS, g.OUT = os.path.join(d, 'leads.json'), os.path.join(d, 'out.json')
    with open(g.LEADS, 'w') as f:
        json.dump([{'case': 'CACE-99-%06d' % i, 'folio': '5140000000%02d' % i} for i in range(n)], f)
    def _get(*a, **k):
        if isinstance(cfg, Exception):
            raise cfg
        return _Resp(200, cfg)
    g.requests.get = _get
    def _post(url, headers=None, json=None, **k):
        SENT.append((url, dict(headers or {}), json))
        return resp
    del SENT[:]
    g.requests.post = _post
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

# 4. the search key is re-read from the public config, property-tax entry only, with a Referer
rc, out = _run(_Resp(200, {'results': [{'hits': []}] * 3}))
url, hdr, body = SENT[0]
check('config key used (not business-tax, not fallback)',
      hdr.get('x-algolia-api-key') == 'keynewpublic' and hdr.get('x-algolia-application-id') == 'APPNEW', hdr)
check('host follows config app id', url.startswith('https://APPNEW-dsn.algolia.net/'), url)
check('index follows config', body['requests'][0]['indexName'] == 'fl-x.property_tax', body)
check('Referer is the portal (key is referer-restricted)', hdr.get('Referer') == g.PORTAL, hdr)
check('run says the key came from config, never prints it', 'from config' in out and 'keynewpublic' not in out, out)

# 5. config unreachable -> last-known constants, run still proceeds
rc, out = _run(_Resp(200, {'results': [{'hits': []}] * 3}), cfg=ValueError('boom'))
check('config down -> fallback key', SENT and SENT[0][1].get('x-algolia-api-key') == g.KEY, out)
check('config down -> says fallback', 'from fallback' in out, out)

# 6. property-tax entry with Algolia switched off / blank key -> fallback, not a blank key
for name, cfg in (('disabled', _cfg([('property-tax', 'APPNEW', 'k', 'i', False)])),
                  ('blank key', _cfg([('property-tax', 'APPNEW', '', 'i', True)])),
                  ('reshaped config', {'unexpected': []})):
    app, key, idx, src = g.public_algolia(get=lambda *a, cfg=cfg, **k: _Resp(200, cfg))
    check('%s -> fallback' % name, src == 'fallback' and key == g.KEY, (app, key, idx, src))

print('ALL PASS' if not fails else '%d FAILED' % fails)
sys.exit(1 if fails else 0)
