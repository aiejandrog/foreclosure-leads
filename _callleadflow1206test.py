"""_callleadflow1206test -- call_rows lead-flow fixes from the 2026-12-06 audit.

Run:  python _callleadflow1206test.py   (exit 0 = safe; invented leads and 555-01xx numbers, no network)

Pins:
  1. "parcel not linked": dropped only when no clean number remains. Clean numbers dial (the DNC one
     never); no number and no DNC -> Find a number; DNC only -> neither list.
  2. the -25 equity floor uses the UNDERWATER gate's basis (county value / COUNTY_ROLL_LAG, a
     confident ARV as is) and never fires on an estimated debt (loan_balance debtEst / eqest);
     a recorded judgment deep under the bar still drops.
  3. a Find a number row takes its household's seat bucket (same street line + ZIP as a dial row),
     not the bucket of its own case number.
"""
import datetime as _dt
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_T = tempfile.mkdtemp(prefix='leadflow1206_')
os.environ['DEALFLOW_BK_CACHE'] = os.path.join(_T, 'no_bk_cache.json')
os.environ.pop('CALLMODE_EQ_FLOOR', None)
import call_mode  # noqa: E402

FAILS = []


def rec(name, ok, extra=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' | ' + str(extra)[:400]) if extra and not ok else ''))
    if not ok:
        FAILS.append(name)


_AUC = (_dt.date.today() + _dt.timedelta(days=40)).strftime('%m/%d/%Y')


def lead(case, n=0, **kw):
    d = {'case': case, 'county': 'MIAMI-DADE', 'st': 'FC', 'auction': _AUC, 'days': 40, 'tier': 'B',
         'score': 50, 'value': 400000, 'owners': 'TESTER ' + case[-6:], 'oname': 'Tester',
         'addr': '%d NW 1 ST, MIAMI, FL 33101' % (100 + n), 'pkey': 'C' + case}
    d.update(kw)
    return d


def ph(nums, dnc):
    return {'phones': nums, 'phdnc': dnc, 'phsrc': ['st'] * len(nums), 'phtype': ['mobile'] * len(nums)}


def run(slim):
    sink = []
    rows, _ = call_mode.call_rows(slim, None, None, lookup=sink)
    return {r['c']: r for r in rows}, {x['c']: x for x in sink}


# ---- 1. parcel not linked ----------------------------------------------------------------------
W = {'warn': 'parcel not linked'}
P_MIX = lead('2026-091001-CA-01', 1, **W, **ph(['3055550121', '3055550122'], [True, False]))
P_CLEAN = lead('2026-091002-CA-01', 2, **W, **ph(['3055550123'], [False]))
P_DNC = lead('2026-091003-CA-01', 3, **W, **ph(['3055550124'], [True]))
P_NONE = lead('2026-091004-CA-01', 4, **W)
rows, lk = run([P_MIX, P_CLEAN, P_DNC, P_NONE])
r = rows.get(P_MIX['case'])
rec('parcel not linked + a DNC number + a clean one: a dial row on the clean number only',
    bool(r) and r.get('p') == ['3055550122'], r and r.get('p'))
rec('...the DNC number is never dialable', bool(r) and '3055550121' not in (r.get('p') or []))
rec('parcel not linked + clean number only: a dial row with that number (not retyped on Find a number)',
    P_CLEAN['case'] in rows and P_CLEAN['case'] not in lk and rows[P_CLEAN['case']].get('p') == ['3055550123'],
    (sorted(rows), sorted(lk)))
rec('parcel not linked + DNC only: on neither list', P_DNC['case'] not in rows and P_DNC['case'] not in lk)
rec('parcel not linked + no number: Find a number', P_NONE['case'] in lk and P_NONE['case'] not in rows)

# ---- 2. equity floor ---------------------------------------------------------------------------
E_LAG = lead('2026-092001-CA-01', 11, value=100000, judgment=130000, eq=-30.0, **ph(['3055550131'], [False]))
E_EST = lead('2026-092002-CA-01', 12, st='LP', auction='', days=9999, filedDate=(_dt.date.today() - _dt.timedelta(days=5)).strftime('%m/%d/%Y'),
             value=100000, eq=-60.0, eqest=True, debtEst=160000, eqstate='priced', **ph(['3055550132'], [False]))
E_DEEP = lead('2026-092003-CA-01', 13, value=100000, judgment=400000, eq=-300.0, **ph(['3055550133'], [False]))
rec('setup: the floor test reads the county-basis figure the gate uses',
    call_mode._floor_equity(E_LAG) is not None and call_mode._floor_equity(E_LAG) > -25, call_mode._floor_equity(E_LAG))
rec('setup: an estimated-only debt has no floor figure', call_mode._floor_equity(E_EST) is None)
rows, lk = run([E_LAG, E_EST, E_DEEP])
rec('a -30% lead on the raw roll that the gate does not call underwater (value / 0.70) ships',
    E_LAG['case'] in rows, sorted(rows))
rec('an LP row whose only debt is the amortization estimate is not floored', E_EST['case'] in rows, sorted(rows))
rec('a recorded judgment far above the gate basis still drops', E_DEEP['case'] not in rows, sorted(rows))
rec('_floor_equity with a confident ARV uses it as is',
    call_mode._floor_equity(dict(E_LAG, arv=100000, arvconf='ok')) == -30.0,
    call_mode._floor_equity(dict(E_LAG, arv=100000, arvconf='ok')))

# ---- 3. household seat for Find a number rows ---------------------------------------------------
# a dial row and a no-number row at the same street + ZIP, different person keys, whose own case
# buckets fall on different phones (two seats: bucket % 2)
base = 93000
pair = None
for k in range(1, 400):
    a, b = '2026-%06d-CA-01' % (base + k), '2026-%06d-CA-01' % (base + k + 500)
    if call_mode._seat_bucket(a) % 2 != call_mode._seat_bucket(b) % 2:
        pair = (a, b)
        break
rec('setup: two cases on different seats by case number', bool(pair))
H_DIAL = lead(pair[0], 0, addr='777 SW 7 AVE, MIAMI, FL 33130', **ph(['3055550141'], [False]))
H_LK = lead(pair[1], 0, addr='777 SW 7 AVE, MIAMI, FL 33130')
rows, lk = run([H_DIAL, H_LK])
rec('setup: one dial row, one Find a number row', H_DIAL['case'] in rows and H_LK['case'] in lk, (sorted(rows), sorted(lk)))
if H_DIAL['case'] in rows and H_LK['case'] in lk:
    rec('the Find a number row takes its household\'s seat bucket',
        rows[H_DIAL['case']]['sb'] == lk[H_LK['case']]['sb'], (rows[H_DIAL['case']]['sb'], lk[H_LK['case']]['sb']))
H_ALONE = lead('2026-094444-CA-01', 0, addr='999 SE 9 ST, MIAMI, FL 33131')
rows, lk = run([H_ALONE])
rec('a lone Find a number row keeps its own case bucket',
    lk.get(H_ALONE['case'], {}).get('sb') == call_mode._seat_bucket(H_ALONE['case']), lk)

print('\n%d failure(s)' % len(FAILS) if FAILS else '\nall passed')
sys.exit(1 if FAILS else 0)
