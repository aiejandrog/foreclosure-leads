"""equity_state.card() nets open HOA / code / IRS liens the way the board does (2026-11-29 audit).

Invented rows only, no files, no network.
  1. quotable net subtracts orhoa + orcode + orirs (diligence_flags.open_lien_extra_of)
  2. on the association's own case, a claim still in orhoa is netted against the judgment (no double count)
  3. recorded-tier debt adds the same liens on top of the open mortgage stack
  4. an association lis pendens on a CLEAR chain is not recorded-tier: UNVERIFIED, first mortgage unknown
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import diligence_flags as DF  # noqa: E402
import equity_state as ES  # noqa: E402

ok, bad = [], []


def rec(name, cond, detail=''):
    (ok if cond else bad).append(name)
    print(('  PASS ' if cond else '  FAIL ') + name + (('  | ' + str(detail)[:240]) if detail and not cond else ''))


def fc(**kw):
    d = {'case': '2099-000001-CA-01', 'st': 'FC', 'value': 300000, 'judg': 100000, 'ftype': 'MORTGAGE',
         'ctype': 'Bank/Mortgage', 'eqstate': 'clear', 'orliens': []}
    d.update(kw)
    return d


def lp(**kw):
    d = {'case': '2099-000002-CA-01', 'st': 'LP', 'value': 400000, 'ju': True, 'ftype': 'HOA', 'ctype': 'HOA',
         'eqstate': 'priced', 'orliens': [{'st': 'OPEN', 'amt': 150000}]}
    d.update(kw)
    return d


# 1 -------------------------------------------------------------------------------------------
base = ES.card(fc())
rec('a lender case with no other liens nets value - judgment', base['may_quote'] and base['net'] == 200000, base)
k = ES.card(fc(orhoa=12000, orcode=3000, orirs=500))
rec('quotable net subtracts open HOA, code and IRS liens', k['net'] == 200000 - 15500, k)
rec('known_debt_of itself is unchanged (UNDERWATER keeps its definition)',
    DF.known_debt_of(fc(orhoa=12000, orcode=3000))['total'] == 100000)

# 2 -------------------------------------------------------------------------------------------
hoa = fc(ftype='HOA', ctype='HOA', judg=20000, orhoa=25000)
k = ES.card(hoa)
rec("association's own case: only the claim above its judgment counts", k['net'] == 300000 - 20000 - 5000, k)
k = ES.card(dict(hoa, orhoaown=1))
rec('claim already out of orhoa (orhoaown): the rest is another lien, counted in full',
    k['net'] == 300000 - 20000 - 25000, k)
k = ES.card(dict(hoa, orhoa=15000))
rec('claim smaller than the judgment adds nothing', k['net'] == 280000, k)

# 3 -------------------------------------------------------------------------------------------
k = ES.card(lp())
rec('recorded tier unchanged with no other liens', k['recorded'] and k['recorded_debt'] == 150000, k)
k = ES.card(lp(orhoa=8000, orcode=2000))
rec('recorded debt adds open HOA and code liens', k['recorded'] and k['recorded_debt'] == 160000
    and k['recorded_net'] == 240000, k)
rec('association why says its recorded claim is in the figure', 'claim of lien is in the figure' in k['why'], k['why'])
k = ES.card(lp(ftype='MORTGAGE', ctype='Bank/Mortgage', orcode=4000))
rec('lender filing: code lien added to the stack', k['recorded_debt'] == 154000, k)
k = ES.card(lp(orcode=500000))
rec('liens can push recorded net negative (out of Has equity)', k['recorded_net'] < 0, k)

# 4 -------------------------------------------------------------------------------------------
k = ES.card(lp(eqstate='clear', orliens=[]))
rec('association LP on a clear chain is not recorded-tier', not k['recorded'] and k['recorded_net'] is None, k)
rec('...and reads UNVERIFIED, not a fact', k['state'] == 'none' and not k['fact']
    and k['label'].startswith('UNVERIFIED') and 'first mortgage is unknown' in k['label'], k)
k = ES.card(fc(ftype='HOA', ctype='HOA', judg=20000))
rec('association case WITH a judgment on a clear chain is untouched (out of scope)', k['fact'] and k['may_quote'], k)
k = ES.card(lp(eqstate='clear', orliens=[], ftype='MORTGAGE', ctype='Bank/Mortgage'))
rec('a lender LP on a clear chain is still not recorded', not k['recorded'], k)

print('\n%d passed, %d failed' % (len(ok), len(bad)))
sys.exit(1 if bad else 0)
