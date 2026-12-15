#!/usr/bin/env python3
"""lp_leads.py — turn the LIS PENDENS feed (lis_pendens.py -> lis_pendens.json) into board leads.

The LP feed is the FRONT of the funnel: owners whose foreclosure was just FILED, months before an
auction date exists. LP records carry the real court CASE NUMBER + the legal description but NO folio
(foliO_NUMBER is 0 on a lis pendens), so there's no cheap folio->appraiser address/value at this stage.
What we DO have is the homeowner name (the defendant) and the plaintiff — enough to People-search a
phone and be the first call. Emits `lp_leads.json` in the slim shape make_tracker glob-merges, tagged
st='LP' (days=9999, no auction) so the board's _playFor stamps it LP-EARLY.

ADDRESSES (added 2026-07-30) — lp_resolve.py closes the gap the docstring above describes.
It matches each LP legal description against the Miami-Dade parcel roll and writes lp_addresses.json.
We consume it here, but ONLY the rows it graded `high`. That restraint is the whole point:
  - `high`   = the legal-description key found exactly one parcel AND the owner of record corroborates.
               85 of 125 on the first run. 125/125 rows went through adversarial re-derivation and not
               one `high` row was refuted. These fill addr/folio for real, so skiptrace can run.
  - medium/low = every one of the three refutations landed here. They carry `needsHuman`, so the
               address goes into ADVISORY fields (addrGuess/addrWhy) that render as "verify before
               contact" and never feed outreach. A wrong address sends someone to a stranger's door.
  - ownerMismatch = the parcel is right but title moved after the filing (LLC/trust/REO). The address
               is usable; the NAME is not. Flagged so nobody greets a stranger by the defendant's name.

Run:  python lp_leads.py           # reads lis_pendens.json (+ lp_addresses.json) -> lp_leads.json
"""
import json
import os
import re
import time

import requests

import foreclosure_leads as F   # people/cyberbg builders
import county_leads as C        # _people_name / _rec_name

HERE = os.path.dirname(os.path.abspath(__file__))
IN = os.path.join(HERE, 'lis_pendens.json')
ADDR = os.path.join(HERE, 'lp_addresses.json')
STATUS = os.path.join(HERE, '_lp_status_cache.json')
OUT = os.path.join(HERE, 'lp_leads.json')
COMPANY_RE = re.compile(r'\b(LLC|CORP|INC|TRUST|ASSOC|ASSN|BANK|COMPANY|HOLDINGS|LP|LTD|TR|EST|ESTATE|PROPERT|INVEST|GROUP|REALTY|CAPITAL|VENTURES|CONDO)\b', re.I)


def _addresses():
    """case -> resolved-address record from lp_resolve.py. Absent file is fine: no addresses, no crash."""
    if not os.path.exists(ADDR):
        return {}
    try:
        return json.load(open(ADDR, encoding='utf-8')) or {}
    except Exception as e:
        print(f'lp_addresses.json unreadable ({e}) — continuing without addresses')
        return {}


def _statuses():
    """case -> clerk case status from lp_status.py. A lis pendens stays in the Official Records
    forever, so nothing in the LP feed says the case DIED — the owner reinstated, refinanced, sold,
    or the bank withdrew. 8 of the current 125 are voluntarily dismissed. Without this they sit in
    the EARLY nurture lane looking fresh, and somebody calls a homeowner about a foreclosure that
    no longer exists."""
    if not os.path.exists(STATUS):
        return {}
    try:
        return json.load(open(STATUS, encoding='utf-8')) or {}
    except Exception:
        return {}


def _candidates_guess(a):
    """(addrGuess, addrWhy) for a row whose defendant's name sits on SEVERAL parcels and nothing picks
    one (broward_resolve `low`, lp_resolve2 `pass2-revoked`). Every candidate goes in the UNCONFIRMED
    chip — never one of them as the address: picking one is the coin flip that sent CACE-26-013184's
    outreach to the owner's homestead while the lis pendens was on her rental (2026-09-16)."""
    cands = [c for c in (a.get('candidates') or []) if str(c.get('addr') or '').strip()]
    if len(cands) < 2:
        return '', ''
    shown = ' · '.join(str(c['addr']).strip() for c in cands[:4]) + (' …' if len(cands) > 4 else '')
    ev = str(a.get('evidence') or '')
    why = ev if ev.upper().startswith('AMBIGUOUS') else 'AMBIGUOUS — ' + ev
    return 'ONE OF %d PARCELS: %s' % (len(cands), shown), why[:180]


def _full_addr(a):
    """'430 NW 72 AVE, Miami, FL 33126' from the resolver's parts. Skiptrace parses this shape."""
    street = str(a.get('addr') or '').strip()
    if not street:
        return ''
    city = str(a.get('city') or '').strip()
    # the parcel roll says "Unincorporated County" where there is no municipality; that is not a city
    # a geocoder or a skip-trace provider can use, and mailing it would be undeliverable.
    if city.lower().startswith('unincorporated'):
        city = 'Miami'
    zc = str(a.get('zip') or '').strip()[:5]      # roll stores ZIP+4 as "33126-0000"
    return ', '.join(x for x in (street, city, 'FL ' + zc if zc else 'FL') if x)


_CODEF_ENT = re.compile(r'(?<![A-Z])(ASSOCIATION|ASSN|ASSOC|INC|LLC|FOUNDATION|CORP|CORPORATION|COMPANY|CONDOMINIUM|BANK|'
                        r'AUTHORITY|UNITED STATES|STATE OF FLORIDA|CITY OF|COUNTY|FSB|LTD|CLERK|SECRETARY)(?![A-Z])')


def _name_tokens(s):
    return [t for t in re.split(r'[^A-Z0-9]+', str(s or '').upper()) if t]


def split_codefendants(owner, a):
    """The homeowner out of a run-on defendant string (2026-12-08). Palm Beach's grid joins every defendant
    with no separator, so a card read "KINYANJUI PAULINE NJERI HARBOUR OAKS ... HOMEOWNERS ASSOCIATION INC JOHN D
    AND CATHERINE T MACARTHUR FOUNDATION ...". Only when the string carries an association / company / bank
    word: keep the leading words that match the owner the resolver already identified (the appraiser's
    paOwner when it was not a mismatch, else the resolver's parsed lpOwner), at least two of them. A single
    letter matches an initial. With no such name to anchor on, the string is left exactly as filed."""
    owner = str(owner or '')
    if len(owner.split()) <= 4 or not _CODEF_ENT.search(owner.upper()):
        return owner
    toks = _name_tokens(owner)
    for src in ((a.get('paOwner') if not a.get('ownerMismatch') else ''), a.get('lpOwner')):
        ref = _name_tokens(src)
        if len(ref) < 2:
            continue
        pre = []
        for t in toks:
            if any(t == r or (len(r) == 1 and t.startswith(r)) or (len(t) == 1 and r.startswith(t)) for r in ref):
                pre.append(t)
            else:
                break
        if 2 <= len(pre) < len(toks):
            return ' '.join(pre)
    return owner


def usable_case(case):
    """True when `case` can key a lead: at least five digits (2026-12-06).

    The Broward grid hands back placeholders ('NOT SHOWN', '-NOT SHOWN', 'OTHER', 'UNKNOWN') and a
    Miami-Dade row with no number became 'LP-<OWNER>'. None of those can key a docket, a stay or the
    federal bankruptcy check -- bk_lookup does not treat a number with fewer than five digits as a
    key, so a Broward placeholder row skipped the hold every other Broward lead waits on, and two of
    them were dial rows on the 12-06 build. Palm Beach already drops its case-less rows (pb_case)."""
    return len(re.sub(r'\D', '', str(case or ''))) >= 5


# ---- WHAT MAY REACH THE CALL LIST (2026-12-15) ---------------------------------------------------------
# A lis pendens is recorded for any suit that touches the land: a buyer suing for specific performance, a
# contract-and-indebtedness collection, an owner dispute. None of those is a foreclosure and none has a sale to
# talk about. Alejandro's rule: a lead reaches the call list only if the court case type is a foreclosure OR the
# plaintiff is a mortgage lender. Everything else (no foreclosure type, no lender plaintiff: a person, a buyer, a
# company with no mortgage role, an association with no case type on record) stays off. A case type that names a
# contract/collection/specific-performance suit is refused even when the plaintiff looks like a lender.
# These rows are all filed-only (no judgment, no sale date), so nothing else can vouch for them.
# An association plaintiff with no case type on record is let through (ON since 2026-12-15, his call; an
# association lien suit is a real foreclosure play). DEALFLOW_LP_HOA_UNTYPED=0 turns that off.
NOT_FORECLOSURE_RE = re.compile(r'CONTRACT|INDEBTED|SPECIFIC PERF|BREACH|EVICT|EJECT|QUIET TITLE|PARTITION|'
                                r'DECLARATORY|DAMAGES|NEGLIGEN|INJUNCT', re.I)
FORECLOSURE_TYPE_RE = re.compile(r'^\s*RPMF\b|FORECLOS', re.I)
MORTGAGE_PLAINTIFF_EXTRA = re.compile(r'LIFE INSURANCE|ANNUITY|ASSET COMPANY|MCLP|\bSPO I\b|REAL TIME RESOLUTIONS|'
                                      r'MORTGAGE|LOAN|LENDER|SERVICING|FIRSTBANK|\bBANK', re.I)


def call_list_gate(court_type, plaintiff, kind=''):
    """'' when the lead may reach the call list, else the reason it may not."""
    t = str(court_type or '')
    if NOT_FORECLOSURE_RE.search(t):
        return 'case type is not a foreclosure (%s)' % t[:30]
    if FORECLOSURE_TYPE_RE.search(t):
        return ''
    import lis_pendens as _LP
    p = str(plaintiff or '')
    if _LP.LENDER_RE.search(p) or MORTGAGE_PLAINTIFF_EXTRA.search(p):
        return ''
    if kind == 'HOA/JUNIOR' and os.environ.get('DEALFLOW_LP_HOA_UNTYPED', '1').strip() != '0':
        return ''
    return 'no foreclosure case type and the plaintiff is not a mortgage lender'


def build():
    if not os.path.exists(IN):
        print('no lis_pendens.json — run lis_pendens.py first'); return []
    feed = json.load(open(IN, encoding='utf-8'))
    addrs = _addresses()
    stats = _statuses()
    # BROWARD RELEASES FROM THE FREE OR DAILY INDEX (2026-11-30). No Broward clerk status exists
    # (no API key), so every Broward LP row is unchecked. broward_or_feed.py writes the recorded
    # releases it already reads; a release linked to every lis pendens of the case marks the row
    # dismissed, anything weaker is a 'review' cstatus that drops nothing.
    import broward_or_feed as _BOF
    or_idx = _BOF.load_closings()
    bw_lps = {}
    for _lp in feed:
        if str(_lp.get('county') or '').upper() == 'BROWARD' and _lp.get('instrument'):
            _d = _BOF._iso_date('', str(_lp.get('date') or ''))
            bw_lps.setdefault(_BOF.normalize_case(_lp.get('case')), {})[str(_lp['instrument'])] = _d
    nreleased = nrelreview = 0
    nhigh = nadv = nmismatch = nvalued = ndismissed = nclosed = nunanchored = 0
    nmailtrace = 0
    npromoted = 0
    npbnocase = 0
    nnocase = 0
    nfamily = 0
    ncodef = 0
    out, seen = [], set()
    ngate = 0
    _ctype = {}
    for _r in feed:
        if _r.get('case') and _r.get('courtType'):
            _ctype[str(_r['case']).strip()] = _r['courtType']
    for lp in feed:
        case = str(lp.get('case') or '').strip()
        owner = str(lp.get('owner') or '').strip()
        if not owner:
            continue
        if call_list_gate(lp.get('courtType') or _ctype.get(case), lp.get('plaintiff'), lp.get('kind', '')):
            ngate += 1
            continue
        if (lp.get('county') or '').upper() == 'PALM BEACH':
            # The grid's literal "CASE" collapsed every such row into one lead (lis_pendens.pb_case).
            # Read the number from the legal text; a row with no usable number is not a lead: no
            # docket, stay or address lookup can key it.
            import lis_pendens as _LP
            case = _LP.pb_case(case, lp.get('legal'))
            if not case:
                npbnocase += 1
                continue
        if not usable_case(case):
            nnocase += 1
            continue
        # FAMILY COURT IS NOT A FORECLOSURE (2026-12-08). A Miami-Dade "-FC-" number is the family division:
        # a divorce lis pendens on the marital home, recorded by one spouse against the other. It reached the
        # dial list as a preforeclosure, the owner was told her house was in foreclosure ("I know my house is
        # not in"), and sale_history never reads FC dockets, so every text and email was refused as unverified.
        if re.search(r'^\d{4}-\d{6}-FC-\d{2}$', case.upper()):
            nfamily += 1
            continue
        key = case or (owner + lp.get('date', ''))
        if key in seen:
            continue
        seen.add(key)
        _o0 = owner
        owner = split_codefendants(owner, addrs.get(case) or {})
        if owner != _o0:
            ncodef += 1
        is_co = bool(COMPANY_RE.search(owner.split(';')[0]))
        ent = bool(re.search(r'\b(TR|TRS|EST|ESTATE|FUND|PROPERT|REALTY|HOMES|GROUP|INVEST|LAND|ASSN|ASSOC|CONDO)\b', owner, re.I))
        nm = C._people_name(owner)
        people = ('https://www.truepeoplesearch.com/results?name=' + requests.utils.quote(nm)) if (nm and not is_co and not ent) else ''
        # case-number deep links (docket + records) — the LP has no auction/folio yet
        docket = ('https://www2.miamidadeclerk.gov/ocs/') if case else ''   # /ocs/Search.aspx retired -> 404 (2026-09-15)

        # ---- resolved address, gated on confidence -------------------------------------------
        a = addrs.get(case) or {}
        conf = str(a.get('confidence') or 'none')
        full = _full_addr(a)
        addr = folio = ''
        addr_guess = addr_why = ''
        if conf == 'high' and full:
            addr, folio = full, str(a.get('folio') or '')
            nhigh += 1
        elif full:
            # Deliberately NOT `addr`. Everything downstream — skiptrace, the door route, the letter
            # merge, the map — reads `addr` and would treat a guess as a fact. These land in advisory
            # fields the row renders as "verify before contact" and no outreach path consumes.
            addr_guess = full
            addr_why = '%s confidence — %s' % (conf, str(a.get('evidence') or '')[:180])
            nadv += 1
        else:
            addr_guess, addr_why = _candidates_guess(a)
            if addr_guess:
                nadv += 1

        # ---- THE ANCHOR STATE, stamped rather than inferred -----------------------------------
        # Everything above decides what to SHOW. This decides whether the lead may be CONTACTED,
        # and it is a different question with a worse failure. `addrGuess` already carried the
        # answer as prose ("ONE OF 8 PARCELS: ..."), which means every consumer that wanted to act
        # on it had to parse an English sentence — so none of them did, and the row went out
        # looking like any other. diligence_flags.parcel_unanchored() reads this key, the diligence
        # gate turns it into a hold, and Call Mode and the Morning Worker already refuse a held
        # lead. Stamped only when TRUE: an absent key means anchored, and the board payload does
        # not grow a false on 1,400 rows to say so.
        _cands = [c for c in (a.get('candidates') or []) if str(c.get('addr') or '').strip()]
        unanchored = (not addr) and len(_cands) >= 2
        if unanchored:
            nunanchored += 1
        mismatch = bool(a.get('ownerMismatch')) and bool(addr or addr_guess)
        if mismatch:
            nmismatch += 1
        # PHONE SEARCH BY MAILING ADDRESS (2026-10-15, Alejandro chose "Yes, one-match only").
        # A medium Broward row is ONE parcel in the county carrying every token of the defendant's
        # name, short of the homestead corroboration that makes it 'high'. The tax roll's mailing
        # address on that parcel is where its owner gets mail, so skiptrace may search the person
        # there. It is NOT the property address: `addr` stays empty, so doors, letters and the map
        # never read it, and diligence_flags ADDRESS_UNCONFIRMED holds the row from every contact
        # path (Call Mode, Morning Worker, call sheet) until an address is confirmed.
        mail_trace = ''
        if (conf == 'medium' and not addr and not unanchored and not mismatch and not _cands
                and not a.get('ownerMismatch')
                # Palm Beach joined 2026-11-16: fl_lp/palmbeach_resolve.py grades by the same rule
                # (one parcel in the county carries every token of the name), so it gets the same
                # treatment the 2026-10-15 and 2026-10-27 decisions gave Broward.
                and str(a.get('county') or lp.get('county') or '').upper() in ('BROWARD', 'PALM BEACH')):
            mail_trace = str(a.get('mailAddr') or '').strip()
            if mail_trace:
                nmailtrace += 1
        # THE ONE-PARCEL ADDRESS GOES ON THE ROW (2026-10-27, Alejandro). A mailTrace row is one
        # parcel carrying every token of the defendant's name; its address was sitting in addrGuess
        # while ADDRESS_UNCONFIRMED held the row, phones and all. `addr` now carries that parcel,
        # stamped addrConf='medium' so every reader can tell it from a homestead-corroborated 'high'.
        # Value stays gated on 'high' (no equity is computed off it), skiptrace keeps searching the
        # mailing address (skiptrace._confirmed_addr), the board merge attaches no email (skiptrace or
        # Whitepages), and the Whitepages deep search skips it. Door routes and letters that read `addr`
        # DO now see this parcel; that is the exposure Alejandro accepted on 2026-10-27.
        addr_conf = ''
        if mail_trace and full and not addr:
            addr, folio, addr_conf = full, str(a.get('folio') or ''), 'medium'
            addr_guess = ''
            npromoted += 1

        # VALUE (lp_values.py, off the Property Appraiser). Gated on `high` for the same reason the
        # address is: pricing a parcel we are not sure we identified produces a confident number
        # about the wrong house. It is also the difference between the funnel working and not —
        # every outreach stage ranks by net equity, which derives from value, so a value-less lead
        # sorts dead last in the very list it was resolved to join.
        value = int(a.get('value') or 0) if conf == 'high' else 0
        if value:
            nvalued += 1

        # ---- is the case still alive? ------------------------------------------------------
        _s = stats.get(case) or {}
        _relrev = ''
        if not _s and or_idx and str(lp.get('county') or '').upper() == 'BROWARD':
            _v, _day = _BOF.release_verdict(or_idx, case, bw_lps.get(_BOF.normalize_case(case)))
            if _v == 'release':
                _s = {'status': 'LP RELEASED', 'dismissed': True, 'terminal': True, 'src': 'broward-or',
                      'at_day': _day}
                nreleased += 1
            elif _v == 'review':
                _relrev = 'LP RELEASE? ' + _day   # 22 chars: Call Mode's cstatus width
                nrelreview += 1
        # Was this case's status ACTUALLY looked up? An unchecked row and a row checked-and-OPEN
        # both arrive here as an empty dict, and both used to render as a live fresh filing
        # (audit 2026-09-21, defect 10). Only Miami-Dade has a case-status adapter today, so
        # every Broward and Palm Beach LP row is unchecked -- say so on the row.
        lp_checked = bool(_s)
        lp_asof = ''
        if _s.get('at'):
            try:
                lp_asof = time.strftime('%Y-%m-%d', time.localtime(float(_s['at'])))
            except Exception:
                lp_asof = ''
        lp_status = str(_s.get('status') or '') or _relrev
        lp_asof = lp_asof or str(_s.get('at_day') or '')
        lp_dismissed = bool(_s.get('dismissed'))
        # terminal WITHOUT a dismissal docket: the case ended some other way (likely judgment).
        # Either way it is no longer a fresh filing, but the two are different stories and the
        # board says which rather than collapsing them.
        lp_closed = bool(_s.get('terminal')) and not lp_dismissed
        if lp_dismissed:
            ndismissed += 1
        elif lp_closed:
            nclosed += 1

        _cty = (lp.get('county') or 'MIAMI-DADE').upper()
        out.append({
            'county': _cty, 'st': 'LP', 'stage': 'LP',   # 'LP' -> _isLP()/lpOnly Fresh-filings lane
            'case': case or ('LP-' + re.sub(r'\W', '', owner)[:16]),
            'owners': owner, 'oname': C._rec_name(owner), 'rname': C._rec_name(owner),
            'addr': addr, 'mail': '', 'value': value, 'folio': folio,
            # advisory-only; never an outreach input. See the confidence gate above.
            'addrGuess': addr_guess, 'addrWhy': addr_why,
            # the parcel is right but the deed moved after the filing — use the address, not the name
            'paOwner': (a.get('paOwner') or '') if mismatch else '',
            'ownerMismatch': mismatch,
            # judg stays 0: a lis pendens has no final judgment yet.
            #
            # 🔴 `eq` IS A PERCENT. It was set to `value` — DOLLARS — in a field every other lane
            # and every consumer treats as a percentage (tracker_template says so in as many
            # words: "r.eq is a PERCENT (75.7), not dollars"). 389 of 1007 LP rows carried eq >
            # 100; Call Mode rendered "Equity 9748005% gross", the equity floor compared dollars
            # against -25, and the dial-order sort ranked LP dollar figures against FC percentages
            # so the biggest-value filings outranked every genuinely scored lead in their band.
            # It was contained only by `eqfake`, one data-coverage step from clearing itself.
            #
            # The honest value is NONE, not 0 and not the price: without a judgment the equity
            # PERCENTAGE is not computable, and not-computable is not zero (the board's own
            # not-checked-is-not-zero rule). `value` already carries the dollars for anything that
            # wants them, and eqfake still marks the whole-value-vs-unknown-debt caveat.
            'judg': 0, 'eq': None, 'eqfake': bool(value),
            'hs': bool(a.get('hs')) if conf == 'high' else False,
            'beds': a.get('beds') or 0, 'baths': a.get('baths') or 0,
            'sqft': a.get('sqft') or 0, 'built': a.get('built') or 0,
            'dor_desc': a.get('dor') or '',
            'condo': ('CONDO' in owner.upper()) or ('CONDO' in str(a.get('dor') or '').upper()),
            'vac': False, 'co': is_co, 'plaintiff': lp.get('plaintiff', ''), 'defs': '', 'named': [],
            'mr': False, 'ip': False, 'tier': 'C', 'score': 0, 'auction': '', 'days': 9999,
            'filed': lp.get('date', ''), 'filedDate': lp.get('date', ''),   # the Fresh-filings sort keys on filedDate
            'lpkind': lp.get('kind', ''), 'legal': lp.get('legal', ''),
            'cstatus': lp_status, 'lpDismissed': lp_dismissed, 'lpClosed': lp_closed,
            # an old lis pendens is not evidence the case is still live; these two say whether
            # anyone checked, and when.
            'lpStatusChecked': lp_checked, 'lpStatusAsOf': lp_asof,
            'bookpage': lp.get('bookpage', ''),
            'zillow': '',
            # deep links are per-recorder — a Broward owner deep-linked into Miami-Dade's PA
            # search is worse than no link. BCPA/Broward clerk links land with the Phase-2 adapter.
            # DEEP-LINK WHEN WE HAVE THE FOLIO (2026-08-22). This emitted the county's generic
            # search page even on rows that carry a resolved folio, and emitted NO 'tax' key at
            # all — so 483 leads with a perfectly good parcel id fell through to the board's
            # search-engine fallback ("the tax link only takes me to a Google search"). Both URLs
            # are pure functions of folio + county; derive them here rather than throw the folio
            # away. The generic search page stays as the honest fallback when folio is empty.
            'pa': (F._pa_url_from_folio({'folio': folio, 'county': _cty})
                   or ('https://apps.miamidadepa.gov/PropertySearch/#/' if _cty == 'MIAMI-DADE'
                       else 'https://web.bcpa.net/BcpaClient/#/Record-Search' if _cty == 'BROWARD' else '')),
            # 'tax' — the SLIM board key. lp_leads emits already-slim rows (note 'pa'/'people'/
            # 'cases' beside it), so the fat-shape name 'tax_url' would be silently ignored.
            'tax': F._tax_url_from_folio({'folio': folio, 'county': _cty}),
            'people': people, 'peopleaddr': '', 'cyberbg': F.cyberbg_url(nm, '') if (nm and not is_co and not ent) else '',
            'cyberbgaddr': '',
            'records': ('https://onlineservices.miamidadeclerk.gov/officialrecords/'
                        if _cty == 'MIAMI-DADE'
                        else 'https://officialrecords.broward.org/AcclaimWeb/' if _cty == 'BROWARD' else ''),
            'cases': ('https://www2.miamidadeclerk.gov/ocs/' if _cty == 'MIAMI-DADE'
                      else 'https://www.browardclerk.org/Web2' if _cty == 'BROWARD' else ''),
            'docket': (docket if _cty == 'MIAMI-DADE' else ''),
            'ctype': 'Bank/Mortgage', 'ftype': 'MORTGAGE',
        })
        if unanchored:
            out[-1]['unanchored'] = True
            out[-1]['anchorN'] = len(_cands)
            out[-1]['anchorWhy'] = str(a.get('evidence') or '')[:180]
        if mail_trace:
            out[-1]['mailTrace'] = mail_trace
        if addr_conf:
            out[-1]['addrConf'] = addr_conf
    # This file had NO write guard at all — 1,007 rows, overwritten unconditionally, so an upstream
    # lis_pendens.json that came back thin (a walled sweep, an interrupted write) silently emptied
    # the entire Fresh-filings lane and the board simply showed fewer leads. Same ratio rule as the
    # county and Miami-Dade writers now use. (scrape_guard.py)
    import scrape_guard
    _ok, _msg = scrape_guard.check('LP lane', len(out), OUT, min_abs=10,
                                   force=os.environ.get('DEALFLOW_FORCE') == '1')
    print(_msg)
    if not _ok:
        raise SystemExit(1)
    json.dump(out, open(OUT, 'w', encoding='utf-8'), indent=1)
    print(f'call-list gate: {ngate} filing(s) kept OFF (no foreclosure case type and no mortgage-lender plaintiff, or a contract/specific-performance type)')
    print(f'DONE: {len(out)} LP leads -> lp_leads.json (st=LP -> board play LP-EARLY)')
    if npbnocase:
        print(f'  palm beach: {npbnocase} row(s) with no CA/CC case number in the legal text, left off')
    # printed zero included, like the anchor line: "0 left off" and "the check stopped running"
    # are different facts
    print(f'  family court: {nfamily} Miami-Dade -FC- (family division) lis pendens left off: a divorce filing, not a foreclosure')
    print(f'  co-defendants: {ncodef} run-on defendant string(s) cut to the homeowner the resolver identified')
    print(f'  case number: {nnocase} row(s) with no usable case number (placeholder or blank), left off '
          f'-- no docket, stay or bankruptcy check can key them')
    if addrs:
        print(f'  addresses: {nhigh} filled (high confidence, skiptrace-ready) · '
              f'{nadv} advisory only (needs human) · {nmismatch} owner-of-record changed since filing')
        print(f'  mailing-address phone search: {nmailtrace} one-parcel Broward row(s) '
              f'({npromoted} carry their one matched parcel as addr, addrConf=medium)')
        # Printed unconditionally, zero included: "0 unanchored" and "the stamp stopped running"
        # are different facts and only one of them is good news.
        print(f'  anchor:    {nunanchored} row(s) UNANCHORED — the defendant\'s name sits on '
              f'several parcels and nothing picks one. Held out of every outbound queue by '
              f'diligence_flags.PARCEL_UNANCHORED until a record settles the parcel.')
        print(f'  broward OR: {nreleased} row(s) with a recorded release of every lis pendens (dismissed, '
              f'off the dial list and Find a number) · {nrelreview} release-in-case row(s) left on as review'
              + ('' if or_idx else ' — no closings.json, broward_or_feed.py has not run'))
        print(f'  case:      {ndismissed} DISMISSED, {nclosed} closed without a dismissal docket'
              + (' — these drop out of the EARLY lane' if (ndismissed or nclosed) else ''))
        print(f'  values:    {nvalued} priced from the Property Appraiser'
              + ('' if nvalued else ' — run lp_values.py to rank these by equity'))
    else:
        print('  no lp_addresses.json — run lp_resolve.py to fill addresses (leads stay un-skiptraceable)')
    return out


if __name__ == '__main__':
    build()
