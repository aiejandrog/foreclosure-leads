#!/usr/bin/env python
"""bk_lookup.py — federal bankruptcy check for board leads.

CourtListener (Free Law Project) REST API v4 is the provider. PACER registration is not
available. A finished CourtListener search with no open match is not, by itself, a release
for a Broward or Palm Beach lead: that result stays held (clear_unconfirmed) until the
owner sets DEALFLOW_BK_ALLOW_CL_CLEAR=1, which is a business decision. Miami-Dade keeps the
state-docket stay gate (stay_gate.py, #72). This lookup only ADDS a hold there, and only
when it finds an open match. A lifted or closed Miami bankruptcy is not an extra hold.
An active stay is cross-checked with one page of that day's FLSB/FLMB filings; a miss
leaves the docket verdict as it was.

A PACER Case Locator provider can be dropped in later behind BankruptcyProvider. The parked
PCL client is still pacer_stay.py; it is not called from here. Set DEALFLOW_BK_PROVIDER=pacer
only after that class implements the search methods — until then it reports unavailable and
every lead that needs this check stays held.

AUTH. COURTLISTENER_TOKEN in the environment (a Windows user env var on the laptop). Sent as
`Authorization: Token <token>`. The token is never printed, logged, or written to a status
file. No token means the check is unavailable and the lead stays held.

RATE BUDGET (free account, rolling windows): 5/minute, 50/hour, 125/day. A full minute
or hour window waits until a slot frees (the clock is injectable). Only the daily cap, or
a 429 that survives the bounded retries, stops the run. BK_MAX_RUNTIME_S (default 900)
caps one nightly run so the 5:30 refresh is not held up; the pull cursor is saved after
every page and the next run resumes. A cut-off run writes status reason time_budget and
still exits 0.

TWO READS.
  1. Nightly: new bankruptcy filings in the Southern District of Florida (court id flsb)
     since the last successful pull. Search API type=d, court + filed_after, paginated.
     Cached under DEALFLOW_DIR (not the repo). Matched locally against every lead.
  2. Once per lead: a party-name search of federal bankruptcy courts (court ids ending
     in b) for cases still open (no date terminated / closed), filed within
     BK_FILED_AFTER_YEARS (default 10), newest first. CourtListener keeps a single
     `court` parameter, so the id list is space-separated in that one value. A result
     set that still overflows is searched again with the same name tokens, limited to
     the Florida bankruptcy courts and a shorter filed-after window, with more pages.
     A city, ZIP, or exact phrase is not put in `party:`. Cached 14 days. Re-checked
     before a first touch older than that. The 5:30 run stops at BK_MAX_RUNTIME_S.
     The 21:00 evening check runs a second pass so the leftover daily budget is used
     after the hour window frees.

MATCHING. Names are folded (case, accents, punctuation). Middle initials, Hispanic double
surnames, LLC/TRUST owners, and joint owners are all read. An exact open-case match in
flsb, flmb, or flnb is a hard hold. An exact name match in any other bankruptcy court,
with no address or county evidence, is only `possible`. Any weaker plausible match is a
hold whose reason is `possible bankruptcy: <case number>` and is cleared only by a person or the evidence resolver below. A
closed case is not a hold. A CourtListener clear does not release a Broward or Palm Beach
lead unless DEALFLOW_BK_ALLOW_CL_CLEAR=1. The Miami docket date is cross-checked only while
that stay is active, and only as one FLSB/FLMB page for that day. A miss does not add a
hold. A lifted or closed docket bankruptcy leaves the docket verdict as it was unless an
open CourtListener match was found.
A manual override file (DEALFLOW_DIR/bk_overrides.json) drops one bankruptcy case number
for one lead id. Another lead matching that case stays held.

Nothing written here is committed. Filings carry debtor names and stay in DEALFLOW_DIR.
The lead cache and the status file carry case numbers and counts only.

    python bk_lookup.py                 # nightly pull + local match + new-lead searches
    python bk_lookup.py --status        # counts only
    python bk_lookup.py --case CACE-99-000123 [--case ...]
    python bk_lookup.py --resolve-possible [--offline]   # evidence clears / upgrades of possible holds

POSSIBLE-HOLD RESOLVER (2026-12-06). A plausible pair is cleared only on evidence: the domicile
rule (non-Florida court, owner homesteaded on the Florida property or mailed there, one person,
filed inside the roll window; 28 USC 1408) or a CourtListener debtor address that is neither the
property nor the owner's mailing address. A debtor address at the property or mailing ZIP upgrades
the pair to exact. Clears go to DEALFLOW_DIR/bk_overrides_auto.json (rebuilt every run), merged by
load_overrides(); the human bk_overrides.json is never written. See resolve_possible().
"""
import argparse
import datetime as dt
import glob
import http.client
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))

SEARCH_URL = 'https://www.courtlistener.com/api/rest/v4/search/'
PROVIDER_COURTLISTENER = 'courtlistener'
PROVIDER_PACER = 'pacer_pcl'
FLSB = 'flsb'
RECHECK_DAYS = 14.0
ENV_MAX_AGE = 'DEALFLOW_BK_MAX_AGE_DAYS'
ENV_TOKEN = 'COURTLISTENER_TOKEN'
ENV_PROVIDER = 'DEALFLOW_BK_PROVIDER'
ENV_MAX_RUNTIME = 'BK_MAX_RUNTIME_S'
ENV_FILED_YEARS = 'BK_FILED_AFTER_YEARS'
# A CourtListener clear is not a PACER clear. Broward and Palm Beach stay held unless
# the owner sets this to 1. That is a business decision, not the default.
ENV_ALLOW_CL_CLEAR = 'DEALFLOW_BK_ALLOW_CL_CLEAR'
# 2026-10-13, attorney approved in writing (texts to Alejandro, saved in the project files as
# ATTORNEY-OK-UNCHECKED-BK-CALLS-2026-10-13.png and ATTORNEY-OK-UNCHECKED-BK-ALL-CHANNELS-2026-10-13.png):
# Broward and Palm Beach homeowners in active foreclosure may be phoned, texted and emailed BEFORE a
# bankruptcy search has run on them, on two conditions: anyone who says they filed is never contacted
# again, and leads already known to be in bankruptcy stay off the list. This flag is that decision.
# It releases ONLY the verdicts that mean "nobody has looked": no cache entry, a check that has not
# run, errored or gone stale, and a CourtListener clear the owner had not accepted. An open or
# possible match, a PACER active hit, a new-filer hit, a Miami docket stay and NEVER_CONTACT are
# never touched by it. Every release carries UNCHECKED_WHY so the card can say "ask first".
ENV_ALLOW_UNCHECKED = 'DEALFLOW_BK_ALLOW_UNCHECKED'
UNCHECKED_CODE = 'unchecked'
UNCHECKED_WHY = ('bankruptcy not checked: attorney-approved contact (2026-10-13). Ask first; '
                 'if they filed, end the call and mark Do Not Contact')
VERDICT_CLEAR_UNCONFIRMED = 'clear_unconfirmed'
DOCKET_WINDOW_DAYS = 3
# One page of the docket day. Shoulders and extra pages would spend the 125/day budget
# on a check the docket stay already decides.
DOCKET_PAGE_CAP = 1
# Miami docket dates are checked against these two courts, not the national list.
DOCKET_COURTS = ('flsb', 'flmb')
CLEAR_UNCONFIRMED_WHY = ('CourtListener found no open match — not a confirmed clear, '
                         'lead stays held')
DEFAULT_MAX_RUNTIME = 900.0
DEFAULT_FILED_YEARS = 10
PRESEND_MAX_WAIT = 3.0
FIRST_PULL_DAYS = 14
PULL_PAGE_CAP = 20
PARTY_PAGE_CAP = 2
PRIORITY_PAGE_CAP = 6
CLI_PAGE_CAP = 8
# The second pass follows more pages than the default lead cap.
NARROW_PAGE_CAP = 8
NIGHTLY_PRESEND_RESERVE = 10
RETRY_429 = 3
RETRY_SLEEP = (2.0, 4.0, 8.0)
MAX_SLEEP = 30.0

CAP_MINUTE = 5
CAP_HOUR = 50
CAP_DAY = 125
WIN_MINUTE = 60.0
WIN_HOUR = 3600.0
WIN_DAY = 86400.0

CACHE_NAME = 'bk_lead_cache.json'
FILINGS_NAME = 'bk_filings.json'
OVERRIDES_NAME = 'bk_overrides.json'
AUTO_OVERRIDES_NAME = 'bk_overrides_auto.json'   # resolver clears, rebuilt every run; never hand-edited
DEBTOR_ADDR_NAME = 'bk_debtor_addr.json'         # debtor city/state/ZIP per bankruptcy case (no street)
REASON_DOMICILE = 'domicile'
REASON_ADDR = 'debtor-address-elsewhere'
AUTO_REASONS = (REASON_DOMICILE, REASON_ADDR)
STATUS_NAME = 'bk_lookup_status.json'
BUDGET_NAME = 'bk_budget.json'
PULL_STATE_NAME = 'bk_pull_state.json'
FILING_KEEP_DAYS = 400

GEN = {'JR', 'SR', 'II', 'III', 'IV', 'V'}
TAILS = {'LLC', 'INC', 'CORP', 'CORPORATION', 'TRUST', 'TRUSTEE', 'LP', 'LLP', 'PLLC',
         'LTD', 'LIMITED', 'COMPANY', 'CO', 'NA', 'ASSOC', 'ASSOCIATION', 'FOUNDATION',
         'PARTNERSHIP', 'LLLP'}
_BK_COURT = re.compile(r'^[a-z]{2,12}b$')
# CourtListener jurisdiction=FB, 2026-09-27. Every id ends in b. Party search sends this
# list as one space-separated court value so a common name is not paged across district
# courts. nebraskab and tennesseeb are ids the courts API actually returns.
BK_COURT_IDS = (
    'almb', 'alnb', 'alsb', 'akb', 'arb', 'areb', 'arwb', 'cacb', 'caeb', 'canb', 'casb',
    'cob', 'ctb', 'deb', 'dcb', 'flmb', 'flnb', 'flsb', 'gamb', 'ganb', 'gasb', 'hib', 'idb',
    'ilcb', 'ilnb', 'ilsb', 'innb', 'insb', 'ianb', 'iasb', 'ksb', 'kyeb', 'kywb', 'laeb',
    'lamb', 'lawb', 'meb', 'mdb', 'mab', 'mieb', 'miwb', 'mnb', 'msnb', 'mssb', 'moeb',
    'mowb', 'mtb', 'nebraskab', 'nvb', 'nhb', 'njb', 'nmb', 'nyeb', 'nynb', 'nysb', 'nywb',
    'nceb', 'ncmb', 'ncwb', 'ndb', 'ohnb', 'ohsb', 'okeb', 'oknb', 'okwb', 'orb', 'paeb',
    'pamb', 'pawb', 'rib', 'scb', 'sdb', 'tneb', 'tnmb', 'tnwb', 'tennesseeb', 'txeb',
    'txnb', 'txsb', 'txwb', 'utb', 'vtb', 'vaeb', 'vawb', 'waeb', 'wawb', 'wvnb', 'wvsb',
    'wieb', 'wiwb', 'wyb', 'gub', 'nmib', 'prb', 'vib',
)
# Florida bankruptcy courts. The narrow pass searches only these.
FL_BK_COURT_IDS = ('flsb', 'flmb', 'flnb')
TRUNC_WHY = 'CourtListener party search truncated — lead stays held'
_IN_RE = re.compile(r'^(?:IN\s+RE|IN\s+THE\s+MATTER\s+OF)\s+', re.I)


class ProviderError(Exception):
    # Counts only, set by http_get for the status file: the HTTP status the last attempt got
    # (0 when no status came back) and how many requests the call made. Never text from the body.
    http_status = 0
    attempts = 0


class BudgetExhausted(ProviderError):
    pass


class RateLimited(ProviderError):
    pass


class TimeBudget(Exception):
    """The nightly run hit BK_MAX_RUNTIME_S. Progress is saved. Not a hard failure."""


class NetworkError(ProviderError):
    """The request never got an HTTP status back (timeout, reset, DNS, a cut-off body)."""


# A nightly run stops its per-lead searches after this many network failures. One slow
# search should not end the night; a dead connection should not burn BK_MAX_RUNTIME_S.
NIGHTLY_NET_ERROR_LIMIT = 3


def log(msg):
    print(msg, flush=True)


def scrub(text, token):
    """Drop a credential if one ever lands in an error body. Not for logging the token."""
    s = str(text or '')
    if token and token in s:
        s = s.replace(token, '[redacted]')
    return s[:180]


# --------------------------------------------------------------------------------------------------
# provider interface
# --------------------------------------------------------------------------------------------------
class BankruptcyProvider:
    """Federal bankruptcy search. CourtListener implements it. A PACER Case Locator provider
    implements the same three methods and nothing else in the gate has to change."""

    name = ''

    def available(self, env=None):
        """(ok, reason). reason is safe to print: it never contains a credential."""
        return False, 'no bankruptcy provider is configured'

    def filings_request(self, court, filed_after):
        """Absolute URL for one page of new filings. Pagination follows the response `next`."""
        raise ProviderError('%s has no filings request' % (self.name or 'provider'))

    def filings_window_request(self, courts, filed_after, filed_before):
        """Absolute URL for filings in a date window. No party query."""
        raise ProviderError('%s has no filings window' % (self.name or 'provider'))

    def party_request(self, query, filed_after=None, courts=None):
        """Absolute URL for one party-name search. `query` is provider-specific and contains
        no lead id. `courts` is one space-joined court parameter, not repeated keys."""
        raise ProviderError('%s has no party request' % (self.name or 'provider'))

    def parse_search(self, payload):
        """{results: [normalized row], next: url or ''}. A row is court_id, no, filed,
        terminated, parties (strings), open (bool). No other fields are kept."""
        raise ProviderError('%s has no parser' % (self.name or 'provider'))

    def auth_headers(self, env=None):
        return {}


class CourtListenerProvider(BankruptcyProvider):
    name = PROVIDER_COURTLISTENER

    def __init__(self, env=None):
        self.env = env

    def available(self, env=None):
        env = self.env if env is None else env
        env = os.environ if env is None else env
        if str(env.get(ENV_TOKEN) or '').strip():
            return True, ''
        return False, ('CourtListener token missing (set COURTLISTENER_TOKEN) — federal bankruptcy '
                       'check unavailable, lead stays held')

    def auth_headers(self, env=None):
        env = self.env if env is None else env
        env = os.environ if env is None else env
        token = str(env.get(ENV_TOKEN) or '').strip()
        if not token:
            return {}
        return {'Authorization': 'Token ' + token}

    def filings_request(self, court, filed_after):
        q = urllib.parse.urlencode({
            'type': 'd',
            'court': court,
            'filed_after': filed_after,
            'order_by': 'dateFiled desc',
        })
        return SEARCH_URL + '?' + q

    def party_request(self, query, filed_after=None, courts=None):
        """Bankruptcy courts only, newest first, with a filed-after bound.

        CourtListener accepts one `court` value and splits it on spaces. Repeated
        `court=` keys are not a list: the server keeps the last key only, so a loop
        that appends every court id searches `vib` and nothing else."""
        filed = filed_after or default_filed_after(self.env)
        ids = tuple(courts) if courts else BK_COURT_IDS
        params = [
            ('type', 'd'),
            ('q', query),
            ('filed_after', filed),
            ('order_by', 'dateFiled desc'),
            ('court', ' '.join(ids)),
        ]
        return SEARCH_URL + '?' + urllib.parse.urlencode(params)

    def filings_window_request(self, courts, filed_after, filed_before):
        """Docket list for a date window. No party query. Both dates are inclusive.
        `courts` is one space-joined court value."""
        params = [
            ('type', 'd'),
            ('court', ' '.join(courts)),
            ('filed_after', filed_after),
            ('filed_before', filed_before),
            ('order_by', 'dateFiled desc'),
        ]
        return SEARCH_URL + '?' + urllib.parse.urlencode(params)

    def parse_search(self, payload):
        if not isinstance(payload, dict) or not isinstance(payload.get('results'), list):
            raise ProviderError('CourtListener search response is not a listing')
        rows = []
        for row in payload.get('results') or []:
            if not isinstance(row, dict):
                continue
            norm = _normalize_recap(row)
            if norm['no']:
                rows.append(norm)
        nxt = payload.get('next') or ''
        if not _same_host(nxt):
            nxt = ''
        return {'results': rows, 'next': nxt}


class PacerCaseLocatorProvider(BankruptcyProvider):
    """Slot for the PACER Case Locator. Not implemented: registration is not available, and
    pacer_stay.py remains the parked PCL client the stay gate already knows how to read.
    available() is false so selecting this provider holds every lead that needs a check."""

    name = PROVIDER_PACER

    def available(self, env=None):
        return False, ('PACER Case Locator is not registered — CourtListener is the federal '
                       'bankruptcy provider, and this lead stays held')


def get_provider(name=None, env=None):
    env = os.environ if env is None else env
    name = (name if name is not None else env.get(ENV_PROVIDER) or PROVIDER_COURTLISTENER)
    name = str(name or '').strip().lower()
    if name in ('pacer', 'pacer_pcl', 'pcl'):
        return PacerCaseLocatorProvider()
    return CourtListenerProvider(env)


def _same_host(url):
    if not url:
        return False
    try:
        host = (urllib.parse.urlparse(url).hostname or '').lower()
    except Exception:
        return False
    return host == 'www.courtlistener.com' or host == 'courtlistener.com'


def _date_field(row, *keys):
    for k in keys:
        if k not in row:
            continue
        v = row.get(k)
        if v is None:
            continue
        s = str(v).strip()
        if s and s.lower() not in ('none', 'null'):
            return s[:10]
    return ''


def _party_strings(row):
    out = []
    party = row.get('party')
    if isinstance(party, list):
        out.extend(str(x) for x in party if str(x or '').strip())
    elif isinstance(party, str) and party.strip():
        out.append(party)
    for k in ('caseName', 'case_name', 'caseNameFull'):
        if row.get(k):
            out.append(str(row.get(k)))
    return out


def _normalize_recap(row):
    court_id = str(row.get('court_id') or row.get('courtId') or '').strip().lower()
    court = str(row.get('court') or '').strip()
    terminated = _date_field(row, 'dateTerminated', 'date_terminated', 'dateClosed', 'date_closed')
    return {
        'court_id': court_id,
        'court': court,
        'no': str(row.get('docketNumber') or row.get('docket_number') or '').strip(),
        'filed': _date_field(row, 'dateFiled', 'date_filed'),
        'terminated': terminated,
        'parties': _party_strings(row),
        'open': not bool(terminated),
    }


def is_bk_court(court_id, court_name=''):
    cid = str(court_id or '').lower()
    if _BK_COURT.match(cid):
        return True
    name = str(court_name or '').lower()
    return 'bankruptcy' in name and 'appellate' not in name


# --------------------------------------------------------------------------------------------------
# names
# --------------------------------------------------------------------------------------------------
def tokens(raw):
    s = unicodedata.normalize('NFKD', str(raw or ''))
    s = ''.join(c for c in s if not unicodedata.combining(c))
    s = s.upper().replace("'", '').replace('\u2019', '').replace('`', '')
    return re.findall(r'[A-Z0-9]+', s)


def is_entity_text(raw):
    return any(t in TAILS for t in tokens(raw))


def entity_core(raw):
    return [t for t in tokens(raw) if t not in TAILS and t != 'THE']


def _strip_caption(raw):
    return _IN_RE.sub('', str(raw or '').strip())


def person_readings(raw, order):
    """Plausible {first, surnames, middle} readings. [] when it is not a person's name."""
    raw = _strip_caption(raw)
    if not raw or is_entity_text(raw):
        return []
    readings = []
    if ',' in raw:
        last, _, rest = raw.partition(',')
        lt = [t for t in tokens(last) if t not in GEN]
        rt = [t for t in tokens(rest) if t not in GEN]
        if lt and rt and len(rt[0]) > 1 and all(len(t) > 1 for t in lt):
            readings.append({'first': rt[0], 'surnames': lt, 'middle': rt[1:]})
        return readings
    toks = [t for t in tokens(raw) if t not in GEN]
    if len(toks) < 2 or len(toks) > 4:
        return []
    if order == 'first_last':
        if len(toks) == 2:
            readings.append({'first': toks[0], 'surnames': [toks[1]], 'middle': []})
        elif len(toks) == 3:
            readings.append({'first': toks[0], 'surnames': [toks[2]], 'middle': [toks[1]]})
            readings.append({'first': toks[0], 'surnames': [toks[1], toks[2]], 'middle': []})
        else:
            readings.append({'first': toks[0], 'surnames': [toks[2], toks[3]], 'middle': [toks[1]]})
            readings.append({'first': toks[0], 'surnames': [toks[3]], 'middle': toks[1:3]})
    else:
        if len(toks) == 2:
            readings.append({'first': toks[1], 'surnames': [toks[0]], 'middle': []})
        elif len(toks) == 3:
            readings.append({'first': toks[2], 'surnames': [toks[0], toks[1]], 'middle': []})
            readings.append({'first': toks[1], 'surnames': [toks[0]], 'middle': [toks[2]]})
        else:
            readings.append({'first': toks[2], 'surnames': [toks[0], toks[1]], 'middle': [toks[3]]})
            readings.append({'first': toks[3], 'surnames': [toks[0], toks[1]], 'middle': [toks[2]]})
    return [r for r in readings if len(r['first']) > 1 and all(len(s) > 1 for s in r['surnames'])]


def _mid_rank(a, b):
    """'exact' when middles are absent or compatible, else 'plausible'."""
    if not a or not b:
        return 'exact'
    if a == b:
        return 'exact'
    af, bf = a[0], b[0]
    if af[0] == bf[0] and (len(af) == 1 or len(bf) == 1 or af.startswith(bf) or bf.startswith(af)):
        return 'exact'
    return 'plausible'


def match_readings(owners, parties):
    best = None
    for o in owners:
        for p in parties:
            if o['first'] == p['first']:
                first = 'exact'
            elif (len(o['first']) == 1 and p['first'].startswith(o['first'])) or (
                    len(p['first']) == 1 and o['first'].startswith(p['first'])):
                first = 'plausible'
            elif o['first'].startswith(p['first']) or p['first'].startswith(o['first']):
                first = 'plausible'
            else:
                continue
            osn, psn = set(o['surnames']), set(p['surnames'])
            if not (osn & psn):
                continue
            sur = 'exact' if osn == psn else 'plausible'
            mid = _mid_rank(o['middle'], p['middle'])
            if first == 'exact' and sur == 'exact' and mid == 'exact':
                return 'exact'
            best = 'plausible'
    return best


def match_entity(a, b):
    if a and a == b:
        return 'exact'
    if not a or not b:
        return None
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if set(short) <= set(long_) and any(len(t) >= 4 for t in short):
        return 'plausible'
    return None


def owners_from(raw, order):
    """People and entities on one owner string. Joint owners split on &, AND, ; and /."""
    text = str(raw or '').strip()
    if not text:
        return []
    owners = []
    for chunk in re.split(r'\s*;\s*', text):
        prev = None
        for part in re.split(r'\s*(?:&|\bAND\b|/)\s*', chunk, flags=re.I):
            part = part.strip()
            if not part:
                continue
            if is_entity_text(part):
                core = entity_core(part)
                if core:
                    owners.append({'kind': 'entity', 'tokens': core, 'readings': []})
                prev = None
                continue
            readings = person_readings(part, order)
            if not readings:
                one = [t for t in tokens(part) if t not in GEN]
                if len(one) == 1 and len(one[0]) > 1 and prev and prev['kind'] == 'person':
                    readings = [{'first': one[0], 'surnames': list(r['surnames']), 'middle': []}
                                for r in prev['readings']]
            if not readings:
                continue
            person = {'kind': 'person', 'tokens': [], 'readings': readings}
            owners.append(person)
            prev = person
    return owners


def party_readings(party):
    party = _strip_caption(party)
    if ',' in party:
        return person_readings(party, 'last_first')
    return None


def match_owner_party(owner, party):
    party = _strip_caption(party)
    if owner['kind'] == 'entity':
        core = entity_core(party) or [t for t in tokens(party) if t not in GEN]
        return match_entity(owner['tokens'], core)
    comma = party_readings(party)
    if comma is not None:
        return match_readings(owner['readings'], comma)
    best = None
    for order in ('first_last', 'last_first'):
        got = match_readings(owner['readings'], person_readings(party, order))
        if got == 'exact':
            return 'exact'
        if got:
            best = 'plausible'
    return best


def match_owners(owners, parties):
    """'exact' | 'plausible' | None against any party string."""
    best = None
    for owner in owners:
        for party in parties or []:
            got = match_owner_party(owner, party)
            if got == 'exact':
                return 'exact'
            if got:
                best = 'plausible'
    return best


def query_for(owner):
    """One CourtListener `q` value. Empty when the name is too thin to search (fail closed)."""
    if owner['kind'] == 'entity':
        toks = [t for t in owner['tokens'] if len(t) > 1][:4]
    else:
        reading = max(owner['readings'], key=lambda r: (len(r['surnames']), len(r['first'])))
        toks = [t for t in list(reading['surnames']) + [reading['first']] if len(t) > 1][:4]
    if owner['kind'] == 'person' and len(toks) < 2:
        return ''
    if not toks:
        return ''
    return 'party:(' + ' AND '.join(toks) + ')'


def case_no_key(value):
    s = ' '.join(str(value or '').split()).upper()
    return re.sub(r'\s*-\s*', '-', s)


# --------------------------------------------------------------------------------------------------
# state files (DEALFLOW_DIR — never the repo)
# --------------------------------------------------------------------------------------------------
def state_dir():
    d = str(os.environ.get('DEALFLOW_DIR') or '').strip()
    if not d:
        import paths as P
        d = P.DEALFLOW_DIR
    os.makedirs(d, exist_ok=True)
    return d


def _path(name, env_key):
    override = str(os.environ.get(env_key) or '').strip()
    if override:
        parent = os.path.dirname(override)
        if parent:
            os.makedirs(parent, exist_ok=True)
        return override
    return os.path.join(state_dir(), name)


def cache_path():
    return _path(CACHE_NAME, 'DEALFLOW_BK_CACHE')


def filings_path():
    return _path(FILINGS_NAME, 'DEALFLOW_BK_FILINGS')


def overrides_path():
    return _path(OVERRIDES_NAME, 'DEALFLOW_BK_OVERRIDES')


def auto_overrides_path():
    """Beside bk_overrides.json (a test that moves that file moves this one too)."""
    if str(os.environ.get('DEALFLOW_BK_OVERRIDES_AUTO') or '').strip():
        return _path(AUTO_OVERRIDES_NAME, 'DEALFLOW_BK_OVERRIDES_AUTO')
    human = str(os.environ.get('DEALFLOW_BK_OVERRIDES') or '').strip()
    if human and os.path.dirname(human):
        return os.path.join(os.path.dirname(human), AUTO_OVERRIDES_NAME)
    return os.path.join(state_dir(), AUTO_OVERRIDES_NAME)


def debtor_addr_path():
    return _path(DEBTOR_ADDR_NAME, 'DEALFLOW_BK_DEBTOR_ADDR')


def status_path():
    return _path(STATUS_NAME, 'DEALFLOW_BK_STATUS')


def budget_path():
    return _path(BUDGET_NAME, 'DEALFLOW_BK_BUDGET')


def pull_state_path():
    return _path(PULL_STATE_NAME, 'DEALFLOW_BK_PULL_STATE')


def _load(path):
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return None, False
    except Exception:
        return None, True
    return data, True


def _dump(path, data):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write('\n')
    os.replace(tmp, path)


class OverrideSet(set):
    """Case numbers dropped for one lead. `auto` names the numbers only the evidence resolver
    dropped (bk_overrides_auto.json). Those stop dropping a row once it is an exact match;
    a number a person dropped in bk_overrides.json always drops."""

    def __init__(self, *args):
        super().__init__(*args)
        self.auto = set()


def _override_rows(data):
    """(lead, number) pairs from {lead: [cases]} or {clears: [{lead_id, case_number}]}."""
    if not isinstance(data, dict):
        return
    clears = data.get('clears')
    if isinstance(clears, list):
        for row in clears:
            if isinstance(row, dict):
                yield (row.get('lead_id') or row.get('lead') or row.get('case'),
                       row.get('case_number') or row.get('case') or row.get('no'))
    for k, v in data.items():
        if k == 'clears' or str(k).startswith('_'):
            continue
        if isinstance(v, list):
            for n in v:
                yield k, n
        elif isinstance(v, str):
            yield k, v


def load_overrides(include_auto=True):
    """{lead_key: OverrideSet(case_no_key)}. The human file (bk_overrides.json) first, then the
    resolver's bk_overrides_auto.json, which only adds numbers the human file does not name.
    An unreadable auto file adds nothing (the holds stay)."""
    out = {}

    def add(lead, number, auto):
        import stay_gate
        key = stay_gate.pacer_key(lead)
        no = case_no_key(number)
        if not (key and no):
            return
        drop = out.setdefault(key, OverrideSet())
        if no in drop:
            return
        drop.add(no)
        if auto:
            drop.auto.add(no)

    data, exists = _load(overrides_path())
    if exists and isinstance(data, dict):
        for lead, number in _override_rows(data):
            add(lead, number, False)
    if include_auto:
        data, exists = _load(auto_overrides_path())
        if exists and isinstance(data, dict) and isinstance(data.get('clears'), list):
            for row in data['clears']:
                if isinstance(row, dict) and row.get('reason') in AUTO_REASONS:
                    add(row.get('lead_id'), row.get('case_number'), True)
    return out


class Budget:
    def __init__(self, hits, now):
        now = float(now)
        self.hits = sorted(float(t) for t in hits if now - float(t) < WIN_DAY)
        self.now = now

    def counts(self, now=None):
        now = self.now if now is None else float(now)
        self.hits = [t for t in self.hits if now - t < WIN_DAY]
        return {
            'minute': sum(1 for t in self.hits if now - t < WIN_MINUTE),
            'hour': sum(1 for t in self.hits if now - t < WIN_HOUR),
            'day': len(self.hits),
        }

    def room(self, now=None, reserve=0):
        c = self.counts(now)
        if c['minute'] >= CAP_MINUTE or c['hour'] >= CAP_HOUR:
            return False
        return c['day'] + int(reserve) < CAP_DAY

    def record(self, now):
        now = float(now)
        self.hits.append(now)
        self.now = now


def load_budget(now):
    """A budget file that exists but cannot be parsed is a full day: fail closed, do not reset."""
    data, exists = _load(budget_path())
    if exists and not isinstance(data, dict):
        b = Budget([float(now)] * CAP_DAY, now)
        b.unreadable = True
        return b
    hits = []
    if isinstance(data, dict):
        hits = data.get('hits') or []
    if not isinstance(hits, list):
        # The file parsed but the hit list is garbage. Same fail-closed rule.
        b = Budget([float(now)] * CAP_DAY, now)
        b.unreadable = True
        return b
    b = Budget(hits, now)
    b.unreadable = False
    return b


def save_budget(budget):
    _dump(budget_path(), {'hits': [round(t, 3) for t in budget.hits]})


class Clock:
    """Wall time for request timestamps.

    A simulated clock (now= or wall=) advances when sleep() is called and when advance()
    is called for time spent waiting on HTTP. The real clock is time.time(), which already
    moves during urlopen, so a request is stamped when the response arrives rather than at
    the last sleep. Tests inject wall= or now=."""

    def __init__(self, now=None, sleeper=None, wall=None):
        self._sleeper = time.sleep if sleeper is None else sleeper
        self._real = wall is None and now is None
        if wall is not None:
            self._wall = wall
        elif now is not None:
            self._box = [float(now)]
            self._wall = lambda: self._box[0]
        else:
            self._wall = time.time
        self._extra = 0.0

    def time(self):
        if self._real:
            return float(self._wall())
        return float(self._wall()) + self._extra

    @property
    def now(self):
        return self.time()

    @now.setter
    def now(self, value):
        if self._real:
            return
        self._extra = float(value) - float(self._wall())

    def advance(self, seconds):
        """Count time that passed outside sleep, such as an HTTP round trip."""
        if self._real:
            return
        self._extra += float(seconds)

    def sleep(self, seconds):
        seconds = max(0.0, min(float(seconds), MAX_SLEEP))
        if seconds:
            self._sleeper(seconds)
        if not self._real:
            self._extra += seconds


def urllib_transport(url, headers, timeout=45):
    req = urllib.request.Request(url, headers=dict(headers or {}), method='GET')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(getattr(e, 'headers', {}) or {}), e.read() or b''


def _retry_after(headers):
    raw = ''
    if isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == 'retry-after':
                raw = str(v)
                break
    try:
        return max(0.0, min(float(raw), MAX_SLEEP))
    except (TypeError, ValueError):
        return 0.0


def _filed_years(env=None):
    env = os.environ if env is None else env
    raw = str((env or {}).get(ENV_FILED_YEARS) or '').strip()
    try:
        years = int(raw) if raw else DEFAULT_FILED_YEARS
    except ValueError:
        years = DEFAULT_FILED_YEARS
    if years < 1:
        years = DEFAULT_FILED_YEARS
    return years


def _years_ago(years, today=None):
    today = dt.date.today() if today is None else today
    try:
        return today.replace(year=today.year - int(years)).isoformat()
    except ValueError:
        return (today - dt.timedelta(days=365 * int(years))).isoformat()


def default_filed_after(env=None, today=None):
    """ISO date. Party search ignores dockets older than this. BK_FILED_AFTER_YEARS, default 10."""
    return _years_ago(_filed_years(env), today)


def narrow_filed_after(env=None, today=None):
    """A shorter window than default_filed_after. Half the configured years, at least 1.
    A finished search at this date cannot clear: older open cases would be invisible."""
    years = _filed_years(env)
    tight = max(1, years // 2)
    if tight >= years and years > 1:
        tight = years - 1
    return _years_ago(tight, today)


def narrow_bounds(env=None, today=None):
    """(courts, filed_after) for the second pass, or None when it would not be narrower.

    Same name tokens. Florida bankruptcy courts, and a shorter filed-after when the
    configured window is longer than a year. No city, ZIP, or quoted phrase."""
    courts = FL_BK_COURT_IDS
    filed = narrow_filed_after(env, today)
    eligible = default_filed_after(env, today)
    tighter_courts = set(courts) < set(BK_COURT_IDS)
    tighter_date = filed > eligible
    if not tighter_courts and not tighter_date:
        return None
    return courts, filed


def scope_can_clear(courts, filed_after, env=None, today=None):
    """True when a finished search of this scope covered every court and year the lead
    is eligible for. A Florida-only search or a shorter window can hold. It cannot clear."""
    if set(BK_COURT_IDS) - set(courts or ()):
        return False
    return str(filed_after or '9999') <= default_filed_after(env, today)


def narrow_page_cap(cap):
    return max(int(cap), NARROW_PAGE_CAP)


def cl_clear_allowed(env=None):
    """True only when the owner has decided a CourtListener clear may release a lead.
    2026-12-06: Alejandro decided yes. It is switched on where the board is built (the user env var
    and refresh-dealflow.bat set DEALFLOW_BK_ALLOW_CL_CLEAR=1); the code default stays off so a
    stray process or a test without the switch keeps the stricter rule."""
    env = os.environ if env is None else env
    return str((env or {}).get(ENV_ALLOW_CL_CLEAR) or '').strip() == '1'


WAIVER_NAME = 'bk_waiver.json'   # tracked, beside this file: {"unchecked_contact": true, "approved": ...}


def unchecked_allowed(env=None, here=None):
    """True when the owner released unchecked leads: DEALFLOW_BK_ALLOW_UNCHECKED=1 in the
    environment, or the tracked bk_waiver.json beside this file says unchecked_contact true.
    The file exists because the laptop's scheduled tasks do not see a new user env var until
    Alejandro signs out and in, and the attorney's approval is dated: the file carries the date
    and the screenshot names, so git history shows when the release began. Anything but a
    literal true is not a release. DEALFLOW_BK_ALLOW_UNCHECKED=0 turns it off whatever the file says."""
    env = os.environ if env is None else env
    v = str((env or {}).get(ENV_ALLOW_UNCHECKED) or '').strip()
    if v == '1':
        return True
    if v == '0':
        return False
    try:
        path = os.path.join(here or os.path.dirname(os.path.abspath(__file__)), WAIVER_NAME)
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        return isinstance(data, dict) and data.get('unchecked_contact') is True
    except Exception:
        return False


def _pacer_flagged(key, now=None):
    """True when PACER evidence, or the never-contact list, says this lead is NOT "unchecked":
    a never-contact case, a PACER per-lead entry whose verdict is stay_active, a production
    new-filer hit that blocks, or a PACER cache / hit index that cannot be read (fail closed).
    A missing PACER file is not a flag: nobody has looked, which is what the waiver covers.
    The send gate already reads these before _merge_bk; the dial queue and the board bake
    did not, so the waiver reads them itself (review of #234, 2026-10-14)."""
    try:
        import stay_gate
        if stay_gate.never_contact(key):
            return True
        root = PACER_ROOT or os.path.dirname(os.path.abspath(stay_gate.__file__))
        idx, err, exists = stay_gate._load_pacer(os.path.join(root, stay_gate.PACER_NAME))
        if err:
            return True
        ent = idx[0].get(key) if (exists and idx) else None
        if ent is not None and stay_gate.pacer_verdict(ent, now)[0] == stay_gate.STAY_ACTIVE:
            return True
        hidx, herr, hexists = stay_gate._load_hits(os.path.join(root, stay_gate.HITS_NAME))
        if herr:
            return True
        hit = hidx[0].get(key) if (hexists and hidx) else None
        return bool(hit is not None and stay_gate.hit_blocks(hit, ent, now))
    except Exception:
        return True


def _unchecked_release(key, op, now=None):
    """The release opinion for a Broward / Palm Beach lead nobody has checked, when the owner
    set DEALFLOW_BK_ALLOW_UNCHECKED=1; None otherwise.

    Takes the same shape of evidence _pacer_release takes and refuses the same things: an open
    exact match (stay_active) and a plausible match (blocks, no further search wanted) are never
    released here. What it does release is every opinion that says the check is missing: no entry
    (op None), not run / errored / stale (bk_need), and clear_unconfirmed. A Miami-Dade stem is
    never this function's to decide. The result says why on every row (UNCHECKED_WHY)."""
    if not unchecked_allowed():
        return None
    try:
        import stay_gate
        if stay_gate.case_stem(key) or not stay_gate.pacer_key(key):
            return None
    except Exception:
        return None
    if _pacer_flagged(key, now):
        return None
    if op:
        code = op.get('code')
        if code == 'stay_active':
            return None
        if op.get('blocks') and not op.get('bk_need') and code != VERDICT_CLEAR_UNCONFIRMED:
            return None
    return {'blocks': False, 'ok': True, 'code': UNCHECKED_CODE, 'bk_need': False, 'bd': '',
            'why': UNCHECKED_WHY, 'src': 'owner_waiver'}


PACER_ROOT = None   # folder holding pacer_stay_cache.json; None = beside stay_gate.py (tests override)


def pacer_confirmed(key, now=None):
    """True only when PACER itself says this lead is clear: a fresh production per-lead
    'clear' in pacer_stay_cache.json (stay_gate.pacer_verdict) and no blocking new-filer hit.

    This is the confirmed clear Broward and Palm Beach have been waiting on. A missing,
    unreadable, stale, QA, 'unverifiable' or 'active' entry is False, and so is any error:
    the lead stays held. It never overrides a CourtListener hold; callers only ask it about
    leads CourtListener did not flag. The files live beside sale_history_cache.json, where
    pacer_stay.py writes them and stay_gate.check() reads them."""
    try:
        import stay_gate
        if stay_gate.never_contact(key):
            return False                               # contacted during a bankruptcy: never released
        root = PACER_ROOT or os.path.dirname(os.path.abspath(stay_gate.__file__))
        idx, err, exists = stay_gate._load_pacer(os.path.join(root, stay_gate.PACER_NAME))
        if not exists or err or not idx:
            return False
        ent = idx[0].get(key)
        if stay_gate.pacer_verdict(ent, now)[0] != stay_gate.CLEAR:
            return False
        hidx, herr, hexists = stay_gate._load_hits(os.path.join(root, stay_gate.HITS_NAME))
        if herr:
            return False
        hit = hidx[0].get(key) if (hexists and hidx) else None
        if hit is not None and stay_gate.hit_blocks(hit, ent, now):
            return False
        return True
    except Exception:
        return False


def max_runtime_s(env=None):
    env = os.environ if env is None else env
    raw = str(env.get(ENV_MAX_RUNTIME) or '').strip()
    try:
        v = float(raw) if raw else DEFAULT_MAX_RUNTIME
    except ValueError:
        return DEFAULT_MAX_RUNTIME
    return v if v > 0 else DEFAULT_MAX_RUNTIME


def _slot_wait(budget, now, reserve=0):
    """Seconds until a minute/hour slot frees. None when the day cap (plus reserve) is spent."""
    c = budget.counts(now)
    if c['day'] + int(reserve) >= CAP_DAY:
        return None
    wait = 0.0
    if c['minute'] >= CAP_MINUTE:
        oldest = min(t for t in budget.hits if now - t < WIN_MINUTE)
        wait = max(wait, WIN_MINUTE - (now - oldest) + 0.05)
    if c['hour'] >= CAP_HOUR:
        oldest = min(t for t in budget.hits if now - t < WIN_HOUR)
        wait = max(wait, WIN_HOUR - (now - oldest) + 0.05)
    return wait


def wait_for_slot(budget, clock, reserve=0, max_wait=None, deadline=None):
    """Block until minute and hour room exists.

    The day cap raises BudgetExhausted and is not waited out. max_wait caps how long a
    caller (the send bridge) is willing to sleep; a longer wait raises BudgetExhausted
    without sleeping it. deadline is the nightly runtime limit."""
    if getattr(budget, 'unreadable', False):
        raise BudgetExhausted('CourtListener rate budget file is unreadable — lead stays held')
    slept = 0.0
    while True:
        now = clock.time()
        if deadline is not None and now >= float(deadline):
            raise TimeBudget('CourtListener nightly run hit its time limit')
        wait = _slot_wait(budget, now, reserve=reserve)
        if wait is None:
            raise BudgetExhausted('CourtListener daily rate budget exhausted — lead stays held')
        if wait <= 0:
            return
        if deadline is not None and now + wait > float(deadline):
            raise TimeBudget('CourtListener nightly run hit its time limit')
        if max_wait is not None and slept + wait > float(max_wait) + 1e-9:
            raise BudgetExhausted('CourtListener rate budget is tight — lead stays held')
        before = clock.time()
        clock.sleep(wait)
        slept += clock.time() - before


def _with_counts(exc, status, attempts):
    try:
        exc.http_status = int(status)
    except (TypeError, ValueError):
        exc.http_status = 0
    exc.attempts = int(attempts)
    return exc


def http_get(url, provider, transport, budget, clock, reserve=0, max_wait=None, deadline=None):
    """(status, payload_dict). Records every attempt. Raises BudgetExhausted, RateLimited, or TimeBudget.
    The token is not included in any exception text. A full minute or hour window waits.
    max_wait bounds every sleep in this call, including 429 backoff. A longer wait raises
    instead of sleeping it."""
    headers = provider.auth_headers()
    token = ''
    auth = headers.get('Authorization') or ''
    if auth.lower().startswith('token '):
        token = auth.split(' ', 1)[1]
    attempt = 0
    slept = 0.0
    while True:
        remaining = None if max_wait is None else max(0.0, float(max_wait) - slept)
        before = clock.time()
        wait_for_slot(budget, clock, reserve=reserve, max_wait=remaining, deadline=deadline)
        slept += clock.time() - before
        try:
            status, hdrs, body = transport(url, headers)
        except (OSError, http.client.HTTPException) as e:
            # Count it: the request may have reached CourtListener before the connection died.
            # The exception text is not kept -- only its class, which carries no name or token.
            budget.record(clock.time())
            if not getattr(budget, 'unreadable', False):
                save_budget(budget)
            raise _with_counts(NetworkError('CourtListener network error (%s)' % type(e).__name__),
                               0, attempt + 1)
        budget.record(clock.time())
        if not getattr(budget, 'unreadable', False):
            save_budget(budget)
        if status == 429 and attempt < RETRY_429:
            wait = _retry_after(hdrs) or RETRY_SLEEP[min(attempt, len(RETRY_SLEEP) - 1)]
            attempt += 1
            if deadline is not None and clock.time() + wait > float(deadline):
                raise TimeBudget('CourtListener nightly run hit its time limit')
            if max_wait is not None and slept + wait > float(max_wait) + 1e-9:
                raise _with_counts(RateLimited(
                    'CourtListener returned 429 until the retry budget was spent — lead stays held'),
                    429, attempt)
            before = clock.time()
            clock.sleep(wait)
            slept += clock.time() - before
            continue
        if status == 429:
            raise _with_counts(RateLimited(
                'CourtListener returned 429 until the retry budget was spent — lead stays held'),
                429, attempt + 1)
        if status != 200:
            # Touch the body only to redact a token if the server echoed one. The text is not logged.
            raw = body.decode('utf-8', 'replace') if isinstance(body, (bytes, bytearray)) else body
            scrub(raw, token)
            raise _with_counts(ProviderError('CourtListener HTTP %s' % status), status, attempt + 1)
        try:
            payload = json.loads(body.decode('utf-8') if isinstance(body, (bytes, bytearray)) else body)
        except Exception:
            raise _with_counts(ProviderError('CourtListener response was not JSON'), status, attempt + 1)
        return status, payload


def paginate(url, provider, transport, budget, clock, page_cap, reserve=0, on_page=None,
             max_wait=None, deadline=None):
    """(rows, truncated). on_page(page_rows, next_url) runs after each page so a cursor can be saved."""
    rows = []
    seen = 0
    truncated = False
    while url and seen < page_cap:
        if not _same_host(url) and seen:
            break
        _status, payload = http_get(url, provider, transport, budget, clock, reserve=reserve,
                                    max_wait=max_wait, deadline=deadline)
        page = provider.parse_search(payload)
        rows.extend(page['results'])
        seen += 1
        nxt = page.get('next') or ''
        if on_page:
            on_page(page['results'], nxt)
        url = nxt
        if url and seen >= page_cap:
            truncated = True
            url = ''
    if url:
        truncated = True
    return rows, truncated


# --------------------------------------------------------------------------------------------------
# verdicts
# --------------------------------------------------------------------------------------------------
def max_age_days():
    raw = str(os.environ.get(ENV_MAX_AGE) or '').strip()
    try:
        v = float(raw) if raw else RECHECK_DAYS
    except ValueError:
        return 0.0
    return v if v > 0 else 0.0


def _public_case(row, match):
    return {
        'no': str(row.get('no') or '')[:40],
        'court': str(row.get('court_id') or row.get('court') or '')[:12],
        'open': bool(row.get('open')),
        'match': match if match in ('exact', 'plausible') else '',
        'filed': str(row.get('filed') or '')[:10],
    }


def merge_cases(old, new):
    """Keep prior open matches unless a newer row shows that case number closed.
    A plausible match is never dropped just because a later search did not repeat it."""
    by = {}
    for c in old or []:
        if isinstance(c, dict) and case_no_key(c.get('no')):
            by[case_no_key(c.get('no'))] = dict(c)
    for c in new or []:
        if not isinstance(c, dict):
            continue
        k = case_no_key(c.get('no'))
        if not k:
            continue
        if not c.get('open'):
            by.pop(k, None)
            continue
        prev = by.get(k)
        row = dict(c)
        if prev and prev.get('match') == 'exact':
            row['match'] = 'exact'
        by[k] = row
    return list(by.values())


def _place_evidence(hit, county, place):
    """True when the hit text carries this lead's county or place. Name-only is not evidence."""
    parts = [str(p) for p in (hit.get('parties') or [])]
    for k in ('address', 'addresses', 'county', 'city', 'zip'):
        v = hit.get(k)
        if v:
            parts.append(str(v))
    blob = ' '.join(parts).upper()
    raw_county = ' '.join(str(county or '').upper().split())
    if raw_county and len(raw_county) >= 4 and raw_county in blob:
        return True
    token = str(place or '').upper().strip()
    if token and len(token) >= 4 and token in blob:
        return True
    return False


def cases_from_hits(owners, hits, county='', place=''):
    """Normalized public cases (no party names) for bankruptcy hits that name an owner.

    An exact match outside flsb/flmb/flnb with no address or county evidence is stored as
    plausible, so it is a possible hold and not a hard hold. Florida exact matches stay exact."""
    fl = set(FL_BK_COURT_IDS)
    found = []
    for hit in hits or []:
        if not is_bk_court(hit.get('court_id'), hit.get('court')):
            continue
        level = match_owners(owners, hit.get('parties') or [])
        if not level:
            continue
        court_id = str(hit.get('court_id') or '').lower()
        if level == 'exact' and court_id not in fl and not _place_evidence(hit, county, place):
            level = 'plausible'
        if not hit.get('open'):
            row = _public_case(hit, level)
            row['open'] = False
            row['match'] = level
            found.append(row)
            continue
        found.append(_public_case(hit, level))
    return found


def verdict_of(cases, searched, ok_check, err_why=''):
    exact = [c for c in cases if c.get('open') and c.get('match') == 'exact' and c.get('no')]
    plaus = [c for c in cases if c.get('open') and c.get('match') == 'plausible' and c.get('no')]
    if exact:
        nos = ', '.join(c['no'] for c in exact[:3])
        return 'active', 'open federal bankruptcy %s (exact match)' % nos
    if plaus:
        nos = ', '.join(c['no'] for c in plaus[:3])
        return 'possible', 'possible bankruptcy: %s' % nos
    if searched and ok_check and not err_why:
        return 'clear', 'no open federal bankruptcy matched this owner'
    return 'unavailable', err_why or 'federal bankruptcy check has not run for this lead'


def apply_override(cases, lead_key, overrides):
    drop = overrides.get(lead_key) or set()
    if not drop:
        return list(cases or [])
    auto = getattr(drop, 'auto', ())
    out = []
    for c in cases or []:
        no = case_no_key(c.get('no'))
        if no in drop and not (no in auto and c.get('match') == 'exact'):
            continue
        out.append(c)
    return out


def entry_opinion(key, ent, overrides, now):
    """What the stay gate should do with one cache entry. None when there is no entry."""
    if not isinstance(ent, dict):
        return None
    cases = apply_override(ent.get('cases') or [], key, overrides)
    had_cases = bool(ent.get('cases'))
    overridden_all = had_cases and not cases and bool(overrides.get(key))
    verdict, why = verdict_of(cases, bool(ent.get('searched')), bool(ent.get('ok_check')),
                              '' if overridden_all else str(ent.get('err') or ''))
    if overridden_all and verdict == 'unavailable' and not ent.get('err'):
        # The only matches were the false positive this lead's override names.
        if ent.get('searched') or ent.get('verdict') in ('active', 'possible'):
            verdict, why = 'clear', 'no open federal bankruptcy matched this owner'
    age = None
    try:
        age = (float(now) - float(ent.get('t') or 0)) / 86400.0
    except (TypeError, ValueError):
        age = None
    limit = max_age_days()
    bd = ''
    opens = [c for c in cases if c.get('open') and c.get('filed')]
    if opens:
        bd = max(str(c.get('filed') or '') for c in opens)
    if verdict == 'active':
        return {'blocks': True, 'ok': False, 'code': 'stay_active', 'why': why,
                'bk_need': False, 'bd': bd, 'src': 'courtlistener'}
    if verdict == 'possible':
        return {'blocks': True, 'ok': False, 'code': 'stay_unverified', 'why': why,
                'bk_need': False, 'bd': bd, 'src': 'courtlistener'}
    if verdict == 'clear':
        # A missed docket-date cross-check is not a hold. The Miami stay gate already
        # holds an active stay, and a lifted or closed one must stay clear unless an
        # open match was stored in `cases` (that recomputes as active above).
        fresh = age is not None and limit > 0 and -1 <= age <= limit
        if not fresh:
            return {'blocks': False, 'ok': False, 'code': 'stay_unverified', 'bk_need': True, 'bd': '',
                    'why': 'federal bankruptcy check is older than %g days — re-check before contact' % (limit or 0),
                    'src': 'courtlistener'}
        try:
            import stay_gate
            stem = bool(stay_gate.case_stem(key))
        except Exception:
            stem = False
        if not stem and not cl_clear_allowed() and not pacer_confirmed(key, now):
            # A CourtListener clear alone does not release Broward or Palm Beach. A fresh
            # PACER per-lead clear does (pacer_confirmed).
            return {'blocks': True, 'ok': False, 'code': VERDICT_CLEAR_UNCONFIRMED,
                    'why': CLEAR_UNCONFIRMED_WHY, 'bk_need': False, 'bd': '', 'src': 'courtlistener'}
        return {'blocks': False, 'ok': True, 'code': 'clear', 'why': why,
                'bk_need': False, 'bd': '', 'src': 'courtlistener'}
    return {'blocks': True, 'ok': False, 'code': 'stay_unverified', 'why': why,
            'bk_need': True, 'bd': '', 'src': 'courtlistener'}


def gate_opinion(case, now=None):
    """stay_gate's view of this case. None when no CourtListener cache exists yet
    (the PACER path is unchanged). Never raises."""
    try:
        import stay_gate
        key = stay_gate.pacer_key(case)
    except Exception:
        return None
    if not key:
        return None
    data, exists = _load(cache_path())
    now = time.time() if now is None else now
    if not exists:
        # No cache yet: the PACER path decides, unless the owner released unchecked leads.
        return _unchecked_release(key, None, now)
    if not isinstance(data, dict):
        return {'blocks': True, 'ok': False, 'code': 'stay_unverified', 'bk_need': True, 'bd': '',
                'why': 'federal bankruptcy cache is unreadable — lead stays held',
                'src': 'courtlistener'}
    ent = data.get(key)
    if not isinstance(ent, dict):
        return _unchecked_release(key, None, now) or {
            'blocks': False, 'ok': False, 'code': '', 'why': '', 'bk_need': True, 'bd': '',
            'src': 'courtlistener'}
    op = entry_opinion(key, ent, load_overrides(), now)
    # Release direction only: a Broward / Palm Beach lead CourtListener could not confirm is
    # cleared when PACER has a fresh clear, or when the owner released unchecked leads
    # (_unchecked_release refuses an open or possible match). Everything else is returned as before.
    if op and not op.get('ok') and not stay_gate.case_stem(key):
        op = _pacer_release(key, op, now) or _unchecked_release(key, op, now) or op
    return op


def contact_blocked_reason(case, here=None):
    """(held, why) using the same stay_gate verdict the send bridge uses."""
    try:
        import stay_gate
        root = here or os.path.dirname(os.path.abspath(stay_gate.__file__))
        v = stay_gate.check(case, os.path.join(root, 'sale_history_cache.json'))
    except Exception:
        return True, 'federal bankruptcy check unavailable — lead stays held'
    if v.get('ok'):
        return False, ''
    return True, v.get('why') or 'federal bankruptcy check has not run for this lead'


def _pacer_release(key, op, now):
    """The clear opinion for a Broward / Palm Beach lead when PACER has a fresh clear and
    CourtListener found nothing against the owner; None otherwise.

    CourtListener evidence always wins: an open exact match (stay_active), a plausible match
    (possible: blocks with no further search wanted), and an unreadable cache all return None.
    Only a CourtListener result that failed to CONFIRM a clear (clear_unconfirmed, stale, not
    run, truncated, errored) can be completed by PACER's national per-lead search."""
    if op:
        code = op.get('code')
        if code == 'stay_active':
            return None
        if op.get('blocks') and not op.get('bk_need') and code != VERDICT_CLEAR_UNCONFIRMED:
            return None
    if not pacer_confirmed(key, now):
        return None
    return {'blocks': False, 'ok': True, 'code': 'clear', 'bk_need': False, 'bd': '',
            'why': 'no open federal bankruptcy for the owner in PACER', 'src': 'pacer_pcl'}


def _non_stem_opinion(key, op, now):
    """A Broward / Palm Beach lead CourtListener did not clear: held unless _pacer_release."""
    rel = _pacer_release(key, op, now) or _unchecked_release(key, op, now)
    if rel:
        return rel
    op = dict(op)
    op['blocks'] = True
    if not op.get('why'):
        op['why'] = 'federal bankruptcy check has not run for this lead'
    return op


class HoldIndex:
    """One read of the CourtListener cache, reused for every row of a dial queue."""

    def __init__(self, data, exists, overrides, now):
        self.unreadable = bool(exists and not isinstance(data, dict))
        self.cache = data if isinstance(data, dict) else {}
        self.exists = bool(exists and isinstance(data, dict))
        self.overrides = overrides or {}
        self.now = now
        self._memo = {}

    def hold(self, case):
        """(held, why). Miami is held only when CourtListener flagged it, or when the cache
        file exists but cannot be read (it may be the one flagging it). A keyable non-stem
        lead is held once a cache file exists and it has no fresh clear.
        No cache file yet: not a hold (the board bake still stamps saleBkAct)."""
        key = str(case or '')
        if key in self._memo:
            return self._memo[key]
        try:
            import stay_gate
        except Exception:
            out = (True, 'federal bankruptcy check unavailable — lead stays held')
            self._memo[key] = out
            return out
        pk = stay_gate.pacer_key(case)
        if not pk:
            out = (False, '')
        elif self.unreadable:
            out = (True, 'federal bankruptcy cache is unreadable — lead stays held')
        elif not self.exists and not self.unreadable:
            out = (False, '')
        else:
            ent = self.cache.get(pk)
            if isinstance(ent, dict):
                op = entry_opinion(pk, ent, self.overrides, self.now)
                if op and not stay_gate.case_stem(pk) and not op.get('ok'):
                    op = _non_stem_opinion(pk, op, self.now)
                if op and op.get('blocks'):
                    out = (True, op.get('why') or 'federal bankruptcy check has not run for this lead')
                else:
                    out = (False, '')
            elif (not stay_gate.case_stem(pk) and not pacer_confirmed(pk, self.now)
                  and not _unchecked_release(pk, None, self.now)):
                out = (True, 'federal bankruptcy check has not run for this lead')
            else:
                out = (False, '')
        out = _apply_clerk_hold(case, out, self.now)
        self._memo[key] = out
        return out


_HOLD_MEMO = None  # (signature, HoldIndex) so a planner loop does not re-read the file


def _cache_sig():
    path = cache_path()
    try:
        st = os.stat(path)
        base = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        base = (path, None, None)
    for extra_path in (overrides_path(), auto_overrides_path()):
        try:
            st = os.stat(extra_path)
            base = base + (st.st_mtime_ns, st.st_size)
        except OSError:
            base = base + (None, None)
    extra = None
    if str(os.environ.get('DEALFLOW_CLERK_BK') or '').strip() == '1':
        try:
            import clerk_bk
            extra = (clerk_bk.cache_sig(), clerk_bk.county_sig())
        except Exception:
            extra = ('clerk-unreadable',)
    return (base, extra)


def _apply_clerk_hold(case, out, now=None):
    """(held, why). With DEALFLOW_CLERK_BK off this is `out` unchanged. An active clerk stay
    replaces a weaker answer. Any other clerk hold replaces a clear only, including a lead
    recorded as Broward or Palm Beach whose number is not a clerk-readable civil case. A
    throw while the flag is on holds. `now` is the HoldIndex clock."""
    held, why = out
    if str(os.environ.get('DEALFLOW_CLERK_BK') or '').strip() != '1':
        return out
    try:
        import clerk_bk
        op = clerk_bk.gate_opinion(case, now)
    except Exception:
        return True, 'clerk docket check failed. Lead stays held.'
    if not isinstance(op, dict) or not op.get('blocks'):
        return out
    if op.get('code') == 'stay_active' or not held:
        return True, (op.get('why') or why)
    return out


def federal_hold_index(now=None):
    """Load the CourtListener cache once. call_rows keeps the returned index for the whole call."""
    global _HOLD_MEMO
    sig = _cache_sig()
    now = time.time() if now is None else now
    if _HOLD_MEMO and _HOLD_MEMO[0] == sig:
        _HOLD_MEMO[1].now = now
        return _HOLD_MEMO[1]
    data, exists = _load(cache_path())
    overrides = load_overrides() if exists else {}
    idx = HoldIndex(data, exists, overrides, now)
    _HOLD_MEMO = (sig, idx)
    return idx


def federal_hold(case, here=None, index=None):
    """(held, why) for Call Mode and the knock planner.

    Miami-Dade leads that are not docket-clear (stay_unverified lis pendens included) stay
    callable unless this cache flags them or PACER data shows an open bankruptcy on the number. A Broward or Palm Beach lead is dropped once the
    cache file exists and the lead has no fresh clear. With DEALFLOW_CLERK_BK=1, a lead
    recorded as Broward or Palm Beach is also dropped unless it is a Broward civil number
    with a fresh full clerk read of no active stay, and an unreadable lead list drops every
    case that has no Miami-Dade stem. `here` is accepted so older callers
    keep working; the cache does not live beside the sale-history file. Pass `index` from
    federal_hold_index() so a queue does not re-read the file per row."""
    nc = _never_contact_hold(case)
    if nc:
        return nc
    ps = _pacer_stem_hold(case, here)
    if ps:
        return ps
    if index is None:
        index = federal_hold_index()
    return index.hold(case)


def _pacer_stem_hold(case, here=None):
    """(True, why) when PACER data shows an open bankruptcy on a Miami-Dade case number, else None.

    stay_gate.check already refuses these at the send bridge (src pacer_pcl / pacer_newfilers),
    but send_hold, federal_hold and flags_for_cases hold a Miami-stem case only on a CourtListener
    verdict, so letters, Call Mode, the knock planner and the board flags did not see a PACER
    active entry or a production new-filer hit on a Miami number. This only adds holds: a missing
    or unreadable PACER file adds none (the same additive rule stay_gate uses on a stem), and a
    check that throws holds."""
    try:
        import stay_gate
        stem = stay_gate.case_stem(case)
        if not stem:
            return None
        root = here or PACER_ROOT or os.path.dirname(os.path.abspath(stay_gate.__file__))
        cache = os.path.join(root, 'sale_history_cache.json')
        ppath, hpath = stay_gate._pacer_path(cache), stay_gate._hits_path(cache)
        fed = stay_gate._pacer_active_on_stem(stem, ppath)
        if fed:
            return True, (stay_gate.pacer_verdict(fed[1])[1]
                          + ' (the state docket does not show it yet)')[:300]
        nf = stay_gate._hit_on_stem(stem, hpath, ppath)
        if nf:
            return True, (stay_gate._hit_why(nf[1]) + ' (the state docket does not show it yet)')[:300]
    except Exception as e:
        return True, 'PACER stay check failed (%s) -- lead stays held' % str(e)[:80]
    return None


def _never_contact_hold(case):
    """(True, why) for a case on stay_gate.NEVER_CONTACT, or when that list cannot be read;
    None otherwise. Every contact path holds these, whatever a docket or federal check says."""
    try:
        import stay_gate
        held = stay_gate.never_contact(case)
    except Exception as e:
        return True, 'never-contact list unreadable (%s) -- lead stays held' % str(e)[:80]
    if held:
        return True, 'contacted during its bankruptcy -- never contacted again'
    return None


def send_hold(case, here=None):
    """(held, why) for stamping saleBkAct and for the letter queue.

    Stricter than federal_hold: a keyable non-stem lead is held even before the cache file
    exists, because email and letters are sends. Miami is held only when CourtListener
    blocks or PACER data shows an open bankruptcy on the number (_pacer_stem_hold). A missing
    docket clear is not, by itself, a federal hold."""
    nc = _never_contact_hold(case)
    if nc:
        return nc
    ps = _pacer_stem_hold(case, here)
    if ps:
        return ps
    try:
        import stay_gate
    except Exception:
        return True, 'federal bankruptcy check unavailable — lead stays held'
    if not stay_gate.pacer_key(case):
        return False, ''
    try:
        root = here or os.path.dirname(os.path.abspath(stay_gate.__file__))
        v = stay_gate.check(case, os.path.join(root, 'sale_history_cache.json'))
    except Exception:
        if stay_gate.case_stem(case):
            return False, ''
        return True, 'federal bankruptcy check unavailable — lead stays held'
    if v.get('ok'):
        return False, ''
    if v.get('src') == 'courtlistener' or not stay_gate.case_stem(case):
        return True, v.get('why') or 'federal bankruptcy check has not run for this lead'
    return False, ''


FLAGS_DEGRADED = ''   # why the last flags_for_cases() fell back to holding; '' when it ran clean
HOLD_UNAVAILABLE = 'federal bankruptcy check unavailable on this build. Lead stays held.'
HOLD_ERRORED = 'federal bankruptcy check failed for this lead. Lead stays held.'


def hold_every_case(cases, why=HOLD_UNAVAILABLE):
    """Every case held, keyed strip+upper: the key the board bake tries first, so the holds
    land even when stay_gate cannot be imported to build a pacer_key."""
    out = {}
    for raw in cases or []:
        key = str(raw or '').strip().upper()
        if key:
            out[key] = {'hold': True, 'why': why[:180], 'hard': False}
    return out


RELEASE_PAGE_HOURS = 48     # a page built from a release goes stale after this: a hold that lands
                            # after the build (new filing, never-contact, an expired clear) reaches a
                            # page only on its next build, and the board rebuilds nightly


def release_until(key, now=None):
    """Epoch seconds until which a page built now may treat this Broward / Palm Beach lead as
    released; None for a Miami-Dade stem (the docket gate, not this, decides those). The earlier
    of: the PACER clear's own expiry (stay_gate max age), and now + RELEASE_PAGE_HOURS. Any doubt
    gives the RELEASE_PAGE_HOURS bound. The board and Call Mode re-hold the lead once it passes,
    so a page left open (or a copy cached on a phone) cannot keep a release past its evidence."""
    import stay_gate
    now = time.time() if now is None else now
    if stay_gate.case_stem(key):
        return None
    until = now + RELEASE_PAGE_HOURS * 3600.0
    try:
        root = PACER_ROOT or os.path.dirname(os.path.abspath(stay_gate.__file__))
        idx, err, exists = stay_gate._load_pacer(os.path.join(root, stay_gate.PACER_NAME))
        ent = idx[0].get(key) if (exists and not err and idx) else None
        if ent is not None and stay_gate.pacer_verdict(ent, now)[0] == stay_gate.CLEAR:
            age = stay_gate._pacer_age_days(ent, now)
            if age is not None:
                until = min(until, now + (stay_gate.pacer_max_age_days() - age) * 86400.0)
    except Exception:
        pass
    return int(until)


def flags_for_cases(cases, now=None):
    """{pacer_key: {hold, why, hard}} for the board bake. Counts and case numbers only.

    With DEALFLOW_CLERK_BK=1, a lead recorded as Broward or Palm Beach is a hold unless it
    is a Broward civil number with a fresh full clerk read of no active stay. An unreadable
    lead list holds every case that has no Miami-Dade stem.

    Fails CLOSED (2026-09-29). It used to return {} when stay_gate would not import, and any
    one case that raised took the whole call down to the bake's `except`, which also held
    nothing: every Broward and Palm Beach lead reached texting and the Morning Worker with no
    saleBkAct. Now: stay_gate missing or the cache unloadable -> every case held. One case
    raising -> that case held, the rest still judged, and the clerk check still runs for it.
    An unreadable cache holds every keyed case, Miami included, with no PACER release: the
    file that would say a Miami lead has an open federal case cannot be read, and the send
    gate (gate_opinion) and HoldIndex.hold hold on the same state. FLAGS_DEGRADED says which
    of these happened, for the bake log and the census."""
    global FLAGS_DEGRADED
    FLAGS_DEGRADED = ''
    cases = list(cases or [])
    try:
        import stay_gate
    except Exception as e:
        FLAGS_DEGRADED = 'stay_gate unavailable (%s)' % type(e).__name__
        return hold_every_case(cases)
    now = time.time() if now is None else now
    try:
        data, exists = _load(cache_path())
        unreadable = bool(exists and not isinstance(data, dict))
        if unreadable:
            data = {}
        overrides = load_overrides() if exists else {}
    except Exception as e:
        FLAGS_DEGRADED = 'cache load failed (%s)' % type(e).__name__
        return hold_every_case(cases)
    try:
        nc_stems = stay_gate.never_contact_stems()     # read once, not once per case
    except Exception:
        nc_stems = None
    out = {}
    errored = 0
    for raw in cases:
        try:
            key = stay_gate.pacer_key(raw)
        except Exception:
            errored += 1
            k = str(raw or '').strip().upper()
            if k:
                out[k] = {'hold': True, 'why': HOLD_ERRORED, 'hard': False}
            continue
        if not key:
            continue
        try:
            ent = data.get(key) if isinstance(data, dict) else None
            if unreadable:
                op = {'blocks': True, 'code': 'stay_unverified',
                      'why': 'federal bankruptcy cache is unreadable. Lead stays held.'}
            elif isinstance(ent, dict):
                op = entry_opinion(key, ent, overrides, now)
                # A stale clear is not a pass. Broward and Palm Beach stay held until a fresh
                # search says no open match. Miami-Dade is not held for a stale or missing check.
                if op and not stay_gate.case_stem(key) and not op.get('ok'):
                    op = _non_stem_opinion(key, op, now)
            elif not stay_gate.case_stem(key) and not pacer_confirmed(key, now):
                op = _unchecked_release(key, None, now) or {
                    'blocks': True, 'code': 'stay_unverified',
                    'why': 'federal bankruptcy check has not run for this lead'}
            else:
                op = None
            if op and op.get('blocks'):
                out[key] = {'hold': True, 'why': str(op.get('why') or '')[:180],
                            'hard': op.get('code') == 'stay_active'}
            elif op and op.get('code') == UNCHECKED_CODE:
                # Released only because the owner waived the check: the bake stamps bkAsk so the
                # card and the scripts say "ask first". Not a hold.
                out[key] = {'hold': False, 'ask': True, 'why': str(op.get('why') or '')[:180], 'hard': False}
            ps = _pacer_stem_hold(key)
            if ps:
                hard = not str(ps[1]).startswith('PACER stay check failed')
                if hard or key not in out:                # never soften a hard hold already on the case
                    out[key] = {'hold': True, 'why': str(ps[1])[:180], 'hard': hard}
        except Exception:
            errored += 1
            if key not in out:
                out[key] = {'hold': True, 'why': HOLD_ERRORED, 'hard': False}
        try:
            import clerk_bk
            cop = clerk_bk.gate_opinion(key, now)
        except Exception:
            cop = ({'blocks': True, 'code': 'stay_unverified',
                    'why': 'clerk docket check failed. Lead stays held.'}
                   if str(os.environ.get('DEALFLOW_CLERK_BK') or '').strip() == '1' else None)
        if isinstance(cop, dict) and cop.get('blocks'):
            # A waiver 'ask' entry is not a hold: the clerk read still replaces it.
            if cop.get('code') == 'stay_active' or not (out.get(key) or {}).get('hold'):
                out[key] = {'hold': True, 'why': str(cop.get('why') or '')[:180],
                            'hard': cop.get('code') == 'stay_active'}
        # NEVER-CONTACT on the board itself (2026-09-29), Miami included. The board used to learn
        # these only from sale_history, which holds just the 3 built-ins when never_contact.json
        # is unreadable. An unreadable list holds every case, as federal_hold and stay_gate do.
        if nc_stems is None:
            if key not in out:
                out[key] = {'hold': True, 'why': 'never-contact list unreadable. Lead stays held.',
                            'hard': False}
        elif ({stay_gate.case_stem(raw), key} - {''}) & nc_stems:
            out[key] = {'hold': True, 'why': 'contacted during its bankruptcy -- never contacted again',
                        'hard': True}
    why = []
    if unreadable:
        why.append('cache unreadable')
    if nc_stems is None:
        why.append('never-contact list unreadable')
    if errored:
        why.append('%d case(s) errored' % errored)
    FLAGS_DEGRADED = '; '.join(why)
    return out


def health_counts():
    data, exists = _load(cache_path())
    if not exists or not isinstance(data, dict):
        return {'ok': False, 'cases': 0, 'holds': 0, 'clear': 0}
    holds = clear = 0
    overrides = load_overrides()
    now = time.time()
    for k, ent in data.items():
        if str(k).startswith('_') or not isinstance(ent, dict):
            continue
        op = entry_opinion(k, ent, overrides, now)
        if not op:
            continue
        if op.get('blocks'):
            holds += 1
        elif op.get('ok'):
            clear += 1
    return {'ok': True, 'cases': holds + clear, 'holds': holds, 'clear': clear}


# --------------------------------------------------------------------------------------------------
# leads and searches
# --------------------------------------------------------------------------------------------------
def _day(value):
    s = str(value or '').strip()
    for fmt in ('%m/%d/%Y', '%Y-%m-%d'):
        try:
            return dt.datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def _note_contact(ld, row):
    """Remember how soon this lead is contacted, and by which channel. Soonest days win."""
    raw_days = row.get('days')
    if raw_days is None:
        raw_days = row.get('days_to_auction')
    try:
        days = int(float(raw_days))
    except (TypeError, ValueError):
        days = None
    if days is not None and days >= 0:
        prev = ld.get('days')
        if prev is None or days < prev:
            ld['days'] = days
    emails = row.get('emails') if isinstance(row.get('emails'), list) else []
    if str(row.get('email') or '').strip() or any(str(e or '').strip() for e in emails):
        ld['email'] = True
    phones = row.get('phones') if isinstance(row.get('phones'), list) else []
    if str(row.get('phone') or '').strip() or any(str(p or '').strip() for p in phones):
        ld['phone'] = True
    if str(row.get('addr') or row.get('Address') or row.get('mail') or '').strip():
        ld['mail'] = True
    place = _place_token(row)
    if place and not ld.get('place'):
        ld['place'] = place
    # Residence evidence for the possible-hold resolver. Kept in memory on the lead only.
    for hk in ('hs', 'homestead'):
        if row.get(hk) is True:
            ld['hs'] = True
        elif row.get(hk) is False:
            ld['hs_no'] = True
    if row.get('ownerMismatch'):
        ld['owner_mismatch'] = True
    for k, dest in (('addr', 'prop_addrs'), ('Address', 'prop_addrs'),
                    ('mail', 'mail_addrs'), ('mailing_address', 'mail_addrs')):
        a = _addr_text(row.get(k))
        if a:
            got = ld.setdefault(dest, [])
            if a not in got and len(got) < 4:
                got.append(a)


def _place_token(row):
    """ZIP if the row has one, otherwise a city token. Stored on the lead only.
    CourtListener `party:` is names, so this is never added to a search query."""
    for key in ('zip', 'Zip', 'postal'):
        z = re.search(r'\b(\d{5})\b', str(row.get(key) or ''))
        if z:
            return z.group(1)
    blob = ' '.join(str(row.get(k) or '') for k in ('addr', 'Address', 'mail', 'city'))
    z = re.search(r'\b(\d{5})\b', blob)
    if z:
        return z.group(1)
    addr = str(row.get('addr') or row.get('Address') or row.get('mail') or '')
    parts = [p.strip() for p in addr.split(',') if p.strip()]
    if len(parts) >= 2:
        tail = parts[-1]
        city = parts[-2] if re.search(r'\b[A-Z]{2}\b', tail, re.I) else parts[-1]
        city = re.sub(r'\d', '', city)
        city = re.sub(r'[^A-Za-z ]', '', city).strip()
        if len(city) >= 3:
            return city.upper()
    return ''


def party_page_cap(ld, cli=False):
    """CLI and leads next to be contacted may follow more pages. Everyone else stays at 2."""
    if cli:
        return CLI_PAGE_CAP
    if ld.get('email') or ld.get('phone'):
        return PRIORITY_PAGE_CAP
    return PARTY_PAGE_CAP


def contact_rank(ld):
    """Sort key. Lower is sooner. Email, a phone, and a letter address pull a lead forward.
    Miami sits in the same list as every other county."""
    try:
        days = int(ld.get('days'))
    except (TypeError, ValueError):
        days = 9999
    if days < 0:
        days = 9999
    boost = 0
    if ld.get('email'):
        boost -= 3000
    if ld.get('phone'):
        boost -= 2000
    if ld.get('mail'):
        boost -= 1000
    return (days + boost, str(ld.get('key') or ''))


def lead_paths(here=HERE):
    """The files load_leads reads, in that order.

    leads_final.json and lp_leads.json are always listed, even when they are missing, so a
    county map keyed on mtimes notices when one appears. The middle paths are the county
    *_leads.json files this function already keeps."""
    paths = [os.path.join(here, 'leads_final.json')]
    skip = ('leads_final.json', 'leads_raw.json', 'lp_leads.json', 'balloon_leads.json')
    for f in sorted(glob.glob(os.path.join(here, '*_leads.json'))):
        bn = os.path.basename(f)
        if bn in skip or bn.startswith('_'):
            continue
        paths.append(f)
    paths.append(os.path.join(here, 'lp_leads.json'))
    return paths


def load_leads(here=HERE):
    import stay_gate
    leads = {}

    def add(case, county, owner, order, row=None):
        key = stay_gate.pacer_key(case)
        if not key:
            return
        ld = leads.get(key)
        if ld is None:
            ld = leads[key] = {'key': key, 'case': str(case).strip(), 'county': str(county or '').upper(),
                               'owners_raw': []}
        raw = str(owner or '').strip()
        pair = (raw, order)
        if raw and pair not in ld['owners_raw']:
            ld['owners_raw'].append(pair)
        if county and not ld['county']:
            ld['county'] = str(county).upper()
        _note_contact(ld, row or {})

    paths = lead_paths(here)
    rows = _read_json(paths[0])
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict):
            add(r.get('Case #') or r.get('case'), 'MIAMI-DADE', r.get('owners') or r.get('owner_clean'),
                'first_last', r)
    for f in paths[1:-1]:
        rows = _read_json(f)
        for d in rows if isinstance(rows, list) else []:
            if isinstance(d, dict) and d.get('st') != 'BAL':
                add(d.get('case'), d.get('county'), d.get('owners'), 'last_first', d)
    lp = _read_json(paths[-1])
    for d in lp if isinstance(lp, list) else []:
        if isinstance(d, dict) and not d.get('lpDismissed'):
            add(d.get('case'), d.get('county') or 'MIAMI-DADE', d.get('owners'), 'last_first', d)
    return leads


def lead_owners(ld):
    owners = []
    for raw, order in (ld.get('owners_raw') or []):
        owners.extend(owners_from(raw, order))
    return owners


def _stamp():
    return dt.datetime.now().astimezone().isoformat(timespec='seconds')


def load_cache():
    data, exists = _load(cache_path())
    if not exists or not isinstance(data, dict):
        return {}
    return data


class CacheUnreadable(Exception):
    """bk_lead_cache.json exists but is not a readable dict; it is never written over."""


def cache_unreadable():
    """True when the CourtListener cache file exists but will not read as a dict."""
    data, exists = _load(cache_path())
    return bool(exists and not isinstance(data, dict))


def save_cache(data):
    """Refuses to write over an unreadable cache (2026-09-29). load_cache reads one as {}, so a
    save would replace every stored party-search match with only what this run searched. Left
    in place, the file keeps every reader holding (flags_for_cases, HoldIndex, gate_opinion)."""
    global _HOLD_MEMO
    if cache_unreadable():
        raise CacheUnreadable('bk_lead_cache.json is unreadable; not overwritten')
    _dump(cache_path(), data)
    _HOLD_MEMO = None


def stay_cache_error(here=None):
    """'' when sale_history_cache.json (the Miami-Dade docket stays) holds readable stay data,
    else a short reason. The test is stay_gate._load's, the one stay_gate.check refuses every
    send on: missing, unreadable, not a dict, or empty. Any error here is a reason too."""
    try:
        import stay_gate
        root = here or os.path.dirname(os.path.abspath(stay_gate.__file__))
        idx, err = stay_gate._load(os.path.join(root, 'sale_history_cache.json'))
    except Exception as e:
        return 'stay check unavailable (%s)' % type(e).__name__
    if err or idx is None:
        return 'stay data unavailable: %s' % str(err or 'no index')[:100]
    return ''


def miami_stay_data_hold(case, here=None):
    """(held, why): a Miami-Dade case is held while sale_history_cache.json is not readable stay
    data (stay_cache_error), AND when that cache holds an ACTIVE, unlifted docket stay for it (the
    rule stay_gate.check and foreclosure_leads.stamp_cached_stays use). Anything that is not a
    Miami-Dade stem is not this check's business.

    For the paths that act on a RAW lead row (door routes, dial sheet, knock planner, the email
    load). The board bake holds the same rows with hold_miami_on_bad_stay_cache, but these read
    leads_final.json / lp_leads.json directly, and a bad cache leaves those files with no stay
    flags (restore_stays_from_cache restores nothing on purpose). Any error here holds."""
    try:
        import stay_gate
        if not stay_gate.case_stem(case):
            return False, ''
    except Exception:
        return True, 'stay check unavailable. Lead stays held.'
    try:
        err = stay_cache_error(here)
    except Exception:
        return True, 'stay check unavailable. Lead stays held.'
    if err:
        return True, err[:140]
    # A healthy cache can still say ACTIVE. These raw-row paths see that only if sale_history
    # stamped the row that night; lp_addresses.json rows are never stamped at all.
    try:
        root = here or os.path.dirname(os.path.abspath(stay_gate.__file__))
        idx, ierr = stay_gate._load(os.path.join(root, 'sale_history_cache.json'))
        if ierr or idx is None:
            return True, 'stay data unavailable: %s' % str(ierr or 'no index')[:100]
        for _k, v in (idx.get(stay_gate.case_stem(case)) or []):
            if isinstance(v, dict) and stay_gate.entry_stay_active(v):
                return True, 'ACTIVE bankruptcy stay on the state docket. Lead stays held.'
    except Exception:
        return True, 'stay check unavailable. Lead stays held.'
    return False, ''


def raw_row_hold(case, here=None):
    """(held, why) for a path that acts on a raw lead row and has no board bake behind it:
    federal_hold (CourtListener, never-contact, Broward/Palm Beach with a cache) plus
    miami_stay_data_hold. The row's own sale_bk_active flag is the caller's. Any error holds."""
    try:
        held, why = federal_hold(case)
        if held:
            return True, why
        return miami_stay_data_hold(case, here=here)
    except Exception:
        return True, 'federal bankruptcy check unavailable — lead stays held'


def put_entry(cache, key, cases, searched, ok_check, err_why, now):
    prev = cache.get(key) if isinstance(cache.get(key), dict) else {}
    merged = merge_cases(prev.get('cases') or [], cases)
    if not ok_check:
        # A failed search must not wipe a prior match, and must not become a clear.
        merged = merge_cases(prev.get('cases') or [], cases)
        searched_flag = bool(prev.get('searched'))
        ok_flag = False
    else:
        searched_flag = bool(searched or prev.get('searched'))
        ok_flag = True
    verdict, why = verdict_of(merged, searched_flag, ok_flag, '' if ok_flag else err_why)
    if not ok_flag and err_why and verdict not in ('active', 'possible'):
        why = err_why
        verdict = 'unavailable'
    exact = [c for c in merged if c.get('open') and c.get('match') == 'exact']
    cache[key] = {
        'verdict': verdict,
        'why': why[:200],
        'env': 'prod',
        'src': 'courtlistener',
        't': round(float(now), 1),
        'q': _stamp(),
        'searched': searched_flag if ok_flag else bool(prev.get('searched')),
        'ok_check': bool(ok_flag and searched_flag and verdict != 'unavailable'),
        'err': '' if ok_flag else err_why[:160],
        'a': bool(exact),
        'bd': max((str(c.get('filed') or '') for c in exact), default=''),
        'cases': merged[:12],
    }
    _relabel_clear(cache[key], key)
    return cache[key]


def _has_miami_stem(key):
    try:
        import stay_gate
        return bool(stay_gate.case_stem(key))
    except Exception:
        return False


def _relabel_clear(entry, key):
    """A finished CourtListener clear is not a release for Broward or Palm Beach."""
    if not isinstance(entry, dict) or entry.get('verdict') != 'clear':
        return entry
    if _has_miami_stem(key) or cl_clear_allowed():
        return entry
    entry['verdict'] = VERDICT_CLEAR_UNCONFIRMED
    entry['why'] = CLEAR_UNCONFIRMED_WHY
    return entry


def miami_docket_bd(case, here):
    """Bankruptcy filing date from an ACTIVE Miami docket stay, or '' otherwise.

    A lifted or closed entry (`entry_stay_active` false) does not count, even when it
    still carries a `bd`. Using that date marked a clear lead `docket_bk_unconfirmed`."""
    if not here:
        return ''
    try:
        import stay_gate
    except Exception:
        return ''
    if not stay_gate.case_stem(case):
        return ''
    path = os.path.join(here, stay_gate.CACHE_NAME)
    if not os.path.isfile(path):
        return ''
    idx, err = stay_gate._load(path)
    if err or not idx:
        return ''
    stem = stay_gate.case_stem(case)
    for _k, v in idx.get(stem) or []:
        if not isinstance(v, dict) or not stay_gate.entry_stay_active(v):
            continue
        bd = str(v.get('bd') or '').strip()[:10]
        if bd and _day(bd):
            return bd
    return ''


def _docket_windows(bd):
    """(start, end) inclusive slices: the docket day, then the three days on each side."""
    day = _day(bd)
    if not day:
        return []
    return [
        (day, day),
        (day - dt.timedelta(days=DOCKET_WINDOW_DAYS), day - dt.timedelta(days=1)),
        (day + dt.timedelta(days=1), day + dt.timedelta(days=DOCKET_WINDOW_DAYS)),
    ]


def _scan_docket_window(provider, transport, budget, clock, start, end, owners, county, place,
                        max_wait, deadline):
    """(rows, matched, truncated). Stops early once an open name match is in hand."""
    url = provider.filings_window_request(DOCKET_COURTS, start.isoformat(), end.isoformat())
    rows = []
    seen = 0
    while url and seen < DOCKET_PAGE_CAP:
        if seen and not _same_host(url):
            break
        _status, payload = http_get(url, provider, transport, budget, clock, reserve=0,
                                    max_wait=max_wait, deadline=deadline)
        page = provider.parse_search(payload)
        rows.extend(page['results'])
        seen += 1
        if _open_match(cases_from_hits(owners, page['results'], county=county, place=place)):
            return rows, True, False
        url = page.get('next') or ''
        if url and seen >= DOCKET_PAGE_CAP:
            return rows, False, True
    return rows, False, False


def _florida_exact(cases):
    fl = set(FL_BK_COURT_IDS)
    return any(c.get('open') and c.get('match') == 'exact' and str(c.get('court') or '') in fl
               for c in (cases or []))


def _confirm_docket(cache, entry, ld, owners, here, provider, transport, budget, clock,
                    max_wait, deadline):
    """When the Miami docket stay is active, look at one page of FLSB/FLMB filings that day.

    A lifted or closed bankruptcy is not checked and cannot add a hold. A miss does not
    add one either: the docket stay is already the hold, and the stay-check verdict stays
    whatever the docket says unless this page contains an open name match. One window and
    one page, so the 125/day budget still belongs to the party search."""
    if not isinstance(entry, dict):
        return entry
    if entry.get('verdict') not in ('clear', VERDICT_CLEAR_UNCONFIRMED):
        # Already a hold (or not a finished search). Another page cannot change that.
        return entry
    bd = miami_docket_bd(ld.get('case') or ld.get('key'), here)
    if not bd or _florida_exact(entry.get('cases')):
        return entry
    windows = _docket_windows(bd)[:1]
    if not windows:
        return entry
    start, end = windows[0]
    try:
        rows, matched, _cut = _scan_docket_window(
            provider, transport, budget, clock, start, end, owners,
            ld.get('county') or '', ld.get('place') or '', max_wait, deadline)
    except (TimeBudget, BudgetExhausted, RateLimited, ProviderError):
        # The party-search result stands. Do not invent a hold the docket did not ask for.
        return entry
    if not matched or not rows:
        return entry
    more = cases_from_hits(owners, rows, county=ld.get('county') or '', place=ld.get('place') or '')
    return put_entry(cache, ld['key'], more, True, True, '', clock.time())


def public_status():
    """Counts-only slice pipeline_alerts publishes. No names, no case numbers, no token."""
    data, exists = _load(status_path())
    if not exists or not isinstance(data, dict):
        return {'readable': False}
    try:
        pull_t = float(data.get('pull_t') or 0)
    except (TypeError, ValueError):
        pull_t = 0.0
    age_h = None
    if pull_t > 0:
        age_h = round((time.time() - pull_t) / 3600.0, 2)
    def num(k):
        try:
            return int(data.get(k) or 0)
        except (TypeError, ValueError):
            return 0
    return {
        'readable': True,
        'pull_ok': bool(data.get('pull_ok')),
        'pull_age_h': age_h,
        'filings': num('filings'),
        'leads_checked': num('leads_checked'),
        'holds': num('holds'),
        'errors': num('errors'),
        'requests_used': num('requests_used'),
        'truncated': num('truncated'),
        'provider': 'courtlistener' if data.get('provider') in (None, '', 'courtlistener') else 'other',
        'reason': re.sub(r'[^a-z0-9_:-]', '', str(data.get('reason') or '').lower())[:40],
        'needing_search': num('needing_search'),
        'searched_this_run': num('searched_this_run'),
        'starved_runs': num('starved_runs'),
        'match_s': num('match_s'),
        'last_http_status': num('last_http_status'),
        'pull_attempts': num('pull_attempts'),
        'pull_fail': re.sub(r'[^a-z0-9_]', '', str(data.get('pull_fail') or '').lower())[:20],
    }


def write_status(**fields):
    cur, exists = _load(status_path())
    if not isinstance(cur, dict):
        cur = {}
    # Drop anything that is not a count, a bool, or a short safe label.
    allowed = ('pull_ok', 'pull_t', 'pull_ts', 'filings', 'leads_checked', 'holds', 'errors',
               'requests_used', 'requests_minute', 'requests_hour', 'requests_day', 'truncated',
               'provider', 'reason', 'needing_search', 'searched_this_run', 'match_s',
               'requests_this_run', 'starved_runs', 'last_http_status', 'pull_attempts', 'pull_fail',
               'resolve_domicile', 'resolve_addr_clear', 'resolve_upgraded', 'resolve_held',
               'resolve_requests')
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k in ('reason', 'pull_fail'):
            v = re.sub(r'[^a-z0-9_:-]', '', str(v or '').lower())[:40]
        elif k == 'provider':
            v = 'courtlistener' if v == 'courtlistener' else 'other'
        elif k == 'pull_ts':
            v = str(v)[:40]
        elif k == 'pull_ok':
            v = bool(v)
        elif k == 'pull_t':
            v = round(float(v), 1)
        else:
            v = int(v)
        cur[k] = v
    _dump(status_path(), cur)
    return cur


def _budget_fields(budget, now):
    c = budget.counts(now)
    return {'requests_used': c['day'], 'requests_minute': c['minute'],
            'requests_hour': c['hour'], 'requests_day': c['day']}


def load_filings():
    data, exists = _load(filings_path())
    if not exists or not isinstance(data, dict):
        return {}
    return data


def save_filings(rows, now):
    """rows are normalized hits WITH parties. Stored only under DEALFLOW_DIR."""
    cur = load_filings()
    items = cur.get('items') if isinstance(cur.get('items'), dict) else {}
    for row in rows:
        k = case_no_key(row.get('no')) + '|' + str(row.get('court_id') or '')
        if not row.get('no'):
            continue
        items[k] = {
            'no': row.get('no'),
            'court_id': row.get('court_id') or '',
            'filed': row.get('filed') or '',
            'terminated': row.get('terminated') or '',
            'open': bool(row.get('open')),
            'parties': [str(p)[:120] for p in (row.get('parties') or [])[:8]],
        }
    cutoff = (dt.date.today() - dt.timedelta(days=FILING_KEEP_DAYS)).isoformat()
    kept = {k: v for k, v in items.items()
            if isinstance(v, dict) and str(v.get('filed') or '9999') >= cutoff}
    _dump(filings_path(), {'updated': round(float(now), 1), 'items': kept})
    return kept


def _owner_index_tokens(owners):
    """Tokens a filing must share with this lead to be worth comparing, or None when an owner has
    none (then every filing is compared, as before). A person match needs a shared surname token
    (match_readings skips a pair with no surname overlap); an entity match needs a shared token
    (match_entity: equal token lists, or the shorter a subset of the longer)."""
    keys = set()
    for o in owners:
        if o.get('kind') == 'entity':
            got = set(o.get('tokens') or [])
        else:
            got = set()
            for r in o.get('readings') or []:
                got.update(r.get('surnames') or [])
        if not got:
            return None
        keys |= got
    return keys


def _index_filings(items):
    """({token: [item position, ...]}, [positions always compared], [items in order]).

    Each filing is indexed under every token of every party string, both as stored and with the
    'IN RE' caption stripped, which is a superset of what the matcher compares. A filing whose
    parties are not a list is always compared, so it behaves exactly as it did."""
    order = []
    by_token = {}
    always = []
    for item in items.values():
        if not isinstance(item, dict):
            continue
        pos = len(order)
        order.append(item)
        parties = item.get('parties')
        if not isinstance(parties, (list, tuple)):
            always.append(pos)
            continue
        seen = set()
        for party in parties:
            seen.update(tokens(party))
            seen.update(tokens(_strip_caption(party)))
        for t in seen:
            by_token.setdefault(t, []).append(pos)
    return by_token, always, order


def match_filings_to_leads(leads, items, cache, now):
    """Local match. Open filing + name match writes a hold. Does not clear a lead by itself.

    Filings are indexed by name token, so a lead is compared only with the filings that share a
    token with it. The comparison itself (cases_from_hits) and the order of the results are the
    same as comparing every lead with every filing."""
    holds = 0
    by_token, always, order = _index_filings(items)
    everything = range(len(order))
    for ld in leads.values():
        owners = lead_owners(ld)
        if not owners:
            continue
        keys = _owner_index_tokens(owners)
        if keys is None:
            cand = everything
        else:
            hit = set(always)
            for t in keys:
                hit.update(by_token.get(t, ()))
            cand = sorted(hit)
        found = []
        for pos in cand:
            found.extend(cases_from_hits(owners, [order[pos]], county=ld.get('county') or '',
                                         place=ld.get('place') or ''))
        if not found:
            continue
        entry = put_entry(cache, ld['key'], found, searched=False, ok_check=True, err_why='', now=now)
        # Index evidence alone is not a completed party search, so it cannot clear.
        if entry['verdict'] == 'clear':
            entry['verdict'] = 'unavailable'
            entry['ok_check'] = False
            entry['searched'] = False
            entry['why'] = 'federal bankruptcy check has not run for this lead'
        if entry['verdict'] in ('active', 'possible'):
            holds += 1
    return holds


def _collect_queries(queries, provider, transport, budget, clock, page_cap, max_wait, deadline,
                     filed_after=None, courts=None):
    """(rows, truncated). Stops paging a query once it overflows; the caller may narrow."""
    collected = []
    truncated = False
    for q in queries:
        url = provider.party_request(q, filed_after=filed_after, courts=courts)
        rows, cut = paginate(url, provider, transport, budget, clock, page_cap, reserve=0,
                             max_wait=max_wait, deadline=deadline)
        collected.extend(rows)
        if cut:
            truncated = True
    return collected, truncated


def _open_match(cases):
    return any(c.get('open') and c.get('match') in ('exact', 'plausible') and c.get('no')
               for c in (cases or []))


def _store_search(cache, key, owners, rows, clock, conclusive, narrow_overflow=False,
                  county='', place=''):
    """Combine every hit seen. A match holds. A clear requires a finished eligible search.
    Anything else stays truncated and held, including a narrow pass that overflowed or
    could not be built."""
    cases = cases_from_hits(owners, rows, county=county, place=place)
    matched = _open_match(cases)
    if conclusive:
        return put_entry(cache, key, cases, True, True, '', clock.time())
    if matched and not narrow_overflow:
        return put_entry(cache, key, cases, True, True, '', clock.time())
    return put_entry(cache, key, cases, False, False, TRUNC_WHY, clock.time())


def search_lead(ld, provider, transport, budget, clock, cache, max_wait=None, deadline=None,
                page_cap=None, here=None):
    """One lead's party search. Fail closed on any error.

    The eligible search is every bankruptcy court and the configured filed-after window.
    It can clear only when that search finishes inside the page cap. If it overflows, the
    same name query is run again for the Florida bankruptcy courts over a shorter window,
    with more pages. Hits from both passes are kept. A match in either holds the lead.
    The narrower pass cannot clear. An active Miami docket stay is checked against one
    page of FLSB/FLMB filings on that date. A miss does not add a hold. A lifted or
    closed docket bankruptcy is not checked.
    TimeBudget propagates so a cut-off search is not stored as a clear."""
    owners = lead_owners(ld)
    if not owners:
        put_entry(cache, ld['key'], [], False, False, 'no owner name on the lead — check cannot run', clock.time())
        return cache[ld['key']]
    queries = []
    for owner in owners[:4]:
        q = query_for(owner)
        if q and q not in queries:
            queries.append(q)
    if not queries or len(owners) > 4:
        put_entry(cache, ld['key'], [], False, False,
                  'owner name cannot be searched — lead stays held', clock.time())
        return cache[ld['key']]
    cap = PARTY_PAGE_CAP if page_cap is None else int(page_cap)
    env = getattr(provider, 'env', None)
    eligible = default_filed_after(env)
    county = ld.get('county') or ''
    place = ld.get('place') or ''
    collected = []

    def finish(entry):
        return _confirm_docket(cache, entry, ld, owners, here, provider, transport, budget, clock,
                               max_wait, deadline)

    try:
        wide, wide_cut = _collect_queries(
            queries, provider, transport, budget, clock, cap, max_wait, deadline,
            filed_after=eligible, courts=BK_COURT_IDS)
        collected.extend(wide)
        if not wide_cut and scope_can_clear(BK_COURT_IDS, eligible, env):
            return finish(_store_search(cache, ld['key'], owners, collected, clock, True,
                                        county=county, place=place))
        bounds = narrow_bounds(env)
        if not bounds:
            return finish(_store_search(cache, ld['key'], owners, collected, clock, False,
                                        narrow_overflow=True, county=county, place=place))
        n_courts, n_filed = bounds
        # The send bridge passes a few-second max_wait. Extra pages there would spend
        # the minute budget and come back as a rate hold. Nightly and the CLI, which
        # pass no max_wait, follow the longer narrow cap.
        ncap = narrow_page_cap(cap) if max_wait is None else cap
        narrow_rows, narrow_cut = _collect_queries(
            queries, provider, transport, budget, clock, ncap, max_wait, deadline,
            filed_after=n_filed, courts=n_courts)
        collected.extend(narrow_rows)
        # The narrow scope is not the full window. Finishing it cannot clear.
        can_clear = (not narrow_cut) and scope_can_clear(n_courts, n_filed, env)
        return finish(_store_search(cache, ld['key'], owners, collected, clock, can_clear,
                                    narrow_overflow=bool(narrow_cut), county=county, place=place))
    except TimeBudget:
        raise
    except BudgetExhausted as e:
        entry = put_entry(cache, ld['key'], cases_from_hits(owners, collected, county=county, place=place),
                          False, False, str(e), clock.time())
        return finish(entry)
    except (RateLimited, ProviderError) as e:
        entry = put_entry(cache, ld['key'], cases_from_hits(owners, collected, county=county, place=place),
                          False, False, str(e), clock.time())
        return finish(entry)


def _needs_party_search(ent, now):
    if not isinstance(ent, dict):
        return True
    if ent.get('err'):
        try:
            age = (float(now) - float(ent.get('t') or 0)) / 86400.0
        except (TypeError, ValueError):
            return True
        return age >= 1.0
    if not ent.get('searched') or not ent.get('ok_check'):
        return True
    try:
        age = (float(now) - float(ent.get('t') or 0)) / 86400.0
    except (TypeError, ValueError):
        return True
    limit = max_age_days()
    return limit <= 0 or age < -1 or age > limit


def _pull_caught_up(state):
    """True when the flsb cursor is empty and today's window already completed."""
    if not isinstance(state, dict):
        return False
    if str(state.get('cursor') or '').strip():
        return False
    return str(state.get('last_success_date') or '')[:10] == dt.date.today().isoformat()


def pull_filings(provider, transport, budget, clock, deadline=None, max_wait=None):
    """Pull flsb filings. The next-page cursor is saved after every page so a cut-off
    run resumes instead of restarting the lookback. Returns (items, caught_up, n_rows)."""
    state, _exists = _load(pull_state_path())
    if not isinstance(state, dict):
        state = {}
    cursor = str(state.get('cursor') or '').strip()
    if cursor and not _same_host(cursor):
        cursor = ''
        state['cursor'] = ''
    if not cursor and _pull_caught_up(state):
        items = load_filings().get('items') or {}
        return (items if isinstance(items, dict) else {}), True, 0
    if cursor:
        url = cursor
    else:
        last = str(state.get('last_success_date') or '')[:10]
        try:
            start = dt.date.fromisoformat(last) - dt.timedelta(days=1)
        except ValueError:
            start = dt.date.today() - dt.timedelta(days=FIRST_PULL_DAYS)
        state['filed_after'] = start.isoformat()
        state['cursor'] = ''
        _dump(pull_state_path(), state)
        url = provider.filings_request(FLSB, start.isoformat())
    kept = {}
    n_rows = [0]

    def on_page(page_rows, nxt):
        n_rows[0] += len(page_rows or [])
        saved = save_filings(page_rows or [], clock.time())
        kept.clear()
        kept.update(saved)
        nxt = nxt if nxt and _same_host(nxt) else ''
        state['cursor'] = nxt
        state['updated'] = round(clock.time(), 1)
        if not nxt:
            state['last_success_date'] = dt.date.today().isoformat()
            state['last_success_t'] = round(clock.time(), 1)
        _dump(pull_state_path(), state)

    _rows, truncated = paginate(url, provider, transport, budget, clock, PULL_PAGE_CAP,
                                reserve=NIGHTLY_PRESEND_RESERVE, on_page=on_page,
                                max_wait=max_wait, deadline=deadline)
    if not kept:
        items = load_filings().get('items') or {}
        kept = items if isinstance(items, dict) else {}
    caught = (not truncated) and _pull_caught_up(state)
    return kept, caught, n_rows[0]


# --------------------------------------------------------------------------------------------------
# possible-hold resolver (2026-12-06): clear or harden a `possible` (plausible) pair with evidence
# --------------------------------------------------------------------------------------------------
# A plausible match (a weaker name, or an exact name in a non-Florida court with no place on the hit)
# holds a lead as stay_unverified and nothing used to clear it but a person. This resolves one
# (lead, bankruptcy case) pair at a time, both directions, and only on evidence:
#
#   DOMICILE (no network). Bankruptcy venue is the district of the debtor's domicile/residence for
#   the 180 days before filing, or the longer part of them (28 USC 1408). The county roll on the
#   lead row says where the owner lived on January 1 of the roll year: a homestead exemption on the
#   Florida property, or a tax mailing address that is the property itself. A case filed only in a
#   NON-Florida bankruptcy court at least 91 days after that January 1 could only have been venued
#   in Florida if it were this owner's, so the pair clears. A Florida mailing address that is not
#   the property is NOT enough (it can be a relative, an agent or a box) and stays held. Joint or
#   entity owners do not clear this way: the homestead may belong to an owner who is not the debtor.
#   An earlier filing stays held: the roll does not say where the owner lived before that January.
#
#   DEBTOR ADDRESS (CourtListener, free). The docket's party record carries the debtor's address in
#   party_types[].extra_info. A debtor whose name matches an owner and whose ZIP is the property's or
#   the owner's mailing ZIP (or the same Florida city) upgrades the pair to an exact (active) hold.
#   A debtor address in neither place clears the pair, but only when the owner's own residence is
#   known from the roll, the owner is one person, and the filing is inside the same window. No party
#   record (most RECAP bankruptcy dockets are RSS shells) leaves the pair held, unchanged.
#
# Clears go to DEALFLOW_DIR/bk_overrides_auto.json (rebuilt every run, a reason per pair) and are
# merged by load_overrides(); bk_overrides.json (people) is never written here. An auto clear stops
# applying the moment that case row becomes an exact match. Upgrades are written into the lead
# cache row as match exact with up=debtor-address. Florida exact matches are never touched.
DOCKETS_URL = 'https://www.courtlistener.com/api/rest/v4/dockets/'
PARTIES_URL = 'https://www.courtlistener.com/api/rest/v4/parties/'
ENV_RESOLVE_MAX_REQ = 'BK_RESOLVE_MAX_REQ'
RESOLVE_NIGHTLY_REQ = 10          # the nightly run's share; the lead searches come first
RESOLVE_CLI_REQ = 40              # python bk_lookup.py --resolve-possible
DEBTOR_RECHECK_DAYS = 30.0        # a docket with no party record is asked again after this
DEBTOR_OK_DAYS = 180.0
VENUE_MAJORITY_DAYS = 91          # more than half of the 180-day venue window
_ZIP5 = re.compile(r'\b(\d{5})(?:-\d{4})?\b')
_STATE_ZIP = re.compile(r'\b([A-Z]{2})[\s,.-]+(\d{5})(?:-\d{4})?\b')
_FL_WORD = re.compile(r'\b(FL|FLA|FLORIDA)\b')
_CITY_LINE = re.compile(r"^\s*([A-Z][A-Z .'-]*?)\s*,\s*([A-Z]{2})\s+(\d{5})(?:-\d{4})?\s*$")


def _addr_text(value):
    """An address string, or '' for blanks and placeholders such as N/A or None."""
    s = ' '.join(str(value or '').split())
    return s if re.search(r'\d', s) else ''


def addr_parts(value):
    """(house_no, city, zip5) of '123 MAIN ST, CITY, FL 33101'. Pieces it cannot read stay ''."""
    s = _addr_text(value).upper()
    if not s:
        return '', '', ''
    m = re.match(r'(\d+)\b', s)
    house = m.group(1) if m else ''
    zips = _ZIP5.findall(s)
    z = zips[-1] if zips else ''
    city = ''
    parts = [p.strip() for p in s.split(',')]
    for p in reversed(parts[1:]):
        t = ' '.join(re.sub(r'[^A-Z ]', ' ', _ZIP5.sub(' ', p)).split())
        t = re.sub(r'\s*\b(FLORIDA|FLA|[A-Z]{2})$', '', t).strip()
        if len(t) >= 3:
            city = t
            break
    return house, city, z


def is_fl_address(value):
    s = _addr_text(value).upper()
    if not s:
        return False
    tail = s.split(',')[-1] if ',' in s else s
    if _FL_WORD.search(tail) or re.search(r'\b(FL|FLA|FLORIDA)[\s,.-]+\d{5}', s):
        return True
    other = [st for st, _z in _STATE_ZIP.findall(s) if st not in ('FL',)]
    if other:
        return False
    z = _ZIP5.findall(s)
    return bool(z) and z[-1][:2] in ('32', '33', '34')


def same_address(a, b):
    """Same house number and the same ZIP (or, when one has no ZIP, the same city)."""
    ha, ca, za = addr_parts(a)
    hb, cb, zb = addr_parts(b)
    if not ha or ha != hb:
        return False
    if za and zb:
        return za == zb
    return bool(ca) and ca == cb


def lead_residence(ld):
    """Where the county roll says this owner lives. 'homestead' (exemption on the property),
    'mail=property' (the tax mailing address is the property), 'fl-mail' (a Florida mailing
    address elsewhere), 'mail' (a mailing address outside Florida), or ''."""
    if ld.get('hs') and not ld.get('hs_no'):
        return 'homestead'
    mails = ld.get('mail_addrs') or []
    props = ld.get('prop_addrs') or []
    if any(same_address(m, p) for m in mails for p in props):
        return 'mail=property'
    if any(is_fl_address(m) for m in mails):
        return 'fl-mail'
    if mails:
        return 'mail'
    return ''


def lead_places(ld):
    """({zip5}, {city}) of the property and the owner's mailing address."""
    zips, cities = set(), set()
    for a in list(ld.get('prop_addrs') or []) + list(ld.get('mail_addrs') or []):
        _h, c, z = addr_parts(a)
        if z:
            zips.add(z)
        if c:
            cities.add(c)
    return zips, cities


def distinct_people(owners):
    """(people, entities). The same person read from two lead files is folded only on an exact
    reading match, so two different people are never counted as one."""
    people = []
    ents = 0
    for o in owners or []:
        if o.get('kind') != 'person':
            ents += 1
            continue
        if any(match_readings(o['readings'], p['readings']) == 'exact' for p in people):
            continue
        people.append(o)
    return len(people), ents


def residence_known_from(today=None):
    """First filing date the roll's residence evidence covers. Before July the county rolls still
    carry last year's values, so the roll year is last year."""
    today = today or dt.date.today()
    roll = today.year if today.month >= 7 else today.year - 1
    return dt.date(roll, 1, 1) + dt.timedelta(days=VENUE_MAJORITY_DAYS)


def _owner_known_block(ld, owners, case, start):
    """'' when the owner side lets a pair clear, else why not (a counts label)."""
    filed = _day(case.get('filed'))
    if not filed:
        return 'no filing date'
    # ROLL WINDOW OFF BY DEFAULT (2026-12-06, Alejandro: "drop the timing guard"). The current roll's
    # homestead / mail=property stands as the owner's residence for any filing date; BK_ROLL_WINDOW=1
    # restores the "filed 91+ days after the roll's January 1" requirement.
    if os.environ.get('BK_ROLL_WINDOW', '') == '1' and filed < start:
        return 'filed before the roll window'
    if ld.get('owner_mismatch'):
        return 'owner changed on the roll'
    people, ents = distinct_people(owners)
    if ents or people != 1:
        return 'joint or entity owner'
    return ''


def domicile_decision(ld, owners, case, start):
    """(evidence, why_not). evidence is 'homestead' or 'mail=property' when the pair clears."""
    court = str(case.get('court') or '').lower()
    if not court or court in FL_BK_COURT_IDS:
        return '', 'Florida court'
    if not (case.get('open') and case.get('match') == 'plausible'):
        return '', 'not a plausible open match'
    res = lead_residence(ld)
    if res not in ('homestead', 'mail=property'):
        return '', {'fl-mail': 'Florida mail elsewhere only', 'mail': 'mail outside Florida',
                    '': 'no residence evidence'}[res]
    block = _owner_known_block(ld, owners, case, start)
    if block:
        return '', block
    return res, ''


def parse_debtor_address(text):
    """(city, state, zip5) from a PACER party block ('street\\nCITY, ST 12345\\nCOUNTY-ST\\n...').
    The street, the county and any SSN line are not returned."""
    for line in str(text or '').upper().splitlines():
        m = _CITY_LINE.match(line)
        if m:
            return ' '.join(m.group(1).split()), m.group(2), m.group(3)
    m = _STATE_ZIP.search(str(text or '').upper())
    if m:
        return '', m.group(1), m.group(2)
    return '', '', ''


def address_decision(ld, owners, rec, case, start):
    """'match' (upgrade), 'elsewhere' (clear) or None, from one debtor record."""
    debtors = [d for d in (rec or {}).get('debtors') or []
               if isinstance(d, dict) and match_owners(owners, [str(d.get('name') or '')])]
    if not debtors:
        return None
    zips, cities = lead_places(ld)
    for d in debtors:
        z = str(d.get('zip') or '')
        city = str(d.get('city') or '').upper()
        if z and z in zips:
            return 'match'
        if city and city in cities and str(d.get('state') or 'FL').upper() == 'FL':
            return 'match'
    if not all(d.get('zip') or d.get('state') for d in debtors):
        return None
    if not zips or not lead_residence(ld):
        return None
    if _owner_known_block(ld, owners, case, start):
        return None
    return 'elsewhere'


def load_debtor_db():
    data, exists = _load(debtor_addr_path())
    return data if exists and isinstance(data, dict) else {}


def _debtor_fresh(rec, now):
    if not isinstance(rec, dict):
        return False
    try:
        age = (float(now) - float(rec.get('t') or 0)) / 86400.0
    except (TypeError, ValueError):
        return False
    limit = DEBTOR_OK_DAYS if rec.get('status') == 'ok' else DEBTOR_RECHECK_DAYS
    return -1 <= age <= limit


def fetch_debtor_record(court, no, provider, transport, budget, clock, reserve=0, deadline=None):
    """Two reads: the docket by court + number, then its parties. Debtors only, with the debtor's
    city/state/ZIP. Raises the http_get errors."""
    url = DOCKETS_URL + '?' + urllib.parse.urlencode({'court': court, 'docket_number': no})
    _st, payload = http_get(url, provider, transport, budget, clock, reserve=reserve, deadline=deadline)
    rows = [r for r in (payload or {}).get('results') or [] if isinstance(r, dict) and r.get('id')]
    if not rows:
        return {'status': 'no_docket', 'debtors': []}
    if len(rows) > 1:
        return {'status': 'ambiguous', 'debtors': []}
    did = str(rows[0].get('id'))
    url = PARTIES_URL + '?' + urllib.parse.urlencode({'docket': did})
    _st, payload = http_get(url, provider, transport, budget, clock, reserve=reserve, deadline=deadline)
    debtors = []
    for p in (payload or {}).get('results') or []:
        if not isinstance(p, dict):
            continue
        types = [t for t in p.get('party_types') or [] if isinstance(t, dict)
                 and str(t.get('docket_id') or did) == did]
        if not any('DEBTOR' in str(t.get('name') or '').upper() for t in types):
            continue
        blob = '\n'.join([str(p.get('extra_info') or '')] + [str(t.get('extra_info') or '') for t in types])
        city, state, z = parse_debtor_address(blob)
        debtors.append({'name': str(p.get('name') or '')[:120], 'city': city[:40], 'state': state,
                        'zip': z})
    return {'status': 'ok' if debtors else 'no_parties', 'debtors': debtors[:6]}


def _resolve_max_requests(env, default):
    raw = str((env or {}).get(ENV_RESOLVE_MAX_REQ) or '').strip()
    try:
        return max(0, int(raw)) if raw else default
    except ValueError:
        return default


def _recompute_entry(ent):
    """Verdict fields after a row changed. The search time `t` is not touched."""
    cases = ent.get('cases') or []
    verdict, why = verdict_of(cases, bool(ent.get('searched')), bool(ent.get('ok_check')),
                              str(ent.get('err') or ''))
    exact = [c for c in cases if c.get('open') and c.get('match') == 'exact']
    ent['verdict'] = verdict
    ent['why'] = why[:200]
    ent['a'] = bool(exact)
    ent['bd'] = max((str(c.get('filed') or '') for c in exact), default='')


def resolve_possible(here=HERE, env=None, transport=None, clock=None, provider=None, leads=None,
                     cache=None, budget=None, network=True, max_requests=None, deadline=None,
                     today=None):
    """Resolve open plausible (lead, case) pairs on current leads. Returns counts only.

    With cache=None it loads and saves bk_lead_cache.json itself; the nightly run passes its own
    in-memory leads/cache/budget and saves the cache after. bk_overrides_auto.json is rewritten
    every call from what this call can prove, so a clear whose evidence is gone does not linger."""
    env = os.environ if env is None else env
    clock = clock or Clock()
    now = clock.time()
    today = today or dt.date.fromtimestamp(now)
    start = residence_known_from(today)
    own_cache = cache is None
    if own_cache:
        if cache_unreadable():
            log('Resolver: bk_lead_cache.json is unreadable. Nothing resolved; possible holds stay.')
            return {'error': 'cache_unreadable'}
        cache = load_cache()
    leads = load_leads(here) if leads is None else leads
    human = load_overrides(include_auto=False)
    db = load_debtor_db()
    db_dirty = False
    out = {'pairs': 0, 'domicile': 0, 'addr_clear': 0, 'upgraded': 0, 'held': 0, 'requests': 0,
           'net_errors': 0, 'held_why': {}}
    clears = []
    held = []
    remaining = []
    for key in sorted(leads):
        ld = leads[key]
        ent = cache.get(key)
        if not isinstance(ent, dict):
            continue
        owners = lead_owners(ld)
        for c in apply_override(ent.get('cases') or [], key, human):
            if not (c.get('open') and c.get('match') == 'plausible' and c.get('no')):
                continue
            out['pairs'] += 1
            evidence, why_not = domicile_decision(ld, owners, c, start)
            if evidence:
                clears.append({'lead_id': key, 'case_number': str(c.get('no')), 'court': c.get('court', ''),
                               'filed': c.get('filed', ''), 'reason': REASON_DOMICILE, 'evidence': evidence})
                out['domicile'] += 1
                continue
            remaining.append((key, ld, owners, c, why_not))
    provider = provider or get_provider(env=env)
    ok_av = False
    if network:
        ok_av, _why = provider.available(env)
    cap = _resolve_max_requests(env, RESOLVE_CLI_REQ if max_requests is None else max_requests)
    if ok_av and budget is None:
        budget = load_budget(now)
    transport = transport or urllib_transport
    run_t0 = clock.time()
    upgraded = set()
    remaining.sort(key=lambda r: (contact_rank(r[1]), str(r[3].get('no'))))
    for key, ld, owners, c, why_not in remaining:
        ck = '%s|%s' % (str(c.get('court') or '').lower(), case_no_key(c.get('no')))
        rec = db.get(ck)
        if not _debtor_fresh(rec, clock.time()):
            rec = None
        if rec is None and ok_av:
            spent = sum(1 for t in budget.hits if t >= run_t0)
            if spent + 2 > cap or _slot_wait(budget, clock.time(), reserve=NIGHTLY_PRESEND_RESERVE) is None:
                ok_av = False
            elif deadline is not None and clock.time() >= float(deadline):
                ok_av = False
            else:
                try:
                    rec = fetch_debtor_record(str(c.get('court') or '').lower(), str(c.get('no')), provider,
                                              transport, budget, clock, reserve=NIGHTLY_PRESEND_RESERVE,
                                              deadline=deadline)
                    rec['t'] = round(clock.time(), 1)
                    db[ck] = rec
                    db_dirty = True
                except (TimeBudget, BudgetExhausted, RateLimited):
                    ok_av = False
                except ProviderError:
                    out['net_errors'] += 1
                    if out['net_errors'] >= NIGHTLY_NET_ERROR_LIMIT:
                        ok_av = False
        decision = None
        if rec is not None and rec.get('status') == 'ok':
            decision = address_decision(ld, owners, rec, c, start)
        if decision == 'match':
            for row in cache[key].get('cases') or []:
                if case_no_key(row.get('no')) == case_no_key(c.get('no')):
                    row['match'] = 'exact'
                    row['up'] = 'debtor-address'
            upgraded.add(key)
            out['upgraded'] += 1
            continue
        if decision == 'elsewhere':
            clears.append({'lead_id': key, 'case_number': str(c.get('no')), 'court': c.get('court', ''),
                           'filed': c.get('filed', ''), 'reason': REASON_ADDR, 'evidence': 'debtor-address'})
            out['addr_clear'] += 1
            continue
        out['held'] += 1
        if rec is None:
            addr = 'debtor address not fetched'
        elif rec.get('status') != 'ok':
            addr = 'no debtor address on CourtListener'
        else:
            addr = 'debtor address not conclusive'
        label = '%s / %s' % (why_not or 'n/a', addr)
        out['held_why'][label] = out['held_why'].get(label, 0) + 1
        # Per pair, for Call Mode's "Bankruptcy check" list: why this one is still a person's call.
        # Generic labels plus the debtor's city/state when CourtListener has it (no street, no name).
        dplace = ''
        if rec is not None and rec.get('status') == 'ok':
            for d in rec.get('debtors') or []:
                if isinstance(d, dict) and match_owners(owners, [str(d.get('name') or '')]):
                    dplace = ', '.join(x for x in (str(d.get('city') or '').strip().title(),
                                                   str(d.get('state') or '').strip().upper()) if x)
                    if dplace:
                        break
        held.append({'lead_id': key, 'case_number': str(c.get('no')),
                     'why': label + ((' / debtor on file: ' + dplace) if dplace else '')})
    for key in upgraded:
        _recompute_entry(cache[key])
    if budget is not None:
        out['requests'] = sum(1 for t in budget.hits if t >= run_t0)
    _dump(auto_overrides_path(), {
        '_about': ('Written by bk_lookup.py (possible-hold resolver). Rebuilt every run; do not edit. '
                   'People clear pairs in bk_overrides.json, which this never writes.'),
        'generated': _stamp(),
        'roll_window_from': start.isoformat(),
        'clears': clears,
        'held': held,
    })
    if db_dirty:
        _dump(debtor_addr_path(), db)
    if own_cache and upgraded:
        save_cache(cache)
    global _HOLD_MEMO
    _HOLD_MEMO = None
    return out


def run_nightly(here=HERE, env=None, transport=None, clock=None, provider=None, progress=None):
    """progress, when given, is a dict this run keeps current (stage, budget, filings, checked,
    errors, truncated) so main() can write real counters if the run dies part way."""
    prog = progress if isinstance(progress, dict) else {}
    prog['stage'] = 'start'
    env = os.environ if env is None else env
    provider = provider or get_provider(env=env)
    clock = clock or Clock()
    transport = transport or urllib_transport
    budget = load_budget(clock.time())
    prog['budget'] = budget
    deadline = clock.time() + max_runtime_s(env)
    ok_av, why = provider.available(env)
    leads = load_leads(here)
    cache = load_cache()
    if cache_unreadable():
        # load_cache read a corrupt file as {}; searching on would spend budget on a cache
        # save_cache then refuses to write. Stop here: the file stays as it is, every reader keeps
        # holding on it, and the status tells pipeline_alerts why.
        log('CourtListener: bk_lead_cache.json is unreadable. Nothing searched, nothing saved; '
            'every lead that needs the check stays held until it is restored or removed.')
        write_status(pull_ok=False, pull_t=clock.time(), pull_ts=_stamp(), reason='cache_unreadable',
                     provider='courtlistener' if provider.name == PROVIDER_COURTLISTENER else 'other')
        return {'pull_ok': False, 'checked': 0, 'holds': 0, 'errors': 0, 'truncated': 0,
                'reason': 'cache_unreadable'}
    errors = 0
    pull_ok = False
    n_rows = 0
    time_stopped = False
    reason = 'ok'
    run_t0 = clock.time()
    fail_status = fail_attempts = 0
    fail_label = ''
    items = {}
    if not ok_av:
        items = load_filings().get('items') or {}
        if not isinstance(items, dict):
            items = {}
        reason = 'provider_unavailable'
        if provider.name == PROVIDER_COURTLISTENER and not str(env.get(ENV_TOKEN) or '').strip():
            reason = 'token_missing'
        log('CourtListener: check unavailable (%s). Leads that need it stay held.' % reason)
    else:
        prog['stage'] = 'pull'
        try:
            items, pull_ok, n_rows = pull_filings(
                provider, transport, budget, clock, deadline=deadline)
            log('CourtListener: pulled %d filing row(s), cache %d.' % (
                n_rows, len(items) if isinstance(items, dict) else 0))
            if not pull_ok:
                reason = 'pull_truncated'
                log('CourtListener: pull paused before the last page. The next run resumes.')
        except TimeBudget:
            items = load_filings().get('items') or {}
            st, _exists = _load(pull_state_path())
            pull_ok = _pull_caught_up(st)
            reason = 'time_budget'
            time_stopped = True
            log('CourtListener: nightly run hit its time limit. Progress saved.')
        except BudgetExhausted:
            items = load_filings().get('items') or {}
            st, _exists = _load(pull_state_path())
            pull_ok = _pull_caught_up(st)
            reason = 'budget'
            errors += 1
            time_stopped = True
            log('CourtListener: nightly pull stopped, daily rate budget exhausted. Remaining leads stay held.')
        except (RateLimited, ProviderError) as e:
            items = load_filings().get('items') or {}
            pull_ok = False
            reason = 'pull_failed'
            errors += 1
            fail_status = int(getattr(e, 'http_status', 0) or 0)
            fail_attempts = int(getattr(e, 'attempts', 0) or 0)
            fail_label = ('rate_limited' if isinstance(e, RateLimited)
                          else 'network' if isinstance(e, NetworkError) else 'http_error')
            log('CourtListener: nightly pull failed. Leads stay held.')
    if not isinstance(items, dict):
        items = {}
    prog.update(filings=len(items), pull_ok=bool(pull_ok), errors=errors, stage='match')
    match_t0 = clock.time()
    match_filings_to_leads(leads, items, cache, clock.time())
    match_s = max(0, int(clock.time() - match_t0))
    needing = sum(1 for ld in leads.values() if _needs_party_search(cache.get(ld['key']), clock.time()))
    checked = 0
    truncated_n = 0
    net_errors = 0
    prog.update(checked=0, truncated=0, stage='search')
    if ok_av and not time_stopped and clock.time() >= deadline and needing > 0:
        # The deadline passed before one lead was searched (the match step can outrun it). Say so:
        # without this the status read reason ok, leads_checked 0 and nothing alerted.
        if reason in ('ok', 'pull_truncated'):
            reason = 'time_budget'
        log('CourtListener: the time limit passed before any lead was searched '
            '(match step %ds, %d lead(s) still need a search). They stay held.' % (match_s, needing))
    if ok_av and not time_stopped and clock.time() < deadline:
        # Soonest contact first: first-touch email, then a phone, then a letter.
        # Miami is in this same order, not after every other county.
        order = sorted(leads.values(), key=contact_rank)
        for ld in order:
            if clock.time() >= deadline:
                reason = 'time_budget'
                log('CourtListener: nightly run hit its time limit. Progress saved.')
                break
            ent = cache.get(ld['key'])
            if not _needs_party_search(ent, clock.time()):
                continue
            if _slot_wait(budget, clock.time(), reserve=NIGHTLY_PRESEND_RESERVE) is None:
                if reason in ('ok', 'pull_truncated'):
                    reason = 'budget'
                log('CourtListener: left the rest of the new-lead searches for later (budget). They stay held.')
                break
            before = budget.counts(clock.time())['day']
            try:
                entry = search_lead(ld, provider, transport, budget, clock, cache, deadline=deadline,
                                    page_cap=party_page_cap(ld), here=here)
            except TimeBudget:
                reason = 'time_budget'
                log('CourtListener: nightly run hit its time limit. Progress saved.')
                break
            if budget.counts(clock.time())['day'] != before or entry.get('searched'):
                checked += 1
            err = entry.get('err') or ''
            if 'truncated' in err:
                # A common-name overflow is not an HTTP failure. It is counted on its own.
                truncated_n += 1
            elif err:
                errors += 1
                if 'network error' in err:
                    net_errors += 1
                if '429' in err or 'budget' in err:
                    if reason in ('ok', 'pull_truncated'):
                        reason = 'rate_limit' if '429' in err else 'budget'
                    prog.update(checked=checked, errors=errors, truncated=truncated_n)
                    break
                if net_errors >= NIGHTLY_NET_ERROR_LIMIT:
                    if reason in ('ok', 'pull_truncated'):
                        reason = 'network'
                    log('CourtListener: %d network failures, left the rest of the new-lead searches '
                        'for later. They stay held.' % net_errors)
                    prog.update(checked=checked, errors=errors, truncated=truncated_n)
                    break
            prog.update(checked=checked, errors=errors, truncated=truncated_n)
    prog['stage'] = 'review'
    try:
        # Call Mode "Bankruptcy check" taps (bk_review.apply_notes): a person's 'not them' goes to
        # bk_overrides.json, 'it's them' makes the row exact. Before the resolver, so a pair a person
        # called is not also auto-resolved. Saved with the cache below.
        import bk_review
        rv = bk_review.apply_notes(cache=cache, save=False, here=here)
        log('CourtListener: Call Mode bankruptcy taps: not-them=%d its-them=%d before=%d stale=%d%s'
            % (rv.get('cleared', 0), rv.get('upgraded', 0), rv.get('already', 0), rv.get('ignored', 0),
               (' (%s)' % rv['error']) if rv.get('error') else ''))
    except Exception as e:
        log('CourtListener: Call Mode bankruptcy taps not applied (%s). Those holds stay as they were.'
            % type(e).__name__)
    prog['stage'] = 'resolve'
    resolved = {}
    try:
        # Evidence clears/upgrades for possible holds. The local domicile rule always runs; the
        # debtor-address reads only use what the lead searches left, under the same deadline.
        resolved = resolve_possible(
            here=here, env=env, transport=transport, clock=clock, provider=provider, leads=leads,
            cache=cache, budget=budget, network=bool(ok_av and not time_stopped and clock.time() < deadline),
            max_requests=_resolve_max_requests(env, RESOLVE_NIGHTLY_REQ), deadline=deadline)
        log('CourtListener: possible holds resolved: domicile=%d debtor-address=%d upgraded=%d held=%d '
            'requests=%d' % (resolved.get('domicile', 0), resolved.get('addr_clear', 0),
                             resolved.get('upgraded', 0), resolved.get('held', 0), resolved.get('requests', 0)))
    except Exception as e:
        log('CourtListener: possible-hold resolver failed (%s). Those holds stay as they were.'
            % type(e).__name__)
    prog['stage'] = 'save'
    save_cache(cache)
    fields = _budget_fields(budget, clock.time())
    prog['stage'] = 'holds'
    overrides = load_overrides()
    hold_n = 0
    for k, ent in cache.items():
        if isinstance(ent, dict):
            op = entry_opinion(k, ent, overrides, clock.time())
            if op and op.get('blocks'):
                hold_n += 1
    prev, _ex = _load(status_path())
    try:
        prev_starved = int((prev or {}).get('starved_runs') or 0) if isinstance(prev, dict) else 0
    except (TypeError, ValueError):
        prev_starved = 0
    starved = (prev_starved + 1) if (reason == 'time_budget' and checked == 0 and needing > 0) else 0
    this_run_requests = sum(1 for t in budget.hits if t >= run_t0)
    write_status(pull_ok=bool(pull_ok), pull_t=clock.time(), pull_ts=_stamp(),
                 filings=len(items) if isinstance(items, dict) else 0,
                 leads_checked=checked, holds=hold_n, errors=errors, truncated=truncated_n,
                 provider='courtlistener' if provider.name == PROVIDER_COURTLISTENER else 'other',
                 reason=reason, needing_search=needing, searched_this_run=checked,
                 match_s=match_s, requests_this_run=this_run_requests, starved_runs=starved,
                 last_http_status=fail_status, pull_attempts=fail_attempts, pull_fail=fail_label,
                 resolve_domicile=resolved.get('domicile', 0), resolve_addr_clear=resolved.get('addr_clear', 0),
                 resolve_upgraded=resolved.get('upgraded', 0), resolve_held=resolved.get('held', 0),
                 resolve_requests=resolved.get('requests', 0),
                 **fields)
    log('CourtListener: status filings=%d checked=%d holds=%d errors=%d truncated=%d requests=%d' % (
        len(items) if isinstance(items, dict) else 0, checked, hold_n, errors, truncated_n,
        fields['requests_used']))
    return {'pull_ok': bool(pull_ok), 'checked': checked, 'holds': hold_n, 'errors': errors,
            'truncated': truncated_n, 'reason': reason}


def presend_check(case, here=HERE, env=None, transport=None, clock=None, provider=None,
                  max_wait=PRESEND_MAX_WAIT, page_cap=None):
    """One lead, just before a send. Returns {status, why, verdict}. Does not raise.

    max_wait defaults to a few seconds so the send bridge never sleeps out a minute
    window. Pass None to pace until the search finishes (the CLI does that)."""
    env = os.environ if env is None else env
    provider = provider or get_provider(env=env)
    clock = clock or Clock()
    transport = transport or urllib_transport
    try:
        import stay_gate
        key = stay_gate.pacer_key(case)
    except Exception:
        return {'status': 'error', 'why': 'stay gate could not key this case', 'verdict': ''}
    if not key:
        return {'status': 'unsearchable', 'why': 'case number cannot be keyed', 'verdict': ''}
    if cache_unreadable():
        # Not searched and not saved: save_cache would refuse, and the send gate already holds
        # every lead on an unreadable cache (gate_opinion).
        return {'status': 'error', 'why': 'federal bankruptcy cache is unreadable', 'verdict': ''}
    cache = load_cache()
    ent = cache.get(key)
    if isinstance(ent, dict) and not _needs_party_search(ent, clock.time()):
        return {'status': 'cached', 'why': '', 'verdict': ent.get('verdict') or ''}
    ok_av, why = provider.available(env)
    if not ok_av:
        write_status(reason='token_missing' if 'token missing' in why else 'provider_unavailable',
                     provider=provider.name if provider.name == PROVIDER_COURTLISTENER else 'other')
        return {'status': 'unavailable', 'why': why, 'verdict': ''}
    leads = load_leads(here)
    ld = leads.get(key)
    if ld is None:
        ld = {'key': key, 'case': str(case), 'county': '', 'owners_raw': []}
        # No owner on file: do not clear.
        put_entry(cache, key, [], False, False, 'no owner name on the lead — check cannot run', clock.time())
        save_cache(cache)
        return {'status': 'unsearchable', 'why': cache[key]['why'], 'verdict': cache[key]['verdict']}
    budget = load_budget(clock.time())
    try:
        entry = search_lead(ld, provider, transport, budget, clock, cache, max_wait=max_wait,
                            page_cap=page_cap, here=here)
    except TimeBudget as e:
        entry = {'err': str(e), 'why': str(e), 'verdict': 'unavailable'}
    save_cache(cache)
    fields = _budget_fields(budget, clock.time())
    err = entry.get('err') or ''
    cur = public_status()
    extra = {}
    if 'truncated' in err:
        extra['truncated'] = int(cur.get('truncated') or 0) + 1
    elif err:
        extra['errors'] = int(cur.get('errors') or 0) + 1
    write_status(leads_checked=int(cur.get('leads_checked') or 0) + 1, **extra, **fields)
    if entry.get('err'):
        err = entry['err']
        if '429' in err:
            status = 'rate_limit'
        elif 'budget' in err:
            status = 'budget'
        else:
            status = 'error'
        return {'status': status, 'why': entry['why'], 'verdict': entry.get('verdict') or ''}
    return {'status': 'searched', 'why': entry.get('why') or '', 'verdict': entry.get('verdict') or ''}


def resolve_lead(case, here=HERE):
    """The lead row for a case number. A Miami stem without the -CA-01 suffix matches that lead.
    None when nothing on file matches. Does not write the cache."""
    import stay_gate
    leads = load_leads(here)
    raw = str(case or '').strip()
    key = stay_gate.pacer_key(raw)
    if key and key in leads:
        return leads[key]
    stem = stay_gate.case_stem(raw)
    if not stem:
        return None
    matches = [ld for ld in leads.values() if stay_gate.case_stem(ld.get('case') or '') == stem]
    if not matches:
        return None
    ca = [ld for ld in matches if str(ld.get('case') or '').upper().endswith('-CA-01')]
    if len(ca) == 1:
        return ca[0]
    if len(matches) == 1:
        return matches[0]
    return ca[0] if ca else matches[0]


def case_report(case):
    """One public line: flagged, match type, bankruptcy case number. No party names."""
    try:
        import stay_gate
        key = stay_gate.pacer_key(case)
    except Exception:
        key = ''
    ent = load_cache().get(key) if key else None
    cases = []
    if isinstance(ent, dict):
        cases = [c for c in (ent.get('cases') or [])
                 if isinstance(c, dict) and c.get('open') and c.get('no')
                 and c.get('match') in ('exact', 'plausible')]
    match = 'none'
    if any(c.get('match') == 'exact' for c in cases):
        match = 'exact'
    elif cases:
        match = 'plausible'
    flagged = 'yes' if match != 'none' else 'no'
    nos = []
    for c in cases:
        if c.get('match') == match and c.get('no') not in nos:
            nos.append(str(c.get('no'))[:40])
    bk = ','.join(nos[:3]) if nos else '-'
    return '%s flagged=%s match=%s bk=%s' % (str(case).strip()[:40], flagged, match, bk)


def _crash_site(exc):
    """'file.py:123 func' for the innermost frame of exc. No values, no message."""
    tb = getattr(exc, '__traceback__', None)
    last = None
    while tb is not None:
        last = tb
        tb = tb.tb_next
    if last is None:
        return 'unknown'
    code = last.tb_frame.f_code
    return '%s:%d %s' % (os.path.basename(code.co_filename), last.tb_lineno, code.co_name)


def _crash_status(progress, exc):
    """Status fields for a nightly run that raised. The counters are this run's, not the last
    good run's: a crash that left yesterday's numbers in place read as a run that made no calls.
    pull_ok stays False so the bk-lookup alert still fires. holds is not recounted."""
    prog = progress if isinstance(progress, dict) else {}
    fields = {'pull_ok': False, 'pull_t': time.time(), 'pull_ts': _stamp(),
              'provider': 'courtlistener',
              'reason': 'crash:' + type(exc).__name__,
              'errors': int(prog.get('errors') or 0) + 1,
              'leads_checked': int(prog.get('checked') or 0),
              'truncated': int(prog.get('truncated') or 0)}
    if 'filings' in prog:
        fields['filings'] = int(prog.get('filings') or 0)
    else:
        items = load_filings().get('items') or {}
        fields['filings'] = len(items) if isinstance(items, dict) else 0
    budget = prog.get('budget')
    if budget is not None:
        try:
            fields.update(_budget_fields(budget, time.time()))
        except Exception:
            pass
    return fields


def main(argv=None, clock=None, transport=None, here=None):
    ap = argparse.ArgumentParser(description='Federal bankruptcy check (CourtListener)')
    ap.add_argument('--status', action='store_true')
    ap.add_argument('--case', action='append', default=[])
    ap.add_argument('--resolve-possible', action='store_true',
                    help='clear or harden possible holds with evidence (domicile, debtor address)')
    ap.add_argument('--offline', action='store_true', help='with --resolve-possible: no CourtListener reads')
    args = ap.parse_args(argv)
    if args.status:
        st = public_status()
        log('CourtListener status: ' + json.dumps(st, sort_keys=True))
        return 0
    if args.resolve_possible:
        clock = clock or Clock()
        res = resolve_possible(here=here or HERE, transport=transport, clock=clock, network=not args.offline,
                               deadline=clock.time() + max_runtime_s())
        if res.get('error'):
            log('Resolver: ' + res['error'])
            return 1
        log('Resolver: pairs=%d domicile=%d debtor-address=%d upgraded=%d held=%d requests=%d' % (
            res['pairs'], res['domicile'], res['addr_clear'], res['upgraded'], res['held'], res['requests']))
        for label, n in sorted(res['held_why'].items(), key=lambda kv: -kv[1]):
            log('  held %4d  %s' % (n, label))
        return 0
    cases = [str(c).strip() for c in (args.case or []) if str(c or '').strip()]
    if cases:
        # Pace the whole search and follow more pages than the send bridge will.
        root = here or HERE
        for case in cases:
            ld = resolve_lead(case, root)
            if ld is None:
                log('no lead for this case')
                continue
            presend_check(ld.get('case') or case, here=root, max_wait=None, clock=clock,
                          transport=transport, page_cap=CLI_PAGE_CAP)
            log(case_report(ld.get('case') or case))
        return 0
    progress = {}
    try:
        run_nightly(here=here or HERE, clock=clock, transport=transport, progress=progress)
    except TimeBudget:
        log('CourtListener: nightly run hit its time limit. Progress saved.')
        try:
            st, _exists = _load(pull_state_path())
            write_status(pull_ok=_pull_caught_up(st), pull_t=time.time(), pull_ts=_stamp(),
                         reason='time_budget', provider='courtlistener')
        except Exception:
            pass
    except Exception as e:
        # The class, the stage and the line say where it died. The exception text does not go
        # out: it can carry an owner name from a lead row or a filing.
        stage = str(progress.get('stage') or 'start')
        log('CourtListener: nightly run failed during %s (%s at %s). Leads that need the check '
            'stay held.' % (stage, type(e).__name__, _crash_site(e)))
        try:
            write_status(**_crash_status(progress, e))
        except Exception:
            pass
    _maybe_clerk_docket()
    return 0


def _maybe_clerk_docket():
    """The 5:30 refresh already runs this file. The clerk docket check rides along only when
    DEALFLOW_CLERK_BK=1. A failure here does not change this process's exit code."""
    try:
        import clerk_bk
        if not clerk_bk.enabled():
            return
        clerk_bk.run_nightly(here=HERE)
    except Exception:
        log('Clerk docket check failed. Broward and Palm Beach stay held while that check is on.')


if __name__ == '__main__':
    sys.exit(main())
