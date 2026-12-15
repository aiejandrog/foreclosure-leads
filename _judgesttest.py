"""Judgment-based equity estimate tag: a label for unverified lender cases, never a fact, never quotable."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import equity_state as E, call_mode as C
bad = []
def chk(n, ok):
    print(('ok   ' if ok else 'FAIL ') + n)
    if not ok: bad.append(n)
def lead(**k):
    d = dict(st='FC', ctype='Bank/Mortgage', value=500000, judg=100000, eqstate='unpriced'); d.update(k); return d
c = E.card(lead())
chk('lender FC, unverified chain: tagged 80%', c['judg_est_pct'] == 80 and c['judg_est_net'] == 400000.0)
chk('tag never makes it quotable or a fact', c['may_quote'] is False and c['fact'] is False and c['state'] == 'unpriced')
chk('unchecked/none states tagged too', all(E.card(lead(eqstate=s))['judg_est_pct'] == 80 for s in ('none', 'unchecked')))
chk('verified + judgment is the quotable card, no tag', E.card(lead(eqstate='priced'))['judg_est_pct'] is None)
chk('association case is not tagged (its judgment is not the mortgage)', E.card(lead(ctype='HOA', ftype='HOA'))['judg_est_pct'] is None)
chk('judgment above value is not tagged', E.card(lead(judg=600000))['judg_est_pct'] is None)
chk('no judgment is not tagged', E.card(lead(judg=0))['judg_est_pct'] is None)
chk('tax deed opening bid is not tagged', E.card(lead(st='TD', ctype='Tax deed'))['judg_est_pct'] is None)
s = C._eqc_slim(c)
chk('slim carries je/jn', s.get('je') == 80 and s.get('jn') == 400000.0)
chk('slim keeps q=0 and no n', s.get('q') == 0 and 'n' not in s)
chk('slim drops the tag when quotable', 'je' not in C._eqc_slim(E.card(lead(eqstate='priced'))))
chk('Has-equity lane ignores the tag (isEquity unchanged)', 'function isEquity(r){\n  if(!r || isBalloon(r)) return false;\n  var c = r.eqc;\n  return !!(c && ((c.q && typeof c.n === \'number\' && c.n > 0) || isRecordedEquity(r)));\n}' in C._PAGE)
print('%d failure(s)' % len(bad)); sys.exit(1 if bad else 0)
