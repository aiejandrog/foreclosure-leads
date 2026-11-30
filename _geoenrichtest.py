"""geo_enrich: a cached point is reused only for the address it was made from; a Miami-Dade lead's legacy point
outside Miami-Dade (the md-name rung searched the Martin roll until 2026-11-29) is re-geocoded or dropped.
Invented addresses and cases only. No network: geocode_batch / geocode_one are stubbed."""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import geo_enrich as GE  # noqa: E402

FAILS = []


def rec(name, ok, info=''):
    print(('ok   ' if ok else 'FAIL ') + name + ('' if ok else ' | %s' % (info,)))
    if not ok:
        FAILS.append(name)


MIAMI = (25.7, -80.3)
MARTIN = (27.1, -80.2)
asked = []


def batch(rows):
    asked.extend(r[0] for r in rows)
    return {r[0]: MIAMI for r in rows if not r[1].startswith('999')}   # '999 ...' never matches


GE.geocode_batch = batch
GE.geocode_one = lambda a: None
GE.time.sleep = lambda s: None

LEADS = [
    ('MD-OLD-MARTIN', {'county': 'MIAMI-DADE', 'addr': '100 NW 1st Ave, Miami, 33101'}),   # legacy Martin pin
    ('MD-OLD-OK', {'county': 'MIAMI-DADE', 'addr': '200 NW 1st Ave, Miami, 33101'}),       # legacy, in county
    ('MD-GONE', {'county': 'MIAMI-DADE', 'addr': ''}),                                     # address re-resolved away
    ('BR-OLD', {'county': 'BROWARD', 'addr': '300 Test St, Testville, 33301'}),            # legacy north of 25.98
    ('MD-MOVED', {'county': 'MIAMI-DADE', 'addr': '400 New St, Miami, 33101'}),            # 'a' no longer matches
    ('MD-SAME', {'county': 'MIAMI-DADE', 'addr': '500 Same St, Miami, 33101'}),            # 'a' matches
    ('MD-MISS', {'county': 'MIAMI-DADE', 'addr': '999 Nowhere Rd, Miami, 33101'}),         # stale and new misses
    ('TWO', {'county': 'MIAMI-DADE', 'addr': '600 First St, Miami, 33101'}),               # two sources, one case
    ('TWO', {'county': 'MIAMI-DADE', 'addr': '700 Second St, Miami, 33101'}),
]
GE._leads = lambda: LEADS

with tempfile.TemporaryDirectory() as td:
    GE.OUT = os.path.join(td, 'geo.json')
    json.dump({
        'MD-OLD-MARTIN': {'lat': MARTIN[0], 'lng': MARTIN[1]},
        'MD-OLD-OK': {'lat': MIAMI[0], 'lng': MIAMI[1]},
        'MD-GONE': {'lat': MARTIN[0], 'lng': MARTIN[1]},
        'BR-OLD': {'lat': 26.1, 'lng': -80.2},
        'MD-MOVED': {'lat': MIAMI[0], 'lng': MIAMI[1], 'a': GE._akey('1 Old St', '33101')},
        'MD-SAME': {'lat': 1.0, 'lng': 2.0, 'a': GE._akey('500 Same St', '33101')},
        'MD-MISS': {'lat': MARTIN[0], 'lng': MARTIN[1]},
        'TWO': {'lat': 3.0, 'lng': 4.0, 'a': GE._akey('600 First St', '33101')},
    }, open(GE.OUT, 'w'))
    GE.main()
    got = json.load(open(GE.OUT))
    rec('a legacy Miami-Dade point in Martin is re-geocoded and stamped',
        got['MD-OLD-MARTIN'] == {'lat': MIAMI[0], 'lng': MIAMI[1], 'a': GE._akey('100 NW 1st Ave', '33101')}, got.get('MD-OLD-MARTIN'))
    rec('a legacy Miami-Dade point inside the county is kept as is', got['MD-OLD-OK'] == {'lat': MIAMI[0], 'lng': MIAMI[1]})
    rec('a lead with no address left drops its out-of-county point', 'MD-GONE' not in got)
    rec('a legacy Broward point is never second-guessed by the Miami-Dade box', got['BR-OLD'] == {'lat': 26.1, 'lng': -80.2})
    rec('an address change re-geocodes', got['MD-MOVED'].get('a') == GE._akey('400 New St', '33101'))
    rec('the same address is not asked again', got['MD-SAME'] == {'lat': 1.0, 'lng': 2.0, 'a': GE._akey('500 Same St', '33101')})
    rec('a stale point whose new address misses is dropped, not kept', 'MD-MISS' not in got)
    rec('two sources for one case: the first address wins, nothing re-asked', got['TWO']['lat'] == 3.0)
    rec('only the stale cases were sent', sorted(asked) == ['MD-MISS', 'MD-MOVED', 'MD-OLD-MARTIN'], asked)
    rec('no plaintext street is written to the tracked cache',
        not any(ch in json.dumps(got) for ch in ('Ave', ' St', '|')), json.dumps(got)[:200])
    del asked[:]
    GE.main()
    rec('a second run asks only the miss again', asked == ['MD-MISS'], asked)

print('ALL PASS' if not FAILS else 'FAILED: ' + '; '.join(FAILS))
sys.exit(1 if FAILS else 0)
