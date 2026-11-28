"""stub_resolve._md_pagis_fallback (2026-11-28): only a HIGH county-parcel-layer match is taken for a
Miami-Dade auction stub, and owner_clean is read when the defendants field parses to nobody.
Offline: the parcel layer and the appraiser read are faked."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'fl_lp'))
import stub_resolve as S  # noqa: E402
import palmbeach_resolve as PR  # noqa: E402

FAIL = []


def check(name, cond, extra=''):
    print(('  ok   ' if cond else '  FAIL ') + name + (('  | %s' % extra) if extra and not cond else ''))
    if not cond:
        FAIL.append(name)


seen = {}


def fake_pagis(conf, folio='3012345678901'):
    def f(rec, names=None, q=None, enrich=None):
        seen['names'] = list(names or [])
        if conf == 'none':
            return {'confidence': 'none', 'candidates': []}
        return {'confidence': conf, 'folio': folio, 'addr': '100 SW 1 ST', 'city': 'Miami', 'zip': '33130'}
    return f


VAL = lambda county, folio: (None, {'market_value': 450000, 'homestead': True})  # noqa: E731
NOVAL = lambda county, folio: (None, {'market_value': 0})                          # noqa: E731
orig_p, orig_l = PR.resolve_pagis_name, S._legal_of
try:
    row = {'Case #': 'X-1', 'defendants': 'RIVERA, LUIS; SOME CONDO ASSOCIATION INC', 'owner_clean': 'LUIS RIVERA'}
    PR.resolve_pagis_name, S._legal_of = fake_pagis('high'), VAL
    r = S._md_pagis_fallback(row)
    check('high match -> folio, value info, street address', r and r['folio'] == '3012345678901'
          and r['how'] == 'pagis-name-high' and r['info']['market_value'] == 450000 and '100 SW 1 ST' in r['addr'], r)
    check('the defendant is asked for (the association is not a person)',
          any('RIVERA' in n.upper() for n in seen.get('names', [])), seen)

    for conf in ('medium', 'low', 'none'):
        PR.resolve_pagis_name = fake_pagis(conf)
        check('%s match is NOT taken (never guess)' % conf, S._md_pagis_fallback(row) is None)

    PR.resolve_pagis_name, S._legal_of = fake_pagis('high'), NOVAL
    check('a parcel the appraiser gives no value for is not taken', S._md_pagis_fallback(row) is None)

    PR.resolve_pagis_name, S._legal_of = fake_pagis('high'), VAL
    row2 = {'Case #': 'X-2', 'defendants': '', 'owner_clean': 'MARIA LOPEZ'}
    r = S._md_pagis_fallback(row2)
    check('owner_clean is read when the defendants field is empty', r is not None
          and any('LOPEZ' in n.upper() for n in seen.get('names', [])), seen)
    check('no name at all -> nothing asked, nothing taken', S._md_pagis_fallback({'Case #': 'X-3'}) is None)

    def boom(*a, **k):
        raise RuntimeError('layer down')
    PR.resolve_pagis_name = boom
    check('a parcel-layer error is a miss, never a crash', S._md_pagis_fallback(row) is None)
finally:
    PR.resolve_pagis_name, S._legal_of = orig_p, orig_l

print('\n%s' % ('all passed' if not FAIL else '%d FAILED' % len(FAIL)))
sys.exit(1 if FAIL else 0)
