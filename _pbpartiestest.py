"""Palm Beach Landmark party split (2026-12-08): each defendant behind <div class='nameSeperator'> stays a
separate party, and the lis pendens owner is the homeowner, not the HOA / tenant co-defendants."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import palmbeach_liens as L
from fl_lp import palmbeach as P

SEP = "<div class='nameSeperator'></div>"
fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  got=%r want=%r' % (got, want)))


check('cell parties', L._cell_parties('nobreak_DOE JANE Q' + SEP + 'OAKS HOMEOWNERS ASSOCIATION INC'),
      ['DOE JANE Q', 'OAKS HOMEOWNERS ASSOCIATION INC'])
check('single party', L._cell_parties('nobreak_DOE JANE'), ['DOE JANE'])

row = {'5': 'nobreak_WELLS FARGO BANK NA', '6': 'nobreak_DOE JANE Q' + SEP + 'DOE JOHN' + SEP +
       'OAKS HOMEOWNERS ASSOCIATION INC' + SEP + 'UNKNOWN TENANT IN POSSESSION 1',
       '7': '12/01/2026', '9': 'LIS PENDENS', '10': 'O', '11': '1', '12': '2', '13': '20260001',
       '15': 'Case Number: 50-2026-CA-001234-XXXA-MB'}
docs = L.gsr_rows_to_docs([row])
check('doc keeps run-on name for old callers', docs[0]['Name'].startswith('DOE JANE Q DOE JOHN'), True)
check('doc carries the list', len(docs[0]['NameParties']), 4)
c = P._rows_to_canonical(docs)
check('one canonical row', len(c), 1)
check('owner = the two people', c[0]['owner'], 'DOE JANE Q & DOE JOHN')
check('defendants kept', c[0]['defendants'].count(';'), 3)
check('kind', c[0]['kind'], 'BANK-1st')

llc = dict(row, **{'6': 'nobreak_SUNNY LLC' + SEP + 'OAKS HOMEOWNERS ASSOCIATION INC', '13': '20260002'})
check('entity owner -> first party', P._rows_to_canonical(L.gsr_rows_to_docs([llc]))[0]['owner'], 'SUNNY LLC')
one = dict(row, **{'6': 'nobreak_DOE JANE Q', '13': '20260003'})
c1 = P._rows_to_canonical(L.gsr_rows_to_docs([one]))[0]
check('single defendant unchanged', (c1['owner'], c1['defendants']), ('DOE JANE Q', ''))

print('ALL PASS' if not fails else '%d FAIL' % fails)
sys.exit(1 if fails else 0)
