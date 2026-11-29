"""comps._comps_county: county sales layer + statewide roll join (2026-11-29). Offline, invented parcels."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import comps as C  # noqa: E402

FAIL = []


def ck(n, c, extra=''):
    print(('  ok   ' if c else '  FAIL ') + n + (('  | %s' % (extra,)) if extra and not c else ''))
    if not c:
        FAIL.append(n)


MS24, MS25, MS26 = 1717200000000, 1748736000000, 1780272000000
BW = C.COUNTY_NO['BROWARD']
SALES = {  # layer -> features (attribute names carry the join prefix, as the live server sends them)
    17: [('S1', '$400,000', 'Q', MS26), ('ME', '$500,000', 'Q', MS26), ('S2', '$410,000', 'U', MS26)],
    18: [('S3', '$390,000', 'Q', MS25), ('S4', '$45,000', 'Q', MS25), ('S5', '$9,000,000', 'Q', MS25)],
    19: [('S1', '$300,000', 'Q', MS24), ('S6', '$380,000', 'Q', MS24), ('S7', '$370,000', 'Q', MS24)],
}
ROLL = {'S1': ('001', 1000), 'S3': ('001', 1100), 'S5': ('001', 1000), 'S6': ('001', 3000),
        'S7': ('100', 1000), 'S2': ('001', 1000)}
CALLS = []


def fake_q(params, tries=3, url=None):
    CALLS.append((url or 'statewide', params.get('where', '')))
    u = url or ''
    if u.endswith('/16/query'):
        return {'spatialReference': {'wkid': 2236},
                'features': [{'geometry': {'rings': [[[0, 0], [10, 0], [10, 10], [0, 10]]]}}]}
    for lyr, rows in SALES.items():
        if u.endswith('/%d/query' % lyr):
            return {'features': [{'attributes': {
                'SQLGIS02.dbo.BCPA_SALES.FOLIO_NUMBER': p, 'SQLGIS02.dbo.BCPA_SALES.SALE_AMOUNT': amt,
                'SQLGIS02.dbo.BCPA_SALES.SALE_VER': q, 'SQLGIS02.dbo.BCPA_SALES.SALE_DATE': ms}}
                for p, amt, q, ms in rows]}
    feats = []
    for p, (dor, lv) in ROLL.items():
        if "'%s'" % p in params.get('where', ''):
            feats.append({'attributes': {'PARCEL_ID': p, 'CO_NO': BW, 'PHY_ADDR1': '1 TEST ST',
                                         'TOT_LVG_AR': lv, 'DOR_UC': dor}})
    return {'features': feats}


C._q = fake_q
C.time.sleep = lambda s: None
out = C._comps_county(BW, {'pid': 'ME', 'sqft': 1000, 'c': (-80.1, 26.1)}, 0.75)
ids = [c['price'] for c in out]
ck('the subject parcel itself is never a comp', 500000 not in ids, ids)
ck('unqualified (U) sales are dropped', 410000 not in ids, ids)
ck('sales at or under $50k are dropped', 45000 not in ids, ids)
ck('a $/sqft above the cap is dropped (non-arm\'s-length)', 9000000 not in ids, ids)
ck('a parcel outside 55-145% of the subject sqft is dropped', 380000 not in ids, ids)
ck('non-residential land use is dropped', 370000 not in ids, ids)
ck('a parcel sold twice keeps only its NEWEST sale', 300000 not in ids and 400000 in ids, ids)
ck('newest first', ids == [400000, 390000], ids)
ck('row shape matches the old statewide comps', set(out[0]) == {'addr', 'price', 'yr', 'sqft', 'psf'}, out[0])
n_roll = sum(1 for u, _ in CALLS if u == 'statewide')
C._comps_county(BW, {'pid': 'ME', 'sqft': 1000}, 0.75)
ck('roll lookups are cached across leads in one run', sum(1 for u, _ in CALLS if u == 'statewide') == n_roll)

C._PT.clear()
C._PT[(BW, 'UNIT')] = None
seen = []
_orig = C._q
C._q = lambda params, tries=3, url=None: (seen.append(params.get('geometry')), {'features': []})[1]
C._county_sales(BW, 'UNIT', 0.75, (-80.1, 26.2))
ck('a condo unit with no county polygon searches from its lon/lat', seen and '"wkid": 4326' in seen[0], seen[:1])

print('\n%s' % ('all passed' if not FAIL else '%d FAILED' % len(FAIL)))
sys.exit(1 if FAIL else 0)
