#!/usr/bin/env python3
"""lp_values.py — put a PRICE on the lis pendens parcels lp_resolve.py located.

WHY THIS EXISTS, AND WHY IT IS NOT OPTIONAL
lp_resolve.py answers "where is this filing?" — it matches the legal description to a parcel and
gives us a street address and a folio. It does not answer "what is it worth?", and on the board
those are two completely different jobs:

  * The funnel ranks every outreach stage by NET EQUITY, best first. That is the whole premise —
    call the owner with $400k of equity before the one with $8k. Net equity is derived from the
    parcel's value, so a lead carrying value=0 computes to zero equity and sorts DEAD LAST in
    every stage. Resolving 85 addresses and stopping there would have quietly buried all 85 at
    the bottom of the very list they were resolved to join.
  * A value-less row also cannot render a value chip, a deal verdict, or comps.

So: read the folios lp_resolve already found, ask the same free Miami-Dade parcel layer what each
one is assessed at, and write the numbers back into lp_addresses.json. lp_leads.py then carries
them onto the board.

NO API KEY, NO CAPTCHA, NO COST. Same unauthenticated MDC.PaGis endpoint the resolver uses.
Only folios already in lp_addresses.json are queried, so this can never wander off the lead set.

WHICH ENDPOINT, AND WHY NOT THE ONE THE RESOLVER USES. The MDC.PaGis layer lp_resolve queries
DECLARES value columns (TOTAL_VAL_CUR, ASSESSED_VAL_CUR) but serves them NULL — verified live on
all 85 folios: beds, baths, heated area and year built come back populated, every value comes back
None. So this uses the Property Appraiser's own proxy instead, the same GetPropertySearchByFolio
call foreclosure_leads.py already enriches Miami-Dade auction leads with. One folio per request,
no key, no captcha.

WHICH NUMBER WE USE. The market/just value out of Assessment.AssessmentInfos[].TotalValue — the
identical field foreclosure_leads.py stores as `market_value`, so an LP lead and an auction lead
are priced on the same basis and the funnel can rank them against each other honestly. Assessed
value is deliberately NOT used: Save Our Homes caps assessed on long-held homesteads, which
understates a property by six figures and would make a great lead look marginal.

NOT EVERY FOLIO IS MIAMI-DADE (2026-09-16). This asked Miami-Dade's proxy to price Broward folios,
cached the empty answer as a permanent $0, and every Broward lis pendens that reached `high` without
a value stayed $0 on the board and in the CRM. Non-Miami-Dade rows that carry no value now price off
the statewide FDOR cadastral roll (fl_cadastral) — the same source fl_lp/broward_resolve.py prices
its own rows from — under a separate `cad:<folio>` cache key so the old MD misses cannot block them.

Run:  python lp_values.py              # fill values for every high-confidence resolved parcel
      python lp_values.py --all        # include medium/low rows too (advisory addresses)
      python lp_values.py --dry-run    # show what it would fetch, write nothing
"""
import json
import os
import re
import sys
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
ADDR = os.path.join(HERE, 'lp_addresses.json')
CACHE = os.path.join(HERE, '_lp_values_cache.json')

PA = 'https://apps.miamidadepa.gov/PApublicServiceProxy/PaServicesProxy.ashx'

S = requests.Session()
S.headers.update({'User-Agent': 'Mozilla/5.0',
                  'Referer': 'https://apps.miamidadepa.gov/PropertySearch/'})


def _has_homestead(benefits):
    return any('HOMESTEAD' in str(b.get('Description', '')).upper() for b in (benefits or []))


def _load(path, default):
    if not os.path.exists(path):
        return default
    try:
        return json.load(open(path, encoding='utf-8'))
    except Exception:
        return default


def _fetch_one(folio):
    """One folio -> the fields the board needs. Returns {} on any failure; the caller records that
    as an explicit miss so a re-run does not re-ask the county for the same dead parcel daily."""
    try:
        d = S.get(PA, params={'Operation': 'GetPropertySearchByFolio',
                              'clientAppName': 'PropertySearch',
                              'folioNumber': folio}, timeout=25).json()
    except Exception as e:
        print('  folio %s failed: %s' % (folio, str(e)[:90]))
        return {}
    try:
        pi = d.get('PropertyInfo') or {}
        infos = (d.get('Assessment') or {}).get('AssessmentInfos') or []
        mkt = next((a['TotalValue'] for a in infos if a.get('TotalValue')), 0)
        benefits = (d.get('Benefit') or {}).get('BenefitInfos') or []
        owners = [o.get('Name', '') for o in (d.get('OwnerInfos') or []) if o.get('Name')]
        return {
            'value': int(mkt or 0),
            'hs': _has_homestead(benefits),
            'beds': pi.get('BedroomCount') or 0,
            'baths': pi.get('BathroomCount') or 0,
            'sqft': pi.get('BuildingHeatedArea') or 0,
            'built': pi.get('YearBuilt') or 0,
            'dor': pi.get('DORDescription') or '',
            'paOwners': '; '.join(owners),
        }
    except Exception as e:
        print('  folio %s parse failed: %s' % (folio, str(e)[:90]))
        return {}


def _fetch_cad(folio):
    """Non-Miami-Dade folio -> the same fields, off the FDOR cadastral roll.

    {} = a failure worth retrying (network, throttle). {'miss': 'cadastral-exact'} = the roll answered and
    holds no parcel with exactly this condo-format id; that one is cached and not asked again."""
    raw = str(folio or '').strip().upper()
    try:
        import fl_cadastral as FC
        if re.search(r'[A-Z]', raw):
            # CONDO-FORMAT folio ('494134CB0170'). The roll stores these WITH the letters (fl_cadastral
            # verified 4/4 live), so ask for that exact PARCEL_ID and accept only an exact echo. Never
            # FC.enrich(): its digits-only fallback can name a DIFFERENT unit, and a wrong price is worse
            # than none. This used to refuse letter folios outright, which left every mortgage-pin condo
            # promotion (7 on 2026-09-16) without a value.
            hits = [h for h in FC._q("PARCEL_ID='%s'" % raw.replace("'", "''"), 2)
                    if str(h.get('PARCEL_ID') or '').strip().upper() == raw]
            if len(hits) != 1:
                return {'miss': 'cadastral-exact'}
            c = FC._norm(hits[0])
        else:
            c = FC.enrich(parcel_id=raw) or {}
    except Exception as e:
        print('  cadastral %s failed: %s' % (folio, str(e)[:90]))
        return {}
    if not c:
        return {}
    return {'value': int(c.get('market_value') or 0), 'hs': bool(c.get('homestead')),
            'sqft': c.get('living_sqft') or 0, 'built': c.get('year_built') or 0,
            'paOwners': str(c.get('owner') or '')}


def _cad_needs(folio, cache):
    """Ask the cadastral for this folio? Absent from the cache = yes. A cached {} on a condo-format folio
    is the OLD refusal (or a transient failure), not an answer from the roll, so it is asked again; a
    {'miss': ...} is a real answer and is not. Numeric folios keep the old rule: any cached entry stands."""
    key = 'cad:' + folio
    if key not in cache:
        return True
    return bool(re.search(r'[A-Za-z]', folio)) and cache[key] == {}


def _is_md(rec):
    return str((rec or {}).get('county') or 'MIAMI-DADE').upper() == 'MIAMI-DADE'


# ---- md-pagis + county-PA homestead promotion (2026-11-29, Claude under Alejandro's delegation) -------
# fl_lp/palmbeach_resolve.resolve_pagis_name grades "exactly one Miami-Dade parcel carries every token of
# the owner's name" high only when the STATE roll shows homestead there. The state roll misses Miami-Dade
# condos, so those rows sat at medium (no address in Call Mode) while the county PA, asked here AFTER the
# grade, says homestead. MEASURED 2026-11-29 on the real caches: 142 medium md-pagis rows, 85 homestead
# per the county PA, every one with a PA owner carrying every LP-owner token. This is the same evidence
# the resolver already accepts as high, read from the county instead of the state. Never on state data.
_NOT_PERSON_RE = re.compile(r'\b(LLC|INC|CORP|CORPORATION|TRUST|TRUSTEES?|TRS?|ASSN|ASSOC|ASSOCIATION|CO|LP|'
                            r'LTD|PLLC|BANK|EST|ESTATES?|DECD|DECEASED|HEIRS?|DEVISEES|LE|REM|LIFE|REMAINDER|'
                            r'UNKNOWN|CONDOMINIUM|CONDO|HOMEOWNERS?|FUND|CITY|COUNTY|STATE)\b')
_UNIT_RE = re.compile(r'(\b(UNIT|APT|STE|PH)\b|#)|\s\S*\d\S*$')


def _promotable(rec):
    """Shape test only (no PA data): a medium md-pagis Miami-Dade row on exactly one parcel."""
    rec = rec or {}
    return (_is_md(rec) and rec.get('rung') == 'md-pagis' and rec.get('confidence') == 'medium'
            and str(rec.get('folio') or '').strip() and str(rec.get('addr') or '').strip()
            and not rec.get('candidates') and not rec.get('ownerMismatch') and not rec.get('unanchored'))


def _person(name):
    return bool(str(name or '').strip()) and not _NOT_PERSON_RE.search(' '.join(str(name).upper().split()))


def md_homestead_refusal(rec, pa):
    """'' when this row may be promoted to high on county-PA homestead, else the reason it may not."""
    import lp_resolve as LR
    if not _promotable(rec):
        return 'not a single-parcel medium md-pagis row'
    pa = pa or {}
    if pa.get('hs') is not True:
        return 'county PA shows no homestead'
    lp_owner = str(rec.get('lpOwner') or '')
    if not _person(lp_owner) or LR.is_company(lp_owner):
        return 'LP owner is not a natural person'
    toks = LR.owner_tokens(lp_owner)
    if len(toks) < 2:
        return 'LP owner name too short to match'
    names = [n for n in str(pa.get('paOwners') or '').split(';') if n.strip()]
    if not names or not all(_person(n) and not LR.is_company(n) for n in names):
        return 'PA owner is not a natural person'
    if not any(set(LR.norm(n).split()) >= set(toks) for n in names):
        return 'PA owner does not carry every LP-owner token'
    addr = ' '.join(str(rec.get('addr') or '').upper().split())
    if 'CONDO' in str(pa.get('dor') or '').upper() and not (len(addr.split()) >= 3 and _UNIT_RE.search(addr)):
        return 'condo address carries no unit number'
    return ''


def promote_md_homestead(addrs, cache):
    """Promote qualifying rows in place; returns the promoted case ids."""
    out = []
    for case, rec in addrs.items():
        if not isinstance(rec, dict) or not _promotable(rec):
            continue
        folio = str(rec['folio']).strip()
        if md_homestead_refusal(rec, cache.get(folio)):
            continue
        rec.update(confidence='high', needsHuman=False, hs=True, rung='md-pagis',
                   evidenceTag='md-pagis+pa-homestead',
                   evidence=str(rec.get('evidence') or '') + '; md-pagis+pa-homestead: the Miami-Dade '
                            'Property Appraiser shows HOMESTEAD on that folio and its owner carries every '
                            'token of the LP owner (the state roll misses county condos)')
        out.append(case)
    return out


def _plan(addrs, cache, every):
    """-> (md, cad): case -> folio in scope for the Miami-Dade proxy and for the cadastral roll.
    Only rows that actually carry a folio. medium/low rows are included only with --all, because
    pricing an address we are not confident in dresses a guess up as a analyzed deal. Non-MD rows
    that already carry a value (broward_resolve prices its own) are left alone."""
    md, cad = {}, {}
    for case, rec in addrs.items():
        folio = str((rec or {}).get('folio') or '').strip()
        if not folio:
            continue
        if not every and str(rec.get('confidence') or '') != 'high' and not _promotable(rec):
            continue
        if _is_md(rec):
            md[case] = folio
        elif not rec.get('value'):
            cad[case] = folio
    return md, cad


def main():
    args = sys.argv[1:]
    dry = '--dry-run' in args
    every = '--all' in args

    addrs = _load(ADDR, {})
    if not addrs:
        print('no lp_addresses.json — run lp_resolve.py first. Nothing to price.')
        return

    cache = _load(CACHE, {})
    want, cad_want = _plan(addrs, cache, every)

    todo = sorted({f for f in want.values() if f not in cache})
    cad_todo = sorted({f for f in cad_want.values() if _cad_needs(f, cache)})
    print(f'{len(want)} resolved Miami-Dade parcel(s) in scope · {len(todo)} need a value '
          f'({len(want) - len(todo)} cached) · {len(cad_want)} other-county parcel(s) without a value, '
          f'{len(cad_todo)} to ask the cadastral')

    if dry:
        for f in todo[:12]:
            print('   would fetch folio', f)
        if len(todo) > 12:
            print(f'    ... and {len(todo)-12} more')
        for f in cad_todo[:12]:
            print('   would ask the cadastral for folio', f)
        return

    # One folio per request — the PA proxy has no bulk mode. Paced so a daily cloud run stays a
    # polite neighbour; 85 folios is ~40 seconds.
    for i, f in enumerate(todo, 1):
        cache[f] = _fetch_one(f)          # {} on failure = an explicit, cached miss
        if i % 20 == 0 or i == len(todo):
            print(f'  {i}/{len(todo)} folios')
        time.sleep(0.4)
    for f in cad_todo:
        cache['cad:' + f] = _fetch_cad(f)
        time.sleep(0.4)

    json.dump(cache, open(CACHE, 'w', encoding='utf-8'), indent=0)

    promoted = promote_md_homestead(addrs, cache)
    print(f'{len(promoted)} medium md-pagis row(s) promoted to high on county-PA homestead')

    filled = 0
    keyed = [(c, f) for c, f in want.items()] + [(c, 'cad:' + f) for c, f in cad_want.items()]
    want = {**want, **cad_want}
    for case, key in keyed:
        a = cache.get(key) or {}
        if not a.get('value'):
            continue
        rec = addrs[case]
        if not every and rec.get('confidence') != 'high':
            continue                      # fetched only to test the promotion above; not priced
        for k in ('value', 'hs', 'beds', 'baths', 'sqft', 'built', 'dor', 'paOwners'):
            if a.get(k) not in (None, ''):
                rec[k] = a[k]
        filled += 1

    json.dump(addrs, open(ADDR, 'w', encoding='utf-8'), indent=1)
    vals = [addrs[c].get('value', 0) for c in want if addrs[c].get('value')]
    print(f'\nlp_addresses.json updated — {filled} parcel(s) priced')
    if vals:
        vals.sort()
        print(f'  median ${vals[len(vals)//2]:,} · range ${vals[0]:,} to ${vals[-1]:,}')
    print('Rebuild to carry them onto the board:  python lp_leads.py && python -c "import json,'
          'foreclosure_leads as F; F.make_tracker(json.load(open(\'leads_final.json\',encoding=\'utf-8\')))"')


if __name__ == '__main__':
    main()
