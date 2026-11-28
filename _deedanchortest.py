"""records_liens.analyze: the appraiser's deed book/page anchors a parcel when no search result carries
the folio (2026-11-28). Offline, invented records."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import records_liens as RL  # noqa: E402

FAIL = []


def check(name, cond, extra=''):
    print(('  ok   ' if cond else '  FAIL ') + name + (('  | %s' % extra) if extra and not cond else ''))
    if not cond:
        FAIL.append(name)


FOL = '3012345678901'


def rec(doc, book, page, date, subdiv='SAMPLE ESTATES', folio='', p1='TESTER, PAT', p2='', amt=0):
    return {'doC_TYPE': doc, 'reC_BOOK': book, 'reC_PAGE': page, 'reC_DATE': date, 'foliO_NUMBER': folio,
            'subdiV_NAME': subdiv, 'firsT_PARTY': p1, 'seconD_PARTY': p2, 'consideratioN_1': amt,
            'reC_BOOKPAGE': '%s/%s' % (book, page), 'cfN_MASTER_ID': '%s%s' % (book, page)}


# no record carries the folio: the deed is at 30111/0222 (the appraiser's sale reference)
models = [rec('DEED - DEE', '30111', '0222', '05/02/2018', p1='SELLER, OLD', p2='TESTER, PAT', amt=310000),
          rec('MORTGAGE - MOR', '30111', '0230', '05/02/2018', p1='TESTER, PAT', p2='SAMPLE BANK NA', amt=248000)]
refs = [{'b': '30111', 'p': '222', 'd': '2018-05-02'}]          # the proxy may drop the leading zero

r0 = RL.analyze(models, FOL, 0, owner='TESTER', case='2026-000001-CA-01')
check('without the appraiser reference the chain is unanchored (low)', r0['conf'] == 'low' and not r0['subdiv'], r0.get('conf'))
r1 = RL.analyze(models, FOL, 0, owner='TESTER', case='2026-000001-CA-01', sale_refs=refs)
check('with the deed book/page the parcel is anchored', r1['subdiv'] == 'SAMPLE ESTATES', r1.get('subdiv'))
check('the anchor is labelled as the deed cross-reference', r1['anchor'] == 'deed-bookpage+subdivision', r1.get('anchor'))
check('the search counts as having reached the subject parcel', r1['parcel_found'] is True)
check('the mortgage in that subdivision is now on the chain', r1['open_count'] >= 1, r1.get('open_count'))

r2 = RL.analyze(models, FOL, 0, owner='TESTER', case='2026-000001-CA-01',
                sale_refs=[{'b': '99999', 'p': '1', 'd': '2001-01-01'}])
check('a deed reference not in the search anchors nothing', not r2['subdiv'] and r2['conf'] == 'low', r2.get('subdiv'))

anchored = models + [rec('DEED - DEE', '29000', '0100', '01/01/2016', subdiv='OTHER PLACE', folio=FOL)]
r3 = RL.analyze(anchored, FOL, 0, owner='TESTER', case='2026-000001-CA-01', sale_refs=refs)
check('a folio-carrying record still wins (deed anchor only when it is missing)',
      r3['subdiv'] == 'OTHER PLACE' and r3['anchor'] == 'folio+subdivision', (r3.get('subdiv'), r3.get('anchor')))

check('blank book/page references are ignored',
      not RL.analyze(models, FOL, 0, owner='TESTER', sale_refs=[{'b': '', 'p': ''}])['subdiv'])

print('\n%s' % ('all passed' if not FAIL else '%d FAILED' % len(FAIL)))
sys.exit(1 if FAIL else 0)
