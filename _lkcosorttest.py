"""_lkcosorttest -- Find a number rows flag company owners (co=1) so the page sorts them after people.

Invented owners only.  python _lkcosorttest.py
"""
import sys
import call_mode as C

bad = []
def rec(name, ok):
    print(('  ok   ' if ok else '  FAIL ') + name)
    if not ok:
        bad.append(name)

def lead(case, owners):
    return {'case': case, 'county': 'MIAMI-DADE', 'st': 'LP', 'owners': owners, 'oname': owners,
            'addr': '100 NW 1ST AVE, MIAMI, FL 33101', 'pkey': 'K' + case}

rows, _ = C.coverage_rows([lead('2026-000001-CA-01', 'XPRESS ASSET MANAGEMENT LLC'),
                           lead('2026-000002-CA-01', 'JOHN DOE'),
                           lead('2026-000003-CA-01', 'JANE ROE LIVING TRUST'),
                           lead('2026-000004-CA-01', 'SUNNY PALMS CONDOMINIUM ASSOCIATION INC')], [])
co = {r['c']: r.get('co') for r in rows}
rec('an LLC owner is flagged co', co.get('2026-000001-CA-01') == 1)
rec('a person is not flagged', not co.get('2026-000002-CA-01'))
rec('a living trust stays a person (trustee is findable)', not co.get('2026-000003-CA-01'))
rec('a condo association is flagged co', co.get('2026-000004-CA-01') == 1)
src = open(C.__file__, encoding='utf-8').read()
rec('lkSorted puts co rows after people in the same group, worker picks untouched',
    "if(a.g !== 0 && !a.r.co !== !b.r.co) return a.r.co ? 1 : -1;" in src)
print('\n==== %d failed ====' % len(bad))
sys.exit(1 if bad else 0)
