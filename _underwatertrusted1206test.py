"""_underwatertrusted1206test -- the UNDERWATER hold counts only debt the equity math trusts (2026-12-06).

Run:  python _underwatertrusted1206test.py   (exit 0 = safe; invented leads, 555-01xx numbers, no network)

Pins:
  1. a low-confidence, name-matched chain (orconf 'low', not priced) is the ONLY debt -> no UNDERWATER,
     not held, reaches Call Mode, and the card still says CEILING (unverified) with the dollars kept
     as `unverified` on trusted_debt_of.
  2. trusted debt over the value (confident chain, a priced Miami low chain, a judgment) -> still held.
  3. mixed (judgment + low chain) -> held only when the judgment ALONE clears the underwater bar.
  4. Call Mode's equity math and the gate use one test (chain_untrusted), so they cannot disagree.
"""
import datetime as _dt
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_T = tempfile.mkdtemp(prefix='uwtrusted1206_')
os.environ['DEALFLOW_BK_CACHE'] = os.path.join(_T, 'no_bk_cache.json')
os.environ.pop('CALLMODE_EQ_FLOOR', None)
os.environ.pop('DEALFLOW_DILIGENCE_GATE', None)
import diligence_flags as DF  # noqa: E402
import diligence_gate as DG  # noqa: E402
import equity_state as ES  # noqa: E402
import call_mode  # noqa: E402

FAILS = []


def rec(name, ok, extra=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' | ' + str(extra)[:300]) if extra and not ok else ''))
    if not ok:
        FAILS.append(name)


_AUC = (_dt.date.today() + _dt.timedelta(days=40)).strftime('%m/%d/%Y')
# county value 200,000 -> the gate's bar is 200,000 / COUNTY_ROLL_LAG (0.70) = 285,714


def lp(case, n, **kw):
    d = {'case': case, 'county': 'BROWARD', 'st': 'LP', 'ctype': 'MORTGAGE FORECLOSURE', 'days': 9999,
         'tier': 'B', 'score': 50, 'value': 200000, 'owners': 'TESTER ' + case[-5:], 'oname': 'Tester',
         'addr': '%d NE 1 ST, FORT LAUDERDALE, FL 33301' % (100 + n), 'pkey': 'P' + case,
         'phones': ['954555010%d' % n], 'phdnc': [False], 'phsrc': ['st'], 'phtype': ['mobile']}
    d.update(kw)
    return d


def fc(case, n, **kw):
    d = lp(case, n, st='FC', auction=_AUC, days=40)
    d.update(kw)
    return d


def uw(r):
    return 'UNDERWATER' in (DF.contact_gate(r).get('codes') or [])


# ---- 1. low-confidence chain is the only debt ---------------------------------------------------
LOW = lp('CACE26-900001', 1, orconf='low', eqstate='unpriced', eqlow=True, orsurv=400000)
LOW_NONE = lp('CACE26-900002', 2, orconf='low', eqstate='none', orsurvfirst=350000)
td = DF.trusted_debt_of(LOW)
rec('low chain: trusted debt is 0 and the 400k rides as unverified',
    td['total'] == 0 and td['unverified'] == 400000, td)
rec('low chain: known_debt_of itself is unchanged (400k still visible)',
    DF.known_debt_of(LOW)['total'] == 400000)
rec('low-only debt -> no UNDERWATER flag', not uw(LOW) and not uw(LOW_NONE),
    [DF.contact_gate(LOW).get('codes'), DF.contact_gate(LOW_NONE).get('codes')])
g = DG.gate(LOW)
rec('low-only debt -> gate releases it', g['hold'] is False, g)
c = ES.card(LOW)
rec('low-only debt -> card is a CEILING (unverified), never a quotable figure',
    c['state'] == 'unpriced' and not c['fact'] and not c['may_quote']
    and c['label'].startswith(('CEILING', 'UNVERIFIED')), c)
_b = dict(LOW)                     # the slim bake's own sequence (foreclosure_leads DILIGENCE BAKE)
_b.update(DF.annotate(_b))
_b.update(DG.board_fields(_b))
if not DG.gate(_b)['hold']:
    _b.pop('ddhold', None)
rec('slim bake: no ddhold, no UNDERWATER in its flags',
    not _b.get('ddhold') and 'UNDERWATER' not in str(_b.get('ddflags')), _b.get('ddflags'))

# ---- 2. trusted debt over value ------------------------------------------------------------------
OK = lp('CACE26-900003', 3, orconf='ok', eqstate='priced', orsurv=400000)
MD_LOW_PRICED = lp('2026-900004-CA-01', 4, county='MIAMI-DADE', orconf='low', eqstate='priced',
                   orsurv=400000)
JUDG = fc('CACE26-900005', 5, judg=300000, orconf='low', eqstate='unpriced')
for nm, r in (('confident chain', OK), ('Miami low chain equity_state PRICED', MD_LOW_PRICED),
              ('judgment alone', JUDG)):
    rec('trusted debt over value (%s) -> UNDERWATER, held' % nm, uw(r) and DG.gate(r)['hold'] is True,
        DG.gate(r))
rec('trusted chain carries no unverified dollars', DF.trusted_debt_of(OK)['unverified'] == 0)

# ---- 3. mixed --------------------------------------------------------------------------------------
MIX_HELD = fc('CACE26-900006', 6, judg=290000, orconf='low', eqstate='unpriced', orsurv=100000)
MIX_FREE = fc('CACE26-900007', 7, judg=150000, orconf='low', eqstate='unpriced', orsurv=200000)
rec('mixed: judgment alone over the bar -> held', uw(MIX_HELD) and DG.gate(MIX_HELD)['hold'] is True)
rec('mixed: judgment alone under the bar (350k only with the low chain) -> not UNDERWATER',
    not uw(MIX_FREE) and DF.known_debt_of(MIX_FREE)['total'] >= 200000 / DF.COUNTY_ROLL_LAG,
    DF.contact_gate(MIX_FREE))
rec('mixed: trusted part is the judgment only', DF.trusted_debt_of(MIX_FREE)['total'] == 150000
    and DF.trusted_debt_of(MIX_FREE)['unverified'] == 200000)

# ---- 4. Call Mode agrees with the gate ------------------------------------------------------------
rec('Call Mode floor ignores the low chain (no recorded debt -> no floor)',
    call_mode._floor_equity(LOW) is None, call_mode._floor_equity(LOW))
rec('Call Mode floor counts the trusted chain', (call_mode._floor_equity(OK) or 0) < -25,
    call_mode._floor_equity(OK))
rec('Call Mode equity counts a PRICED Miami low chain, as the gate does',
    call_mode._call_equity_parts(dict(MD_LOW_PRICED, eq=50))[0] < 0,
    call_mode._call_equity_parts(dict(MD_LOW_PRICED, eq=50)))
rec('Call Mode equity leaves an unpriced low chain out',
    call_mode._call_equity_parts(dict(MIX_FREE, eq=50))[0] == 25.0,
    call_mode._call_equity_parts(dict(MIX_FREE, eq=50)))

NOPH = lp('CACE26-900008', 8, orconf='low', eqstate='unpriced', orsurv=400000, phones=[], phdnc=[],
          phsrc=[], phtype=[])
sink = []
rows, _ = call_mode.call_rows([LOW, NOPH, OK, MD_LOW_PRICED, MIX_HELD, MIX_FREE], None, None, lookup=sink)
dial = {r['c'] for r in rows}
look = {x['c'] for x in sink}
rec('call_rows: low-only lead with a number is dialable', LOW['case'] in dial, sorted(dial))
rec('call_rows: low-only lead with no number goes to Find a number', NOPH['case'] in look, sorted(look))
rec('call_rows: mixed lead free on trusted debt reaches the phone', MIX_FREE['case'] in dial, sorted(dial))
held = {OK['case'], MD_LOW_PRICED['case'], MIX_HELD['case']}
rec('call_rows: every lead underwater on TRUSTED debt stays off both lists', not (held & (dial | look)),
    sorted(held & (dial | look)))

print('\n%s (%d failure%s)' % ('FAIL' if FAILS else 'PASS', len(FAILS), '' if len(FAILS) == 1 else 's'))
sys.exit(1 if FAILS else 0)
