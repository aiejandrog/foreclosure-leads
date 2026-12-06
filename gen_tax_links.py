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

# Public search-only Algolia credentials lifted from the site's own public config (they are
# shipped to every visitor's browser — not secrets). Index: Broward property-tax accounts.
APPID, KEY, IDX = '0LWZO52LS2', 'c0745578b56854a1b90ed57b63fbf0ba', 'fl-broward.property_tax'
# The site rotates that public key (the pair above has answered 403 "Invalid Application-ID or API
# key" since 2026-10-26). These env vars take the current pair without a code change: open the tax
# portal in a real browser, DevTools > Network, any *-dsn.algolia.net request's two x-algolia headers.
ENV_APPID, ENV_KEY = 'COUNTY_TAXES_ALGOLIA_APPID', 'COUNTY_TAXES_ALGOLIA_KEY'


def _creds():
    appid = (os.environ.get(ENV_APPID) or '').strip() or APPID
    key = (os.environ.get(ENV_KEY) or '').strip() or KEY
    return (f'https://{appid}-dsn.algolia.net/1/indexes/*/queries',
            {'x-algolia-application-id': appid, 'x-algolia-api-key': key})


API, HDR = _creds()
BASE = 'https://county-taxes.net/broward/property-tax/'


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

    api, hdr = _creds()
    ok = fail = api_fail = 0
    for i in range(0, len(todo), 20):            # Algolia multi-query: 20 folios per POST
        chunk = todo[i:i + 20]
        body = {'requests': [{'indexName': IDX,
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
                      f'The site rotated its public key: set {ENV_APPID} / {ENV_KEY} to the pair '
                      f'its tax portal sends now (browser DevTools > any *-dsn.algolia.net request).')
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
