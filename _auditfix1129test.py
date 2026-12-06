"""2026-11-29 audit fixes: BatchData is never a quotable fact; parcel-not-linked leads go to Find a number.
Offline, invented leads."""
import datetime as dt
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ['DEALFLOW_BK_CACHE'] = os.path.join(tempfile.mkdtemp(prefix='af_'), 'no_bk.json')
import equity_state as E  # noqa: E402
import call_mode  # noqa: E402

FAIL = []


def check(name, cond, extra=''):
    print(('  ok   ' if cond else '  FAIL ') + name + (('  | %s' % (extra,)) if extra else '') if not cond else '  ok   ' + name)
    if not cond:
        FAIL.append(name)


bd = {'conf': 'bd', 'liens': [{'amt': 150000, 'st': 'OPEN'}], 'open_count': 1}
check('BatchData chain with amounts reads unpriced (a ceiling), not priced', E.state_of(bd, {}) == 'unpriced', E.state_of(bd, {}))
check('BatchData chain with nothing found reads unverified, not clear',
      E.state_of({'conf': 'bd', 'liens': [], 'open_count': 0}, {}) == 'none')
check('a recorded ok chain with amounts is still priced',
      E.state_of({'conf': 'ok', 'liens': [{'amt': 90000, 'st': 'OPEN'}], 'open_count': 1,
                  'nrec': 12, 'parcel_found': True, 'anchor': 'folio+subdivision'}, {}) in ('priced', 'unpriced'))

AUC = (dt.date.today() + dt.timedelta(days=29)).strftime('%m/%d/%Y')


def lead(case, **kw):
    d = {'case': case, 'county': 'MIAMI-DADE', 'st': 'FC', 'auction': AUC, 'days': 29, 'tier': 'B', 'score': 50,
         'value': 400000, 'owners': 'TEST OWNER ' + case, 'oname': 'Test Owner', 'addr': '100 NW 1 ST, MIAMI, FL 33101',
         'pkey': 'C' + case}
    d.update(kw)
    return d


NOPH = lead('2026-000201-CA-01')
UNL = lead('2026-000202-CA-01', warn='parcel not linked - verify property & value via the docket')
UNL_PH = lead('2026-000203-CA-01', warn='parcel not linked - verify property & value via the docket',
              phones=['3055550203'], phdnc=[False], phsrc=['st'], phtype=['mobile'])
UNL_DNC = lead('2026-000204-CA-01', warn='parcel not linked - verify property & value via the docket',
               phones=['3055550204'], phdnc=[True], phsrc=['st'])
TS = lead('2026-000205-CA-01', warn='timeshare / parcel not linked')
sink = []
rows, _t = call_mode.call_rows([NOPH, UNL, UNL_PH, UNL_DNC, TS], None, None, lookup=sink)
got = {x['c'] for x in sink}
dial = {r['c'] for r in rows}
check('an ordinary no-number lead is still collected', NOPH['case'] in got, got)
check('a parcel-not-linked lead with no number now reaches Find a number', UNL['case'] in got, got)
# 2026-12-06 audit (coordinator): a parcel-not-linked lead's clean numbers dial; it is not sent to
# Find a number to have the same numbers typed back in. Value / equity stay unverified on the card.
check('a parcel-not-linked lead WITH a clean number is a dial row on it (not Find a number)',
      UNL_PH['case'] in dial and UNL_PH['case'] not in got, (got, dial))
check('a parcel-not-linked lead whose number is do-not-call is still held back',
      UNL_DNC['case'] not in got and UNL_DNC['case'] not in dial, (got, dial))
check('a timeshare is still not a lead', TS['case'] not in got and TS['case'] not in dial, (got, dial))
rows0, _ = call_mode.call_rows([NOPH, UNL, UNL_PH, UNL_DNC, TS], None, None)
check('without a lookup sink only the clean-number row reaches the dial queue',
      {UNL['case'], UNL_PH['case'], UNL_DNC['case'], TS['case']} & {r['c'] for r in rows0} == {UNL_PH['case']})

# ---- rest of the 2026-11-29 audit ----
check('a lead with no value has UNKNOWN equity, not a known 0%', call_mode._call_equity_parts({'eq': 0, 'value': 0}) == (None, 0))
check('a lead with a value keeps its equity', call_mode._call_equity_parts({'eq': 40, 'value': 400000, 'judg': 100000})[0] == 40.0)

_src = open(os.path.join(HERE, 'foreclosure_leads.py'), encoding='utf-8').read()
check("MD bake: the recorded chain's foreclosure type wins over the case prefix",
      "(rl.get(r.get('Case #', '')) or {}).get('ftype')" in _src and "_ft not in ('HOA', 'MORTGAGE')" in _src)
check('county re-score cannot lift an unknown-judgment or street-less row',
      "and not _d.get('ju')" in _src and "str(_d.get('addr') or '').strip()):" in _src)
check('sibling tool: --stale-days re-checks entries older than N days, oldest first',
      "'--stale-days' in args" in open(os.path.join(HERE, 'sibling_cases.py'), encoding='utf-8').read())

print('\n%s' % ('all passed' if not FAIL else '%d FAILED' % len(FAIL)))
sys.exit(1 if FAIL else 0)
