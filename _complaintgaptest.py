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

# ---- complaint_reader: chain-first ordering + time cap (2026-11-29) ----
import complaint_reader as CR  # noqa: E402
ck('no chain / empty chain reads first', CR._chain_rank(None) == 0 and CR._chain_rank({'liens': []}) == 0)
ck('a low-confidence chain reads second', CR._chain_rank({'liens': [{'bp': '1/2'}], 'conf': 'low'}) == 1)
ck('a confident chain reads last', CR._chain_rank({'liens': [{'bp': '1/2'}], 'conf': 'ok'}) == 2)
import tempfile, json as _j, datetime as _dt  # noqa: E401,E402
_d = tempfile.mkdtemp(prefix='cg_')
_leads = [{'case': 'A', 'county': 'MIAMI-DADE', 'filed': '11/20/2026'},
          {'case': 'B', 'county': 'MIAMI-DADE', 'filed': '11/21/2026'},
          {'case': 'C', 'county': 'MIAMI-DADE', 'filed': '11/22/2026'}]
_j.dump(_leads, open(os.path.join(_d, 'lp_leads.json'), 'w'))
_j.dump({'C': {'liens': [{'bp': '1/2'}], 'conf': 'ok'}, 'B': {'liens': []}}, open(os.path.join(_d, 'records_liens.json'), 'w'))
_order = []
CR.read_miami = lambda case, today, col=None: (_order.append(case), {'status': 'read', 'is_complaint': True})[1]
import document_collectors as _DC  # noqa: E402
_DC.MiamiCollector = lambda: object()
CR.run(['MIAMI-DADE'], limit=10, here=_d, today=_dt.date(2026, 11, 29), pause=0)
ck('Miami reads chain-empty leads before a confident chain', _order and _order[-1] == 'C' and set(_order) == {'A', 'B', 'C'}, _order)
_order.clear()
os.remove(os.path.join(_d, 'complaints.json'))
_t = [0.0]
CR.time.time = lambda: _t.__setitem__(0, _t[0] + 400) or _t[0]
CR.run(['MIAMI-DADE'], limit=10, here=_d, today=_dt.date(2026, 11, 29), pause=0, max_minutes=10)
ck('--max-minutes stops starting new reads once the time is up', 0 < len(_order) < 3, _order)
# R1-4: a condo/HOA complaint's Declaration book/page is not the foreclosed mortgage.
import complaint_reader as CR  # noqa: E402
decl = CR.parse_complaint(['COMPLAINT TO FORECLOSE CLAIM OF LIEN. Unit 4, a condominium according to the Declaration '
                           'of Condominium recorded in Official Records Book 12345, Page 678, of the Public Records.'])
ck('a Declaration book/page is read as or_fallback', decl.get('mtg_bp') == '12345/678'
   and decl.get('mtg_bp_src') == 'or_fallback', decl)
ck('...and does not demote a clear chain', E.state_of(G.stamp(clear, 'C3', {'C3': decl}), lead) == 'clear')
mtg = CR.parse_complaint(['COMPLAINT. The mortgage was recorded in Official Records Book 29000, Page 100.'])
ck('a mortgage-anchored book/page is read as mortgage', mtg.get('mtg_bp_src') == 'mortgage', mtg)
ck('...and still demotes a clear chain when no lead is given', E.state_of(G.stamp(clear, 'C4', {'C4': mtg}), lead) == 'none')
ck('an HOA lead skips the foreclosed-mortgage check',
   G.stamp(clear, 'C4', {'C4': mtg}, {'ctype': 'HOA/Condo'}) is clear)
ck('a lead with no ctype keeps the check', G.stamp(clear, 'C4', {'C4': mtg}, {}) is not clear)
ck('a lender lead keeps it', E.state_of(G.stamp(clear, 'C4', {'C4': mtg}, {'ctype': 'Bank/Mortgage'}),
                                        {'ctype': 'Bank/Mortgage'}) != 'clear')
ck('an HOA lead still has its missing junior mortgage flagged',
   [x['what'] for x in G.missing(chain, jr, {'ctype': 'HOA/Condo'})] == ['mortgage'])

print('\n%s' % ('all passed' if not FAIL else '%d FAILED' % len(FAIL)))
sys.exit(1 if FAIL else 0)
