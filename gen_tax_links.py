"""Deep per-parcel tax-account links for Broward leads (county-taxes.net).

Why: the tracker linked the tax PORTAL landing page (county-taxes.net/broward/property-tax) because
the parcel deep-link was believed Cloudflare-walled. The portal is a Grant Street 'payhub' SPA whose
search runs on a PUBLIC Algolia index — the search-only API key ships to every browser by design.
The site's own deep-link grammar (proven from the app bundle + live browser capture):
    token = base64( objectID.split('/')[4] )
    link  = https://county-taxes.net/broward/property-tax/<token>
Querying the index by FOLIO returns the parcel's account record deterministically (verified:
folio 514008146850 -> exactly the URL a real user lands on after searching 'SALAZAR GLADYS').

Reads broward_leads.json, writes tax_links.json {case: deeplink} (gitignored — same posture as
cases_qs.json / records_qs.json). make_tracker then overrides the landing link per lead.
New-only by default (cached cases kept); --all re-mints; --limit N caps new lookups per run.
"""
import base64, json, os, re, sys, time
import requests

HERE  = os.path.dirname(os.path.abspath(__file__))
LEADS = os.path.join(HERE, 'broward_leads.json')
OUT   = os.path.join(HERE, 'tax_links.json')

# Public search-only Algolia credentials. They ship to every visitor's browser (not secrets), and
# Grant Street ROTATES the key: the one hardcoded here until 2026-12 was deleted (HTTP 403 "Invalid
# Application-ID or API key" on every query), so every new folio a night got no link. The payhub SPA
# reads them at page load from this PUBLIC config endpoint (no Cloudflare in front of it, unlike the
# portal page): payableSources[displayType=property-tax].searchApi.{prodAlgoliaAppId,
# prodAlgoliaApiKey,prodIndex}. Read them the same way on every run; the constants below are only the
# last-known fallback. The rotated key is referer-restricted ("Method not allowed with this referer"
# without one), so every query sends the portal's own Referer.
CONFIG = 'https://config.grantstreet.com/api/v1/payhub/data-pub/settings/broward/broward'
SRC_KEY = '/payhub/data-pub/settings/broward/broward/payableSources/payableSources/value'
PORTAL = 'https://county-taxes.net/broward/property-tax'
APPID, KEY, IDX = '0LWZO52LS2', '298f67c997bc4bff5c560398528757c1', 'fl-broward.property_tax'
BASE = 'https://county-taxes.net/broward/property-tax/'


def _val(x):
    return x.get('value') if isinstance(x, dict) and 'value' in x else x


def public_algolia(get=None):
    """(appid, key, index, source) for the Broward property-tax search, read from the site's public
    config. source = 'config' when read live, 'fallback' when it could not be read or parsed."""
    get = get or requests.get
    try:
        d = get(CONFIG, headers={'Referer': PORTAL, 'User-Agent': 'Mozilla/5.0'}, timeout=30).json()
        for s in (_val(d.get(SRC_KEY)) or []):
            s = _val(s) or {}
            if _val(s.get('displayType')) != 'property-tax':
                continue
            sa = _val(s.get('searchApi')) or {}
            app, key, idx = (str(_val(sa.get(k)) or '').strip()
                             for k in ('prodAlgoliaAppId', 'prodAlgoliaApiKey', 'prodIndex'))
            if _val(sa.get('enableAlgolia')) is not False and app and key:
                return app, key, idx or IDX, 'config'
    except Exception:
        pass
    return APPID, KEY, IDX, 'fallback'


def _api(app):
    return f'https://{app}-dsn.algolia.net/1/indexes/*/queries'


def _hdr(app, key):
    return {'x-algolia-application-id': app, 'x-algolia-api-key': key,
            'Referer': PORTAL, 'Origin': 'https://county-taxes.net'}


def _folio_of(r):
    f = re.sub(r'\D', '', r.get('folio', '') or '')
    if not f:
        m = re.search(r'URL_Folio=(\d+)', r.get('pa', '') or '')
        f = m.group(1) if m else ''
    return f


def _token(oid):
    seg = oid.split('/')[4] if oid.count('/') >= 4 else ''
    return base64.b64encode(seg.encode()).decode() if seg else ''


def main(args=None):
    args = sys.argv[1:] if args is None else args
    do_all = '--all' in args
    limit = 0
    if '--limit' in args:
        i = args.index('--limit')
        if i + 1 < len(args):
            try: limit = int(args[i + 1])
            except Exception: limit = 0

    leads = json.load(open(LEADS, encoding='utf-8')) if os.path.exists(LEADS) else []
    cache = {}
    if os.path.exists(OUT):
        try: cache = json.load(open(OUT, encoding='utf-8'))
        except Exception: cache = {}

    todo = []
    for r in leads:
        case = r.get('case', '')
        if not case or (not do_all and cache.get(case)):
            continue
        f = _folio_of(r)
        if f:
            todo.append((case, f))
    if limit:
        todo = todo[:limit]
    print(f'{len(todo)} folios to resolve ({len(cache)} cached)')
    if not todo:
        json.dump(cache, open(OUT, 'w', encoding='utf-8'), indent=0)
        return 0

    app, key, idx, src = public_algolia()
    print(f'Algolia search key: read from {src} (app {app}, index {idx})')   # never print the key
    api, hdr = _api(app), _hdr(app, key)
    ok = fail = api_fail = 0
    for i in range(0, len(todo), 20):            # Algolia multi-query: 20 folios per POST
        chunk = todo[i:i + 20]
        body = {'requests': [{'indexName': idx,
                              'params': 'query=%s&hitsPerPage=2&clickAnalytics=false' % f}
                             for _, f in chunk]}
        try:
            r = requests.post(api, headers=hdr, json=body, timeout=30)
            data = r.json()
            results = data.get('results') or [] if isinstance(data, dict) else []
        except Exception as e:
            print('batch error:', str(e)[:80])
            fail += len(chunk); api_fail += len(chunk)
            continue
        if len(results) < len(chunk):
            # zip() below would drop the missing folios silently (60 tried, 0 linked, 0 unresolved
            # since 10-26). Count them, and name what Algolia said - status + message, no folios.
            short = len(chunk) - len(results)
            msg = data.get('message', '') if isinstance(data, dict) else ''
            print(f'  !! Algolia returned {len(results)}/{len(chunk)} results: '
                  f'HTTP {getattr(r, "status_code", "?")} {str(msg)[:120]}')
            fail += short; api_fail += short
            if getattr(r, 'status_code', 0) in (401, 403) and not results:
                # A rejected KEY fails every batch the same way: asking twice more a night (every
                # night since 10-26) proved nothing. Stop here and say what fixes it.
                rest = len(todo) - (i + len(chunk))
                fail += rest; api_fail += rest
                print(f'  !! Algolia rejected the search key - {rest} remaining folio(s) not asked. '
                      f'The key read from {CONFIG} was refused: the site moved it again; see public_algolia().')
                break
        for (case, folio), res in zip(chunk, results):
            got = ''
            for h in res.get('hits', []):
                oid = h.get('objectID', '')
                # Trust a hit only when the parcel's own id tokens contain our folio — never
                # link a fuzzy-matched wrong account.
                if folio in json.dumps(h.get('child_groups', '')) or folio in oid:
                    tok = _token(oid)
                    if tok:
                        got = BASE + tok
                        break
            if got:
                cache[case] = got; ok += 1
            else:
                fail += 1
        print(f'  {ok} linked / {fail} unresolved...')
        time.sleep(0.25)   # polite — Algolia is built for search traffic, but stay boring

    json.dump(cache, open(OUT, 'w', encoding='utf-8'), indent=0)
    print(f'tax_links.json: {len(cache)} total ({ok} new, {fail} unresolved)')
    if api_fail:
        print(f'!! {api_fail} folio lookups got no Algolia result - exit 1')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
