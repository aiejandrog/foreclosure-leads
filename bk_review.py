"""bk_review.py - a review sheet for leads held as "possible bankruptcy" (plausible CourtListener match).

A plausible match is the same name as the owner in a federal bankruptcy court with no address or
county on the hit, so many are namesakes. The stay gate never auto-clears one; a person has to
compare the filing to the homeowner and say it is a false positive (bk_overrides.json).

    python bk_review.py              # write bk_review.csv to DEALFLOW_DIR; counts only on screen
    python bk_review.py --apply F    # add rows a person marked  decision=clear  to bk_overrides.json
    python bk_review.py --from-notes # apply Call Mode "Bankruptcy check" taps from worker_notes.json

The sheet has the owner name, county, case number, court, filed date and a CourtListener search
link per open plausible case. It lives in DEALFLOW_DIR (outside OneDrive), never in git, and the
screen output carries counts only. --apply is add-only, writes only (lead, case) pairs that are
still a plausible open hold right now, ignores every other row, and leaves an override file it
cannot parse exactly as it is. It spends nothing and calls no API.

--from-notes (2026-12-06) reads the taps Call Mode's "Bankruptcy check" list saves on each lead note
(notes[case].bkrev = {case number: {d: 'not' | 'is', ts, by}}, synced through the send bridge into
worker_notes.json). A person decided each one; nothing here decides for them:
  - 'not' (not them) adds the pair to bk_overrides.json, by the same add-only rules as --apply, and
    only while the pair is still an open plausible hold.
  - 'is' (it's them) turns the cache row into an exact match (a hard hold, stay_active), so the lead
    never comes back to review. Permanent: a later 'not' on the same pair never undoes it.
  - A decision on a case that is now exact, closed or already cleared is ignored.
bk_lookup.py's nightly run calls this before the possible-hold resolver (no .bat change).
"""
import csv
import json
import os
import time
import sys
import urllib.parse

import bk_lookup as BK
import stay_gate

OUT_NAME = 'bk_review.csv'
COLS = ['decision', 'lead_id', 'county', 'owners', 'case_number', 'court', 'filed', 'search_link']


def _out_path():
    return os.path.join(BK.state_dir(), OUT_NAME)


def search_link(case_number):
    """CourtListener RECAP search for one bankruptcy case number (no names in the URL)."""
    return 'https://www.courtlistener.com/?' + urllib.parse.urlencode({'q': case_number, 'type': 'r'})


def open_plausible(key, ent, overrides):
    """Open plausible case rows that keep this lead held as a POSSIBLE bankruptcy, else [].

    An index-only hit (searched/ok_check false) is never listed: clearing it would turn the
    verdict to clear without a full-court party search ever running (review 2026-10-15)."""
    if not isinstance(ent, dict):
        return []
    if not (ent.get('searched') and ent.get('ok_check')) or ent.get('err'):
        return []
    cases = BK.apply_override(ent.get('cases') or [], key, overrides)
    if BK.verdict_of(cases, bool(ent.get('searched')), bool(ent.get('ok_check')),
                     str(ent.get('err') or ''))[0] != 'possible':
        return []
    return [c for c in cases if c.get('open') and c.get('match') == 'plausible' and c.get('no')]


def held_reasons():
    """{(lead_id, CASE NO KEY): why the resolver could not clear it} from bk_overrides_auto.json.
    Empty when the file is missing or unreadable. Generic labels only (no names, no streets)."""
    data, exists = BK._load(BK.auto_overrides_path())
    out = {}
    if not (exists and isinstance(data, dict) and isinstance(data.get('held'), list)):
        return out
    for row in data['held']:
        if isinstance(row, dict) and row.get('lead_id') and row.get('case_number'):
            out[(str(row['lead_id']), BK.case_no_key(row['case_number']))] = str(row.get('why') or '')[:120]
    return out


def possible_rows(leads=None, cache=None, overrides=None):
    leads = BK.load_leads() if leads is None else leads
    cache = BK.load_cache() if cache is None else cache
    overrides = BK.load_overrides() if overrides is None else overrides
    rows = []
    for key, ent in sorted(cache.items()):
        cases = open_plausible(key, ent, overrides)
        if not cases:
            continue
        ld = leads.get(key) or {}
        owners = ' / '.join(sorted({r for r, _o in ld.get('owners_raw') or [] if r}))
        for c in cases:
            rows.append({'decision': '', 'lead_id': key, 'county': ld.get('county', ''),
                         'owners': owners.lstrip('=+@-\t\r') if owners[:1] in '=+@-\t\r' else owners, 'case_number': c['no'], 'court': c.get('court', ''),
                         'filed': c.get('filed', ''),
                         'search_link': search_link(c['no'])})
    return rows


def write_sheet(rows, path=None):
    path = path or _out_path()
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)
    return path


def _add_clears(marked, live, path=None, extra=None):
    """Add-only write of (lead, case number) pairs to bk_overrides.json. Only pairs in `live`
    (still an open plausible hold) are written. An override file that does not parse, or whose
    `clears` is not a list, is left exactly as it is. Returns (added, skipped, error)."""
    path = path or BK.overrides_path()
    if not marked:
        return 0, 0, ''
    data, exists = BK._load(path)
    if exists and not isinstance(data, dict):
        return 0, len(marked), 'bk_overrides.json does not parse, left as is'
    data = data if isinstance(data, dict) else {}
    clears = data.get('clears')
    if clears is not None and not isinstance(clears, list):
        return 0, len(marked), 'bk_overrides.json clears is not a list, left as is'
    clears = list(clears or [])
    have = {(stay_gate.pacer_key(c.get('lead_id') or c.get('lead') or c.get('case')) or '',
             BK.case_no_key(c.get('case_number') or c.get('case') or c.get('no')))
            for c in clears if isinstance(c, dict)}
    added = skipped = 0
    for i, (lead, no) in enumerate(marked):
        k = (lead, BK.case_no_key(no))
        if k not in live or k in have:
            skipped += 1
            continue
        row = {'lead_id': lead, 'case_number': no}
        if extra and i < len(extra) and isinstance(extra[i], dict):
            row.update(extra[i])
        clears.append(row)
        have.add(k)
        added += 1
    if added:
        data['clears'] = clears
        BK._dump(path, data)
    return added, skipped, ''


def apply_sheet(sheet, rows, path=None):
    """Add rows marked decision=clear to bk_overrides.json. Returns (added, skipped, error)."""
    live = {(r['lead_id'], BK.case_no_key(r['case_number'])) for r in rows}
    marked = []
    with open(sheet, encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            if str(r.get('decision') or '').strip().lower() != 'clear':
                continue
            marked.append((str(r.get('lead_id') or '').strip(), str(r.get('case_number') or '').strip()))
    return _add_clears(marked, live, path)


# --------------------------------------------------------------------------------------------------
# Call Mode taps (worker_notes.json -> bk_overrides.json / cache upgrade)
# --------------------------------------------------------------------------------------------------
NOTES_ENV = 'DEALFLOW_WORKER_NOTES'


def notes_path(here=None):
    """worker_notes.json, which the send bridge writes beside its own code (the engine checkout)."""
    p = str(os.environ.get(NOTES_ENV) or '').strip()
    return p or os.path.join(here or BK.HERE, 'worker_notes.json')


def note_decisions(payload):
    """{(lead_key, CASE NO KEY): {'d': 'not'|'is', 'no': raw number, 'by', 'ts'}} from a notes payload.
    'is' wins over 'not' for one pair (a person said it is them; that is never undone)."""
    notes = payload.get('notes') if isinstance(payload, dict) else None
    out = {}
    if not isinstance(notes, dict):
        return out
    for case, n in notes.items():
        rev = n.get('bkrev') if isinstance(n, dict) else None
        if not isinstance(rev, dict):
            continue
        key = stay_gate.pacer_key(case)
        if not key:
            continue
        for no, v in rev.items():
            d = v.get('d') if isinstance(v, dict) else v
            if d not in ('not', 'is'):
                continue
            nk = BK.case_no_key(no)
            if not nk:
                continue
            k = (key, nk)
            prev = out.get(k)
            if prev and prev['d'] == 'is':
                continue
            out[k] = {'d': d, 'no': str(no).strip()[:40],
                      'by': str((v.get('by') if isinstance(v, dict) else '') or '')[:40],
                      'ts': str((v.get('ts') if isinstance(v, dict) else '') or '')[:40]}
    return out


def apply_notes(cache=None, payload=None, overrides_file=None, save=None, here=None):
    """Apply Call Mode bankruptcy taps. Returns counts only:
    {'cleared', 'upgraded', 'already', 'ignored', 'error'}.

    cache=None loads bk_lead_cache.json and saves it when a row was upgraded (save=False skips
    that: the nightly run passes its own in-memory cache and saves it after). An unreadable notes
    file, cache or overrides file changes nothing on that side and says so in `error`."""
    out = {'cleared': 0, 'upgraded': 0, 'already': 0, 'ignored': 0, 'error': ''}
    if payload is None:
        payload, exists = BK._load(notes_path(here))
        if not exists:
            return out
        if not isinstance(payload, dict):
            out['error'] = 'worker_notes.json does not parse; nothing applied'
            return out
    dec = note_decisions(payload)
    if not dec:
        return out
    own = cache is None
    if own:
        if BK.cache_unreadable():
            out['error'] = 'bk_lead_cache.json is unreadable; nothing applied'
            return out
        cache = BK.load_cache()
    save = own if save is None else save
    human = BK.load_overrides(include_auto=False)
    full = BK.load_overrides()
    marked, extra, live = [], [], set()
    upgraded = set()
    for (key, nk), v in sorted(dec.items()):
        ent = cache.get(key)
        rows = [c for c in ((ent or {}).get('cases') or []) if isinstance(c, dict)
                and BK.case_no_key(c.get('no')) == nk] if isinstance(ent, dict) else []
        # Applied on an earlier night: the pair is in the human file ('not') or already exact ('is').
        if (v['d'] == 'not' and nk in (human.get(key) or set())) or                 (v['d'] == 'is' and any(c.get('open') and c.get('match') == 'exact' and c.get('up') == 'person'
                                        for c in rows)):
            out['already'] += 1
            continue
        # A pair a person already cleared, or a row that is closed, exact or gone: stale, ignored.
        if nk in (human.get(key) or set()) or not any(c.get('open') and c.get('match') == 'plausible'
                                                        for c in rows):
            out['ignored'] += 1
            continue
        if v['d'] == 'is':
            for c in rows:
                if c.get('open') and c.get('match') == 'plausible':
                    c['match'] = 'exact'
                    c['up'] = 'person'
            upgraded.add(key)
            out['upgraded'] += 1
            continue
        # 'not': only while the lead is still a possible hold on this exact pair (the review list).
        if not any(BK.case_no_key(c.get('no')) == nk for c in open_plausible(key, ent, full)):
            out['ignored'] += 1
            continue
        no = next((str(c.get('no')) for c in rows if c.get('no')), v['no'])
        marked.append((key, no))
        extra.append({'src': 'callmode', 'by': v['by'], 'ts': v['ts'] or time.strftime('%Y-%m-%d %H:%M')})
        live.add((key, nk))
    for key in upgraded:
        BK._recompute_entry(cache[key])
    if upgraded and save:
        try:
            BK.save_cache(cache)
        except BK.CacheUnreadable:
            out['error'] = 'bk_lead_cache.json is unreadable; upgrades not saved'
            out['upgraded'] = 0
    added, skipped, err = _add_clears(marked, live, overrides_file, extra)
    out['cleared'] = added
    out['ignored'] += skipped if not err else 0
    if err:
        out['error'] = (out['error'] + '; ' if out['error'] else '') + err
    BK._HOLD_MEMO = None
    return out


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if '--from-notes' in argv:
        res = apply_notes()
        print('BK-REVIEW from-notes: %d not-them cleared, %d its-them made hard holds, %d applied before, '
              '%d ignored (stale)%s' % (res['cleared'], res['upgraded'], res['already'], res['ignored'],
                 (' - ERROR ' + res['error']) if res['error'] else ''))
        return 1 if res['error'] else 0
    rows = possible_rows()
    if '--apply' in argv:
        i = argv.index('--apply')
        if i + 1 >= len(argv):
            print('BK-REVIEW apply: give the sheet path after --apply')
            return 1
        sheet = argv[i + 1]
        added, skipped, err = apply_sheet(sheet, rows)
        print('BK-REVIEW apply: %d cleared, %d skipped (not a live plausible hold, or already cleared)%s'
              % (added, skipped, (' - ERROR ' + err) if err else ''))
        return 1 if err else 0
    p = write_sheet(rows)
    print('BK-REVIEW: %d open plausible cases across %d leads written to %s'
          % (len(rows), len({r['lead_id'] for r in rows}), p))
    print('Mark decision=clear on each false positive, save, then: python bk_review.py --apply "%s"' % p)
    return 0


if __name__ == '__main__':
    sys.exit(main())
