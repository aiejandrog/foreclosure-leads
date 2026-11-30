"""md-pagis + county-PA homestead promotion (lp_values.promote_md_homestead, 2026-11-29). Offline, invented
rows only: the PA proxy is faked, so this checks the refusal rules and the wiring, not the network."""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lp_values as V  # noqa: E402

FAIL = []


def check(name, cond):
    print(('  ok   ' if cond else '  FAIL ') + name)
    if not cond:
        FAIL.append(name)


def row(**kw):
    r = {'case': 'T-1', 'county': 'MIAMI-DADE', 'rung': 'md-pagis', 'confidence': 'medium', 'needsHuman': True,
         'folio': '0100000000001', 'addr': '100 SW 1 ST', 'city': 'Miami', 'lpOwner': 'TESTER, PAT Q',
         'candidates': [], 'ownerMismatch': False, 'hs': False, 'evidence': 'county parcel layer: one parcel'}
    r.update(kw)
    return r


def pa(**kw):
    p = {'value': 300000, 'hs': True, 'dor': 'RESIDENTIAL - SINGLE FAMILY : 1 UNIT', 'paOwners': 'PAT QUINN TESTER'}
    p.update(kw)
    return p


R = V.md_homestead_refusal
check('single parcel + PA homestead + every token + person = promote', R(row(), pa()) == '')
check('PA shows no homestead = refused', R(row(), pa(hs=False)) != '')
check('no PA record at all = refused', R(row(), None) != '' and R(row(), {}) != '')
check('state-roll homestead alone (row hs, PA says no) = refused', R(row(hs=True), pa(hs=False)) != '')
check('LP owner is a company = refused', R(row(lpOwner='TESTER HOLDINGS LLC'), pa(paOwners='TESTER HOLDINGS LLC')) != '')
check('LP owner is an estate = refused', R(row(lpOwner='ESTATE OF PAT TESTER'), pa()) != '')
check('LP owner is unknown heirs = refused', R(row(lpOwner='UNKNOWN HEIRS OF PAT TESTER'), pa()) != '')
check('LP owner is a trust = refused', R(row(lpOwner='PAT TESTER TRUST'), pa(paOwners='PAT TESTER TRS')) != '')
check('PA owner is a life estate = refused', R(row(), pa(paOwners='PAT QUINN TESTER LE; SAM TESTER REM')) != '')
check('PA co-owner is an LLC = refused', R(row(), pa(paOwners='PAT QUINN TESTER; TESTER VENTURES LLC')) != '')
check('PA owner misses an LP-owner token = refused', R(row(), pa(paOwners='PAT QUINN TESTERSON')) != '')
check('tokens split across two PA owners do not count', R(row(), pa(paOwners='PAT SMITH; JO TESTER')) != '')
check('second PA owner carrying the tokens is enough', R(row(), pa(paOwners='JO SAMPLE; PAT Q TESTER')) == '')
check('a one-token LP owner = refused', R(row(lpOwner='TESTER'), pa()) != '')
CONDO = 'RESIDENTIAL - TOTAL VALUE : CONDOMINIUM - RESIDENTIAL'
check('condo with no unit number = refused', R(row(addr='100 SW 1 ST'), pa(dor=CONDO)) != '')
check('condo with a trailing unit number = promote', R(row(addr='100 SW 1 ST 1203'), pa(dor=CONDO)) == '')
check('condo with UNIT keyword = promote', R(row(addr='100 SW 1 ST UNIT B'), pa(dor=CONDO)) == '')
check('candidate list = refused', R(row(candidates=[{'folio': '1'}, {'folio': '2'}]), pa()) != '')
check('ownerMismatch = refused', R(row(ownerMismatch=True), pa()) != '')
check('unanchored = refused', R(row(unanchored=True), pa()) != '')
check('low confidence = refused', R(row(confidence='low'), pa()) != '')
check('another rung (md-name, state roll) = refused', R(row(rung='md-name'), pa()) != '')
check('not Miami-Dade = refused', R(row(county='BROWARD'), pa()) != '')
check('no folio / no address = refused', R(row(folio=''), pa()) != '' and R(row(addr=''), pa()) != '')

addrs = {'A': row(case='A'), 'B': row(case='B', folio='0100000000002'), 'C': row(case='C', confidence='high',
                                                                                 folio='0100000000003')}
cache = {'0100000000001': pa(), '0100000000002': pa(hs=False), '0100000000003': pa()}
got = V.promote_md_homestead(addrs, cache)
check('promote returns only the qualifying case', got == ['A'])
check('promoted row is high, no human, auditable evidence tag',
      addrs['A']['confidence'] == 'high' and addrs['A']['needsHuman'] is False and addrs['A']['hs'] is True
      and addrs['A']['evidenceTag'] == 'md-pagis+pa-homestead' and 'md-pagis+pa-homestead' in addrs['A']['evidence'])
check('refused row is left exactly as it was', addrs['B']['confidence'] == 'medium' and 'evidenceTag' not in addrs['B'])

# wiring: main() fetches the candidate folios, promotes, and prices ONLY high rows
d = tempfile.mkdtemp()
V.ADDR, V.CACHE = os.path.join(d, 'a.json'), os.path.join(d, 'c.json')
json.dump({'A': row(case='A'), 'B': row(case='B', folio='0100000000002'),
           'D': row(case='D', confidence='low', folio='0100000000004',
                    candidates=[{'folio': '5', 'addr': 'x'}, {'folio': '6', 'addr': 'y'}])},
          open(V.ADDR, 'w', encoding='utf-8'))
asked = []
fake = {'0100000000001': pa(), '0100000000002': pa(hs=False, value=111), '0100000000004': pa()}
V._fetch_one = lambda f: (asked.append(f), dict(fake.get(f) or {}))[1]
V.time.sleep = lambda s: None
sys.argv = ['lp_values.py']
V.main()
out = json.load(open(V.ADDR, encoding='utf-8'))
check('main asks PA for the promotable folios only (not the low row)', sorted(asked) == ['0100000000001', '0100000000002'])
check('main promotes and prices the homestead row', out['A']['confidence'] == 'high' and out['A']['value'] == 300000)
check('main does not price an unpromoted medium row', out['B']['confidence'] == 'medium' and out['B'].get('value') != 111)

print('\n%s' % ('all passed' if not FAIL else '%d FAILED' % len(FAIL)))
sys.exit(1 if FAIL else 0)
