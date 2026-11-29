"""complaint_gap + equity_state: a chain missing a debt the lender's complaint names is never a fact
(2026-11-29). Offline, invented book/page numbers."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import complaint_gap as G  # noqa: E402
import equity_state as E  # noqa: E402

FAIL = []


def ck(n, c, extra=''):
    print(('  ok   ' if c else '  FAIL ') + n + (('  | %s' % (extra,)) if extra and not c else ''))
    if not c:
        FAIL.append(n)


ck('book/page forms normalise alike', G.norm_bp('OR Book 30111, Page 0222') == G.norm_bp('30111/222') == ('30111', '222'))
ck('a plat book with one number is not a book/page', G.norm_bp('PB 12') is None)

chain = {'conf': 'ok', 'nrec': 40, 'parcel_found': True, 'anchor': 'folio+subdivision', 'second_fc': [],
         'liens': [{'bp': '30111/0230', 'amt': 248000, 'st': 'OPEN'}], 'open_count': 1}
lead = {'ctype': 'HOA'}                                     # not a lender case: the lender rule stays out of it
base = E.state_of(chain, lead)
ck('control: the chain alone is priced', base == 'priced', base)

cmp_ok = {'is_complaint': True, 'mtg_bp': 'Book 30111 Page 230', 'juniors': []}
ck('complaint mortgage IS on the chain -> nothing missing, same object back',
   G.stamp(chain, 'C1', {'C1': cmp_ok}) is chain)

cmp_miss = {'is_complaint': True, 'mtg_bp': '29000/0100', 'juniors': []}
st = G.stamp(chain, 'C1', {'C1': cmp_miss})
ck('foreclosed mortgage missing -> flagged', st.get('cmp_missing') and st['cmp_missing'][0]['what'] == 'foreclosed mortgage')
ck('...and a priced chain becomes a ceiling (unpriced)', E.state_of(st, lead) == 'unpriced', E.state_of(st, lead))
ck('the original chain is not mutated', 'cmp_missing' not in chain)

clear = {'conf': 'ok', 'nrec': 40, 'parcel_found': True, 'anchor': 'folio+subdivision', 'second_fc': [],
         'liens': [], 'open_count': 0}
ck('control: an empty documented chain is clear', E.state_of(clear, lead) == 'clear', E.state_of(clear, lead))
ck('a clear chain the complaint contradicts is unverified',
   E.state_of(G.stamp(clear, 'C2', {'C2': cmp_miss}), lead) == 'none')

jr = {'is_complaint': True, 'mtg_bp': '30111/230', 'juniors': [
    {'who': 'X', 'basis': 'mortgage', 'bp': '30500/10', 'amt': 50000},
    {'who': 'Y', 'basis': 'tenant', 'bp': '30600/20'},
    {'who': 'Z', 'basis': 'association', 'bp': ''}]}
g = G.missing(chain, jr)
ck('a junior MORTGAGE named by book/page and missing is flagged', [x['what'] for x in g] == ['mortgage'], g)
ck('a tenant (party, not a debt) and a junior with no book/page are not', len(g) == 1, g)

ck('a document that is not a complaint is ignored', G.missing(chain, dict(cmp_miss, is_complaint=False)) == [])
ck('no complaint for the case -> chain unchanged', G.stamp(chain, 'NOPE', {'C1': cmp_miss}) is chain)
ck('an unpriced chain stays unpriced (never promoted)',
   E.state_of(G.stamp(dict(chain, liens=[{'bp': '30111/230', 'st': 'OPEN'}]), 'C1', {'C1': cmp_miss}), lead) == 'unpriced')

print('\n%s' % ('all passed' if not FAIL else '%d FAILED' % len(FAIL)))
sys.exit(1 if FAIL else 0)
