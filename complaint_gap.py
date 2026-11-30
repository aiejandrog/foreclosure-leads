"""complaint_gap.py - the lender's own complaint names recorded debts the lien chain did not find.

WHY (2026-11-29). complaints.json holds what complaint_reader.py takes off each foreclosure complaint:
the book/page of the mortgage being foreclosed (`mtg_bp`) and every junior lienholder the lender sued
(`juniors`: who, basis, bp, amt). Measured against records_liens.json the same night, on the 81 Miami
cases that have both:
  * the complaint gives the foreclosed mortgage's book/page on 65; the chain carried it on only 16;
  * the complaint names 37 junior instruments by book/page; the chain carried 5;
  * 10 of those chains were graded PRICED (a quotable fact) while missing a debt the lawsuit names.
A chain that is missing an instrument the lender swore to in court is incomplete by definition, so it
can never stand as a fact. This module only ever DEMOTES (via equity_state.state_of), the same
direction as lien_xcheck's second-source check, and never adds debt it cannot see.

Counted: instruments with a book/page whose basis is a debt (the foreclosed mortgage, junior mortgages,
liens, judgments, association claims, IRS). Tenants, spouses and "unknown parties" are defendants, not
debts, and a junior named without a book/page cannot be checked against the chain.
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
DEBT_BASIS = {'mortgage', 'lien', 'judgment', 'association', 'irs', 'hoa', 'condo', 'code', 'tax'}


def norm_bp(s):
    """'OR Book 32145, Page 0123' / '32145/123' -> ('32145', '123'). None when it is not a book/page."""
    m = re.findall(r'\d+', str(s or ''))
    if len(m) < 2:
        return None
    b, p = m[0].lstrip('0') or '0', m[1].lstrip('0') or '0'
    return (b, p)


def load(path=None):
    p = path or os.path.join(HERE, 'complaints.json')
    try:
        with open(p, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        print('complaint_gap: complaints.json is unreadable; complaint cross-check is OFF this build')
        return {}


def _fc_counts(entry, lead):
    """Is `mtg_bp` the foreclosed mortgage? Not on an HOA/Condo case (classify's 'HOA/Condo'), and not
    when complaint_reader took it from the first Official Records book/page anywhere ('or_fallback'), which on a
    condo complaint is the Declaration or the claim of lien. Entries read before mtg_bp_src existed still count."""
    if isinstance(lead, dict) and str(lead.get('ctype') or lead.get('case_type') or '').upper().startswith('HOA'):
        return False                                   # an association forecloses its lien, not a mortgage
    return entry.get('mtg_bp_src') != 'or_fallback'


def missing(chain, entry, lead=None):
    """-> list of {'what': 'foreclosed mortgage'|basis, 'bp': 'B/P'} the complaint names and the chain lacks."""
    if not isinstance(chain, dict) or not isinstance(entry, dict) or not entry.get('is_complaint'):
        return []
    have = set()
    for l in chain.get('liens') or []:
        if isinstance(l, dict):
            b = norm_bp(l.get('bp'))
            if b:
                have.add(b)
    out, seen = [], set()
    fc = norm_bp(entry.get('mtg_bp')) if _fc_counts(entry, lead) else None
    if fc and fc not in have:
        out.append({'what': 'foreclosed mortgage', 'bp': '%s/%s' % fc})
        seen.add(fc)
    for j in entry.get('juniors') or []:
        if not isinstance(j, dict):
            continue
        basis = str(j.get('basis') or '').strip().lower()
        b = norm_bp(j.get('bp'))
        if not b or basis not in DEBT_BASIS or b in have or b in seen:
            continue
        seen.add(b)
        out.append({'what': basis, 'bp': '%s/%s' % b})
    return out


def stamp(chain, case, complaints, lead=None):
    """Copy of `chain` carrying `cmp_missing` when the complaint names debts the chain lacks.
    Unchanged (same object) when there is no complaint, no chain, or nothing missing."""
    ent = (complaints or {}).get(case)
    if not chain or not isinstance(chain, dict) or not isinstance(ent, dict):
        return chain
    try:
        gap = missing(chain, ent, lead)
    except Exception:
        return chain
    if not gap:
        return chain
    out = dict(chain)
    out['cmp_missing'] = gap
    return out
