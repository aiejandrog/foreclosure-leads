"""_person_keys: two cases on one parcel against the same owner are one person (2026-12-06).
Invented data only. Run: python _personkeysfoliotest.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import foreclosure_leads as F

fails = 0


def chk(ok, msg):
    global fails
    print(('ok   ' if ok else 'FAIL ') + msg)
    if not ok:
        fails += 1


rows = [
    # same parcel, same owner, no phone/email (the Find a number shape): must link
    {'case': '2099-000001-CA-01', 'owners': 'ZEPHYR, QUILLON', 'folio': '01-2345-678-9010', 'st': 'LP'},
    {'case': '2099-000002-CC-05', 'owners': 'QUILLON ZEPHYR; UNKNOWN TENANT', 'folio': '0123456789010', 'st': 'LP'},
    # same parcel, different owner (sold since): must NOT link
    {'case': '2099-000003-CA-01', 'owners': 'MARBLEWOOD, TEAGAN', 'folio': '9988776655443', 'st': 'LP'},
    {'case': '2099-000004-CA-01', 'owners': 'OSTRANDER, PELL', 'folio': '9988776655443', 'st': 'FC'},
    # unanchored row: its folio is a guess, must NOT link
    {'case': 'CACE-99-000005', 'owners': 'VANTREE, ODELL', 'folio': '494213BA0140', 'st': 'LP', 'unanchored': True},
    {'case': 'CACE-99-000006', 'owners': 'VANTREE, ODELL', 'folio': '494213BA0140', 'st': 'LP'},
    # balloon (LLC note) row on a homeowner's parcel: must NOT link
    {'case': 'BAL-99-0007', 'owners': 'BRISKET HOLDINGS LLC KESTREL', 'folio': '5544332211009', 'st': 'BAL'},
    {'case': '2099-000008-CA-01', 'owners': 'KESTREL, AMORY', 'folio': '5544332211009', 'st': 'FC'},
    # short / blank folio never links
    {'case': '2099-000009-CA-01', 'owners': 'LUMEN, TOVE', 'folio': '12', 'st': 'LP'},
    {'case': '2099-000010-CA-01', 'owners': 'LUMEN, TOVE', 'folio': '12', 'st': 'LP'},
]
# institutional guard: one folio on 9 cases sharing a token is not a person
for i in range(9):
    rows.append({'case': '2099-1000%02d-CA-01' % i, 'owners': 'GRANDVIEW TOWERS ASSN %d' % i,
                 'folio': '7777777777777', 'st': 'LP'})

pk, skipped = F._person_keys(rows)
k = lambda c: pk[c][0]
chk(k('2099-000001-CA-01') == k('2099-000002-CC-05') and k('2099-000001-CA-01').startswith('P'),
    'same parcel + shared owner token -> one person key (folio formats normalized)')
chk(pk['2099-000001-CA-01'][1] == 2, 'group size is 2')
chk(k('2099-000003-CA-01') != k('2099-000004-CA-01'), 'same parcel, different owner -> separate people')
chk(k('CACE-99-000005') != k('CACE-99-000006'), 'unanchored row never contributes a folio edge')
chk(k('BAL-99-0007') != k('2099-000008-CA-01'), 'balloon row never contributes a folio edge')
chk(k('2099-000009-CA-01') == 'C2099-000009-CA-01', 'short folio is not a parcel key')
chk(len({k('2099-1000%02d-CA-01' % i) for i in range(9)}) == 9 and skipped >= 1,
    'a folio on more than 8 cases is skipped as institutional')
# phone edge unchanged
pk2, _ = F._person_keys([
    {'case': 'A1', 'owners': 'RIVO, SANNE', 'phones': ['3055550100']},
    {'case': 'A2', 'owners': 'SANNE RIVO', 'phones': ['3055550100']},
    {'case': 'A3', 'owners': 'OTHER, NAME', 'phones': ['3055550100']}])
chk(pk2['A1'][0] == pk2['A2'][0] != pk2['A3'][0], 'phone + name edge behaves as before')
print('\n%s (%d failure%s)' % ('PASS' if not fails else 'FAIL', fails, '' if fails == 1 else 's'))
sys.exit(1 if fails else 0)
