#!/usr/bin/env python
"""fl_lp.palmbeach — fresh LIS PENDENS from Palm Beach Official Records (Landmark).

STATUS AT BIRTH (2026-08-11): the county's Landmark portal is serving HTTP 500 on its own
ROOT page — down for everyone, verified with a plain browser fetch, not a block aimed at us.
This module is built and wired so the first nightly run after the portal recovers lands data
with zero further work. Until then sweep() returns None (blocked/down), never [] (empty week),
and the caller treats those differently.

DESIGN (cheapest captcha spend first):
  1. ONE-TOKEN sweep: Landmark's NameSearch payload carries `doctype` + a date range. Try an
     empty/wildcard name with doctype='LP' over the window — if the portal accepts it, a whole
     sweep costs a single reCAPTCHA solve (1-3 min via 2Captcha).
  2. PLAINTIFF-SWEEP fallback: the Miami-Dade pattern — name-search each major foreclosure
     plaintiff with the doctype filter. Costs one token per plaintiff (slow: ~30-50 min for the
     full list at v2 solve speeds), so it only runs with --deep.
Both emit the canonical lis_pendens row shape (county='PALM BEACH'). Landmark result rows carry
a LEGAL description (unlike Broward's grid), so Phase-2 resolution has something to work with.
"""
import datetime
import json
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
import palmbeach_liens as P                    # noqa: E402  (_curl, session, captcha, gsr parsing)

# Landmark's `doctype` takes a NUMERIC document-type ID, not a label. Every text vocabulary
# ('LP', 'LIS PENDENS', 'L P', 'NOTICE OF LIS PENDENS') is silently ignored and the portal returns the
# whole unfiltered window — which is why PB LP sat at 0 rows for months while the parameter name was
# blamed. The name was right all along; the VALUE was wrong.
# Ground truth, captured 2026-08-15 from the live page by calling Landmark's own
# SetCriteria('DocumentTypeSearch','DocumentType','documentTypeSearchForm') and dumping the object:
#   doctype=20&beginDate=..&endDate=..&recordCount=200&exclude=false&ReturnIndexGroups=false
#   &townName=&mobileHomesOnly=false
# ID 20 = LIS PENDENS (from #dt-DocumentType-20 on erec.mypalmbeachclerk.com; 87 types are listed).
# Verified: doctype=20 -> 200 records, 399 docs, 399 of them LIS PENDENS.
LP_DOCTYPE_ID = '20'
LP_ENDPOINT = 'DocumentTypeSearch'


def _win(days):
    return ((datetime.date.today() - datetime.timedelta(days=days)).strftime('%m/%d/%Y'),
            datetime.date.today().strftime('%m/%d/%Y'))


def _gsr_rows(res):
    """Unwrap Landmark's DataTables envelope -> the actual row list.

    `P.get_search_results()` returns the WHOLE envelope ({draw, recordsTotal, data:[...]}), not the
    rows. Passing the envelope straight into gsr_rows_to_docs() iterates its KEYS ('draw',
    'recordsTotal', 'data') — all strings, all skipped by the isinstance(row, dict) guard — so it
    yields zero docs while the envelope itself stays truthy. That is why Palm Beach logged
    "doctype='LP' -> 0 homeowner LP" every night and PB LP coverage sat at exactly 0 rows while
    Miami-Dade and Broward worked: a parse bug wearing the costume of an empty county.
    broward_judgment_dates.py:262 and palmbeach_liens.py:281 already unwrap; this module did not.
    """
    if isinstance(res, dict):
        return res.get('data') or res.get('aaData') or []
    return res or []


# How many records the criteria object asks Landmark for, and how many grid rows we pull per
# page. Kept as one number so the truncation test below compares like with like.
CRITERIA_COUNT = 200
PAGE = 250
MAX_SPLIT_DEPTH = 3        # 30 days -> at worst 8 sub-windows; each one costs a captcha

# What the last sweep() covered, for lis_pendens.main's per-county coverage record (2026-10-22).
# `windows` holds one entry per date window whose rows were kept: the total Landmark declared for
# it, the rows pulled, and whether those match. `failures` names what was not read.
LAST = {}


def _iso(mdy):
    m, d, y = mdy.split('/')
    return '%s-%s-%s' % (y, m, d)


def _gsr_total(res):
    """How many records Landmark says the search matched, or None if it did not say.

    The DataTables envelope carries this next to `data` and nothing ever read it (audit
    2026-09-21, defect 8). Without it, `len(rows)` is the only signal, and a full page is
    indistinguishable from a complete result -- which is how a capped 200 could be reported as
    the whole window. Line 41 of this file records the measurement that should have been the
    tell: "doctype=20 -> 200 records", exactly the cap that was asked for.
    """
    if not isinstance(res, dict):
        return None
    for k in ('recordsFiltered', 'recordsTotal', 'iTotalDisplayRecords', 'iTotalRecords'):
        v = res.get(k)
        if isinstance(v, bool):
            continue
        if isinstance(v, int):
            return v
        if isinstance(v, str) and v.strip().lstrip('-').isdigit():
            return int(v.strip())
    return None


def _page_all(get, total=None, page=PAGE, limit=40, on_total=None):
    """Pull the whole grid, not just its first window.

    `get(length, start)` is palmbeach_liens.get_search_results. Stops when the declared total is
    reached, when a short page proves the end, or when nothing new arrives. `limit` bounds the
    loop so a server that ignores `start` cannot spin forever.

    Returns (rows, complete). `complete` is False when the source said there were more records
    than we managed to pull -- an honest "this window is partial", which the caller turns into
    a narrower query rather than a silent undercount.
    """
    rows, start, seen, identities = [], 0, 0, set()

    def identity(row):
        if isinstance(row, dict):
            for key in ('InstrumentNumber', 'instrument', 'id', 'ID', 'RecordID',
                        'BookPage', 'bookpage', 'CaseNumber', 'case'):
                value = row.get(key)
                if value not in (None, ''):
                    return (key, str(value).strip().upper())
            try:
                return ('row', json.dumps(row, sort_keys=True, default=str,
                                          separators=(',', ':')))
            except (TypeError, ValueError):
                pass
        return ('row', repr(row))

    while seen < limit:
        seen += 1
        res = get(page, start)
        batch = _gsr_rows(res)
        if total is None:
            total = _gsr_total(res)
            if on_total is not None:
                on_total(total)
        if not batch:
            break
        fresh = [row for row in batch if identity(row) not in identities]
        if not fresh:
            # A server that ignores `start` is not at EOF. Returning the repeated page as
            # complete would inflate the row count to the declared total and falsely certify
            # coverage, so stop conservatively with complete=False below.
            break
        identities.update(identity(row) for row in fresh)
        rows += fresh
        if len(batch) < page:
            break                      # a short page is the end of the grid, positively
        start += len(batch)
        if total is not None and len(rows) >= total:
            break
    complete = (total is not None and len(identities) >= total)
    return rows, complete


def _split_window(d_from, d_to):
    """['m/d/Y','m/d/Y'] -> the two halves of that inclusive date range, or None if it is one day.

    The audit's remedy for an unprovable window: narrow the query until each one is provably
    complete. A single day that still overflows cannot be split further and is reported as such
    rather than silently truncated.
    """
    try:
        a = datetime.datetime.strptime(d_from, '%m/%d/%Y').date()
        b = datetime.datetime.strptime(d_to, '%m/%d/%Y').date()
    except Exception:
        return None
    if a >= b:
        return None
    mid = a + datetime.timedelta(days=(b - a).days // 2)
    if mid < a or mid >= b:
        return None
    return ((a.strftime('%m/%d/%Y'), mid.strftime('%m/%d/%Y')),
            ((mid + datetime.timedelta(days=1)).strftime('%m/%d/%Y'), b.strftime('%m/%d/%Y')))


def _doctype_payload(d_from, d_to, doctype_id=LP_DOCTYPE_ID, count=str(CRITERIA_COUNT)):
    """Byte-for-byte the object Landmark's own SetCriteria() builds for a Document Type search.
    Note there is no `name` field at all — this is a whole-window doctype sweep, not a name search."""
    return (LP_ENDPOINT, [('doctype', doctype_id),
                          ('beginDate', d_from), ('endDate', d_to), ('recordCount', count),
                          ('exclude', 'false'), ('ReturnIndexGroups', 'false'),
                          ('townName', ''), ('mobileHomesOnly', 'false')])


def _payload(name, doctype, d_from, d_to):
    """NameSearch — kept for the --deep plaintiff sweep, which searches BY NAME."""
    return ('NameSearch', [('searchLikeType', '0'), ('type', '0'), ('name', name),
                           ('doctype', doctype), ('bookType', '0'),
                           ('beginDate', d_from), ('endDate', d_to), ('recordCount', '250'),
                           ('exclude', 'false'), ('ReturnIndexGroups', 'false'), ('townName', ''),
                           ('selectedNamesIds', ''), ('includeNickNames', 'false'),
                           ('selectedNames', ''), ('mobileHomesOnly', 'false')])


def _norm_date(v):
    """Landmark ships `/Date(1785729600000)/`; Miami-Dade and Broward canonical rows carry
    `M/D/YYYY`. Leaving the raw form here would put a second date dialect into lis_pendens.json —
    `_lp_age_days()` parses only %m/%d/%Y and %Y-%m-%d, so every PB row would read as age-unknown
    and the LP freshness/ordering logic would silently mis-sort the freshest county."""
    s = str(v or '').strip()
    m = re.search(r'/Date\((-?\d+)', s)
    if m:
        try:
            return datetime.datetime.utcfromtimestamp(int(m.group(1)) / 1000).strftime('%m/%d/%Y')
        except (ValueError, OverflowError, OSError):
            return ''
    return s


def _dedupe(rows):
    """One row per recorded instrument.

    gsr_rows_to_docs deliberately emits a TO-side MIRROR of every record, so a single filing arrives
    twice with plaintiff and owner swapped. Measured: 357 canonical rows for 179 real instruments —
    a 2x phantom inflation of the freshest lead lane if it reached the board. The lender/HOA swap
    heuristic above cannot always tell the mirrors apart (neither side matches LENDER_RE on an
    HOA-vs-owner filing), so dedupe explicitly and PREFER the orientation whose plaintiff is
    institutional — that is the one whose `owner` is the actual homeowner."""
    best = {}
    for r in rows:
        k = r.get('instrument') or r.get('case') or r.get('parties', '')[:60]
        cur = best.get(k)
        if cur is None or (r.get('kind') != 'OTHER/PRIVATE' and cur.get('kind') == 'OTHER/PRIVATE'):
            best[k] = r
    return list(best.values())


_NOT_PERSON = re.compile(r'(?<![A-Z])(ASSOCIATION|ASSN|ASSOC|INC|LLC|FOUNDATION|CORP|CORPORATION|COMPANY|'
                         r'CONDOMINIUM|HOMEOWNERS|BANK|TRUSTEE|AUTHORITY|UNITED STATES|STATE OF|CITY OF|COUNTY|'
                         r'FSB|LTD|LP|CLERK|SECRETARY|UNKNOWN|TENANT|SPOUSE|HEIRS|DEVISEES|OCCUPANT|PARTIES|'
                         r'DEPARTMENT|REVENUE|SERVICE)(?![A-Z])')


def _homeowner(parties, joined):
    """The homeowner out of a Landmark defendant list (2026-12-08): the person parties, up to two
    (husband and wife are separate entries), never the HOA / bank / 'UNKNOWN TENANT' co-defendants.
    No person among them (an LLC or a trust owns it) -> the first party. No list -> the cell as it was."""
    ps = [p for p in (parties or []) if p]
    if len(ps) <= 1:
        return joined
    people = [p for p in ps if not _NOT_PERSON.search(p)]
    return ' & '.join(people[:2]) if people else ps[0]


def _rows_to_canonical(docs):
    from lis_pendens import LENDER_RE, HOA_RE, pb_case
    out = []
    for d in docs:
        if 'LIS' not in (d.get('DocTypeDescription') or '').upper():
            continue
        direct = (d.get('Name') or d.get('Direct') or '').strip()
        # gsr_rows_to_docs emits 'CrossPartyName' (the AcclaimWeb schema), NOT 'Reverse'. Reading
        # 'Reverse' left `owner` empty on every row, so the `if not owner: continue` below dropped
        # 100% of them — invisible until doctype=20 finally let real LIS PENDENS through (399 docs
        # in, 0 canonical out). Keep 'Reverse' as a fallback for any other caller's schema.
        reverse = (d.get('CrossPartyName') or d.get('Reverse') or '').strip()
        plaintiff, owner = direct, reverse
        pl_list, ow_list = d.get('NameParties') or [], d.get('CrossParties') or []
        if owner and LENDER_RE.search(owner) and not LENDER_RE.search(plaintiff):
            plaintiff, owner = owner, plaintiff
            pl_list, ow_list = ow_list, pl_list
        if not owner or LENDER_RE.search(owner):
            continue
        defendants = '; '.join(ow_list) if len(ow_list) > 1 else ''
        owner = _homeowner(ow_list, owner)
        if len(pl_list) > 1:
            plaintiff = '; '.join(pl_list)
        kind = ('BANK-1st' if LENDER_RE.search(plaintiff)
                else 'HOA/JUNIOR' if HOA_RE.search(plaintiff) else 'OTHER/PRIVATE')
        out.append({'date': _norm_date(d.get('RecordDate')),
                    'case': pb_case(d.get('CaseNumber'), d.get('DocLegalDescription') or d.get('Legal')),
                    'docType': (d.get('DocTypeDescription') or 'LIS PENDENS').strip(),
                    'bookpage': (d.get('BookPage') or '').strip(),
                    'legal': (d.get('DocLegalDescription') or d.get('Legal') or '').strip(),
                    'parties': '%s; %s' % (plaintiff, owner),
                    'plaintiff': plaintiff, 'owner': owner, 'kind': kind,
                    'defendants': defendants,
                    'county': 'PALM BEACH',
                    'instrument': str(d.get('InstrumentNumber') or '').strip()})
    return _dedupe(out)


def _sweep_window(d_from, d_to, depth=0):
    """One date window, pulled to completion. -> canonical rows, or None if it never ran.

    WHY THIS IS NOT ONE REQUEST ANY MORE (audit 2026-09-21, defect 8). The sweep asked Landmark
    for 200 records, read the first grid page, and returned it as the window's answer. It never
    read `recordsFiltered` from the envelope it was already parsing, so it could not tell a
    30-day window that genuinely held 180 filings from one that held 900 and got cut at the cap.
    Palm Beach LP coverage would simply have been short, every night, with nothing in the log
    saying so.

    Now: page the grid to the declared total, and when the SOURCE says the criteria cap truncated
    the match, halve the date window and sweep each half. A window that still overflows at one
    day wide is reported rather than quietly truncated -- an undercount we know about is a
    different thing from one we do not.
    """
    for attempt in range(3):
        tok = P.solve_token_2captcha()
        if not tok:
            return None
        body = P.search(_doctype_payload(d_from, d_to), token=tok)
        if body is None:
            continue                            # transient rejection — same query, fresh token
        declared = {}
        rows, complete = _page_all(P.get_search_results,
                                   on_total=lambda v: declared.__setitem__('v', v))
        if not rows:
            if declared.get('v') == 0:
                LAST.setdefault('windows', []).append({
                    'from': _iso(d_from), 'to': _iso(d_to), 'total': 0,
                    'retrieved': 0, 'complete': True})
                print('PALM BEACH: %s..%s doctype=%s -> verified empty window'
                      % (d_from, d_to, LP_DOCTYPE_ID))
                return []
            continue
        truncated = (not complete) or len(rows) >= CRITERIA_COUNT
        if truncated and depth < MAX_SPLIT_DEPTH:
            halves = _split_window(d_from, d_to)
            if halves:
                print('PALM BEACH: %s..%s returned %d with more on the server — splitting'
                      % (d_from, d_to, len(rows)))
                out = []
                ran = False
                missed = []
                for lo, hi in halves:
                    part = _sweep_window(lo, hi, depth + 1)
                    if part is not None:
                        ran = True
                        out += part
                    else:
                        missed.append('%s..%s' % (lo, hi))
                if ran:
                    # One half read and one did not: the rows are real, the window is not whole.
                    LAST.setdefault('failures', []).extend('window %s did not run' % m for m in missed)
                    return out
        docs = P.gsr_rows_to_docs(rows)
        out = _rows_to_canonical(docs)
        # Report all three counts. "0 homeowner LP" alone cannot distinguish a quiet window from
        # a broken parse or an over-tight filter — and that ambiguity is exactly what hid the
        # envelope bug. raw>0 with out==0 means the FILTER dropped them, not the portal.
        print('PALM BEACH: %s..%s doctype=%s -> %d raw / %d parsed / %d homeowner LP%s'
              % (d_from, d_to, LP_DOCTYPE_ID, len(rows), len(docs), len(out),
                 '  [PARTIAL — source has more than this window returned]' if truncated else ''))
        LAST.setdefault('windows', []).append({
            'from': _iso(d_from), 'to': _iso(d_to), 'total': declared.get('v'),
            'retrieved': len(rows), 'complete': not truncated})
        if truncated:
            LAST.setdefault('failures', []).append('window %s..%s truncated at %d rows' % (d_from, d_to, len(rows)))
            print('PALM BEACH: %s..%s is INCOMPLETE — %d rows pulled, source reports more and the '
                  'window cannot be narrowed further.' % (d_from, d_to, len(rows)), file=sys.stderr)
        return out
    return None


def sweep(days=30, deep=False):
    """-> canonical rows, or None when the portal is down/blocked (None != empty).
    LAST says whether the rows cover the whole window ('ok') or only part of it ('partial')."""
    LAST.clear()
    LAST.update({'status': 'failed', 'window': [], 'windows': [], 'failures': []})
    ok = False
    for i in range(4):
        ok = P.start_session()
        if ok:
            break
        time.sleep(10 + i * 10)
    if not ok:
        try:
            _st, _cd = P.portal_state()
        except Exception:
            _st, _cd = 'down', 0
        if _st == 'offline':
            print('PALM BEACH: the clerk took the records site OFFLINE (HTTP 503 "taken offline temporarily by '
                  'the IT Department") - not a block on us. Sweep skipped; pb_lp_catchup.py retries it later today.',
                  file=sys.stderr)
            LAST['failures'].append('portal offline (clerk maintenance, HTTP 503)')
        else:
            print('PALM BEACH: no Landmark session (portal %s, HTTP %s) - sweep skipped' % (_st, _cd),
                  file=sys.stderr)
            LAST['failures'].append('no session (portal %s, HTTP %s)' % (_st, _cd))
        LAST['portal'] = _st
        return None
    d_from, d_to = _win(days)
    LAST['window'] = [_iso(d_from), _iso(d_to)]

    # ---- one-token DOCTYPE sweep -------------------------------------------------------------
    # Retry the SAME search rather than cycling vocabularies: the first search after start_session()
    # frequently returns Landmark's error page, and P.search() now detects that and returns None.
    # The old loop treated a transient rejection as "wrong vocabulary" and moved on, burning a
    # captcha per attempt on values that were never going to work anyway.
    got = _sweep_window(d_from, d_to, depth=0)
    if got is not None:
        _summarize()
        return got
    if not deep:
        print('PALM BEACH: one-token sweep rejected; rerun with --deep for the plaintiff sweep '
              '(~1 captcha per plaintiff, slow)', file=sys.stderr)
        return None

    # ---- plaintiff sweep (expensive) ---------------------------------------------------------
    from lis_pendens import PLAINTIFFS
    seen, out = set(), []
    for name in PLAINTIFFS:
        tok = P.solve_token_2captcha()
        if not tok:
            break
        body = P.search(_payload(name, 'LP', d_from, d_to), token=tok)
        if body is None:
            continue
        rows = _gsr_rows(P.get_search_results(250, 0))
        for r in _rows_to_canonical(P.gsr_rows_to_docs(rows)):
            k = r['instrument'] or r['case'] or r['parties'][:50]
            if k not in seen:
                seen.add(k)
                out.append(r)
        time.sleep(0.6)
    print('PALM BEACH deep sweep: %d homeowner LP' % len(out))
    # A plaintiff-list sweep can only be complete over the names on the list.
    LAST['failures'].append('doctype sweep rejected; plaintiff-list fallback only')
    LAST['status'] = 'partial'
    return out


def _summarize():
    """Fold the per-window records into the county totals lis_pendens.main writes."""
    w = LAST.get('windows') or []
    totals = [x['total'] for x in w]
    LAST['reported_total'] = sum(totals) if w and all(t is not None for t in totals) else None
    LAST['retrieved'] = sum(x['retrieved'] for x in w)
    LAST['pages'] = len(w)
    if LAST['reported_total'] is None and w:
        LAST['failures'].append('a window did not report a total')
    LAST['status'] = ('ok' if w and all(x['complete'] for x in w) and not LAST['failures']
                      else 'partial')


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=30)
    ap.add_argument('--deep', action='store_true')
    a = ap.parse_args()
    rows = sweep(days=a.days, deep=a.deep)
    if rows is None:
        sys.exit(2)
    print(json.dumps(rows[:4], indent=1))
    print('total:', len(rows))
