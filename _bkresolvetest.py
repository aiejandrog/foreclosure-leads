"""bk_lookup possible-hold resolver: domicile rule + CourtListener debtor address. Offline, invented data.

    python _bkresolvetest.py
"""
import datetime as dt
import hashlib
import json
import os
import pathlib
import sys
import tempfile
import urllib.parse

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
TMP = pathlib.Path(tempfile.mkdtemp(prefix='bkresolve_'))
for _k in ('COURTLISTENER_TOKEN', 'DEALFLOW_BK_PROVIDER', 'DEALFLOW_BK_MAX_AGE_DAYS', 'DEALFLOW_BK_CACHE',
           'DEALFLOW_BK_FILINGS', 'DEALFLOW_BK_OVERRIDES', 'DEALFLOW_BK_OVERRIDES_AUTO', 'DEALFLOW_BK_STATUS',
           'DEALFLOW_BK_BUDGET', 'DEALFLOW_BK_PULL_STATE', 'DEALFLOW_BK_DEBTOR_ADDR', 'BK_RESOLVE_MAX_REQ',
           'DEALFLOW_BK_ALLOW_CL_CLEAR', 'DEALFLOW_CLERK_BK'):
    os.environ.pop(_k, None)
os.environ['DEALFLOW_DIR'] = str(TMP)
os.environ['COURTLISTENER_TOKEN'] = 'cl-test-token-not-real'

import bk_lookup as BL

TODAY = dt.date(2026, 12, 6)
NOW = dt.datetime(2026, 12, 6, 12, 0).timestamp()
FAILS = []


def check(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (('  -- ' + str(detail)[:300]) if detail and not cond else ''))
    if not cond:
        FAILS.append(name)


def lead(case, owners, hs=None, mail='', addr=''):
    return {'Case #': case, 'owners': owners, 'homestead': hs, 'mailing_address': mail, 'Address': addr,
            'days_to_auction': 30}


def case_row(no, court, match, filed):
    return {'no': no, 'court': court, 'open': True, 'match': match, 'filed': filed}


def entry(*rows):
    e = {'searched': True, 'ok_check': True, 'err': '', 't': NOW - 3600, 'cases': list(rows)}
    BL._recompute_entry(e)
    return e


# ---- invented leads (Miami stems, so a full clear releases) ----
PROP_A = '100 NW 1 ST, MIAMI, FL 33101'
leads_rows = [
    lead('2099-000001-CA-01', 'JUAN PEREZ', hs=True, addr=PROP_A),                       # non-FL + homestead
    lead('2099-000002-CA-01', 'ANA LOPEZ', hs=False, mail='200 SW 2 AVE, HIALEAH, FL 33010',
         addr='300 NE 3 CT, MIAMI, FL 33137'),                                            # FL court, no address
    lead('2099-000003-CA-01', 'MARIO ROSSI', hs=True, addr='400 NW 4 ST, MIAMI, FL 33126'),  # address match
    lead('2099-000004-CA-01', 'LUIS DIAZ', hs=True, addr='500 SW 5 ST, MIAMI, FL 33130'),    # address elsewhere
    lead('2099-000005-CA-01', 'PEDRO GOMEZ', hs=True, addr='600 NW 6 ST, MIAMI, FL 33125'),  # FL exact
    lead('2099-000006-CA-01', 'JOSE RUIZ', hs=True, addr='700 NW 7 ST, MIAMI, FL 33127'),    # filed before window
    lead('2099-000007-CA-01', 'CARLOS VEGA & MARIA VEGA', hs=True, addr='800 NW 8 ST, MIAMI, FL 33128'),  # joint
    lead('2099-000008-CA-01', 'ELENA SOTO', hs=False, mail='9 OCEAN DR, NAPLES, FL 34102',
         addr='900 NW 9 ST, MIAMI, FL 33129'),                                            # FL mail elsewhere
    lead('2099-000009-CA-01', 'RAUL MORA', hs=False, mail='1000 NW 10 ST, MIAMI, FL 33150',
         addr='1000 NW 10 ST, MIAMI, FL 33150'),                                          # mail = property
    lead('2099-000010-CA-01', 'NOEL CRUZ', hs=True, addr='1100 NW 11 ST, MIAMI, FL 33131'),  # human override pair
]
root = TMP / 'repo'
root.mkdir()
(root / 'leads_final.json').write_text(json.dumps(leads_rows), encoding='utf-8')

cache = {
    '2099-000001-CA-01': entry(case_row('4:26-bk-00001', 'txsb', 'plausible', '2026-06-01')),
    '2099-000002-CA-01': entry(case_row('26-10002', 'flsb', 'plausible', '2026-07-01')),
    '2099-000003-CA-01': entry(case_row('26-10003', 'flmb', 'plausible', '2026-08-01')),
    '2099-000004-CA-01': entry(case_row('26-10004', 'flnb', 'plausible', '2026-08-01')),
    '2099-000005-CA-01': entry(case_row('26-10005', 'flsb', 'exact', '2026-05-01')),
    '2099-000006-CA-01': entry(case_row('1:24-bk-00006', 'ganb', 'plausible', '2024-03-01')),
    '2099-000007-CA-01': entry(case_row('2:26-bk-00007', 'njb', 'plausible', '2026-06-01')),
    '2099-000008-CA-01': entry(case_row('3:26-bk-00008', 'cacb', 'plausible', '2026-06-01')),
    '2099-000009-CA-01': entry(case_row('5:26-bk-00009', 'nvb', 'plausible', '2026-09-01')),
    '2099-000010-CA-01': entry(case_row('26-10010', 'flsb', 'plausible', '2026-07-01'),
                               case_row('6:26-bk-00011', 'azb', 'plausible', '2026-07-01')),
}
BL.save_cache(cache)
human_path = pathlib.Path(BL.overrides_path())
human_path.write_text(json.dumps({'clears': [{'lead_id': '2099-000010-CA-01', 'case_number': '26-10010'}]}),
                      encoding='utf-8')
human_sha = hashlib.sha256(human_path.read_bytes()).hexdigest()

# ---- fake CourtListener: dockets by (court, number), then parties by docket id ----
DOCKETS = {('flsb', '26-10002'): 2, ('flmb', '26-10003'): 3, ('flnb', '26-10004'): 4,
           ('ganb', '1:24-bk-00006'): 6, ('njb', '2:26-bk-00007'): 7, ('cacb', '3:26-bk-00008'): 8}


def party(name, kind, did, info):
    return {'name': name, 'extra_info': '', 'party_types': [
        {'name': kind, 'docket_id': did, 'extra_info': info}]}


PARTIES = {
    2: [],                                                                       # RSS shell: no parties
    3: [party('MARIO ROSSI', 'Debtor', 3, '400 NW 4 ST\nMIAMI, FL 33126\nMIAMI-DADE-FL\nSSN / ITIN: xxx-xx-0000'),
        party('SOME TRUSTEE', 'Trustee', 3, 'PO BOX 1\nTAMPA, FL 33601')],
    4: [party('LUIS DIAZ', 'Debtor', 4, '12 PINE RD\nPENSACOLA, FL 32501\nESCAMBIA-FL\nSSN / ITIN: xxx-xx-0000')],
    6: [], 7: [], 8: [],
}
calls = []


def transport(url, headers):
    calls.append(url)
    assert url.startswith('https://www.courtlistener.com/api/rest/v4/'), url
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    if '/dockets/' in url:
        did = DOCKETS.get((q.get('court'), q.get('docket_number')))
        body = {'results': [{'id': did}] if did else []}
    else:
        body = {'results': PARTIES.get(int(q.get('docket')), [])}
    return 200, {}, json.dumps(body).encode()


def codes(overrides=None):
    data = BL.load_cache()
    ov = BL.load_overrides() if overrides is None else overrides
    return {k: (BL.entry_opinion(k, data.get(k), ov, NOW) or {}).get('code') for k in data}


before = codes()
check('setup: every plausible lead starts held as stay_unverified',
      all(before[k] == 'stay_unverified' for k in before if k not in ('2099-000005-CA-01',)), before)
check('setup: Florida exact match is stay_active', before['2099-000005-CA-01'] == 'stay_active')

# ---- pure helpers ----
check('roll window: Dec 2026 -> April 2 2026', BL.residence_known_from(TODAY) == dt.date(2026, 4, 2))
check('roll window: before July uses last year', BL.residence_known_from(dt.date(2026, 3, 1)) == dt.date(2025, 4, 2))
check('address parts read leads_final style', BL.addr_parts('123 NW 5 ST, MIAMI, FL, 33125') == ('123', 'MIAMI', '33125'))
check('address parts read county style', BL.addr_parts('1 NE 1 AVE, FORT LAUDERDALE, 33301')[1:] == ('FORT LAUDERDALE', '33301'))
check('Florida mail detected', BL.is_fl_address('9 OCEAN DR, NAPLES, FL 34102'))
check('Georgia mail not Florida', not BL.is_fl_address('12 FLORIDA AVE, ATLANTA, GA 30301'))
check('placeholder mail ignored', BL._addr_text('N/A') == '')
check('debtor address parsed without street/SSN',
      BL.parse_debtor_address('12 PINE RD\nPENSACOLA, FL 32501\nESCAMBIA-FL\nSSN / ITIN: xxx-xx-0000')
      == ('PENSACOLA', 'FL', '32501'))

# ---- offline run: domicile only, no reads ----
rc = BL.main(['--resolve-possible', '--offline'], clock=BL.Clock(now=NOW, sleeper=lambda s: None),
             transport=transport, here=str(root))
check('offline run exits 0 and makes no request', rc == 0 and calls == [], calls)
auto = json.loads(pathlib.Path(BL.auto_overrides_path()).read_text(encoding='utf-8'))
pairs = {(r['lead_id'], r['case_number']): r for r in auto['clears']}
check('non-FL court + homestead clears by domicile',
      pairs.get(('2099-000001-CA-01', '4:26-bk-00001'), {}).get('reason') == 'domicile'
      and pairs[('2099-000001-CA-01', '4:26-bk-00001')]['evidence'] == 'homestead', auto['clears'])
check('non-FL court + mailing address = property clears by domicile',
      pairs.get(('2099-000009-CA-01', '5:26-bk-00009'), {}).get('evidence') == 'mail=property')
check('non-FL pair beside a human-cleared FL pair clears too',
      ('2099-000010-CA-01', '6:26-bk-00011') in pairs)
check('roll window is OFF by default: an early filing on a homestead owner clears (BK_ROLL_WINDOW=1 restores the hold)', any(k[0] == '2099-000006-CA-01' for k in pairs))
check('joint owners stay held', not any(k[0] == '2099-000007-CA-01' for k in pairs))
check('Florida mail elsewhere (not the property) stays held', not any(k[0] == '2099-000008-CA-01' for k in pairs))
check('Florida-court plausible never clears by domicile', not any(k[0] in ('2099-000002-CA-01', '2099-000003-CA-01',
                                                                       '2099-000004-CA-01') for k in pairs))
after = codes()
check('domicile-cleared Miami lead is released', after['2099-000001-CA-01'] == 'clear', after)
check('lead with human + auto clears on every case is released', after['2099-000010-CA-01'] == 'clear', after)
check('held leads unchanged offline', all(after[k] == 'stay_unverified' for k in
      ('2099-000002-CA-01', '2099-000003-CA-01', '2099-000004-CA-01',
       '2099-000007-CA-01', '2099-000008-CA-01')), after)
check('early filing on a homesteaded single owner is released (roll window off)', after['2099-000006-CA-01'] == 'clear', after)
check('human override file untouched (bytes)', hashlib.sha256(human_path.read_bytes()).hexdigest() == human_sha)
check('human-only load excludes auto clears',
      '2099-000001-CA-01' not in BL.load_overrides(include_auto=False))

# ---- network run: debtor addresses ----
res = BL.resolve_possible(here=str(root), transport=transport, clock=BL.Clock(now=NOW, sleeper=lambda s: None),
                          network=True, max_requests=40, today=TODAY)
data = BL.load_cache()
row3 = data['2099-000003-CA-01']['cases'][0]
check('debtor address at the property ZIP upgrades to exact', row3['match'] == 'exact'
      and row3.get('up') == 'debtor-address' and data['2099-000003-CA-01']['verdict'] == 'active', row3)
auto = json.loads(pathlib.Path(BL.auto_overrides_path()).read_text(encoding='utf-8'))
pairs = {(r['lead_id'], r['case_number']): r for r in auto['clears']}
check('debtor address elsewhere clears the pair',
      pairs.get(('2099-000004-CA-01', '26-10004'), {}).get('reason') == 'debtor-address-elsewhere', auto['clears'])
check('FL court with no party record stays held', ('2099-000002-CA-01', '26-10002') not in pairs)
check('domicile clears survive the rebuild', ('2099-000001-CA-01', '4:26-bk-00001') in pairs)
after = codes()
check('upgraded lead is stay_active', after['2099-000003-CA-01'] == 'stay_active', after)
check('address-elsewhere lead is released', after['2099-000004-CA-01'] == 'clear', after)
check('FL court without address stays stay_unverified', after['2099-000002-CA-01'] == 'stay_unverified')
check('Florida exact match never touched', data['2099-000005-CA-01']['cases'][0]['match'] == 'exact'
      and after['2099-000005-CA-01'] == 'stay_active'
      and not any(k[0] == '2099-000005-CA-01' for k in pairs))
check('no request for the exact Florida case', not any('26-10005' in c for c in calls), calls)
check('counts add up', res['upgraded'] == 1 and res['addr_clear'] == 1 and res['domicile'] == 4, res)    # 4 with the roll window off (was 3)
debtor_db = pathlib.Path(BL.debtor_addr_path()).read_text(encoding='utf-8')
check('debtor cache keeps no street or SSN line', 'PINE RD' not in debtor_db and 'SSN' not in debtor_db)
check('human override file still untouched', hashlib.sha256(human_path.read_bytes()).hexdigest() == human_sha)

# ---- a rerun reads the debtor cache, not the network ----
n = len(calls)
BL.resolve_possible(here=str(root), transport=transport, clock=BL.Clock(now=NOW + 60, sleeper=lambda s: None),
                    network=True, max_requests=40, today=TODAY)
check('rerun inside the recheck window makes no new docket reads', len(calls) == n, calls[n:])

# ---- an auto clear stops applying once the row becomes exact ----
data = BL.load_cache()
data['2099-000001-CA-01']['cases'][0]['match'] = 'exact'
BL._recompute_entry(data['2099-000001-CA-01'])
BL.save_cache(data)
check('auto clear does not drop a row that turned exact', codes()['2099-000001-CA-01'] == 'stay_active')

# ---- request cap ----
os.environ['DEALFLOW_BK_DEBTOR_ADDR'] = str(TMP / 'empty_debtor.json')
n = len(calls)
r = BL.resolve_possible(here=str(root), transport=transport, clock=BL.Clock(now=NOW + 120, sleeper=lambda s: None),
                        network=True, max_requests=2, today=TODAY)
check('request cap is honored', len(calls) - n <= 2 and r['requests'] <= 2, (len(calls) - n, r))

# ---- the nightly run calls the resolver and records counts ----
os.environ.pop('DEALFLOW_BK_DEBTOR_ADDR', None)


def nightly_transport(url, headers):
    if '/search/' in url:
        calls.append(url)
        return 200, {}, json.dumps({'results': [], 'next': None}).encode()
    return transport(url, headers)


BL.run_nightly(here=str(root), transport=nightly_transport, clock=BL.Clock(now=NOW + 300, sleeper=lambda s: None))
st = json.loads(pathlib.Path(BL.status_path()).read_text(encoding='utf-8'))
check('nightly status carries resolver counts', st.get('resolve_domicile') == 3 and 'resolve_held' in st, st)
auto = json.loads(pathlib.Path(BL.auto_overrides_path()).read_text(encoding='utf-8'))
check('nightly run rebuilt the auto file', ('2099-000009-CA-01', '5:26-bk-00009') in
      {(r['lead_id'], r['case_number']) for r in auto['clears']})
check('human override file untouched after nightly', hashlib.sha256(human_path.read_bytes()).hexdigest() == human_sha)

# ---- unreadable auto file adds nothing ----
pathlib.Path(BL.auto_overrides_path()).write_text('{ broken', encoding='utf-8')
check('unreadable auto file clears nothing', '2099-000004-CA-01' not in BL.load_overrides())

print('\n%d failure(s)' % len(FAILS))
sys.exit(1 if FAILS else 0)
