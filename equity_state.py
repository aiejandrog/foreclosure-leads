"""equity_state — ONE answer to "is this equity number a FACT or a GUESS?", for every lead.

WHY THIS EXISTS (2026-08-27, Alejandro: "i need the equity to be certain ... the whole reason
for the 5 am scraping ... giving me false hope")

The nightly DOES pull the dockets. Measured on the live board the same day:

    BROWARD      247 / 247 live cases had a recorded chain pulled.  ALL of them.
    MIAMI-DADE   351 / 368.
    PALM BEACH   145 / 313.

...and yet only 231 leads on a 1,940-lead board showed any chain at all. The work was done and
then thrown away at the merge, by one line in each of the two merge paths:

    if _h and _h.get('liens'):        # <-- only leads WITH surviving liens got a chain field

A chain that came back EMPTY is not "no data". It is one of two OPPOSITE facts:

    * we searched 30 recorded instruments under this owner and found NO surviving mortgage
      -> the equity is REAL and this is the single strongest lead on the board;   (conf 'ok')
    * we could not establish the chain at all
      -> the equity is a GUESS and must never be pitched.                        (conf 'none')

Both rendered as a blank cell, identical to a lead nobody ever checked. That is precisely the
false hope: 19 Broward leads were VERIFIED FREE AND CLEAR (conf 'ok', 5-30 records examined,
zero surviving mortgages) and sat invisible next to unverified guesses.

Palm Beach has a THIRD state that is structural, not a bug: the Landmark index publishes no
dollar amounts (no consideration column), so a PB chain can prove WHAT instruments exist and
which were released, but never a balance. 226 PB chains sit in exactly that state. Calling it
'resolved' would be a lie; calling it 'nothing' throws away the fact that we know a mortgage
survives. It is a CEILING, and it renders as one.

THE STATES (one field, `eqstate`, on every lead — never absent):

    clear      anchored search, nothing survives         -> equity is a FACT
    priced     every surviving instrument has an amount  -> equity is a FACT (net of `surv`)
    unpriced   instruments exist, total not established  -> equity is a CEILING
    none       chain attempted, could not establish      -> equity is a GUESS
    unchecked  no chain pulled yet                       -> equity is a GUESS

Only `clear` and `priced` may be spoken as fact to a homeowner or to Jose. Two states that used
to reach that pair no longer do -- a low-confidence empty search, and a part-priced lien list.
See `state_of` for why each one was manufacturing certainty it did not have.

`priced` is still RECORDED amounts, never a current payoff. Nothing in a county index knows what
a borrower owes today; interest, arrears and fees are not in the instrument.
"""

FACT = ('clear', 'priced')

LABEL = {
    'clear':     'VERIFIED CLEAR — chain traced, no surviving mortgage found',
    'priced':    'VERIFIED — surviving debt traced and priced',
    'unpriced':  'CEILING ONLY — recorded debt found, surviving total not established',
    'none':      'UNVERIFIED — the recorded chain could not be established',
    'unchecked': 'NOT CHECKED — no recorded chain pulled for this lead yet',
}
SHORT = {'clear': 'CLEAR', 'priced': 'VERIFIED', 'unpriced': 'CEILING',
         'none': 'UNVERIFIED', 'unchecked': 'NOT CHECKED'}


# A lender is foreclosing on this parcel: there IS a mortgage, whatever the recorded search found.
# 'Mortgage/Other' is a mortgage foreclosure whose plaintiff foreclosure_leads.classify could not
# name as a bank (a private lender, a trust): still a mortgage being foreclosed. Counting it can
# only move a CLEAR down to UNVERIFIED, never up.
LENDER_CASE_TYPES = ('Bank/Mortgage', 'Mortgage/Other')
LENDER_OWN_CASE_WHY = ('UNVERIFIED — a lender is foreclosing on this parcel, but the recorded search '
                       'found no open mortgage; the chain missed it')


def county_chain(chain, lead=None, county=None):
    """A Broward / Palm Beach chain (broward_liens.analyze shape). Chains cached before the analyzer
    wrote `deed_conf` are told apart by the lead's county; Miami chains are never one."""
    if isinstance(chain, dict) and 'deed_conf' in chain:
        return True
    c = str(county or (lead or {}).get('county') or '').upper().replace(' ', '')
    return c.startswith(('BROW', 'PALMB', 'PB'))


def low_capped(chain, lead=None, county=None):
    """True when the common-name cap turned this chain from a priced FACT into a CEILING."""
    if not isinstance(chain, dict) or not county_chain(chain, lead, county):
        return False
    liens = [l for l in (chain.get('liens') or []) if isinstance(l, dict)]
    return bool(liens and str(chain.get('conf') or '').lower() == 'low'
                and all(l.get('amt') for l in liens) and not (chain.get('mtg_open_unpriced') or 0)
                and not (chain.get('other_open_unpriced') or 0) and not chain.get('xs_conflict'))


LOW_CEILING_WHY = ('CEILING ONLY — common-name search: the recorded debt may include a namesake\'s loans '
                   'or miss a loan a namesake\'s release paired away; confirm with the owner')


def lender_foreclosure(lead):
    """True when the lead's own case is a lender's mortgage foreclosure (foreclosure_leads.classify).

    Board rows carry the type as `ctype`, raw lead rows as `case_type`.
    """
    if not isinstance(lead, dict):
        return False
    return str(lead.get('ctype') or lead.get('case_type') or '') in LENDER_CASE_TYPES


def state_of(chain, lead=None):
    """chain = the per-case record from records_liens / broward_liens / palmbeach_liens
    (or None). Returns one of the five states above. Never raises, never guesses upward.

    TWO WAYS THIS USED TO GUESS UPWARD (audit 2026-09-21, defects list item 1):

    1. `conf='low'` + an empty lien list returned 'clear', i.e. VERIFIED CLEAR. But 'low' is set
       (records_liens.py) when the search could not be anchored to the parcel or matched more
       than 45 name models -- a search that unreliable cannot prove a NEGATIVE. An empty result
       from it is indistinguishable from having looked in the wrong place, which is the exact
       false hope this module was written to kill. 199 Miami-Dade and 16 Broward cached chains
       sat in that state. Low confidence now reaches 'none' (UNVERIFIED), never a FACT.

       Note the asymmetry, which is deliberate: low + liens FOUND stays priceable. A wrong
       anchor there overstates debt and costs us a lead, which is the safe direction to fail;
       `eqlow` still flags it. Understating debt is what reaches a homeowner.

    2. ONE lien carrying an amount returned 'priced' for the WHOLE list, before `conf='unpriced'`
       was even consulted. A list we cannot total is a CEILING, not a priced chain, so a partial
       or wholly amountless list is 'unpriced' now. `priced` means every surviving instrument is
       accounted for -- and it still means RECORDED amounts, never a current payoff balance.
    """
    if not chain or not isinstance(chain, dict):
        return 'unchecked'
    st = _state_of(chain, lead)
    # AN OPEN LIEN WITH NO PUBLISHED AMOUNT (12-case verification 2026-09-24, defect 1). A city,
    # county, association or tax lien the search found on the parcel, still open, whose amount the
    # index does not publish, means the surviving total is not established: a ceiling, never a
    # FACT, exactly like an unpriced mortgage.
    if st in FACT and (chain.get('other_open_unpriced') or 0) > 0:
        return 'unpriced'
    # A SECOND SOURCE DISAGREES (lien_xcheck): it shows an open instrument this chain does not
    # carry, so the chain is incomplete and cannot be a FACT. Only ever demotes.
    if st in FACT and chain.get('xs_conflict'):
        return 'unpriced'
    # THE LENDER'S COMPLAINT NAMES A DEBT THE CHAIN DOES NOT CARRY (complaint_gap.py, 2026-11-29). The
    # foreclosed mortgage or a junior lien the lawsuit lists by book/page is missing from the chain, so
    # the chain is incomplete: a priced total understates the debt (a ceiling at best), and a clear is
    # disproved outright. Only ever demotes.
    if chain.get('cmp_missing'):
        if st == 'clear':
            return 'none'
        if st == 'priced':
            return 'unpriced'
    # A SEARCH THAT STOPPED EARLY (trap fixture 2026-10-12). The Miami index returns at most 500
    # records, oldest first, so a full page is missing the NEWEST recordings, the loans most likely
    # still open. The loans it did find are real, but the total is not established: UNVERIFIED,
    # never a FACT. (An empty capped chain already fails coverage_documented.)
    if st == 'priced' and (chain.get('capped') or chain.get('truncated')):
        return 'none'
    # A LOAN SET ASIDE AS A NAMESAKE'S. records_liens skips a subdivision-only loan whose borrower
    # reads as another person of the owner's surname, but the index abbreviates given names ('SMITH
    # WM'), so that call can be wrong: the total it leaves is not a FACT, and a clear is not a clear.
    if st in FACT and (chain.get('mtg_namesake_skipped') or 0) > 0:
        return 'none'
    # A PRICED one stays 'clear' on purpose: the state is the MORTGAGE verdict (demote_for_bank_fc and
    # the lender rule key on it), and the lien's figure reaches the deal math as orcode/orhoa/orirs.
    return st


def _state_of(chain, lead=None):
    conf = str(chain.get('conf') or '').strip().lower()
    liens = [l for l in (chain.get('liens') or []) if isinstance(l, dict)]
    # NO MORTGAGE FOUND IS NOT VERIFIED CLEAR (2026-09-23 accuracy audit). An empty list only proves
    # a negative when the chain says how it looked; one that does not is a GUESS. See
    # coverage_documented for the three things a clear has to show.
    if (conf == 'ok' and not liens and not (chain.get('mtg_open_unpriced') or 0)
            and not coverage_documented(chain)):
        return 'none'
    # The source publishes no amounts at all -> a ceiling, whatever any single row happens to carry.
    if conf == 'unpriced':
        return 'unpriced'
    # A BATCHDATA CHAIN IS AN ESTIMATE, NEVER A FACT (2026-11-29 audit). batchdata_liens.json is a
    # property-API snapshot (last written 08-10) of ESTIMATED balances, not recorded instruments. The
    # bake falls back to it where a lead has no recorded chain, and 22 rows then read `priced` with
    # may_quote=True -- every one of Palm Beach's nine quotable figures. It may show what it found and
    # set the CEILING; it never stands as a priced fact.
    if conf == 'bd':
        return 'unpriced' if (liens or (chain.get('open_count') or 0)) else 'none'
    # A COMMON-NAME CHAIN IS A CEILING, NOT A FACT (Broward / Palm Beach, 2026-10-12, Alex: "disgustingly
    # accurately"). The county index is searched by name; conf='low' means the name matched too many
    # records (>35), too many mortgages or open loans, MERS ambiguity, or a case of unknown type. A
    # namesake's mortgage inflates the debt, but a namesake's RELEASE can also pair away a loan that is
    # still owed, so a low chain's total can be wrong in EITHER direction. It may show what was found
    # (the rows, eqlow, the CEILING) and never stands as a priced FACT. Miami chains (no deed_conf key,
    # anchored by subdivision) keep the asymmetry described in state_of; that is a separate decision.
    if liens and conf == 'low' and county_chain(chain, lead):
        return 'unpriced'
    if liens:
        # priced ONLY when every surviving instrument carries a figure. Any gap and the total is
        # unknowable, so the honest answer is the ceiling, not a number the operator would quote.
        # A mortgage the index lists with no amount (mtg_open_unpriced) is part of that list too.
        if all(l.get('amt') for l in liens) and not (chain.get('mtg_open_unpriced') or 0):
            return 'priced'
        return 'unpriced'
    # PB shape: instruments counted but never priced, even when conf says otherwise
    if (chain.get('mtg_open_unpriced') or 0) > 0:
        return 'unpriced'
    if conf == 'ok':
        # A BANK SUING TO FORECLOSE IS PROOF OF A MORTGAGE. Salkey (accuracy audit 2026-09-23)
        # rendered VERIFIED CLEAR beside a lender's foreclosure: the search missed the very mortgage
        # being foreclosed. An empty chain cannot prove a negative the lawsuit disproves. (A lender
        # suing in a SEPARATE case reaches the row later -- demote_for_bank_fc.)
        if lender_foreclosure(lead):
            return 'none'
        # searched the index against a real anchor, documented how, and found nothing surviving.
        return 'clear'
    if conf in ('low', 'none'):
        return 'none'
    return 'unchecked' if not conf else 'none'


def apply(lead, chain):
    """Stamp `eqstate` (+ label/short) onto a board lead. Call this for EVERY lead, including
    the ones whose chain came back empty — that emptiness is the finding."""
    st = state_of(chain, lead)
    lead['eqstate'] = st
    lead['eqstate_why'] = LABEL[st]
    if st == 'none' and lender_foreclosure(lead) and _state_of(chain) == 'clear':
        lead['eqstate_why'] = LENDER_OWN_CASE_WHY
    if (st == 'unpriced' and isinstance(chain, dict) and str(chain.get('conf') or '').lower() == 'low'
            and county_chain(chain, lead) and (chain.get('liens') or [])
            and all(l.get('amt') for l in chain['liens'] if isinstance(l, dict))
            and not (chain.get('mtg_open_unpriced') or 0) and not (chain.get('other_open_unpriced') or 0)):
        lead['eqstate_why'] = LOW_CEILING_WHY
    if st == 'unpriced' and _state_of(chain, lead) == 'clear':
        lead['eqmtgclear'] = True    # the MORTGAGE verdict was clear; only an amountless lien made it
                                     # a ceiling, so a lender's separate case still demotes it
    if isinstance(chain, dict):
        # how hard did we look? an operator deserves to see 30-records-examined vs 0.
        if chain.get('nrec') is not None:
            lead['eqrecs'] = chain.get('nrec')
        if chain.get('traced'):
            lead['eqtraced'] = chain.get('traced')
        if chain.get('chain_note'):
            lead['eqnote'] = chain.get('chain_note')
        if st == 'unpriced':
            # how many instruments we know survive but cannot total. PB reports the count itself;
            # a part-priced list from any county has to be counted here, or the lead renders a
            # CEILING of 0 and reads like a clear one.
            # eqopen counts MORTGAGES still open (a satisfied one is history, not a ceiling); the
            # open city, association and tax liens with no published amount are eqoth, so the
            # board can say which kind of debt it cannot total.
            _liens = [l for l in (chain.get('liens') or []) if isinstance(l, dict)
                      and str(l.get('st') or 'OPEN').upper() != 'SATISFIED']
            # Palm Beach's mtg_open_unpriced already counts every recorded mortgage (priced rows
            # included, it records mtg_recorded); Miami keeps unpriced loans OUT of `liens`, so
            # there the two add up.
            _unp = chain.get('mtg_open_unpriced') or 0
            lead['eqopen'] = (_unp or len(_liens)) if 'mtg_recorded' in chain else _unp + len(_liens)
            if chain.get('other_open_unpriced'):
                lead['eqoth'] = chain.get('other_open_unpriced')
            _gap = [l for l in _liens if not l.get('amt')]
            if _gap:
                lead['eqgap'] = len(_gap)   # instruments with no published figure
        if lead.get('eqstate_why') == LOW_CEILING_WHY and not lead.get('eqopen'):
            lead['eqopen'] = len(chain['liens'])   # recorded loans: a ceiling of 0 would read like a clear one
        if chain.get('xs_conflict'):
            lead['eqxs'] = len(chain['xs_conflict'])   # a second source shows instruments this chain lacks
            if st == 'unpriced' and not lead.get('eqopen'):
                lead['eqopen'] = lead['eqxs']          # a ceiling of 0 would read like a clear one
                lead['eqstate_why'] = ('CEILING ONLY — a second record source shows %d instrument(s) '
                                       'this chain does not carry' % lead['eqxs'])
        if str(chain.get('conf') or '').lower() == 'low':
            lead['eqlow'] = True     # common-name search: the trace is less certain
    return st


# A LENDER'S FORECLOSURE THE CHAIN NEVER SAW (2026-09-23 accuracy audit, Salkey).
# apply() reads only the recorded chain. Evidence that a lender is foreclosing the SAME property as a
# SEPARATE case reaches the row later in the merge (the chain's `second_fc`, surfaced as `orsecond`;
# an open circuit-court sibling case), after the label is already stamped. A bank suing proves an
# open mortgage, so a CLEAR label beside it is the one claim the court file contradicts. Only ever
# moves CLEAR down, to the same UNVERIFIED a lender foreclosure on the lead's own case gets.
import re

BANK_FC_SEPARATE_WHY = ('UNVERIFIED — a lender is foreclosing this property in a separate case '
                        '(%s); the recorded search found no open mortgage, so it missed one')


def bank_fc_evidence(lead):
    """The separate lender foreclosure on a board row, as display text, or ''.

    orsecond: the lien chain's own parcel-anchored find (records_liens / broward_liens second_fc).
    sib: sibling_cases.py's open circuit-court case against the same defendants. That one is matched
    on the OWNERS, not the parcel, so it counts only on an association case with a med/high match --
    the condo-with-two-cases shape it was built for -- and never when the sibling already sold
    (that row is CLAIMED and leaves every lane anyway).
    """
    if not isinstance(lead, dict):
        return ''
    sec = lead.get('orsecond')
    if isinstance(sec, dict) and (sec.get('case') or sec.get('party')):
        return ' '.join(str(x) for x in (sec.get('case'), sec.get('party')) if x)
    case = str(lead.get('case') or '').upper()
    if '-CC-' in case or case.startswith(('COCE', 'CONO', 'COWE', 'COSO')) or re.match(r'^50\d{4}CC', case):
        for s in (lead.get('sib') or []):
            sc = str((s or {}).get('case') or '').upper()
            if (('-CA-' in sc or sc.startswith('CACE')) and not s.get('sold')
                    and str(s.get('conf') or '') in ('high', 'med')):
                return ' '.join(x for x in (sc, str(s.get('pl') or '')[:40]) if x)
    return ''


def demote_for_bank_fc(lead):
    """Call AFTER the merge has attached orsecond / sib. Returns True when it demoted."""
    if not isinstance(lead, dict) or not (lead.get('eqstate') == 'clear' or
                                          (lead.get('eqstate') == 'unpriced' and lead.get('eqmtgclear'))):
        return False
    what = bank_fc_evidence(lead)
    if not what:
        return False
    lead['eqstate'] = 'none'
    lead['eqstate_why'] = BANK_FC_SEPARATE_WHY % what
    lead['eqbankfc'] = True
    return True


def coverage_documented(chain):
    """May an EMPTY chain be read as clear? Only when it records how it searched.

      * `nrec` -- how many records the search returned, present and above zero. A chain that does
        not say is a cache entry from before anyone wrote it down.
      * not capped / truncated -- a search that stopped early cannot prove nothing is left.
      * `second_fc` present and empty -- the chain asked whether a LENDER is foreclosing the same
        property and found no one. A bank's foreclosure proves an open mortgage (Salkey); the key
        being absent means the question was never asked. A lender filing on one of the owner's
        units in the same building whose unit could not be pinned (`second_fc_unsure`) is not a no.
    Missing amounts are handled before this is reached: they are a ceiling, never zero debt.
    """
    if not isinstance(chain, dict):
        return False
    try:
        n = int(chain.get('nrec') or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0 or chain.get('capped') or chain.get('truncated') or chain.get('parcel_found') is False:
        return False
    return ('second_fc' in chain and not chain.get('second_fc')
            and not chain.get('second_fc_unsure'))


# ---------------------------------------------------------------------------------------------
# card(): the ONE object Call Mode and the board read to decide whether an equity number may be
# SPOKEN (2026-10-29, agent-team round 2). Everything here is read off fields the bake already
# stamped (eqstate, judg, orliens, value/arv); no state is re-derived. Baked on each board row as
# `eqc`.
#
#   state            eqstate (clear/priced/unpriced/none/unchecked); 'unchecked' when never stamped
#   label            LABEL[state] (or the row's own eqstate_why when the bake wrote a sharper one)
#   fact             state in FACT
#   judgment         the foreclosing case's figure, or None when it is not posted / unreadable
#   judgment_source  'court copy' (a read final-judgment document) | 'docket' (only a row that says so)
#                    | 'auction listing' (the auction page's figure, no document behind it)
#                    | 'opening bid' (a tax deed: not a judgment, never quotable) | 'not posted'
#   liens            [{type, amount, recorded, source}]  RECORDED amounts, never payoffs
#   basis            value the equity is measured against (confident comps ARV, else county roll)
#   basis_source     'arv' | 'county'
#   net              basis minus the debt this row can see; None unless may_quote
#   may_quote        fact AND a known judgment: the only case where a figure may be said aloud
#   recorded         a lender's filed case (LP, no judgment yet) whose chain is PRICED: every open
#                    instrument carries a recorded amount. Lets Call Mode's "Has equity" lane find the
#                    lead. It never makes a figure sayable: may_quote stays False.
#   recorded_debt    every OPEN recorded mortgage summed, the foreclosing loan included (or the
#                    known_debt_of total if larger), RECORDED amounts only
#   recorded_net     basis minus recorded_debt: a direction for whom to call, never a figure to say.
#                    None unless `recorded`.
#   why              the one-line reason, for the card
#
# A recorded amount is never a payoff: `liens[*].amount` is what the instrument says on the day it
# was signed, and `net` is a direction, not a quote of what the owner owes today.
#
# RECORDED-DEBT TIER (2026-11-11, Alex: "absolutely go on"). 525 of 4,634 rows on the 2026-10-30
# snapshot had a VERIFIED lien chain and missed may_quote only because the case is a lis pendens with
# no judgment yet (docs/VERDICT-BLOCKERS.md 1.6). For a lender's filed case the foreclosed mortgage
# IS on a priced chain (an empty chain beside a lender's case is already demoted to 'none'), so the
# chain's recorded amounts are a real read of the debt, though not a payoff. The
# tier only says "this lead is worth calling": arrears, interest, escrow advances and fees since the
# default are not in a recorded amount, so the payoff is higher and nothing here may be said aloud.
# ---------------------------------------------------------------------------------------------
COURT_COPY = 'court copy'
AUCTION_LISTING = 'auction listing'
OPENING_BID = 'opening bid'


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return f if f == f and f not in (float('inf'), float('-inf')) else 0.0


ASSOC_LP_CLEAR_WHY = ('UNVERIFIED — an association is foreclosing and no mortgage is on record, but '
                      'nothing proves there is none: the first mortgage is unknown')


def card(lead):
    """Never raises. See the block comment above for the schema."""
    lead = lead if isinstance(lead, dict) else {}
    st = lead.get('eqstate')
    if st not in LABEL:
        st = 'unchecked'
    try:
        import diligence_flags as _df
        basis, bsrc = _df.basis_of(lead), _df.basis_src_of(lead)
        debt = _df.known_debt_of(dict(lead, judg=_num(lead.get('judgc'))) if lead.get('judg_src') == COURT_COPY
                                 and _num(lead.get('judgc')) > 0 else lead)
    except Exception:
        basis, bsrc, debt = 0.0, 'county', {'total': 0.0}
    # judgment: a zero or a `ju` row is "not posted", never a $0 debt
    court = lead.get('judg_src') == COURT_COPY and _num(lead.get('judgc')) > 0
    jv = _num(lead.get('judgc')) if court else _num(lead.get('judg') if lead.get('judg') is not None else lead.get('judgment'))
    unknown = bool(lead.get('ju') or lead.get('judgment_unknown'))
    judgment = jv if (jv > 0 and not unknown) else None
    try:
        import diligence_flags as _dfx
        taxdeed = bool(_dfx.is_tax_deed_row(lead))
    except Exception:
        taxdeed = str(lead.get('st') or lead.get('sale_type') or '').upper() == 'TD'
    if judgment is None:
        jsrc = 'not posted'
    elif taxdeed:
        jsrc = OPENING_BID          # the bake stores the opening bid in the judgment field
    elif court:
        jsrc = COURT_COPY
    elif lead.get('judg_src') == 'docket':
        jsrc = 'docket'
    else:
        jsrc = AUCTION_LISTING      # county_leads / foreclosure_leads take it from the auction page
    liens = []
    for l in (lead.get('orliens') or []):
        if not isinstance(l, dict):
            continue
        liens.append({'type': str(l.get('kind') or l.get('type') or 'mortgage'),
                      'amount': l.get('amt') or None,
                      'recorded': str(l.get('d') or ''),
                      'source': str(l.get('src') or 'official records')})
    assoc = str(lead.get('ftype') or lead.get('orftype') or '').upper() == 'HOA' and not lender_foreclosure(lead)
    # AN ASSOCIATION'S FRESH FILING ON A CLEAR CHAIN IS NOT VERIFIED (2026-11-29 audit). The 11-15 tier
    # read "no mortgage on record" as no first mortgage and so put 100% of the value in recorded_net
    # (62 rows on the 11-29 twin). An association does not foreclose a mortgage, so nothing in the case
    # proves the chain's negative the way a lender's lawsuit disproves it: the first mortgage is
    # unknown. Card only; eqstate stays the mortgage verdict the rest of the bake keys on.
    if st == 'clear' and assoc and judgment is None and not taxdeed and _lp_row(lead):
        st = 'none'
        lead = dict(lead, eqstate_why=ASSOC_LP_CLEAR_WHY)
    fact = st in FACT
    may = bool(fact and judgment is not None and jsrc != OPENING_BID)
    # open association / code / IRS liens: the board's net subtracts them, known_debt_of() does not
    try:
        extra = _df.open_lien_extra_of(lead, judgment or 0.0)
    except Exception:
        extra = 0.0
    net = None
    if may and basis > 0:
        net = round(basis - _num(debt.get('total')) - extra, 2)
    stack = _open_stack(lead.get('orliens'))
    # ASSOCIATION CASES JOIN THE TIER (2026-11-15, Alejandro: raise the verified count). An HOA or
    # condo association suing does not wipe the mortgage, so the debt that matters is the whole open
    # recorded stack, which is exactly what this tier already totals. The chain must be priced (every
    # open loan has an amount); the CLEAR shape left the tier 2026-11-29 (see above). Beyond the
    # recorded liens the association's claim is not in the figure, and like every row of this tier
    # nothing here may be quoted. Open HOA / code / IRS liens are added on top, as the board does.
    recorded = bool(judgment is None and not taxdeed and _lp_row(lead) and basis > 0 and
                    st == 'priced' and stack is not None and (lender_foreclosure(lead) or assoc))
    # The debt is the WHOLE open stack, the foreclosing loan included. known_debt_of() cannot be
    # reused here: on a lender case broward_liens / records_liens put only the juniors in
    # surv / junior (the foreclosing first is wiped at sale) and nothing forwards first_est, so with
    # no judgment to stand in for it that total leaves the largest loan out. max() keeps any larger
    # figure known_debt_of() does see (a validated deep-equity inventory).
    rdebt = round(max(stack or 0, _num(debt.get('total'))) + extra, 2) if recorded else None
    rnet = round(basis - rdebt, 2) if recorded else None
    why = lead.get('eqstate_why') or LABEL[st]
    if recorded:
        why = why + ('. The case has no judgment yet, so the figure is RECORDED DEBT ONLY, not a '
                     'payoff (arrears, interest and fees are not in it): no figure may be quoted')
        if assoc and _num(lead.get('orhoa')) > 0 and not lead.get('orhoaown'):
            why = why + ". An association is the plaintiff: only its recorded claim of lien is in the figure"
        elif assoc:
            why = why + ". An association is the plaintiff: its claim is not in the figure"
    elif fact and judgment is None:
        why = why + ' — but the judgment is not posted, so no figure may be quoted'
    elif fact and jsrc == OPENING_BID:
        why = why + ' — but this is a tax deed: the figure is the auction opening bid, not a judgment, so no figure may be quoted'
    return {'state': st, 'label': why if why.startswith(('UNVERIFIED', 'CEILING')) else LABEL[st],
            'fact': fact, 'judgment': judgment, 'judgment_source': jsrc, 'liens': liens,
            'basis': basis if basis > 0 else None, 'basis_source': bsrc if basis > 0 else None,
            'net': net, 'may_quote': may, 'recorded': recorded, 'recorded_debt': rdebt,
            'recorded_net': rnet, 'why': why}


def _lp_row(lead):
    """A lis pendens row: board rows carry st 'LP', raw lead rows sale_type 'LP'."""
    return str(lead.get('st') or lead.get('sale_type') or '').upper() == 'LP'


def _open_stack(orliens):
    """Sum of every OPEN recorded mortgage on the row, the foreclosing loan included, or None when
    there is no open loan or any open loan has no amount. A lien with no status counts as open
    (records_liens reads it the same way), so a missing status can only add debt."""
    opens = [l for l in (orliens or []) if isinstance(l, dict)
             and str(l.get('st') or 'OPEN').upper() == 'OPEN']
    if not opens or not all(_num(l.get('amt')) > 0 for l in opens):
        return None
    return sum(_num(l.get('amt')) for l in opens)
