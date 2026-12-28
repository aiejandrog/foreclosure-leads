#!/usr/bin/env python
"""send_server.py -- localhost SMTP bridge for the Morning Worker.

The browser can't call SMTP directly. This is a tiny HTTP server (127.0.0.1 only) that accepts
POST /send requests from the tracker tab, does the real SMTP send via gmail.key, and writes
mail_sent.json. So a click of the worker's Email button becomes a REAL send, not "open Gmail
then click Send again."

WHY 127.0.0.1 ONLY (not 0.0.0.0): the bind address is the only security boundary here. On
127.0.0.1 only processes on THIS machine can reach it; nothing on the LAN, nothing from the
internet, nothing from anyone else's browser. Malware already on the machine can read gmail.key
directly, so this endpoint doesn't widen the attack surface -- it just automates what a human
sitting at the keyboard could already do.

HOW TO RUN:
    python send_server.py                    # binds 127.0.0.1:8823 by default
    python send_server.py --port 8824        # different port
    python send_server.py --limit 100        # override 50/day cap for a batch night

Leave the terminal open. The tracker tab talks to it. Close the terminal and the worker
gracefully falls back to opening Gmail compose (the pre-existing behavior).

ENDPOINTS:
    GET  /health   -> {"ok": true, "user": "you@gmail.com", "sent_today": 3, "cap": 50}
    POST /send     -> {"to","subj","body","meta":{"c","owner","addr","lang","portfolio","test"}}
                      returns {"ok": true, "message_id": "..."} or {"ok": false, "err": "..."}
                      Owner sends (no meta.test) are refused unless meta.c resolves to a case that
                      sale_history_cache.json affirmatively shows is NOT under an active §362 stay:
                      451 {"blocked": "stay_active" | "stay_no_case" | "stay_case_unresolvable" |
                      "stay_unverified", "skip": true}, or 503 {"blocked": "stay_data_unavailable"}.
                      A follow-up (the address was already mailed, or the subject is Re:/Fwd:/Fw:)
                      is refused unless DEALFLOW_FOLLOWUPS_ON is exactly 1. Unset, the response is
                      200 {"blocked": "followups_off", "dry_run": true} and nothing is written.
                      Any other value is 503 {"blocked": "followups_bad"}. First touches are not
                      gated by that switch. meta.test is not a follow-up.
    POST /notes    -> the tracker's full localStorage state {_dealflow_notes, device, notes,
                      workerLog, sentArchive}. Written atomically to worker_notes.json plus a
                      daily snapshot in worker_notes_snapshots/. This is how call dispositions,
                      statuses and the activity feed reach DISK — before this, the entire call
                      history of the business lived only inside one Chrome profile.
"""
import argparse
import datetime as dt
import json
import math
import mimetypes
import os
import re
import smtplib
import socket
import ssl
import sys
import threading

# Pages that may call the bridge from a browser (see Handler._auth). "null" is a local file page.
try:
    import board_url as _BU
    _ALLOWED_ORIGINS = ('/'.join(_BU.BOARD_URL.split('/')[:3]).lower(), 'null')
except ImportError:
    # a copy of this file run on its own (the test harnesses do that) has no board address to allow:
    # stricter, never looser
    _ALLOWED_ORIGINS = ('null',)
_ATTACH_EXT = ('.pdf', '.png', '.jpg', '.jpeg', '.docx')
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
KEY_FILE = os.path.join(HERE, 'gmail.key')
# The company login (alejandro@bsgflorida.com + app password). Preferred over gmail.key when
# present: it is the only login that can send AS the lane aliases in senders.json, because Gmail
# signs DKIM with the alias domain only for aliases registered under that account's Send-mail-as.
BSG_KEY_FILE = os.path.join(HERE, 'bsg_gmail.key')
SENDER_FILE = os.path.join(HERE, 'sender.json')
SENDERS_FILE = os.path.join(HERE, 'senders.json')     # lane -> From address + warm-up ramp
SENT_LEDGER = os.path.join(HERE, 'mail_sent.json')
OPTOUT_FILE = os.path.join(HERE, 'optouts.json')
NOTES_FILE = os.path.join(HERE, 'worker_notes.json')
NOTES_SNAP_DIR = os.path.join(HERE, 'worker_notes_snapshots')
# §362 stay source for the /send gate (stay_gate.py) and the refusal log it writes. See _stay_gate.
STAY_CACHE_FILE = os.path.join(HERE, 'sale_history_cache.json')
REFUSAL_LOG = os.path.join(HERE, 'send_refusals.jsonl')

_EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
# A threaded subject is a follow-up even when delivery evidence still calls the address new.
_THREADED_SUBJ = re.compile(r'(?i)^\s*(re|fwd|fw)\s*:')


def followups_status(env=None):
    """('on', '') | ('off', '') | ('bad', why) for DEALFLOW_FOLLOWUPS_ON.

    The key being absent is off: the caller lists the case and the step and
    sends nothing. The value must be exactly the characters 1 — no stripping,
    so '1 ' and 'true' are not on. Any other value, or an environment that
    cannot be read, is fail-closed. First-touch mail does not consult this.
    """
    if env is None:
        env = os.environ
    try:
        present = 'DEALFLOW_FOLLOWUPS_ON' in env
        raw = env.get('DEALFLOW_FOLLOWUPS_ON') if present else None
    except Exception as e:
        return 'bad', 'DEALFLOW_FOLLOWUPS_ON unreadable (%s)' % type(e).__name__
    if not present:
        return 'off', ''
    if raw == '1':
        return 'on', ''
    shown = repr(raw)
    if '@' in shown:
        shown = "'(redacted)'"
    elif len(shown) > 40:
        shown = shown[:37] + '...'
    return 'bad', 'DEALFLOW_FOLLOWUPS_ON is %s, not exactly 1' % shown


def threaded_subject(subject):
    return bool(_THREADED_SUBJ.match(str(subject or '')))


def followup_due(step, first_touch, subject=''):
    """True when this message is a follow-up the switch has to allow.

    A cadence step of 1 or later is always a follow-up, even if the address
    still looks like a first touch. A Re:/Fwd:/Fw: subject is a follow-up
    even on step 0. An unreadable step is treated as a follow-up. A cold
    first touch is not.
    """
    if threaded_subject(subject):
        return True
    if step is not None and str(step).strip() != '':
        try:
            return int(step) >= 1
        except (TypeError, ValueError):
            return True
    return not bool(first_touch)


def followup_block(first_touch, subject='', is_test=False, step=None):
    """None when the send may proceed. ('off'|'bad', why) when it must not.

    meta.test and outreach --test-to stay exempt: that mail goes to the operator.
    """
    if is_test:
        return None
    if not followup_due(step, first_touch, subject):
        return None
    mode, why = followups_status()
    if mode == 'on':
        return None
    return mode, why


def followup_list_line(case, step_number):
    """One dry-run line: a case number and a 1-based step. No address."""
    c = str(case or '').strip()
    if (not c) or ('@' in c) or any(ch.isspace() for ch in c):
        c = '-'
    try:
        n = int(step_number)
    except (TypeError, ValueError):
        n = 0
    if n < 1:
        n = 2
    return '%s %s' % (c, n)


def followup_step_number(meta=None, prior_sends=None):
    """1-based step for a dry-run line when the caller has no cadence index.

    An explicit numeric meta.step is the 0-based cadence index. With no
    step, prior ledger sends for the case plus one, and never below 2:
    a gated follow-up is at least the second note.
    """
    meta = meta if isinstance(meta, dict) else {}
    raw = meta.get('step')
    if raw is not None and str(raw).strip() != '':
        try:
            n = int(raw)
            return n + 1 if n >= 0 else 2
        except (TypeError, ValueError):
            return 2
    try:
        n = int(prior_sends or 0)
    except (TypeError, ValueError):
        n = 0
    return max(2, n + 1)


def _followup_prior_sends(case):
    """How many real email rows the ledger already has for this case. Counts only."""
    want = str(case or '').strip()
    if not want:
        return 0
    n = 0
    try:
        rows = _load_ledger()
    except Exception:
        return 0
    for row in rows:
        if str(row.get('case') or '').strip() != want:
            continue
        if row.get('message_id'):
            n += 1
    return n


_LEDGER_LOCK = threading.Lock()
_NOTES_LOCK = threading.Lock()


# ---------------------------------------------------------------- credential + sender loading
def _load_credentials():
    env_pw = (os.environ.get('GMAIL_APP_PASSWORD') or '').strip()
    key_file = BSG_KEY_FILE if os.path.exists(BSG_KEY_FILE) else KEY_FILE
    if not os.path.exists(key_file):
        return None, env_pw or None
    # PowerShell `echo "user:pw" > file` keeps the quotes; tolerate them rather than fail auth.
    raw = open(key_file, encoding='utf-8').read().strip().strip('"').strip("'")
    if ':' in raw:
        user, pw = raw.split(':', 1)
        user, pw = user.strip().lower(), pw.strip()
        if env_pw:
            pw = env_pw
        if _EMAIL_RE.match(user) and pw:
            return user, pw
    return None, None


def _load_sender():
    if not os.path.exists(SENDER_FILE):
        return {}
    try:
        return json.load(open(SENDER_FILE, encoding='utf-8'))
    except Exception:
        return {}


def _load_senders():
    """senders.json: which From address each Morning Worker lane uses, and the warm-up ramp.

    ADDED 2026-09-07. Until today every send left as the login account, which for a month was
    Alejandro's PERSONAL Gmail — 247 cold sends in the last four days from the address that owns
    Workspace admin, Search Console and the Business Profile. Two brand-adjacent domains now exist
    as Workspace alias domains with their own SPF/DKIM/DMARC, verified end-to-end (DKIM d= is the
    alias domain, no X-Google-Original-From). This map puts each lane on the domain whose
    reputation it deserves: a reply and a sale-inside-7-days message from the brand, the bulk
    ACTIVE lane from biscaynesolutionsgroup.com, the fresh-filing EARLY lane (largest, coldest)
    from bsgfl.com. Absent file = old behaviour. Returns {} on any error; callers treat {} as off."""
    if not os.path.exists(SENDERS_FILE):
        return {}
    try:
        d = json.load(open(SENDERS_FILE, encoding='utf-8'))
        return d if isinstance(d, dict) and isinstance(d.get('lanes'), dict) else {}
    except Exception:
        return {}


def _senders_active(user, cfg):
    """The lane map only applies when the LOGIN can send as the aliases. A personal-Gmail login
    would have its From silently rewritten by Google, so the map is off for it — and /health
    says so, rather than letting the operator believe the domains are in use."""
    if not (user and cfg):
        return False
    main = str(cfg.get('main_domain') or 'bsgflorida.com').lower()
    return user.lower().endswith('@' + main)


def _ramp_cap(cfg, from_addr, today=None):
    """Sends allowed today FROM this alias. Brand-domain addresses get the flat main_domain_cap;
    warming aliases get the ramp step for (today - ramp_start). The ramp's last row holds."""
    today = today or dt.date.today()
    main = str(cfg.get('main_domain') or 'bsgflorida.com').lower()
    if from_addr.lower().endswith('@' + main):
        return int(cfg.get('main_domain_cap') or 40)
    try:
        start = dt.date.fromisoformat(str(cfg.get('ramp_start')))
    except Exception:
        start = today
    if today < start:
        # Before the ramp opens the alias is warming only (warmup.py, company mailboxes). Zero cold
        # mail. Without this, a future ramp_start computed as "day 1" and allowed 5 a day at once —
        # which is exactly what pushing the date out was meant to stop (2026-09-08).
        return 0
    day = (today - start).days + 1
    cap = 0
    for row in cfg.get('ramp') or []:
        cap = int(row.get('per_day') or 0)
        if day <= int(row.get('through_day') or 0):
            break
    return cap


def _lane_from(cfg, lane, today=None):
    """The From address for this lane -- falling back to the main domain while the lane's own
    alias is still frozen at zero.

    WHY THE FALLBACK EXISTS (2026-09-11). ramp_start is 2026-09-21, so until then _ramp_cap()
    returns 0 for every warming alias. That is correct for reputation, but it silently took the
    LEADS down with it: on 09-11 twenty owners were eligible and nineteen were skipped with
    "biscaynesolutionsgroup.com at its warm-up cap for today (0/0)" -- while bsgflorida.com, which
    is warmed and allowed 40/day, had sent exactly ONE. The queue was not full. The domain was not
    hot. The lane map just pointed at a mailbox that cannot open for another ten days, and some of
    those owners have auctions inside that window.

    A lane whose alias is hard-zero today is not a deliverability decision, it is an outage. Route
    it to the main domain instead, where the 40/day cap still applies and still protects us.

    This is deliberately self-reverting: the moment ramp_start passes and _ramp_cap() returns a
    real number for the alias, the condition stops firing and each lane resumes its own domain
    with no config edit and nothing to remember. The main domain's own cap is unchanged, so this
    can never push bsgflorida.com past 40 -- it only stops us mailing NOBODY on days when the
    warming domains are shut.
    """
    lanes = cfg.get('lanes') or {}
    addr = (lanes.get(str(lane or '').lower()) or lanes.get('default') or '').strip().lower()
    if not _EMAIL_RE.match(addr):
        return ''
    main = str(cfg.get('main_domain') or 'bsgflorida.com').lower()
    if not addr.endswith('@' + main) and _ramp_cap(cfg, addr, today) == 0:
        fallback = (lanes.get('default') or '').strip().lower()
        # Only fall back to something that IS on the main domain; otherwise we would just swap one
        # frozen alias for another and report a confusing From address.
        if _EMAIL_RE.match(fallback) and fallback.endswith('@' + main):
            return fallback
    return addr


# ---- FIRST TOUCH FROM THE WARM-UP DOMAINS (2026-09-26) ---------------------------------------------
# senders.json "first_touch": a first-touch email (the recipient has never been mailed by this system)
# leaves ONLY from the addresses listed in first_touch.from, rotating between them, each under its own
# first-touch daily cap. bsgflorida.com (the main domain) took the 2026-09-19 bounces and RESTS from
# first touches; it still carries replies and follow-ups, and a follow-up leaves from whichever address
# last mailed that recipient so the thread stays on one sender (_thread_from).
#
# The cap reuses _ramp_cap: first_touch has its own ramp_start + ramp in the same shape as the alias
# ramp (or a flat per_day, default FIRST_TOUCH_DEFAULT_PER_DAY). The effective first-touch cap is the
# LOWER of that and the alias's own ramp cap, and every send from the alias (first touch or not) still
# counts against the alias ramp cap and the global caps, exactly as before. Absent first_touch block =
# the old lane mapping, unchanged.
#
# SLOW RESTART (see _bounce_health): while the post-#83 first-touch sample is still small, that
# effective cap is also held to FIRST_TOUCH_RESTART_CAP per sending domain. A ramp already under
# that number is not raised. A healthy sample lifts the extra ceiling and the ramp stands on its own.
FIRST_TOUCH_DEFAULT_PER_DAY = 10
FIRST_TOUCH_RESTART_CAP = FIRST_TOUCH_DEFAULT_PER_DAY


def _first_touch_cfg(cfg):
    ft = (cfg or {}).get('first_touch')
    return ft if isinstance(ft, dict) else {}


def _first_touch_senders(cfg):
    """The warm-up addresses first touches rotate across. The main domain is never one of them."""
    main = str((cfg or {}).get('main_domain') or 'bsgflorida.com').lower()
    out = []
    for x in _first_touch_cfg(cfg).get('from') or []:
        a = str(x or '').strip().lower()
        if _EMAIL_RE.match(a) and not a.endswith('@' + main) and a not in out:
            out.append(a)
    return out


def _first_touch_cap(cfg, addr, today=None):
    ft = _first_touch_cfg(cfg)
    if ft.get('ramp'):
        own = _ramp_cap({'main_domain': (cfg or {}).get('main_domain'),
                         'ramp_start': ft.get('ramp_start') or (cfg or {}).get('ramp_start'),
                         'ramp': ft.get('ramp')}, addr, today)
    else:
        try:
            own = int(ft.get('per_day', FIRST_TOUCH_DEFAULT_PER_DAY))
        except Exception:
            own = FIRST_TOUCH_DEFAULT_PER_DAY
    return max(0, min(own, _ramp_cap(cfg, addr, today)))


def _first_touch_sent_today(from_addr):
    """First-touch sends that left FROM this address today (ledger rows marked touch='first')."""
    today = dt.date.today().isoformat()
    return sum(1 for e in _load_ledger() if _first_touch_row_today(e, today)
               and str(e.get('from') or '').lower() == from_addr)


def _email_domain(addr):
    a = str(addr or '').strip().lower()
    if '@' not in a:
        return ''
    return a.rsplit('@', 1)[-1]


def _first_touch_row_today(e, today):
    return (e.get('d') == today and e.get('message_id') and not e.get('test_mode')
            and not e.get('error') and e.get('touch') == 'first')


def _first_touch_domain_sent_today(domain):
    """First-touch sends today from any address on this sending domain."""
    today = dt.date.today().isoformat()
    domain = str(domain or '').lower()
    if not domain:
        return 0
    return sum(1 for e in _load_ledger()
               if _first_touch_row_today(e, today) and _email_domain(e.get('from')) == domain)


# Passed when the caller already computed the restart ceiling. None means "no extra ceiling"
# (the post-cutoff sample is healthy and the warm-up ramp stands on its own). 0 means first
# touches are paused. A missing bounce list is NOT this None: it is unmeasured, and the
# slow-restart cap still applies.
_FT_CEILING_UNSET = object()


def _first_touch_status(cfg, today=None, ceiling=_FT_CEILING_UNSET):
    """[{addr, first_touch_today, first_touch_cap, sent_today, alias_cap}] per warm-up sender.

    `ceiling` is the slow-restart per-domain cap (or 0 when first touches are paused). It never
    raises the ramp: the number published here is the lower of the two."""
    if ceiling is _FT_CEILING_UNSET:
        ceiling = None      # no restart ceiling since 2026-11-13: each sender's own cap stands
    dom_counts = {}
    out = []
    for a in _first_touch_senders(cfg):
        cap = _first_touch_cap(cfg, a, today)
        extra = {}
        if ceiling is not None:
            cap = min(cap, max(0, int(ceiling)))
            dom = _email_domain(a)
            if dom not in dom_counts:
                dom_counts[dom] = _first_touch_domain_sent_today(dom)
            extra = {'domain_today': dom_counts[dom], 'domain_cap': int(ceiling)}
        out.append({'addr': a, 'first_touch_today': _first_touch_sent_today(a),
                    'first_touch_cap': cap,
                    'sent_today': _alias_sent_today(a), 'alias_cap': _ramp_cap(cfg, a, today),
                    **extra})
    return out


def _placement_paused(addr):
    """True when deliverability.placement_hold() holds this sender. A failure to ask is a hold."""
    try:
        import deliverability as _DV
        return bool(_DV.placement_hold(addr))
    except Exception:
        return True


def _pick_first_touch_from(cfg, today=None, ceiling=_FT_CEILING_UNSET):
    """Rotate: the sender with room under BOTH caps and the fewest first touches today (then fewest
    sends, then list order). ('' , status) when every sender is at a cap. Slots RESERVED by sends
    still in flight count as used (see _reserve_first_touch_from).

    During the slow restart, `ceiling` is also a per-domain cap: two addresses on one domain share
    it. A paused rule passes 0, and nothing is picked."""
    if ceiling is _FT_CEILING_UNSET:
        ceiling = None      # no restart ceiling since 2026-11-13: each sender's own cap stands
    st = _first_touch_status(cfg, today, ceiling=ceiling)
    day = dt.date.today().isoformat()
    with _FT_SLOT_LOCK:
        held = {a: n for (d, a), n in _FT_SLOTS.items() if d == day}
        dom_held = {}
        for (d, a), n in _FT_SLOTS.items():
            if d != day:
                continue
            dom = _email_domain(a)
            dom_held[dom] = dom_held.get(dom, 0) + n
    for x in st:
        x['first_touch_today'] += held.get(x['addr'], 0)
        x['sent_today'] += held.get(x['addr'], 0)
        if ceiling is not None and 'domain_today' in x:
            x['domain_today'] += dom_held.get(_email_domain(x['addr']), 0)
    room = []
    for i, x in enumerate(st):
        if x['first_touch_today'] >= x['first_touch_cap'] or x['sent_today'] >= x['alias_cap']:
            continue
        # A sender paused by the seed test is skipped, so the rotation moves to one that is not.
        if _placement_paused(x['addr']):
            continue
        if ceiling is not None and x.get('domain_today', 0) >= int(ceiling):
            continue
        room.append((x['first_touch_today'], x['sent_today'], i, x['addr']))
    return (min(room)[3] if room else ''), st


# SENDER-SLOT RESERVATION (#83 follow-up, Greptile P1, 2026-09-26). The in-flight claim protects the
# RECIPIENT; nothing protected the SENDER's capacity. Two concurrent first touches with one slot
# left both read the same ledger count, both picked that sender, and both sent before either
# ledger row existed: one over the cap. Pick-and-reserve is now one step under _FT_SLOT_LOCK, and
# the reservation is held until the ledger row that counts the send is written (then released:
# the ledger counts it from there). A send whose outcome is unknown (SMTP error after Gmail may
# have accepted it) or whose ledger write failed KEEPS its slot for the day -- counted high,
# never low. Keyed by day so yesterday's reservations never bind today.
_FT_SLOTS = {}
_FT_SLOT_LOCK = threading.Lock()


def _reserve_first_touch_from(cfg, today=None, ceiling=_FT_CEILING_UNSET):
    """Atomically pick a first-touch sender and reserve one slot on it. ('' , status) when full."""
    with _FT_RESERVE_LOCK:
        addr, st = _pick_first_touch_from(cfg, today, ceiling=ceiling)
        if addr:
            key = (dt.date.today().isoformat(), addr)
            with _FT_SLOT_LOCK:
                _FT_SLOTS[key] = _FT_SLOTS.get(key, 0) + 1
        return addr, st


def _release_first_touch_slot(addr):
    if not addr:
        return
    key = (dt.date.today().isoformat(), addr)
    with _FT_SLOT_LOCK:
        n = _FT_SLOTS.get(key, 0) - 1
        if n > 0:
            _FT_SLOTS[key] = n
        else:
            _FT_SLOTS.pop(key, None)


_FT_RESERVE_LOCK = threading.Lock()   # serialises pick+reserve (the pick reads the ledger)


def _thread_from(addr, cfg, user):
    """The address that last mailed this recipient, when the login can still send as it — so a
    follow-up stays in the same thread and on the same sender. '' when there is no such row."""
    a = (addr or '').strip().lower()
    ok_from = {str(v).strip().lower() for v in ((cfg or {}).get('lanes') or {}).values()}
    ok_from |= set(_first_touch_senders(cfg)) | {str(user or '').lower()}
    best, best_ts = '', ''
    for e in _load_ledger():
        if e.get('ch') != 'email' or not e.get('message_id') or e.get('test_mode'):
            continue
        if a not in {x.strip().lower() for x in [str(e.get('to') or '')] + str(e.get('bcc') or '').split(',')}:
            continue
        t = str(e.get('ts_utc') or e.get('d') or '')
        f = str(e.get('from') or '').strip().lower()
        if t >= best_ts and f in ok_from and _EMAIL_RE.match(f):
            best, best_ts = f, t
    return best


def _alias_sent_today(from_addr):
    """Real (non-test, non-failed) sends that left FROM this alias today, off the ledger."""
    today = dt.date.today().isoformat()
    n = 0
    for e in _load_ledger():
        if (e.get('d') == today and str(e.get('from') or '').lower() == from_addr
                and e.get('message_id') and not e.get('test_mode') and not e.get('error')):
            n += 1
    return n


def _optout_set():
    """The DO-NOT-CONTACT ledger, correctly UNWRAPPED. optouts.json is an envelope
    {_dealflow_notes, exported, device, notes:{...}} whose `notes` dict is keyed by EITHER a case
    number OR '@'+email. Returns two lowercased sets: (cases, emails). 2026-08-19 stress test: the
    bridge /send — the live auto-email chokepoint — consulted this ledger NOWHERE, so a server-side
    or second-entry send to an owner who filed a written STOP had no backstop at all. The client
    worker gates are the primary defense; this is the one that cannot be bypassed."""
    try:
        from optout_sync import OptSet
    except Exception:
        OptSet = set        # no hashing helper next to the bridge: raw keys still match
    cases, emails = OptSet(), OptSet()
    try:
        d = json.load(open(OPTOUT_FILE, encoding='utf-8'))
    except Exception:
        return cases, emails
    notes = d.get('notes') if isinstance(d, dict) else (d if isinstance(d, dict) else {})
    if isinstance(d, list):                       # tolerate a bare-list legacy shape
        for x in d:
            s = str(x).strip().lower()
            (emails if '@' in s else cases).add(s.lstrip('@'))
        return cases, emails
    for k, v in (notes or {}).items():
        if not v:
            continue
        s = str(k).strip().lower()
        if s.startswith('@') or '@' in s:
            emails.add(s.lstrip('@'))
        else:
            cases.add(s)
            # An older phone key saved with punctuation or a leading 1 ('#(305) 555-0100') also
            # stands as '#' + 10 digits, the form /text looks up. Hashed keys (letters) are skipped.
            if s.startswith('#') and not re.search(r'[^0-9()+.\-\s]', s[1:]):
                _d = re.sub(r'\D', '', s)
                if len(_d) == 11 and _d[0] == '1':
                    _d = _d[1:]
                if _d:
                    cases.add('#' + _d)
        # 2026-09-05 (desktop finding): a case-keyed opt-out can carry the person's email only in
        # its VALUE (Hendy: live address in the note text, never a key). Keys-only harvesting left
        # that person protected by case match alone — a second property or a re-scraped case id
        # slips the email check entirely. Harvest every address in the value too; over-suppression
        # is the correct failure direction for a DO-NOT-CONTACT list.
        if isinstance(v, (dict, list)):
            for m in re.findall(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+', json.dumps(v)):
                emails.add(m.lower())
    # Rep-logged DNC (board/phone notes) gates email too, even before the nightly sweep ledgers it
    # (2026-09-25). Read-only union with the ledger; the ledger stays the record.
    try:
        from optout_sync import notes_dnc_keys
        for _k in notes_dnc_keys():
            if _k.startswith('@'):
                emails.add(_k.lstrip('@'))
            elif not _k.startswith('#'):
                cases.add(_k)
    except Exception:
        pass
    return cases, emails


# OPERATOR RECIPIENTS FOR meta.test (2026-10-12). meta.test comes from the request body, and it
# skips the stay gate, the case and same-owner opt-out checks, the deliverability gate, the bounce
# breaker and the 24h dedupe. Until today nothing checked who a test send went to, so any client
# that set the flag could mail an owner past every one of those. The flag now counts only when
# every recipient is one of ours: the advisor (Brief Jesse, tracker_template.html _JESSE; the same
# set as call_mode.ADVISOR_EMAILS) or the sending login itself (self smoke-tests). A test flag on a
# send to anyone else is refused outright, never downgraded and never sent.
try:
    import footprint as _footprint
except ImportError:   # a sandbox that stages a fixed module list (tests do): no config means NO advisor
    _footprint = None
ADVISOR_EMAILS = frozenset(_footprint.advisor_emails() if _footprint else ())   # untracked footprint.local.json; empty = nobody


def _operator_recipients(addrs, login=None):
    """True when every address in addrs is the advisor or the sending login. Empty is False."""
    own = set(ADVISOR_EMAILS) | (_footprint.advisor_emails() if _footprint else set())   # live: a local-config edit needs no restart
    if login:
        own.add(str(login).strip().lower())
    rc = [str(a).strip().lower() for a in addrs if str(a).strip()]
    return bool(rc) and all(a in own for a in rc)


OPTOUT_MAX_AGE_DAYS = float(os.environ.get('DEALFLOW_OPTOUT_MAX_AGE_DAYS', '2'))


def _optout_age_days():
    """Age of the DO-NOT-CONTACT ledger in days, or None when the file is missing.

    2026-09-05: the desktop bridge sent 746 emails across three send-days through an optouts.json
    frozen at 08-22 — every laptop-side STOP recorded after that date was invisible to its gate.
    The gate itself worked; it was reading a two-week-old ledger. Checking the ledger's AGE is the
    guard that would have stopped all three send-days, and it needs no cross-machine sync to work.
    Fail-closed: a MISSING ledger reads as infinitely stale, never as 'no opt-outs'."""
    try:
        return (time.time() - os.path.getmtime(OPTOUT_FILE)) / 86400.0
    except OSError:
        return None


def _optout_readable():
    """True only when optouts.json parses as an object or a list.

    A missing file is not readable (the age gate already blocks owner sends on it). Corrupt JSON
    is not readable either: _optout_set() used to swallow that and return an empty set, which is
    a pass, and a pass against a ledger we cannot read is how a STOP gets mailed. Fail closed."""
    try:
        with open(OPTOUT_FILE, encoding='utf-8') as fh:
            d = json.load(fh)
    except Exception:
        return False
    return isinstance(d, (dict, list))


def _text_hold():
    """(held, why) from text_hold.text_hold(). Texting only — never consulted by /send.

    2026-10-07: Quo is gone, so there is no vendor inbox to scan. Texts go out as plain SMS from
    the phone, replies come back to the phone, and a stop there is ledgered through /notes. What
    texting is held on now is that ledger: missing, unreadable, or stale holds. An import failure
    holds too. Today's 07:15 opt-out sync must also be confirmed, the same gate /send holds email
    on: a list kept fresh by local writes alone can still be missing the other machine's stops."""
    try:
        import text_hold as _TH
        held, why = _TH.text_hold(OPTOUT_FILE)
        if held:
            return True, (why or '')
        sv = _sync_verdict()
        if not sv.get('ok'):
            return True, ('HOLD texting: today\'s 07:15 opt-out sync is not confirmed (%s). '
                          'Run run-optout-sync.bat (or python morning_sync.py) on this computer.'
                          % str(sv.get('reason') or 'no verdict')[:160])
        return False, ''
    except Exception as e:
        return True, ('HOLD texting — the do-not-contact check could not be evaluated (%s). '
                      'Email is not held by this.' % str(e)[:80])


def _stay_gate(case):
    """§362 verdict for one case from sale_history_cache.json -- never from the board payload.

    ADDED 2026-09-26. /send took the board's word that a case was workable, and a board is only as
    fresh as its last build: three Miami cases were emailed under a live bankruptcy stay the week
    of 2026-09-21. The verdict is stay_gate.check() (same predicate outreach_email / outreach_mail
    apply), re-read whenever the cache file changes. If stay_gate cannot even be imported the send
    is refused -- a missing gate is not a passed one."""
    try:
        import stay_gate as _SG
    except Exception as e:
        return {'ok': False, 'code': 'stay_data_unavailable', 'case': str(case or ''),
                'matched': [], 'bd': '', 'sl': '',
                'why': 'stay_gate.py could not be imported (%s)' % str(e)[:120]}
    v = _SG.check(case, STAY_CACHE_FILE)
    if v.get('bk_need') and not v.get('ok'):
        # CourtListener is the federal provider (PACER registration is parked). One party search
        # now, under the free-account rate budget. No token, a 429, or a spent budget leaves the
        # refusal in place. A missing module (an older tree) falls through to the PACER check.
        try:
            import bk_lookup as _BK
            br = _BK.presend_check(case, here=HERE, max_wait=_BK.PRESEND_MAX_WAIT)
        except Exception as e:
            br = {'status': 'error', 'why': 'bk_lookup.py could not run (%s)' % str(e)[:120]}
        v = _SG.check(case, STAY_CACHE_FILE)
        v['bk_presend'] = br.get('status') or 'error'
        if not v.get('ok') and br.get('why'):
            v['why'] = '%s [CourtListener: %s]' % (v.get('why') or '', str(br.get('why'))[:160])
    if v.get('ok') or not v.get('pacer_need'):
        return v
    # PRE-SEND PACER CHECK (2026-09-26, free tier). A lead with no Miami-Dade stem (Broward, Palm
    # Beach, lis pendens without a Miami-Dade docket) has PACER as its only stay source, and on the
    # free tier nobody searches it in bulk. So when the gate says a fresh per-lead search could change
    # the answer, pacer_stay.presend_check() does ONE search now -- under the daily pre-send cap, the
    # $25 quarter cap and #74's monthly cap -- caches the verdict for 14 days, and the gate decides
    # again from the cache. PACER off, budget spent, an error, or anything but a clean clear: the
    # refusal stands, with the same code and log line as before.
    try:
        import pacer_stay as _PS
        r = _PS.presend_check(case, here=HERE)
    except Exception as e:
        r = {'status': 'error', 'why': 'pacer_stay.py could not run (%s)' % str(e)[:120]}
    if r.get('status') in ('searched', 'index_hit', 'unsearchable'):
        v = _SG.check(case, STAY_CACHE_FILE)
    v['pacer_presend'] = r.get('status') or 'error'
    if not v.get('ok'):
        v['why'] = '%s [PACER pre-send: %s%s]' % (v.get('why', ''), v['pacer_presend'],
                                                 (' -- ' + str(r.get('why'))[:160]) if r.get('why') else '')
    return v


def _stay_health():
    try:
        import stay_gate as _SG
        return _SG.health(STAY_CACHE_FILE)
    except Exception as e:
        return {'ok': False, 'err': 'stay_gate.py could not be imported (%s)' % str(e)[:120],
                'cases': 0, 'active': 0}


def _log_refusal(rec):
    """Append one refused send to send_refusals.jsonl. The autostart bridge runs under pythonw.exe,
    where stderr is None and log_message() prints nowhere, so without this file a refusal would be
    invisible after the fact. Case number and reason only -- no recipient address. Never raises."""
    try:
        with _NOTES_LOCK:
            with open(REFUSAL_LOG, 'a', encoding='utf-8') as f:
                f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    except Exception:
        pass


def _load_ledger():
    if not os.path.exists(SENT_LEDGER):
        return []
    try:
        data = json.load(open(SENT_LEDGER, encoding='utf-8'))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _ledger_unreadable():
    """True when mail_sent.json exists and is not a JSON list.

    A missing file is an empty history. A file that will not parse, or that parses as something
    other than a list, used to take the same path as a missing file: `_load_ledger()` returns
    [] and every cap and the bounce cohort read as zero. First touches hold on that (see /send).
    Callers that only need the rows still get [] from `_load_ledger()`."""
    if not os.path.exists(SENT_LEDGER):
        return False
    try:
        data = json.load(open(SENT_LEDGER, encoding='utf-8'))
    except Exception:
        return True
    return not isinstance(data, list)


class LedgerUnreadable(RuntimeError):
    """mail_sent.json exists but would not read as a list after retries."""


def read_ledger_strict(path, tries=5, wait=0.2):
    """The rows, [] for a missing file. A file that EXISTS and will not read is retried, then
    raises: a moment's lock by antivirus or OneDrive must never read as an empty history, because
    the writer would then save a one-row file over every past send."""
    if not os.path.exists(path):
        return []
    last = None
    for i in range(tries):
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, list):
                raise ValueError('not a list')
            return data
        except (OSError, ValueError) as e:
            last = e
            time.sleep(wait * (i + 1))
    raise LedgerUnreadable('%s exists but will not read (%s). Not rewritten.'
                           % (os.path.basename(path), str(last)[:120]))


class ledger_file_lock(object):
    """One lock for every process that rewrites mail_sent.json (bridge, outreach_email, cadence,
    ledger_sync). Each of them reads the file, adds rows and replaces it, so two at once lose a
    row for a delivered email. The lock is a file created with O_EXCL beside the ledger; one left
    behind by a killed process is taken over after `stale` seconds."""

    def __init__(self, path, timeout=30.0, stale=120.0):
        self.lk, self.timeout, self.stale, self.held = path + '.lock', timeout, stale, False

    def __enter__(self):
        end = time.time() + self.timeout
        while True:
            try:
                os.close(os.open(self.lk, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                self.held = True
                return self
            except (FileExistsError, PermissionError):
                # WINDOWS (2026-11-15, flaky "four writers" test): a lock file another writer just
                # removed stays "delete pending" while any handle is open on it (antivirus, indexer),
                # and creating it again in that window fails with PermissionError, not
                # FileExistsError. It means the same thing: someone has it or is letting go. Wait.
                try:
                    if time.time() - os.path.getmtime(self.lk) > self.stale:
                        os.remove(self.lk)
                        continue
                except OSError:
                    pass
                if time.time() > end:
                    raise LedgerUnreadable('%s is held by another process.' % os.path.basename(self.lk))
                time.sleep(0.1)

    def __exit__(self, *exc):
        # A scanner holding the lock file open makes the remove fail for a moment. Swallowing that
        # left the lock behind, and every other writer then waited out the 30 s timeout. Retry.
        if self.held:
            for attempt in range(10):
                try:
                    os.remove(self.lk)
                    break
                except FileNotFoundError:
                    break
                except OSError:
                    time.sleep(0.05 * (attempt + 1))
            self.held = False
        return False


def replace_ledger(path, rows, tries=6):
    """Write `rows` over the ledger through a .tmp and os.replace, retrying the short Windows
    PermissionError a reader causes. On a lasting failure the .tmp is left in place: it holds the
    complete ledger and can be promoted by hand. Call with the lock held."""
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(rows, f, indent=2, ensure_ascii=False)
    last = None
    for attempt in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as e:
            last = e
            time.sleep(0.25 * (attempt + 1))
    raise RuntimeError('%s is locked by another process (%s). The complete ledger is in %s; promote '
                       'it by hand.' % (os.path.basename(path), last, os.path.basename(tmp)))


def append_ledger_row(path, entry):
    """Add one row for an email that has ALREADY gone out. If the ledger will not read, the row is
    parked in <ledger>.pending.jsonl and the error is raised: history is kept, the row is not lost,
    and the next good append folds parked rows back in."""
    pend = path + '.pending.jsonl'
    try:
        with ledger_file_lock(path):
            log = read_ledger_strict(path)
            parked = []
            if os.path.exists(pend):
                with open(pend, encoding='utf-8') as f:
                    for line in f:
                        try:
                            parked.append(json.loads(line))
                        except ValueError:
                            pass
            replace_ledger(path, log + parked + [entry])
            if parked:
                os.remove(pend)
    except LedgerUnreadable:
        with open(pend, 'a', encoding='utf-8') as f:
            f.write(json.dumps(entry, ensure_ascii=False) + chr(10))
        raise


def _append_ledger(entry):
    """One row for a delivered email. _LEDGER_LOCK covers this process's threads;
    append_ledger_row's file lock covers the other programs that write the same file."""
    with _LEDGER_LOCK:
        append_ledger_row(SENT_LEDGER, entry)


def _note_time(n):
    """Newest activity on one case note, as an epoch-ms int. Reads MAX over touches and dials
    rather than the last array element: the client sorts touches by a bare `d` date, which shoves
    every undated touch to index 0 and can make the 'last' entry OLDER than one before it."""
    best = 0
    if not isinstance(n, dict):
        return 0
    for arr in (n.get('touches') or [], n.get('dials') or []):
        for x in arr:
            if not isinstance(x, dict):
                continue
            try:
                t = int(x.get('tsu') or 0)
            except Exception:
                t = 0
            if t > best:
                best = t
    return best


_ARRAY_KEYS = (
    ('touches', lambda t: (str(t.get('ts') or t.get('d') or ''), str(t.get('ch') or ''),
                           str(t.get('out') or ''))),
    ('dials',   lambda d: (str(d.get('ts') or ''), str(d.get('ph4') or ''))),
    ('optlog',  lambda o: (str(o.get('ts') or ''), str(o.get('act') or ''), str(o.get('src') or ''))),
)
_STATUS_RANK = {'DO NOT CONTACT': 3, 'Dead': 2}
_AFTER_YES_KEYS = ('nextStep', 'next', 'equityVerified', 'keepOrSell', 'stageAt', 'afterYesAt')
_AFTER_YES_STAGES = ('Appointment', 'Offer made', 'Under contract', 'Assigned', 'CLOSED')


def _merge_note(cur, inc):
    """Union one case's note. Mirrors the client's _mergeLead: additive arrays, sticky suppression
    flags, and a scalar only ever taken from the side with newer activity. Nothing is ever deleted —
    a merge that can drop a touch is a merge that can un-suppress someone who opted out."""
    cur = cur if isinstance(cur, dict) else {}
    inc = inc if isinstance(inc, dict) else {}
    out = dict(cur)
    added = 0
    for field, keyf in _ARRAY_KEYS:
        a = [x for x in (cur.get(field) or []) if isinstance(x, dict)]
        b = [x for x in (inc.get(field) or []) if isinstance(x, dict)]
        if not a and not b:
            continue
        seen, merged = set(), []
        for x in a + b:
            try:
                k = keyf(x)
            except Exception:
                k = repr(x)
            if k in seen:
                continue
            seen.add(k)
            merged.append(x)
        added += max(0, len(merged) - len(a))
        out[field] = merged
    # Owner emails pasted from Whitepages (notes.wpe, plain strings): union, lower-cased, order kept.
    # Before 2026-11-18 this fell through to newer-wins, so a second address saved on another phone
    # never reached the disk copy (_e2ewiringtest D15). The Morning Worker now sends to these.
    a, b = cur.get('wpe') or [], inc.get('wpe') or []
    if a or b:
        _we = []
        for x in list(a) + list(b):
            e = str(x or '').strip().lower()
            if '@' in e[1:] and e not in _we:
                _we.append(e)
        out['wpe'] = _we
    # Relative / not-sure emails from a whole-page Whitepages capture (notes.wpre, [{e, k, ts, by}]):
    # union by address, 'r' wins over 'u'. Log only: nothing on this bridge sends to them.
    a, b = cur.get('wpre') or [], inc.get('wpre') or []
    if a or b:
        _qm, _qo = {}, []
        for x in list(a) + list(b):
            if not isinstance(x, dict):
                continue
            e, k = str(x.get('e') or '').strip().lower(), x.get('k')
            if '@' not in e[1:] or k not in ('r', 'u'):
                continue
            if e in _qm:
                if k == 'r':
                    _qm[e]['k'] = 'r'
                continue
            _qm[e] = dict(x, e=e)
            _qo.append(_qm[e])
        out['wpre'] = _qo
    for field in ('badph', 'dntph'):
        a, b = cur.get(field) or [], inc.get(field) or []
        if a or b:
            # UNION ONLY. A merge must never resurrect a number someone retired.
            out[field] = sorted({str(x) for x in list(a) + list(b)})
    # Numbers tagged Relative / Not sure in Call Mode (notes.wpr, [{n, k: 'r'|'u', ts, by}], 2026-11-03).
    # Union by number so neither phone's tag is lost; 'r' (relative) wins over 'u'. Call only: nothing
    # on this bridge reads wpr as an owner number.
    a, b = cur.get('wpr') or [], inc.get('wpr') or []
    if a or b:
        _rm, _ro = {}, []
        for x in list(a) + list(b):
            if not isinstance(x, dict):
                continue
            d = re.sub(r'\D', '', str(x.get('n') or ''))[-10:]
            k = x.get('k')
            if len(d) != 10 or k not in ('r', 'u'):
                continue
            if d in _rm:
                if k == 'r':
                    _rm[d]['k'] = 'r'
                continue
            _rm[d] = dict(x, n=d)
            _ro.append(_rm[d])
        out['wpr'] = _ro
    # Call Mode "Bankruptcy check" taps (notes.bkrev = {case number: {d: 'not'|'is', ts, by}}, 2026-12-06).
    # Union by bankruptcy case number so a second case decided on another push is not dropped by the
    # fill-only loop below; 'is' (it's them) wins over 'not' and is never undone. bk_review.py
    # --from-notes reads the result.
    a, b = cur.get('bkrev'), inc.get('bkrev')
    if isinstance(a, dict) or isinstance(b, dict):
        rv = {}
        for src in (a if isinstance(a, dict) else {}, b if isinstance(b, dict) else {}):
            for no, v in src.items():
                if not isinstance(v, dict) or v.get('d') not in ('not', 'is'):
                    continue
                if no not in rv or (v.get('d') == 'is' and rv[no].get('d') != 'is'):
                    rv[no] = v
        out['bkrev'] = rv
    for field in ('optout', 'wrongown'):
        a, b = cur.get(field), inc.get(field)
        if a and b:
            out[field] = min(a, b) if (isinstance(a, str) and isinstance(b, str)) else (a or b)
        elif a or b:
            out[field] = a or b
    ct, it = _note_time(cur), _note_time(inc)
    cs, ins_ = str(cur.get('status') or ''), str(inc.get('status') or '')
    cr, ir = _STATUS_RANK.get(cs, 1 if cs else 0), _STATUS_RANK.get(ins_, 1 if ins_ else 0)
    # A hard suppression outranks anything; otherwise the side with newer activity wins.
    if ir > cr or (ir == cr and ins_ and it > ct):
        out['status'] = ins_
    if inc.get('cooldownH') is not None and (it >= ct or cur.get('cooldownH') is None):
        out['cooldownH'] = inc.get('cooldownH')
    # AFTER THE YES (2026-10-29). Call Mode's "After the yes" panel writes the stage (status), stageAt,
    # nextStep, equityVerified, keepOrSell and afterYesAt as ONE unit. The fill-only loop below would keep
    # an OLD nextStep forever and the activity-time rule above can keep an old stage, so the unit follows
    # the larger afterYesAt. A hard suppression (DO NOT CONTACT / Dead, from either side) is never
    # overridden and never given a next step: the status stays and the unit is left alone.
    try:
        cay, iay = int(cur.get('afterYesAt') or 0), int(inc.get('afterYesAt') or 0)
    except Exception:
        cay, iay = 0, 0
    _dead = str(out.get('status') or '') in ('DO NOT CONTACT', 'Dead')
    if iay > cay and not _dead:
        for k in ('nextStep', 'equityVerified', 'keepOrSell'):
            if k in inc:
                out[k] = inc[k]
            else:
                out.pop(k, None)
        sa = dict(inc['stageAt']) if isinstance(inc.get('stageAt'), dict) else {}
        for k, v in (cur['stageAt'].items() if isinstance(cur.get('stageAt'), dict) else []):
            if k not in sa or str(v) < str(sa[k]):
                sa[k] = v
        if sa:
            out['stageAt'] = sa
        out['afterYesAt'] = iay
        ns = inc.get('nextStep')
        if isinstance(ns, dict) and ns.get('date'):
            out['next'] = ns['date']
        if ins_ in _AFTER_YES_STAGES:
            out['status'] = ins_
    elif cay > iay and not _dead and cs in _AFTER_YES_STAGES:
        out['status'] = cs        # the stored save is newer: an older push does not walk the stage back
    # EQUITY RE-ROUTE (2026-11-05, Call Mode's "Next step"): `route` is one unit and the larger ts wins
    # whole, like the board's _mergeLead. `atty` (the owner has an attorney: never routed) is a sticky
    # date, earliest wins, never cleared.
    def _rts(n):
        x = n.get('route')
        if not isinstance(x, dict):
            return -1
        try:
            return int(x.get('ts') or 0)
        except Exception:
            return 0
    if _rts(inc) > _rts(cur):
        out['route'] = inc['route']
    a, b = cur.get('atty'), inc.get('atty')
    if a or b:
        out['atty'] = min(str(a), str(b)) if (a and b) else (a or b)
    for k, v in inc.items():
        if k in out or k in ('touches', 'dials', 'optlog', 'badph', 'dntph', 'status', 'cooldownH', 'wpr', 'route', 'atty',
                             'bkrev'):
            continue
        if _dead and k in _AFTER_YES_KEYS:
            continue          # a suppressed lead is not handed a next step by a fill
        out[k] = v
    return out, added


def _merge_payload(cur, inc):
    """Union two whole note payloads. Returns (merged, stats)."""
    cn = (cur or {}).get('notes') or {}
    inn = (inc or {}).get('notes') or {}
    merged_notes = dict(cn)
    new_cases, new_rows = 0, 0
    for case, n in inn.items():
        if case not in merged_notes:
            merged_notes[case] = n
            new_cases += 1
            if isinstance(n, dict):
                new_rows += len(n.get('touches') or []) + len(n.get('dials') or [])
            continue
        merged_notes[case], added = _merge_note(merged_notes[case], n)
        new_rows += added
    out = dict(cur or {})
    out.update({k: v for k, v in (inc or {}).items() if k not in ('notes',)})
    out['notes'] = merged_notes
    for field, keyf in (('workerLog', lambda x: json.dumps(x, sort_keys=True)),
                        ('sentArchive', lambda x: json.dumps(x, sort_keys=True))):
        a = (cur or {}).get(field) or []
        b = (inc or {}).get(field) or []
        if not a and not b:
            continue
        seen, merged = set(), []
        for x in a + b:
            try:
                k = keyf(x)
            except Exception:
                k = repr(x)
            if k in seen:
                continue
            seen.add(k)
            merged.append(x)
        out[field] = merged
    return out, {'new_cases': new_cases, 'new_rows': new_rows}


def _richness(payload):
    """A rough 'how much real call history is in here' score. An empty / fresh browser still carries
    ~1 note (the opt-out ledger auto-bakes on every load), so counting notes alone isn't enough —
    weight actual activity (touches + the worker log + the sent archive)."""
    notes = (payload or {}).get('notes') or {}
    touches = 0
    for n in notes.values():
        if isinstance(n, dict):
            # dials counted too (2026-09-10): a phone whose whole contribution is 193 dial rows
            # scored ZERO here, so its push could never win and its work never reached disk.
            touches += len(n.get('touches') or []) + len(n.get('dials') or [])
    return len(notes) + touches + len((payload or {}).get('workerLog') or []) \
        + len((payload or {}).get('sentArchive') or [])


# Result of the LAST _write_notes call, so the handler can tell the client the truth instead of a
# hardcoded 'saved': True. The shrink guard below can legitimately REFUSE a push — 17 real device
# pushes were refused this month (one holding 496 notes) and every one returned 200/saved:true, so
# the person at that device believed their work was backed up. Refusing is right; lying is not.
_WROTE = {'ok': True, 'cur': 0, 'inc': 0}


def _write_notes(payload):
    """Atomic write of the tracker's localStorage state + one snapshot file per day.

    MERGE, not richest-wins and not last-write-wins (changed 2026-09-10).

    127.0.0.1 keeps the LAN out, but it does not keep out a second browser profile, a fresh browser
    with empty localStorage, or an automated test tab on the same machine — any of those pushes
    near-empty state, and plain last-write-wins lets it CLOBBER the real call history (that happened
    on 2026-08-03). The fix was richest-wins: accept a push only if `_richness(inc) >= _richness(cur)`.

    That guard was wrong in a way that took three weeks to show. Richness is a TOTAL ORDER imposed on
    a PARTIAL one. Two devices legitimately hold different work — measured here on 2026-09-10, the
    incoming push carried ~390 cases the backup did not have while the backup held ~645 the push did
    not, so NEITHER was a superset and a single winner had to destroy real outcomes either way. The
    comparison duly refused every push from 2026-08-20 onward; the backup froze for three weeks and
    the only trace was a pile of rejected_*.json nobody reads.

    Union instead. Additive touches/dials/optlog, unioned badph/dntph, sticky optout/wrongown, and a
    scalar only ever taken from the side with newer activity. Nothing is deleted, so a thin push can
    contribute its new outcomes without being able to erase anything — which is what the richness
    guard was protecting against in the first place. A deliberate deletion sets `allow_shrink` and
    replaces wholesale. The incoming payload is snapshotted before every merge, so it is reversible.
    """
    with _NOTES_LOCK:
        os.makedirs(NOTES_SNAP_DIR, exist_ok=True)
        inc = payload or {}
        inc_rich = _richness(inc)
        inc_dev = str(inc.get('device') or '')
        # cur_rich MUST be bound before the try: it used to be assigned only inside
        # `if os.path.exists(NOTES_FILE)` and read unconditionally below, so the FIRST push on any
        # machine without a backup yet raised NameError -> 500 'write failed'. A fresh laptop never
        # backed up at all, and the failure looked like a network problem.
        cur, cur_rich = {}, 0
        try:
            if os.path.exists(NOTES_FILE):
                cur = json.load(open(NOTES_FILE, encoding='utf-8')) or {}
                cur_rich = _richness(cur)
        except Exception:
            cur, cur_rich = {}, 0     # unreadable/corrupt backup — a good push should heal it
        # Snapshot the INCOMING push before touching anything, so every merge is reversible.
        try:
            inb = os.path.join(NOTES_SNAP_DIR, 'incoming_%s_%s.json'
                               % (dt.date.today().isoformat(), (inc_dev or 'nodev')[:24]))
            with open(inb, 'w', encoding='utf-8') as f:
                f.write(json.dumps(inc, indent=1, ensure_ascii=False))
        except Exception:
            pass
        if inc.get('allow_shrink') or not cur:
            merged, stats = inc, {'new_cases': 0, 'new_rows': 0}
        else:
            merged, stats = _merge_payload(cur, inc)
        raw = json.dumps(merged, indent=1, ensure_ascii=False)
        _WROTE['ok'] = True
        _WROTE['cur'] = cur_rich
        _WROTE['inc'] = inc_rich
        _WROTE['out'] = _richness(merged)
        _WROTE['new_cases'] = stats['new_cases']
        _WROTE['new_rows'] = stats['new_rows']
        tmp = NOTES_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(raw)
        os.replace(tmp, NOTES_FILE)
        snap = os.path.join(NOTES_SNAP_DIR, 'worker_notes_%s.json' % dt.date.today().isoformat())
        tmp2 = snap + '.tmp'
        with open(tmp2, 'w', encoding='utf-8') as f:
            f.write(raw)
        os.replace(tmp2, snap)
    return len(raw)


def _sent_today_count():
    today = dt.date.today().isoformat()
    return sum(1 for e in _load_ledger()
               if e.get('ch') == 'email' and str(e.get('d') or '') == today)


BOUNCE_WINDOW_DAYS = 7
BOUNCE_CEILING = 0.10     # refuse bulk outreach above this trailing hard-bounce rate
BOUNCE_Z = 1.96           # 95% one-sided-ish confidence for the lower bound below
# DAILY FIRST-TOUCH PAUSE (2026-09-26), narrowed 2026-09-27.
# The trailing Wilson bound notices a bad week after it has already gone out. It still governs
# FOLLOW-UPS (verified-only while `blocked` is set). It does not, by itself, keep first touches
# off: the 2026-09-19 batch (31 of 85, Wilson lower bound ~27% vs this 10% ceiling) was mailed
# before the #83 verified-send gate existed, the pause stopped new first touches, and the rate
# could not fall.
#
# THE COHORT THAT PAUSES FIRST TOUCHES is post-cutoff first-touch rows only. Pre-cutoff sends
# stay in the trailing fields (`rate`, `lb`, `mailed`, `dead`, `pre_mailed`, `pre_dead`) and do
# not feed `ft_rule`. Why a cutoff instant and not a ledger marker: #83 puts `gate` on the /send
# RESPONSE only. The ledger never stored the verdict. `touch='first'` starts with that same
# release, but the stuck reading is the Wilson bound, which counts every recipient and never
# reads `touch` — the 09-19 rows are in `mailed`/`dead` with `day_sent` 0. A timestamp is the
# comparison those rows can fail. FIRST_TOUCH_GATE_CUTOFF is the #83 merge, 2026-09-26
# 14:21:42 -0400. A row with `ts_utc` is compared to that instant. A row with only a calendar
# date counts when that date is on or after FIRST_TOUCH_GATE_CUTOFF_DATE.
#
# While the post-cutoff sample is under BOUNCE_DAY_MIN_SAMPLE, `ft_rule` is `slow_restart`:
# first touches are allowed, capped at FIRST_TOUCH_RESTART_CAP per sending domain and never
# above a lower warm-up ramp. A missing bounced_emails.json is `ft_rule` `unmeasured`
# (`ft_measured` false) and uses that SAME cap — an absent list is not a clean sample and
# must not lift the ceiling. Those first touches leave only from a configured warm-up sender
# (`_reserve_first_touch_from` with the ceiling). No warm-up sender, or a From on
# `main_domain`, is a 409 hold: the restart cap is not enforced on the login / lane-map path,
# and that path is the domain that took the 09-19 bounces. The backstop sets `ft_rule` to
# `paused` when EITHER
#   - the post-cutoff total (or any one day) is over BOUNCE_DAY_CEILING once at least
#     BOUNCE_DAY_MIN_SAMPLE have been sent, or
#   - one day has FIRST_TOUCH_HARD_BOUNCES or more hard bounces, over the same ceiling, once
#     that day has sent FIRST_TOUCH_HARD_MIN (one restart day). 2 of 9 stays under that, which
#     is the thin sample the Wilson bound also refuses to convict.
# Exactly the ceiling does not trip. bounced_emails.json is harvested before the Morning Worker,
# so a day's bounces are not on the list until the next morning. This only ADDS a reason for
# `blocked` to be true. It never clears the trailing verdict.
BOUNCE_DAY_CEILING = 0.05
BOUNCE_DAY_MIN_SAMPLE = 20
FIRST_TOUCH_HARD_BOUNCES = 2
FIRST_TOUCH_HARD_MIN = 10
# PR #83 merged 2026-09-26 14:21:42 -0400. See the comment above for why this is a timestamp.
FIRST_TOUCH_GATE_CUTOFF = '2026-09-26T18:21:42+00:00'
FIRST_TOUCH_GATE_CUTOFF_DATE = '2026-09-26'


def _env_unit_float(name, default):
    """Env override in [0, 1], else default. A blank or garbage value does not change the constant."""
    raw = (os.environ.get(name) or '').strip()
    if not raw:
        return default
    try:
        v = float(raw)
    except ValueError:
        return default
    if v < 0 or v > 1:
        return default
    return v


def _env_pos_int(name, default):
    """Env override >= 1, else default."""
    raw = (os.environ.get(name) or '').strip()
    if not raw:
        return default
    try:
        v = int(raw)
    except ValueError:
        return default
    if v < 1:
        return default
    return v


def _gate_cutoff_dt():
    return dt.datetime.fromisoformat(FIRST_TOUCH_GATE_CUTOFF)


def _post_gate_send(e):
    """True when this ledger row was sent at or after the #83 verified-send gate.

    `ts_utc` wins when it parses: a send on the gate day but before the merge is still the old
    batch. A row with only `d` counts for the whole calendar day on or after the gate date, so a
    dateless cohort from that morning is not silently dropped and a 2026-09-19 row is."""
    ts = str((e or {}).get('ts_utc') or '').strip()
    if ts:
        try:
            parsed = dt.datetime.fromisoformat(ts.replace('Z', '+00:00'))
        except ValueError:
            parsed = None
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.astimezone(dt.timezone.utc) >= _gate_cutoff_dt()
    d = str((e or {}).get('d') or '')
    return len(d) >= 10 and d[:10] >= FIRST_TOUCH_GATE_CUTOFF_DATE


def _wilson_lower(dead, mailed, z=BOUNCE_Z):
    """Lower bound of the Wilson score interval for dead/mailed.

    Plain English: "given what we have actually observed, the true bounce rate is at least
    this." It collapses toward 0 as the sample shrinks, so a handful of sends can never on
    their own prove a problem -- and it stays high when a small sample is damning enough
    (8 of 21 is not noise, whatever the raw ratio's volatility suggests).
    """
    if mailed <= 0:
        return 0.0
    p = dead / mailed
    z2 = z * z
    centre = p + z2 / (2 * mailed)
    spread = z * math.sqrt(p * (1 - p) / mailed + z2 / (4 * mailed * mailed))
    return max(0.0, (centre - spread) / (1 + z2 / mailed))


def _bounce_measure():
    """Trailing hard-bounce rate, computed from the two files this box already owns.

    WHY (2026-08-08): outreach ran at a 28-33% recipient-level bounce rate for SEVEN STRAIGHT DAYS
    -- 478 of 1,712 addresses confirmed dead -- and nothing anywhere stopped it or even said so.
    The daily cap counts MESSAGES, which says nothing about whether they are landing. Providers
    tolerate ~2% and start blocking near 5%; past that Gmail suppresses the account and every lead
    on the board goes dark at once, live conversations included.

    This is deliberately measured on OBSERVED bounces only. It under-reports when bounces.py has
    not run recently, which is the safe direction for a kill switch: it can be too permissive from
    stale data, never too strict from invented data. The error text says so.

    THE DENOMINATOR IS PER-MACHINE, AND UNTIL 2026-09-18 NOTHING SAID SO. mail_sent.json is
    gitignored, so each box counts only its OWN sends while both read the same shared bounce
    list. On 09-18 that produced two irreconcilable readings of one list: the laptop, which had
    barely sent, reported 38.1% (8 of 21) and refused to mail; this desktop, which had sent
    everything, reported 0.9% (2 of 222) and mailed 182 messages. Neither number was a lie and
    neither was a measurement -- the raw ratio simply has no idea how much evidence is behind it,
    so the idle machine screams and the busy one looks clean.

    The verdict is therefore taken on the Wilson LOWER BOUND, not the raw ratio: block only when
    the observed sample is strong enough that the true rate is over the ceiling even on a
    pessimistic reading. A flat minimum-sample floor was the obvious fix and it is the wrong one
    -- a floor of 50 would have let the laptop's 8-of-21 through, which is the one reading that
    turned out to be real. `rate` stays in the payload untouched because the board prints it; it
    is a display number now, and `blocked` is the decision.
    """
    day_ceiling = _env_unit_float('BOUNCE_DAY_CEILING', BOUNCE_DAY_CEILING)
    day_min = _env_pos_int('BOUNCE_DAY_MIN_SAMPLE', BOUNCE_DAY_MIN_SAMPLE)
    base = {'rate': 0.0, 'lb': 0.0, 'mailed': 0, 'dead': 0, 'known': 0,
            'window': BOUNCE_WINDOW_DAYS, 'ceiling': BOUNCE_CEILING, 'blocked': False,
            'day_date': '', 'day_sent': 0, 'day_dead': 0, 'day_rate': 0.0,
            'day_ceiling': day_ceiling, 'day_min': day_min, 'day_blocked': False,
            'list_unreadable': False,
            'ft_cutoff': FIRST_TOUCH_GATE_CUTOFF, 'ft_measured': False,
            'ft_rule': 'unmeasured', 'ft_why': '',
            'ft_sent': 0, 'ft_dead': 0, 'ft_rate': 0.0,
            'ft_restart_cap': FIRST_TOUCH_RESTART_CAP,
            'ft_hard_bounces': FIRST_TOUCH_HARD_BOUNCES, 'ft_hard_min': FIRST_TOUCH_HARD_MIN,
            'hist_sent': 0, 'hist_dead': 0,
            'pre_mailed': 0, 'pre_dead': 0,
            'post_mailed': 0, 'post_dead': 0, 'post_rate': 0.0, 'post_lb': 0.0,
            'post_trailing_blocked': False}
    path = os.path.join(HERE, 'bounced_emails.json')
    if not os.path.exists(path):
        return dict(base)
    try:
        raw = json.load(open(path, encoding='utf-8'))
    except Exception:
        raw = None
    # A dict's keys are the addresses (what bounces.py writes). A list is the same set,
    # which is the shape the sample test and an older file use. Anything else parsed, but
    # it is not a list we can trust, so it blocks.
    if isinstance(raw, dict):
        bounced = {str(k).lower() for k in raw}
    elif isinstance(raw, list):
        bounced = {str(k).strip().lower() for k in raw if k}
    else:
        bad = dict(base)
        bad['blocked'] = True
        bad['list_unreadable'] = True
        bad['ft_measured'] = True
        bad['ft_rule'] = 'paused'
        bad['ft_why'] = 'list_unreadable'
        return bad
    cutoff = (dt.date.today() - dt.timedelta(days=BOUNCE_WINDOW_DAYS)).isoformat()
    today = dt.date.today().isoformat()
    mailed = dead = 0
    pre_mailed = pre_dead = 0
    post_mailed = post_dead = 0
    cohorts = {}
    pre_first = {}
    for e in _load_ledger():
        if e.get('ch') != 'email' or not e.get('message_id'):
            continue
        d = str(e.get('d') or '')
        gated = _post_gate_send(e)
        if d >= cutoff:
            for a in [e.get('to') or ''] + str(e.get('bcc') or '').split(','):
                a = a.strip().lower()
                if not a:
                    continue
                mailed += 1
                hit_addr = a in bounced
                if hit_addr:
                    dead += 1
                if gated:
                    post_mailed += 1
                    if hit_addr:
                        post_dead += 1
                else:
                    pre_mailed += 1
                    if hit_addr:
                        pre_dead += 1
        # One cohort per send-day inside the same window the Wilson bound uses. A row is one
        # first-touch email, dead if any recipient is on the bounce list. Today's harvest has
        # not happened yet, so yesterday has to be able to pause on its own. Test sends, error
        # rows, and rows that never got a message id are not a sample. Pre-cutoff first touches
        # are counted in pre_first for the history fields and do not enter the cohort that pauses.
        if (e.get('touch') == 'first' and cutoff <= d <= today
                and len(d) == 10 and d[4] == '-' and d[7] == '-'
                and not e.get('test_mode') and not e.get('error')):
            bucket = cohorts if gated else pre_first
            sent_n, dead_n = bucket.get(d, (0, 0))
            recips = [str(e.get('to') or '')] + str(e.get('bcc') or '').split(',')
            hit = any(a.strip().lower() in bounced for a in recips if a.strip())
            bucket[d] = (sent_n + 1, dead_n + (1 if hit else 0))
    lb = _wilson_lower(dead, mailed)
    post_lb = _wilson_lower(post_dead, post_mailed)

    def _cohort_rate(sent_n, dead_n):
        return (dead_n / sent_n) if sent_n else 0.0

    def _over_ceiling(sent_n, dead_n):
        # Exactly the ceiling does not trip (rounded so 1/20 is not "more than" 0.05 by a float hair).
        return round(_cohort_rate(sent_n, dead_n) - day_ceiling, 6) > 0

    def _day_why(sent_n, dead_n):
        if not _over_ceiling(sent_n, dead_n):
            return ''
        if sent_n >= day_min:
            return 'day_rate'
        if dead_n >= FIRST_TOUCH_HARD_BOUNCES and sent_n >= FIRST_TOUCH_HARD_MIN:
            return 'hard_bounces'
        return ''

    day_why = {d: _day_why(*pair) for d, pair in cohorts.items()}
    tripping = [d for d, why in day_why.items() if why]
    ft_sent = sum(p[0] for p in cohorts.values())
    ft_dead = sum(p[1] for p in cohorts.values())
    ft_rate = _cohort_rate(ft_sent, ft_dead)
    agg_over = ft_sent >= day_min and _over_ceiling(ft_sent, ft_dead)
    # The pause reports the worst post-cutoff cohort that actually tripped. When none did, the
    # same fields still describe the worst post-cutoff day, so a 1-of-20 yesterday is visible.
    pool = tripping or [d for d, pair in cohorts.items() if pair[0] > 0]
    if pool:
        day_date = max(pool, key=lambda d: (_cohort_rate(*cohorts[d]), d))
        day_sent, day_dead = cohorts[day_date]
        day_rate = _cohort_rate(day_sent, day_dead)
    else:
        day_date, day_sent, day_dead, day_rate = '', 0, 0, 0.0
    if tripping:
        ft_why = day_why.get(day_date) or 'day_rate'
    elif agg_over:
        ft_why = 'aggregate'
    else:
        ft_why = ''
    day_blocked = bool(tripping) or agg_over
    if day_blocked:
        ft_rule = 'paused'
    elif ft_sent < day_min:
        ft_rule = 'slow_restart'
        ft_why = 'slow_restart'
    else:
        ft_rule = 'clear'
        ft_why = 'clear'
    trailing_blocked = lb > BOUNCE_CEILING
    post_trailing = post_lb > BOUNCE_CEILING
    return {'rate': (dead / mailed) if mailed else 0.0, 'lb': lb,
            'mailed': mailed, 'dead': dead, 'known': len(bounced),
            'window': BOUNCE_WINDOW_DAYS, 'ceiling': BOUNCE_CEILING,
            'blocked': trailing_blocked or day_blocked,
            'day_date': day_date, 'day_sent': day_sent, 'day_dead': day_dead, 'day_rate': day_rate,
            'day_ceiling': day_ceiling, 'day_min': day_min, 'day_blocked': day_blocked,
            'list_unreadable': False,
            'ft_cutoff': FIRST_TOUCH_GATE_CUTOFF, 'ft_measured': True,
            'ft_rule': ft_rule, 'ft_why': ft_why,
            'ft_sent': ft_sent, 'ft_dead': ft_dead, 'ft_rate': ft_rate,
            'ft_restart_cap': FIRST_TOUCH_RESTART_CAP,
            'ft_hard_bounces': FIRST_TOUCH_HARD_BOUNCES, 'ft_hard_min': FIRST_TOUCH_HARD_MIN,
            'hist_sent': sum(p[0] for p in pre_first.values()),
            'hist_dead': sum(p[1] for p in pre_first.values()),
            'pre_mailed': pre_mailed, 'pre_dead': pre_dead,
            'post_mailed': post_mailed, 'post_dead': post_dead,
            'post_rate': (post_dead / post_mailed) if post_mailed else 0.0,
            'post_lb': post_lb, 'post_trailing_blocked': post_trailing}


def _bounce_health():
    """The bounce numbers, with no rule attached (2026-11-13, Alejandro: first-email gates removed).

    _bounce_measure() still reads the ledger and the bounce list and still works out the rates, and
    what it would have ruled is kept under `measured_rule` / `measured_blocked` so the numbers can be
    watched. But nothing pauses on them any more: `blocked`, `day_blocked` and
    `post_trailing_blocked` are always False and `ft_rule` is always 'clear', so /send, /health, the
    Morning Worker banner, Call Mode, pipeline_alerts and outreach_email all read "not paused" from
    this one place. The single exception is a bounce list that will not parse: `list_unreadable`
    is passed through and `blocked` stays True for it, because /send still refuses every send in
    that state (without the list a known-dead address cannot be told from a live one).
    """
    h = dict(_bounce_measure())
    unreadable = bool(h.get('list_unreadable'))
    h['measured_rule'] = h.get('ft_rule')
    h['measured_why'] = h.get('ft_why')
    h['measured_blocked'] = bool(h.get('blocked'))
    h['measured_day_blocked'] = bool(h.get('day_blocked'))
    h['measured_post_trailing_blocked'] = bool(h.get('post_trailing_blocked'))
    h.update({'blocked': unreadable, 'day_blocked': False, 'post_trailing_blocked': False,
              'ft_rule': 'clear', 'ft_why': 'list_unreadable' if unreadable else 'not_enforced',
              'enforced': False})
    return h


PROVEN_MIN_AGE_DAYS = 2   # a hard bounce DSNs within minutes-to-hours; 48h of silence ≈ delivered
def _proven_deliverable():
    """Addresses with DIRECT evidence of deliverability: mailed >= 48h ago, never observed
    bouncing. OBSERVED evidence only — a paid API 'ok' is NOT acceptance-grade (see below).

    WHY (2026-08-10): the bounce breaker rightly blocks bulk sends while the 7-day rate sits
    near 28%, but it also gags follow-ups to the ~1,200 addresses that ACCEPTED mail during
    those same sends — and re-engaging exactly those addresses is both safe (acceptance is the
    strongest free evidence there is; it beats the domain-share 'risky' heuristic, which is
    about UNOBSERVED addresses) and the fastest way to dilute the trailing rate back under the
    ceiling. Dead stays dead. Never-mailed stays blocked until the rate clears or an API key
    exists — those are the addresses that poisoned the list in the first place."""
    try:
        bad = {str(k).lower() for k in json.load(open(
            os.path.join(HERE, 'bounced_emails.json'), encoding='utf-8'))}
    except Exception:
        bad = set()
    ver = {}
    try:
        ver = json.load(open(os.path.join(HERE, 'verified_emails.json'), encoding='utf-8'))
    except Exception:
        pass
    for a, x in ver.items():
        if (x or {}).get('v') == 'dead':
            bad.add(str(a).lower())
    cutoff = (dt.date.today() - dt.timedelta(days=PROVEN_MIN_AGE_DAYS)).isoformat()
    ok = set()
    for e in _load_ledger():
        if e.get('ch') != 'email' or not e.get('message_id'):
            continue
        if str(e.get('d') or '') > cutoff:      # too recent for silence to mean anything
            continue
        for a in [e.get('to') or ''] + str(e.get('bcc') or '').split(','):
            a = a.strip().lower()
            if a and a not in bad:
                ok.add(a)
    # API-'ok' NO LONGER admits (removed 2026-08-26, measured that morning). The 2026-08-12
    # ZeroBounce run produced 381 'ok' rows; the 08-24 Morning Worker wave bulk-mailed 113 of
    # those as "proven" first-contacts and 63 HARD-BOUNCED — a 56% false-valid rate on this
    # list's yahoo/aol-heavy segment. That single wave drove the trailing bounce rate from ~5%
    # to 28.3% and slammed the breaker shut on everything, including genuinely-proven
    # follow-ups. The forensics were only recoverable by reconstruction because the observed
    # bounce rightly OVERRODE the stale paid verdicts (why='hard-bounced (observed', d=08-26),
    # erasing the 'ok' trail. Paid verdicts still matter — they now make an address
    # PROBE-ELIGIBLE (see _cls in the send gate): a few per day, graduating on 48h of observed
    # silence like every other unknown. Vendor "valid" is a hint; acceptance is evidence.
    return ok


# ---- FIRST-TOUCH DELIVERABILITY GATE (2026-09-26) -------------------------------------------------
# WHY. The 7-day bounce breaker is a trailing measurement: it notices a bad batch only after the
# batch has gone out and bounces.py has harvested the DSNs. On 2026-09-19 the laptop mailed 40
# first-touch messages (85 recipients, BCC fan-out included) to fresh Tracerfy addresses in four
# minutes. 31 of the 85 hard-bounced ("Address not found"), 36%, and the breaker then shut every
# send for a week. BCC'd extra addresses died at 44% against 28% for the To: address. Every one of the
# 31 was unknown to the bounce list at send time: nothing looked at the address BEFORE it was mailed.
#
# THE RULE. A non-test send goes to ONE recipient, and only if that address carries evidence it is
# live:
#   delivered         mailed by this system >= PROVEN_MIN_AGE_DAYS ago and never bounced
#                     (_proven_deliverable: acceptance is the strongest free evidence there is)
#   replied           the owner has written to us from this address (replies.json '@<addr>' key)
#   zerobounce_valid  verified_emails.json says v='ok' with why 'zerobounce:valid'
# Everything else is HELD, with the reason: dead (bounced / verifier dead), catch_all, risky,
# unverified (no verdict, 'unknown', or an 'ok' from anything but ZeroBounce valid), and
# awaiting_delivery (mailed less than PROVEN_MIN_AGE_DAYS ago, so silence proves nothing yet).
# Nothing here calls a verification API or spends a credit: a missing verdict is a hold.
#
# ONE ADDRESS PER PERSON. The board sends To = first traced address, Bcc = the rest. The gate walks
# [to] + bcc in that order, mails the FIRST address that passes, and drops the rest. The response
# says which address was used ('to') and how many were dropped, so the caller can record it.
#
# KNOWN LIMIT. ZeroBounce 'valid' is admitted because the operator decided so on 2026-09-26. Note
# the 2026-08-26 measurement recorded at _proven_deliverable: 63 of 113 ZeroBounce 'ok' addresses
# on that list hard-bounced. Set FIRST_TOUCH_ADMIT_ZEROBOUNCE_VALID = False to require observed
# delivery only. While the bounce breaker is engaged a ZeroBounce-valid first touch still has to fit
# the probe quota below it; this gate only narrows what reaches the breaker.
FIRST_TOUCH_ADMIT_ZEROBOUNCE_VALID = True
# VERIFIED-ONLY REMOVED 2026-11-13 (Alejandro). A first email no longer needs delivery evidence or a
# paid verdict: 'unverified', 'catch_all', 'risky' and 'awaiting_delivery' all pass. The one class
# that still does not is 'dead' (it hard-bounced before, or the verifier says the mailbox is gone);
# mailing those is a guaranteed bounce, not a first touch. Order is strength of evidence, and
# _pick_recipient takes the strongest address on file.
GATE_PASS = ('delivered', 'replied', 'zerobounce_valid', 'awaiting_delivery', 'unverified',
             'catch_all', 'risky')


def _load_json_quiet(name, default):
    try:
        with open(os.path.join(HERE, name), encoding='utf-8') as f:
            v = json.load(f)
        return v if isinstance(v, type(default)) else default
    except Exception:
        return default


def _deliverability_evidence():
    """Everything the gate reads, loaded once per request. Files missing = no evidence = hold."""
    bounced = {str(k).strip().lower() for k in _load_json_quiet('bounced_emails.json', {})}
    ver = {str(k).strip().lower(): (v or {}) for k, v in _load_json_quiet('verified_emails.json', {}).items()
           if isinstance(v, dict) or v is None}
    replied = {str(k)[1:].strip().lower() for k in _load_json_quiet('replies.json', {})
               if str(k).startswith('@')}
    last_mailed = {}
    for e in _load_ledger():
        if e.get('ch') != 'email' or not e.get('message_id'):
            continue
        d = str(e.get('d') or '')
        for a in [e.get('to') or ''] + str(e.get('bcc') or '').split(','):
            a = a.strip().lower()
            if a and d > last_mailed.get(a, ''):
                last_mailed[a] = d
    return {'bounced': bounced, 'ver': ver, 'replied': replied, 'last_mailed': last_mailed,
            'proven': _proven_deliverable()}


def _followup_bounce_hold(addr, verdict='', bounced=None):
    """'' when a follow-up to addr may rely on bounced_emails.json, else why it is held.

    2026-10-19: follow-ups reached two addresses whose first emails had already hard-bounced. The
    list is only as fresh as the last bounces.py run, and nothing checked that it had run since the
    previous email. See bounce_scan.py. An address the owner wrote to us from is live by definition,
    so a reply is never held here. A check that cannot run holds (fail closed). `bounced` is the
    list this send's verdict already read, so the check and the verdict see the same file."""
    if verdict == 'replied':
        return ''
    try:
        import bounce_scan as _BS
        return _BS.followup_hold(addr, _load_ledger(), HERE, bounced=bounced)
    except Exception as e:
        return 'follow-up held: the bounce-scan check could not run (%s)' % type(e).__name__


def _bounce_scan_health():
    """/health: when the last clean bounce scan started, and whether the last run was clean."""
    try:
        import bounce_scan as _BS
        t, why = _BS.last_clean_scan(HERE)
        st = _load_json_quiet(_BS.STATUS, {})
        mbs = st.get('mailboxes') if isinstance(st.get('mailboxes'), dict) else {}
        return {'gate_on': _BS.gate_on(), 'last_clean_utc': t.isoformat() if t else None,
                'last_run_ok': st.get('ok'), 'mailboxes': len(mbs),
                'failed_mailboxes': sum(1 for v in mbs.values() if (v or {}).get('last_run_ok') is not True),
                'why': why}
    except Exception as e:
        return {'gate_on': True, 'last_clean_utc': None, 'why': 'unavailable (%s)' % type(e).__name__}


def _recipient_verdict(addr, ev):
    """(code, why) for one address. code in GATE_PASS = may be mailed."""
    a = (addr or '').strip().lower()
    v = ev['ver'].get(a) or {}
    vv, vwhy = str(v.get('v') or ''), str(v.get('why') or '')
    if a in ev['bounced']:
        return 'dead', 'hard-bounced before (bounced_emails.json)'
    if vv == 'dead':
        return 'dead', 'verifier says dead (%s)' % (vwhy[:60] or 'no reason recorded')
    if a in ev['proven']:
        return 'delivered', 'accepted mail from us before and never bounced'
    if a in ev['replied']:
        return 'replied', 'the owner has written to us from this address'
    if FIRST_TOUCH_ADMIT_ZEROBOUNCE_VALID and vv == 'ok' and vwhy.startswith('zerobounce:valid'):
        return 'zerobounce_valid', 'ZeroBounce: valid'
    if a in ev['last_mailed']:
        return 'awaiting_delivery', ('mailed on %s; no delivery evidence until %d days of silence'
                                     % (ev['last_mailed'][a], PROVEN_MIN_AGE_DAYS))
    low = vwhy.lower()
    if 'catch-all' in low or 'catch_all' in low or 'catchall' in low:
        return 'catch_all', 'catch-all domain (%s): the server accepts anything, so it proves nothing' % vwhy[:60]
    if vv == 'risky':
        return 'risky', 'verifier says risky (%s)' % (vwhy[:60] or 'no reason recorded')
    if vv == 'ok':
        return 'unverified', 'marked ok by %s, which is not a ZeroBounce valid' % (vwhy[:40] or 'an unknown source')
    if not vv or (vv == 'unknown' and not vwhy):
        return 'unverified', 'no verification on record'
    return 'unverified', 'verifier: %s (%s)' % (vv, vwhy[:60])


def _pick_recipient(addrs, ev):
    """First address in order that passes, plus every address's verdict. (pick or '', [(a, code, why)])."""
    seen, verdicts = set(), []
    for a in addrs:
        a = (a or '').strip().lower()
        if not a or a in seen:
            continue
        seen.add(a)
        code, why = _recipient_verdict(a, ev)
        verdicts.append((a, code, why))
    # Strongest evidence first (GATE_PASS order), then the order the addresses were offered in.
    ranked = [a for c in GATE_PASS for a, code, _w in verdicts if code == c]
    pick = ranked[0] if ranked else ''
    return pick, verdicts


_FT_CACHE = {'key': None, 'val': None}
_WM_CACHE = {'mtime': None, 'val': None}


def _worker_mailable_domains():
    """The Morning Worker's consumer-domain allowlist (tracker_template.html MAILABLE_DOMAINS), read
    from the template itself so there is ONE list, not a copy that drifts. None when it cannot be
    read -- /health then says its pool is unfiltered rather than pretend. Cached on the mtime."""
    path = os.path.join(HERE, 'tracker_template.html')
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return None
    if _WM_CACHE['mtime'] == mt:
        return _WM_CACHE['val']
    val = None
    try:
        src = open(path, encoding='utf-8').read()
        m = re.search(r'var MAILABLE_DOMAINS\s*=\s*\{(.*?)\};', src, re.S)
        if m:
            val = frozenset(d.lower() for d in re.findall(r"'([a-z0-9.-]+\.[a-z]{2,})'\s*:", m.group(1)))
            val = val or None
    except Exception:
        val = None
    _WM_CACHE.update(mtime=mt, val=val)
    return val


def _worker_mailable(addr, domains):
    """Same test as the worker's _mailable(): allowlisted domain, or the regional *.rr.com family."""
    d = str(addr or '').rsplit('@', 1)[-1].lower()
    return d in domains or d.endswith('.rr.com')


def _onfile_emails(case):
    """The email addresses on file for one case, in the order /send should be offered them.

    Call Mode's one-tap "Send email" (2026-11-13, Alejandro: email a lead from Call Mode the way the
    Morning Worker does). The phone page carries only a COUNT of a lead's addresses, never the
    addresses, so the page cannot name a recipient; it sends the case and this resolves it here, on
    the machine that holds the skip trace. Same source and same filter the Morning Worker's pool
    uses (_first_touch_queue_health): skiptrace_results.json by case number, well-formed addresses
    only, and only the consumer domains the worker composes to when that list can be read.
    An address this system has mailed before comes first, so a follow-up stays on the address the
    first email went to. Nothing is decided here: every gate in /send still runs on the result.
    """
    c = str(case or '').strip()
    if not c:
        return []
    st = _load_json_quiet('skiptrace_results.json', {})
    rec = st.get(c) or st.get(c.upper()) or {}
    out = []
    for a in (rec.get('emails') or []):
        a = str(a or '').strip().lower()
        if _EMAIL_RE.match(a) and a not in out:
            out.append(a)
    wdom = _worker_mailable_domains()
    if wdom is not None:
        out = [a for a in out if _worker_mailable(a, wdom)]
    if len(out) > 1:
        mailed = set()
        for e in _load_ledger():
            if e.get('ch') == 'email' and e.get('message_id'):
                for x in [str(e.get('to') or '')] + str(e.get('bcc') or '').split(','):
                    mailed.add(x.strip().lower())
        out.sort(key=lambda a: 0 if a in mailed else 1)      # stable: file order within each group
    return out[:6]


def _first_touch_queue_health():
    """/health: how the gate would treat today's first-touch pool.

    The pool is every lead in leads_final.json whose skip-trace record (skiptrace_results.json)
    has an address, minus opted-out cases/addresses, minus leads already emailed (the case or any
    of its addresses is in the ledger). That is the set the Morning Worker draws first touches
    from; the board's own queue is baked into the encrypted page and is not readable here.
    Counts only: this payload never carries an address. Cached on the input files' mtimes."""
    names = ('leads_final.json', 'skiptrace_results.json', 'bounced_emails.json',
             'verified_emails.json', 'replies.json', 'optouts.json', os.path.basename(SENT_LEDGER),
             'tracker_template.html')
    key = tuple((os.path.getmtime(os.path.join(HERE, n)) if os.path.exists(os.path.join(HERE, n)) else None)
                for n in names) + (dt.date.today().isoformat(),)
    if _FT_CACHE['key'] == key:
        return _FT_CACHE['val']
    leads = _load_json_quiet('leads_final.json', [])
    st = _load_json_quiet('skiptrace_results.json', {})
    if not leads or not st:
        val = {'ok': False, 'err': 'leads_final.json or skiptrace_results.json missing',
               'held_unverified': None}
        _FT_CACHE.update(key=key, val=val)
        return val
    ev = _deliverability_evidence()
    try:
        oo_cases, oo_emails = _optout_set()
    except Exception:
        oo_cases, oo_emails = set(), set()
    mailed_cases = {str(e.get('case') or '').strip().lower() for e in _load_ledger()
                    if e.get('ch') == 'email' and e.get('message_id')}
    by = {}
    n_leads = n_send = n_addr = 0
    # #83 follow-up (Greptile P2): the worker only composes to its consumer-domain allowlist, so an
    # off-list address -- however good its verdict -- can never reach /send. Left out of the pool.
    wdom = _worker_mailable_domains()
    n_off = 0
    for L in leads:
        c = str((L or {}).get('Case #') or '').strip()
        rec = st.get(c) or {}
        addrs = [str(a).strip().lower() for a in (rec.get('emails') or []) if _EMAIL_RE.match(str(a).strip().lower())]
        addrs = [a for a in addrs if a not in oo_emails]
        if not addrs or c.lower() in oo_cases or c.lower() in mailed_cases:
            continue
        if any(a in ev['last_mailed'] for a in addrs):
            continue                      # not a first touch: someone at this lead was mailed
        if wdom is not None:
            keep = [a for a in addrs if _worker_mailable(a, wdom)]
            n_off += len(addrs) - len(keep)
            addrs = keep
            if not addrs:
                continue                  # nothing here the worker could ever offer to /send
        pick, verdicts = _pick_recipient(addrs, ev)
        n_leads += 1
        n_send += bool(pick)
        for _a, code, _w in verdicts:
            n_addr += 1
            by[code] = by.get(code, 0) + 1
    held = {k: v for k, v in by.items() if k not in GATE_PASS}
    val = {'ok': True,
           'leads': n_leads, 'leads_sendable': n_send, 'leads_held': n_leads - n_send,
           'addresses': n_addr,
           'addresses_pass': sum(v for k, v in by.items() if k in GATE_PASS),
           # the headline number: first-touch addresses held for lack of evidence (dead excluded)
           'held_unverified': sum(v for k, v in held.items() if k != 'dead'),
           'by_verdict': dict(sorted(by.items())),
           # which pool this is: the worker's own filter, or (template unreadable) every address
           'pool': 'worker_mailable' if wdom is not None else 'unfiltered',
           'addresses_not_mailable': n_off if wdom is not None else None}
    _FT_CACHE.update(key=key, val=val)
    return val


# /health DISPLAY COUNTS, cached (2026-12-28). At 08:00 the bridge was up but /health re-parsed the
# ledger, bounce list and stay files on every call and answered in 3-15s; the Morning Worker gives a
# probe a fixed wait, all 6 timed out, and the whole unattended run was skipped as "bridge down".
# Only numbers the pages SHOW are cached. The opt-out, texting and 07:15 sync holds are read live on
# every /health, and /send never reads this: it does its own counting.
_HC_TTL_S = 60.0
_HC_LOCK = threading.Lock()
_HC = {'key': None, 'at': 0.0, 'val': None}


def _health_counts_key():
    key = [dt.date.today().isoformat()]
    for p in (SENT_LEDGER, os.path.join(HERE, 'bounced_emails.json'), STAY_CACHE_FILE,
              os.path.join(HERE, 'senders.json'), os.path.join(HERE, 'bounce_scan_status.json')):
        try:
            st = os.stat(p)
            key.append((p, st.st_mtime_ns, st.st_size))
        except OSError:
            key.append((p, None, None))
    return tuple(key)


def _health_counts_build(user):
    cfg = _load_senders()
    on = _senders_active(user, cfg)
    bh = _bounce_health()
    try:
        ft = _first_touch_queue_health()
    except Exception as e:
        ft = {'ok': False, 'err': str(e)[:120], 'held_unverified': None}
    return {'bh': bh, 'ft': ft, 'sent_today': _sent_today_count(),
            'recipients_today': _recipients_today(), 'stay': _stay_health(),
            'scan': _bounce_scan_health(),
            'ft_from': {'active': bool(_first_touch_senders(cfg)) and on,
                        'rests': str(cfg.get('main_domain') or 'bsgflorida.com'),
                        'rule': bh.get('ft_rule') or '',
                        'senders': _first_touch_status(cfg)},
            'senders_active': on, 'senders': (cfg.get('lanes') or {}),
            'alias_today': {a: [_alias_sent_today(a), _ramp_cap(cfg, a)]
                            for a in sorted(set((cfg.get('lanes') or {}).values()))} if on else {}}


def _health_counts(user):
    """The cached counts: rebuilt when an input file or the day changes, or after _HC_TTL_S. While
    one request rebuilds, the others get today's last counts instead of queueing behind it."""
    key = (user,) + _health_counts_key()
    def fresh():
        return _HC['val'] is not None and _HC['key'] == key and time.monotonic() - _HC['at'] < _HC_TTL_S
    if fresh():
        return _HC['val']
    have = _HC['val'] is not None and _HC['key'][:2] == key[:2]
    if not _HC_LOCK.acquire(blocking=not have):
        return _HC['val']
    try:
        if not fresh():
            val = _health_counts_build(user)
            _HC.update(key=key, at=time.monotonic(), val=val)
        return _HC['val']
    finally:
        _HC_LOCK.release()


def _recipients_today():
    """Gmail meters RECIPIENTS, not messages — and BCC fans one send out to ~2.7 of them.

    At a 150-message cap that is ~400 recipients on an average day, but a day weighted toward
    six-address leads crosses Gmail's 500/day ceiling. Crossing it does not fail politely: the
    server starts rejecting mid-run and can temporarily lock the account, which takes EVERY lead
    on the board dark, not just the ones left in the queue. So the cap is enforced on both axes
    and whichever binds first wins."""
    today = dt.date.today().isoformat()
    n = 0
    for e in _load_ledger():
        if e.get('ch') != 'email' or str(e.get('d') or '') != today:
            continue
        n += 1 + len([a for a in str(e.get('bcc') or '').split(',') if a.strip()])
    return n


def _recently_emailed_to(addr, hours=24):
    """True if this address was on ANY email in the window — as `to` OR inside `bcc`.

    Checking only `to` (the original behaviour) missed every BCC'd address, and the board fans one
    send out to ~2.7 recipients via BCC. So a person who is the `to` of one lead and a BCC of
    another could legitimately be mailed twice in a minute and the dedupe would never see it.
    """
    if not addr:
        return False
    addr = addr.strip().lower()
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    for e in _load_ledger():
        if e.get('ch') != 'email':
            continue
        every = [str(e.get('to') or '')] + str(e.get('bcc') or '').split(',')
        if addr not in {a.strip().lower() for a in every if a.strip()}:
            continue
        try:
            ts = dt.datetime.fromisoformat(e.get('ts_utc') or '')
        except Exception:
            continue
        _err = str(e.get('error') or '').lower()
        if _err and not e.get('message_id'):
            # 2026-11-29 audit: an error row counts toward no quota, but SMTP can drop AFTER Gmail
            # accepted the message. A failure BEFORE any connection (DNS, refused) sent nothing and
            # must not block the address; a drop mid-conversation may have delivered, so it holds
            # the address 72h instead of 24h (the next-day first touch was a duplicate).
            if any(k in _err for k in ('11001', 'getaddrinfo', 'name or service', 'name resolution',
                                       'connection refused', 'network is unreachable')):
                continue
            if any(k in _err for k in ('unexpectedly closed', 'disconnected', 'timed out', 'connection reset',
                                       'connection aborted', 'eof occurred')):
                if ts >= dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=max(hours, 72)):
                    return True
                continue
        if ts >= cutoff:
            return True
    return False


# ---- ATOMIC RECIPIENT CLAIM -----------------------------------------------------------------
# WHY (2026-08-13): the 24h dedupe was a bare check followed later by an unlocked SMTP send and a
# locked ledger write. Two concurrent /send requests therefore both read "not recently emailed",
# both sent, and only then did either one appear in the ledger — a textbook check-then-act race.
# It fired for real: the morning worker's auto-run was started twice, and 146 sends reached only
# 200 unique recipients because 51 people got the SAME email twice, several inside the same second
# (message ids ...1323213 and ...1049364 for one lead at 12:07:45).
#
# The client now refuses a second auto-run, but the client is not the choke point — a second TAB,
# a stale tab, or a script would still race. This is: reserve every recipient (to + bcc) under one
# lock, and hold the reservation until the send resolves. A racing request sees the reservation and
# gets the same 409 'skip' it would get from the ledger, so the caller's existing skip path handles
# it with no new client code.
_INFLIGHT = set()
_INFLIGHT_LOCK = threading.Lock()


def _norm_addrs(*groups):
    out = []
    for g in groups:
        if not g:
            continue
        for a in (g.split(',') if isinstance(g, str) else g):
            a = (a or '').strip().lower()
            if a:
                out.append(a)
    return out


def _claim_recipients(addrs, hours=24):
    """Reserve every address for this send. Returns (ok, blocking_address, reason)."""
    with _INFLIGHT_LOCK:
        for a in addrs:
            if a in _INFLIGHT:
                return False, a, 'a send to this address is already in flight'
        for a in addrs:
            if _recently_emailed_to(a, hours=hours):
                return False, a, f'was emailed inside the last {hours}h'
        _INFLIGHT.update(addrs)
    return True, '', ''


def _release_recipients(addrs):
    with _INFLIGHT_LOCK:
        _INFLIGHT.difference_update(addrs)


# ---------------------------------------------------------------- SMTP
def _sync_verdict():
    """TODAY's 07:15 opt-out sync gate (sync_gate.py, decided 2026-09-26): unless this morning's
    sync finished with every step OK, /send HOLDS every send instead of mailing against yesterday's
    list. Fail-closed here too: if the gate itself cannot be evaluated, that is a hold, not a pass."""
    try:
        import sync_gate
        v = sync_gate.verdict(path=os.path.join(HERE, 'sync_status.json'))
        sync_gate.log_hold(v, log=lambda m: print(m, flush=True))
        return v
    except Exception as e:
        return {'ok': False, 'status': None,
                'reason': 'HOLD - the opt-out sync gate could not be evaluated (%s); holding every send'
                          % str(e)[:80]}


def _unsub_url():
    """outreach_copy.UNSUB_URL, or '' when the copy module could not be imported."""
    try:
        import outreach_copy as _OC
        return str(getattr(_OC, 'UNSUB_URL', '') or '').strip()
    except Exception:
        return ''


def _smtp_send(user, pw, from_display, to_addr, subj, body, bcc='', attach=None, from_addr=None):
    """bcc carries the owner's OTHER traced addresses.

    from_addr (2026-09-07): the lane alias to put in From: and the envelope. Login stays `user`;
    Gmail accepts the alias because it is registered under that account's Send-mail-as and signs
    DKIM with the alias domain. None = From is the login, exactly the old behaviour.

    Skiptrace returns several addresses per lead and only one is usually live, so reaching all of
    them materially raises the odds the owner ever sees the letter. They must be BCC, never a
    shared To:. Case 2025-007384-CA-01 is owned by DEBORAH C DAVIS SLADE while its six traced
    addresses include shamikamiley@, wanda.smiley@ and talldadman@ — household members, not her.
    A visible To: would publish six strangers' addresses to each other and disclose Deborah's
    foreclosure to five people who are not her.
    smtplib's send_message() delivers to Bcc recipients and does NOT transmit the header.

    attach: list of LOCAL file paths (added 2026-08-06). Case workups — dockets, judgments, deed
    copies — are the one thing this bridge is asked to send that is not a plain-text owner letter,
    and mailing a partner a link to a file on Alejandro's own Desktop is useless to them. Paths are
    resolved and read here; a missing/unreadable file raises so the caller sees a real 502 rather
    than silently mailing a workup with nothing attached."""
    # LAST CHECK BEFORE IT LEAVES. The board's worker batch and cadence both arrive here, so this
    # is the one place every generated message must pass. Refuses an unfilled placeholder or a
    # value that rendered empty — "my last note about ." and "My name is [YOUR NAME]" both reached
    # real homeowners and both SUCCEEDED at the SMTP layer, so nothing downstream could see them.
    import mail_guard as _MG
    unsub = _MG.unsubscribe_header(user, _unsub_url())
    _MG.assert_sendable(subj, body, to_addr, unsub=unsub)
    _MG.require_gated(to_addr, bcc, login=user)
    sender = (from_addr or user).strip().lower()
    # SEED-TEST PAUSE (2026-10-19, deliverability.py). A sender whose last placement probe landed in
    # spam, went missing or failed DMARC is paused until a clean retest. Raised before SMTP as an
    # UnsendableError subclass, so /send, cadence and the CLI release their claim and skip.
    try:
        import deliverability as _DV
    except Exception as _dve:
        raise _MG.UnsendableError('placement check unavailable (%s). The message was NOT sent.' % _dve)
    _DV.require_clear(sender, subj, body, to=to_addr, bcc=bcc, login=user)
    msg = EmailMessage()
    msg['From'] = f'{from_display} <{sender}>' if from_display else sender
    msg['To'] = to_addr
    # REPLY-TO: WHERE A HOMEOWNER'S ANSWER LANDS (2026-09-17).
    # From: is a lane alias on biscaynesolutionsgroup.com or bsgfl.com, and nothing set Reply-To,
    # so an owner hitting Reply writes to the alias. Whether that reaches the ONE mailbox
    # replies.py opens depends on how those domains are attached to Workspace -- an alias DOMAIN
    # delivers into alejandro@bsgflorida.com, a secondary domain with its own user does not, and
    # this repo never proved which. Pinning Reply-To at the scanned mailbox makes the answer stop
    # mattering: the reply lands where the scanner looks either way.
    # It also matches the lane strategy already in senders.json -- replied/urgent ride the brand
    # domain because a live conversation belongs there, and a reply IS the conversation.
    # Config-driven and absent-safe: no `reply_to` in senders.json = the old behaviour exactly.
    # Reply-To does not affect SPF or DKIM, so each alias keeps building its own reputation.
    _rt = str(_load_senders().get('reply_to') or '').strip().lower()
    if _rt and _rt != sender:
        msg['Reply-To'] = _rt
    if bcc:
        msg['Bcc'] = bcc
    msg['Subject'] = subj
    msg['Message-ID'] = make_msgid(domain=sender.split('@', 1)[-1])
    msg['Date'] = formatdate(localtime=True)
    # Same two headers as outreach_email._smtp_send. Every board send and every worker batch comes
    # through here, so this is what puts an opt-out on the bodies whose stopEN/stopES still render
    # empty in tracker_template.html.
    if unsub:
        msg['List-Unsubscribe'] = unsub
        _post = _MG.one_click_post(_unsub_url())
        if _post:
            msg['List-Unsubscribe-Post'] = _post
    msg.set_content(body)
    # BSG design as a text/html part beside the text (email_html.py, 2026-10-19). Same words;
    # outreach gates only, reply_send stays plain. A render failure sends the text part alone.
    try:
        import email_html as _EH
        _EH.attach(msg, body, _MG.current_gate())
    except Exception as _e:
        print('[email_html] html part skipped: %s' % str(_e)[:120], flush=True)
    for path in (attach or []):
        p = os.path.abspath(os.path.expanduser(str(path)))
        if not os.path.isfile(p):
            raise FileNotFoundError(f'attachment not found: {p}')
        with open(p, 'rb') as f:
            data = f.read()
        ctype, _ = mimetypes.guess_type(p)
        maintype, _, subtype = (ctype or 'application/octet-stream').partition('/')
        msg.add_attachment(data, maintype=maintype, subtype=subtype or 'octet-stream',
                           filename=os.path.basename(p))
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL('smtp.gmail.com', 465, context=ctx, timeout=60) as s:
        s.login(user, pw)
        s.send_message(msg, from_addr=sender)
    return msg['Message-ID']


# ---------------------------------------------------------------- HTTP handler
class Handler(BaseHTTPRequestHandler):
    server_version = 'DealFlowSend/1.0'
    timeout = 60             # client-socket read timeout: a half-sent request cannot stall a reload drain
    daily_cap = 300          # messages/day (operator-set 2026-08-12, was 150 — the 08-12 run hit it)
    # RECIPIENTS, NOT MESSAGES, ARE THE REAL CEILING. Gmail's free-tier SMTP limit is ~500
    # RECIPIENTS/day, and this board averages 1.92 recipients per message (each send BCCs the
    # owner's alternate addresses). So 300 messages would be ~576 recipients — over the line, and
    # blowing Gmail's limit locks the account the whole business runs on. Keep this at 450: it binds
    # first, at ~234 messages/day, which is still a 56% lift over the old 150 cap. Do NOT raise it
    # toward 500 to chase the message number; cut BCCs instead if more volume is needed.
    recipient_cap = 450      # addresses/day — safety margin under Gmail's ~500

    def log_message(self, fmt, *args):
        """Terse one-line per request in the terminal, no HTTP boilerplate.

        Under pythonw.exe (the silent autostart launcher) sys.stderr is None — an unguarded
        write raised AttributeError INSIDE request handling, killing every response with an
        empty reply. The autostart bridge was dead on arrival because of this line; only a
        console-started `python send_server.py` ever worked.
        """
        try:
            out = sys.stderr or sys.stdout
            if out:
                out.write(f'  {dt.datetime.now().strftime("%H:%M:%S")}  {fmt % args}\n')
        except Exception:
            pass

    def _cors(self):
        """Same-origin doesn't apply from file:// to http://127.0.0.1, so we explicitly allow it.
        The bind address (127.0.0.1) is the actual security boundary; CORS is UX plumbing."""
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, X-Dealflow-Key')
        self.send_header('Access-Control-Allow-Private-Network', 'true')

    def _auth(self, open_ok=False):
        """Device-key gate (bridge_auth.py, 2026-10-13). A request from this computer itself needs
        no key unless DEALFLOW_BRIDGE_REQUIRE_KEY=1 or it came through a proxy. open_ok=True (for
        /health) lets a keyless remote caller through to a minimal answer. Fail closed: if the
        gate cannot be evaluated, the request is refused."""
        try:
            import bridge_auth as _BA
            ok, dev, why = _BA.check(self.client_address[0], self.headers)
        except Exception as e:
            ok, dev, why = False, '', 'the device-key check could not run (%s)' % str(e)[:80]
        self._device = dev
        # WHO IS ASKING (2026-11-14 audit). A browser stamps every cross-site request with the page's
        # Origin, and a page cannot forge it. Before this, any web page open in the operator's browser
        # could POST /send (the loopback caller needs no key and CORS is *). Only our own pages may:
        # the published site, and a local file page (the planner opens one; its Origin is "null").
        # A caller with no Origin is not a web page (curl, python) and is judged by the key rule alone.
        _origin = (self.headers.get('Origin') or '').strip().lower()
        if _origin and _origin not in _ALLOWED_ORIGINS:
            self._json(403, {'ok': False, 'blocked': 'origin', 'err': 'this page may not use the bridge'})
            return False
        # DNS rebinding: a hostile name pointed at 127.0.0.1 arrives keyless with ITS name in Host.
        if ok and dev == 'local':
            _host = (self.headers.get('Host') or '').strip().lower().rsplit(':', 1)[0]
            if _host not in ('127.0.0.1', 'localhost', '[::1]'):
                self._json(403, {'ok': False, 'blocked': 'host', 'err': 'unexpected Host header'})
                return False
        if ok or open_ok:
            return ok
        self._json(401, {'ok': False, 'blocked': 'device_key', 'err': why})
        return False

    def _json(self, status, obj):
        raw = json.dumps(obj).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self._cors()
        self.end_headers()
        self.wfile.write(raw)

    def do_OPTIONS(self):       # browser preflight carries no key; it reveals nothing
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        if self.path.startswith('/pid'):          # cheap liveness for a reloading predecessor
            return self._json(200, {'ok': True, 'pid': os.getpid()})
        if self.path.startswith('/refresh'):
            # Where the running refresh-dealflow.bat is (refresh_progress.py): step, times, estimate.
            # Read-only, step labels and counts only - never log text. The board, Call Mode and the
            # Morning Worker poll it to show a live progress strip on this machine.
            try:
                import refresh_progress
                return self._json(200, refresh_progress.public())
            except Exception as e:
                return self._json(200, {'ok': False, 'err': str(e)[:120]})
        if self.path.startswith('/health'):
            if not self._auth(open_ok=True):      # keyless remote caller: liveness only
                # text_hold is spelled out so a page reading this holds texting with a reason
                # instead of mistaking a missing field for "not held".
                return self._json(200, {'ok': True, 'ready': False, 'auth': 'device key required',
                                        'text_hold': True,
                                        'text_hold_why': 'HOLD texting: this device has no valid bridge key. '
                                                         'Open the setup link for this device once.'})
        elif not self._auth():
            return
        if self.path.startswith('/marks'):
            return self._handle_marks_get()
        if self.path.startswith('/health'):
            user, pw = _load_credentials()
            _hc = _health_counts(user)            # display counts only; every hold below is live
            _bh, _ft = _hc['bh'], _hc['ft']
            _oo_age = _optout_age_days()
            _sg = _sync_verdict()
            _th, _tw = _text_hold()
            self._json(200, {
                'ok': True,
                'pid': os.getpid(),               # a reloading bridge checks its successor by this
                'user': user or '(not configured)',
                'has_password': bool(pw),
                'sent_today': _hc['sent_today'],
                'cap': self.daily_cap,
                'recipients_today': _hc['recipients_today'],
                'recipient_cap': self.recipient_cap,
                'ready': bool(user and pw),
                # 07:15 opt-out sync gate (sync_gate.py). sync_ok false = /send is HOLDING every send
                # until today's sync finishes clean; sync_hold says why, in the words the log uses.
                'sync_ok': bool(_sg.get('ok')),
                'sync_hold': None if _sg.get('ok') else _sg.get('reason'),
                'sync_status': {k: (_sg.get('status') or {}).get(k) for k in ('date', 'state', 'ok', 'finished_at')},
                # Surfaced so the board can show list health next to the cap. `blocked` is the
                # same verdict /send enforces, so the worker can say WHY before it starts a run
                # instead of discovering it 403 by 403.
                # Ledger staleness — the 2026-09-05 desktop incident guard. The board shows this
                # next to the cap so a stale list is visible BEFORE a run 403s send-by-send.
                #
                # `ledger_age_days` is the OPT-OUT ledger's age, not mail_sent.json's. The name
                # does not say so, and on 2026-09-18 that cost two people forty minutes: a reader
                # compared it against mail_sent.json's mtime, saw 0.22 days against 4.7, and
                # reasonably concluded the bridge was reading a different folder. `optout_age_days`
                # below is the same number under a name that cannot be misread. The old key stays
                # because the board reads it; remove it only with the board in the same commit.
                'ledger_age_days': (round(_oo_age, 2) if _oo_age is not None else None),
                'optout_age_days': (round(_oo_age, 2) if _oo_age is not None else None),
                'optout_stale': (_oo_age is None or _oo_age > OPTOUT_MAX_AGE_DAYS or not _optout_readable()),
                'optout_max_age_days': OPTOUT_MAX_AGE_DAYS,
                # Texting hold (text_hold.py): the do-not-contact list is missing, unreadable or
                # stale. It holds TEXTING; email is held on the same list by optout_stale above.
                'text_hold': _th,
                'text_hold_why': _tw if _th else '',
                'bounce': _bh, 'bounce_ceiling': BOUNCE_CEILING,
                'bounce_blocked': _bh['blocked'],
                # Post-cutoff first-touch rule: slow_restart, paused, clear, or unmeasured.
                # Counts live on bounce (ft_sent, ft_dead, pre_mailed, pre_dead). No addresses.
                'bounce_rule': _bh.get('ft_rule') or '',
                # §362 stay source the /send gate reads. stay_data.ok false = every owner send is
                # being refused (fail closed) until sale_history_cache.json is readable again.
                'stay_data': _hc['stay'],
                # verified-only mode: while blocked, sends to proven-deliverable addresses
                # (accepted mail >= 48h ago, never bounced) still go through. The worker
                # banner uses this to say "N addresses still sendable" instead of "all stop".
                'proven_pool': None,          # verified-only mode was removed 2026-11-13
                'probe_quota_left': None,     # so was the unverified daily cap
                # First-touch deliverability gate (2026-09-26): how many first-touch addresses in
                # today's pool /send would HOLD for lack of evidence, and the full breakdown.
                # Counts only, never an address.
                'first_touch_held_unverified': _ft.get('held_unverified'),
                'first_touch_gate': _ft,
                # Follow-ups wait for a clean bounces.py scan after the last email (bounce_scan.py).
                # A scan that keeps failing holds every follow-up, so the time shows here.
                'bounce_scan': _hc['scan'],
                # which warm-up addresses first touches rotate across, and today's use vs caps
                # (senders.json first_touch). The main domain rests from first touches.
                'first_touch_from': _hc['ft_from'],
                # Lane -> From map and today's per-alias warm-up use (senders.json). senders_active
                # false = the login cannot send as the aliases (old personal gmail.key), so every
                # send still leaves as `user`. The board shows this next to the cap.
                'senders_active': _hc['senders_active'],
                'senders': _hc['senders'],
                'alias_today': _hc['alias_today'],
            })
        else:
            self._json(404, {'ok': False, 'err': 'unknown path'})

    def _handle_marks_get(self):
        """GET /marks — the board's boot-time replay feed.

        worker_marks.jsonl was a write-only black box: /mark appended, nothing ever read it, so a
        mark that survived a closed worker tab was safe on disk and useless forever. The board now
        fetches this at boot, re-injects each mark through its own workerAct listener (identical
        semantics, zero duplicated logic), then POSTs /marks/consumed with the offset it processed.
        Offset-based so marks appended DURING the replay are never lost or double-consumed."""
        p = os.path.join(HERE, 'worker_marks.jsonl')
        if not os.path.exists(p):
            return self._json(200, {'ok': True, 'marks': [], 'offset': 0})
        try:
            raw = open(p, 'rb').read()
            marks = []
            for line in raw.decode('utf-8', 'replace').splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    marks.append(json.loads(line))
                except Exception:
                    pass                                   # a torn line is audit noise, not a reason to 500
            return self._json(200, {'ok': True, 'marks': marks, 'offset': len(raw)})
        except Exception as e:
            return self._json(500, {'ok': False, 'err': str(e)[:120]})

    def _handle_marks_consumed(self):
        """POST /marks/consumed {offset} — move the replayed prefix to the applied archive."""
        ln = int(self.headers.get('Content-Length') or 0)
        try:
            off = int((json.loads(self.rfile.read(ln).decode('utf-8')) or {}).get('offset') or 0)
        except Exception:
            return self._json(400, {'ok': False, 'err': 'bad json'})
        p = os.path.join(HERE, 'worker_marks.jsonl')
        if off <= 0 or not os.path.exists(p):
            return self._json(200, {'ok': True, 'consumed': 0})
        try:
            # LOCKED: this is a threaded server, and read->truncate->replace with a concurrent
            # /mark append in the gap OBLITERATES that mark — the flagship race is a worker tab's
            # pagehide beacon landing while a freshly reloaded board consumes. A destroyed mark
            # can be a DNC.
            with _NOTES_LOCK:
                raw = open(p, 'rb').read()
                off = min(off, len(raw))
                with open(os.path.join(HERE, 'worker_marks.applied.jsonl'), 'ab') as f:
                    f.write(raw[:off])
                tmp = p + '.tmp'
                with open(tmp, 'wb') as f:
                    f.write(raw[off:])
                os.replace(tmp, p)
            return self._json(200, {'ok': True, 'consumed': off})
        except Exception as e:
            return self._json(500, {'ok': False, 'err': str(e)[:120]})

    def _handle_mark(self):
        """POST /mark — black-box recorder for worker marks that could not reach the board tab.

        The worker buffers and retries the real postMessage path; this file is the crash-proof
        audit copy so a DNC callout can never be silently lost to a closed board tab (an owner
        who said STOP staying dialable is FTSA exposure, not a UI bug)."""
        ln = int(self.headers.get('Content-Length') or 0)
        if ln <= 0 or ln > 200_000:
            return self._json(400, {'ok': False, 'err': 'missing or oversized body'})
        try:
            d = json.loads(self.rfile.read(ln).decode('utf-8'))
        except Exception:
            return self._json(400, {'ok': False, 'err': 'bad json'})
        rec = {'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
               'c': str(d.get('c') or ''), 'k': str(d.get('k') or ''), 'extra': d.get('extra')}
        # the worker's own mark id: the board's replay re-uses it so a mark it already applied live
        # is skipped instead of written twice
        if d.get('mid'):
            rec['mid'] = str(d.get('mid'))[:80]
        try:
            with _NOTES_LOCK:      # serialized against /marks/consumed's read->truncate->replace
                with open(os.path.join(HERE, 'worker_marks.jsonl'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        except Exception as e:
            return self._json(500, {'ok': False, 'err': str(e)[:120]})
        return self._json(200, {'ok': True})

    def _handle_runlog(self):
        """POST /runlog {ev, x} - flight recorder for the Morning Worker's unattended run (2026-10-21).

        On 10-21 the 8 AM run opened, was armed, and sent nothing, and nothing recorded why: the
        worker's log lives in a tab that closes, and this bridge only logs restarts. This keeps one
        line per run event (task opened, armed or not, board age, queue size per lane, each /send
        answer's refusal code, how the run ended) in worker_runs.jsonl. It writes nothing else and
        decides nothing: no send, hold or suppression path reads it. COUNTS AND CODES ONLY: the
        event name is a short slug, and every value is a number, bool, or a string cut to 80
        characters, so a case number, name or address has no field to ride in."""
        ln = int(self.headers.get('Content-Length') or 0)
        if ln <= 0 or ln > 20_000:
            return self._json(400, {'ok': False, 'err': 'missing or oversized body'})
        try:
            d = json.loads(self.rfile.read(ln).decode('utf-8'))
        except Exception:
            return self._json(400, {'ok': False, 'err': 'bad json'})
        ev = re.sub(r'[^a-z0-9_]', '', str(d.get('ev') or '').lower())[:40]
        if not ev:
            return self._json(400, {'ok': False, 'err': 'ev required'})
        x = {}
        raw = d.get('x')
        for k, v in (list(raw.items())[:20] if isinstance(raw, dict) else []):
            k = re.sub(r'[^a-z0-9_]', '', str(k).lower())[:30]
            if k and (v is None or isinstance(v, (bool, int, float, str))):
                x[k] = v[:80] if isinstance(v, str) else v
        rec = {'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
               'ts_local': dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'ev': ev, 'x': x}
        try:
            with _NOTES_LOCK:
                with open(os.path.join(HERE, 'worker_runs.jsonl'), 'a', encoding='utf-8') as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + '\n')
        except Exception as e:
            return self._json(500, {'ok': False, 'err': str(e)[:120]})
        return self._json(200, {'ok': True})

    def _handle_text_check(self):
        """POST /text/check {case, to, pcs?, portfolio?} — the pre-flight every Text button asks BEFORE
        it opens an sms: composer (2026-10-09, Alex chose "Check first").

        /text only records a text after the phone already opened the composer, so it can never stop
        one. This is the call that can. It answers {ok:true} only when ALL of these hold; any other
        answer, an error, a timeout or a bridge that is down means the page opens nothing:
          1. texting is not held (text_hold.py: ledger present, fresh, today's 07:15 sync confirmed)
          2. the case, any of the owner's other cases the page names (pcs / portfolio), and the
             number ('#digits' / '#1digits') are not on the do-not-contact ledger
          3. the case passes the §362 stay gate (same verdict /send and /text use)
        It writes nothing and sends nothing. It only ever refuses."""
        ln = int(self.headers.get('Content-Length') or 0)
        if ln <= 0 or ln > 20_000:
            return self._json(400, {'ok': False, 'blocked': 'bad_request', 'err': 'missing or oversized body'})
        try:
            d = json.loads(self.rfile.read(ln).decode('utf-8'))
        except Exception:
            return self._json(400, {'ok': False, 'blocked': 'bad_request', 'err': 'bad json'})
        if not isinstance(d, dict):
            return self._json(400, {'ok': False, 'blocked': 'bad_request', 'err': 'bad json'})
        case = str(d.get('case') or '').strip()
        if not case:
            return self._json(200, {'ok': False, 'blocked': 'bad_request', 'err': 'no case'})
        _th, _tw = _text_hold()
        if _th:
            return self._json(200, {'ok': False, 'blocked': 'text_hold',
                                    'err': _tw or 'texting held — do-not-contact list not fresh'})
        _tc, _te = _optout_set()
        _td = re.sub(r'\D', '', str(d.get('to') or ''))
        if len(_td) < 10:
            # no number to check = no pre-flight; the page always sends one, so this is a bad caller
            return self._json(200, {'ok': False, 'blocked': 'bad_request', 'err': 'no usable phone number to check'})
        _keys = [case.lower()]
        for _k in ('pcs', 'portfolio'):
            _v = d.get(_k)
            if isinstance(_v, list):
                _keys += [str(x).strip().lower() for x in _v[:60] if isinstance(x, str) and x.strip()]
        if _td:
            _keys += ['#' + _td, '#' + _td[1:]] if (len(_td) == 11 and _td[0] == '1') else ['#' + _td, '#1' + _td]
        _hit = next((k for k in _keys if k in _tc), None)
        if not _hit:
            # rep-logged hard no / DNC in worker_notes that the nightly sweep has not ledgered yet:
            # _optout_set() leaves '#digits' out (the email path has no use for them), so read them here.
            try:
                from optout_sync import notes_dnc_keys
                try:
                    from optout_sync import OptSet as _OS
                except Exception:
                    _OS = set
                _nk = _OS(notes_dnc_keys())
                _hit = next((k for k in _keys if k in _nk), None)
                if not _hit:
                    _t10 = _td[-10:]
                    _hit = next((k for k in _nk if k.startswith('#') and re.sub(r'\D', '', k)[-10:] == _t10
                                 and len(re.sub(r'\D', '', k)) >= 10), None)
            except Exception:
                _hit = None
        if _hit:
            _log_refusal({'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
                          'd': dt.date.today().isoformat(), 'gate': 'optout', 'ch': 'text',
                          'code': 'text_precheck_optout', 'case': case[:40],
                          'why': 'pre-send check refused: case, owner case or number on the do-not-contact ledger'})
            return self._json(200, {'ok': False, 'blocked': 'optout',
                                    'err': 'on the do-not-contact ledger — do not text'})
        _sv = _stay_gate(case)
        if not _sv.get('ok'):
            _log_refusal({'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
                          'd': dt.date.today().isoformat(), 'gate': 'stay', 'ch': 'text',
                          'code': _sv.get('code') or 'stay_unverified', 'case': case[:40],
                          'why': _sv.get('why', '')})
            return self._json(200, {'ok': False, 'blocked': _sv.get('code') or 'stay_unverified',
                                    'err': 'text refused — %s' % (_sv.get('why') or 'bankruptcy-stay status unknown')})
        return self._json(200, {'ok': True})

    def _handle_text(self):
        """POST /text — the SMS counterpart of mail_sent.json.

        WHY THIS EXISTS. Email history has been server-side since the 2026-08-08 incident (33 owners
        received 4+ emails because _mailHist read only this browser's localStorage). Text history had
        no such ledger at all, so the 3-touch cadence was correct only WITHIN one browser profile: a
        new profile, a second device, or a cleared cache read every owner as never-texted and
        restarted the ladder at touch 1. This closes that.

        `confirmed` is the exact analogue of mail_sent.json's message_id — ONLY confirmed rows count
        as sends. The worker's `textopen` branch deliberately logs no touch (opening a composer is
        not a delivery), so it posts confirmed:false: the attempt stops being invisible without
        becoming a contact.

        Append is read-modify-write under the shared lock, writing the same LIST shape as
        mail_sent.json so _text_ledger() can mirror _mail_ledger() instead of inventing a parser."""
        ln = int(self.headers.get('Content-Length') or 0)
        if ln <= 0 or ln > 200_000:
            return self._json(400, {'ok': False, 'err': 'missing or oversized body'})
        try:
            d = json.loads(self.rfile.read(ln).decode('utf-8'))
        except Exception:
            return self._json(400, {'ok': False, 'err': 'bad json'})
        case = str(d.get('case') or '').strip()
        if not case:
            return self._json(400, {'ok': False, 'err': 'no case'})
        # TEXT HOLD (text_hold.py). A missing, unreadable or stale do-not-contact list means a
        # stop may not be on it. Refuse the ledger write — and the worker treats a refusal as
        # "do not text" — without touching the email path. (Was the Quo inbound scan until
        # 2026-10-07; Quo is gone.)
        _th, _tw = _text_hold()
        if _th:
            return self._json(200, {'ok': False, 'blocked': 'text_hold',
                                    'err': _tw or 'texting held — do-not-contact list not fresh'})
        # Confirmed texts are contact. The same §362 gate as /send: a lead with no fresh
        # federal clear (Broward / Palm Beach) or an open match stays untexted. Opening a
        # composer (confirmed false) is not a send and is not held here.
        if bool(d.get('confirmed')):
            _sv = _stay_gate(case)
            if not _sv.get('ok'):
                _log_refusal({'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
                              'd': dt.date.today().isoformat(), 'gate': 'stay', 'ch': 'text',
                              'code': _sv.get('code') or 'stay_unverified',
                              'case': case[:40], 'why': _sv.get('why', '')})
                return self._json(451, {'ok': False, 'blocked': _sv.get('code') or 'stay_unverified',
                                        'err': 'text refused — %s' % (_sv.get('why') or 'bankruptcy-stay status unknown')})
        # TRIPWIRE, not a gate (2026-10-09). This endpoint is called AFTER the owner's phone opened
        # the sms: composer, and the board ignores the reply, so a refusal here cannot stop a text
        # and would only drop the row the 3-touch cap counts. What it can do is leave a durable
        # record that a text went to someone on the do-not-contact ledger (by case, or by number as
        # '#digits' / '#1digits'). The gate that prevents it is _textContactBlocked on the board.
        if bool(d.get('confirmed')):
            try:
                _tc, _te = _optout_set()
                _td = re.sub(r'\D', '', str(d.get('to') or ''))
                _tk = [case.lower()] + (['#' + _td, '#' + _td[1:]] if len(_td) == 11 and _td[0] == '1'
                                         else (['#' + _td, '#1' + _td] if _td else []))
                if any(k in _tc for k in _tk):
                    _log_refusal({'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
                                  'd': dt.date.today().isoformat(), 'gate': 'optout', 'ch': 'text',
                                  'code': 'text_sent_to_optout', 'case': case[:40],
                                  'why': 'a confirmed text was logged for a case or number on the '
                                         'do-not-contact ledger'})
            except Exception:
                pass
        rec = {'d': dt.date.today().isoformat(),
               'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
               'ch': 'text', 'case': case,
               'pkey': str(d.get('pkey') or ''),
               'to': re.sub(r'\D', '', str(d.get('to') or '')),
               'owner': str(d.get('owner') or '')[:60],
               'stage': str(d.get('stage') or ''), 'tone': str(d.get('tone') or ''),
               'lang': str(d.get('lang') or ''),
               'body_len': int(d.get('body_len') or 0),
               'confirmed': bool(d.get('confirmed')),
               'device': str(d.get('device') or '')[:40]}
        path = os.path.join(HERE, 'text_sent.json')
        try:
            with _NOTES_LOCK:
                rows = []
                if os.path.exists(path):
                    try:
                        rows = json.load(open(path, encoding='utf-8')) or []
                    except Exception:
                        rows = []          # a corrupt ledger must never block recording a send
                        try:               # ...but never DESTROY the history: park the unreadable file first
                            import shutil
                            shutil.copy2(path, path + '.corrupt-' + dt.datetime.now().strftime('%Y%m%d%H%M%S'))
                        except Exception:
                            pass
                if not isinstance(rows, list):
                    rows = []
                rows.append(rec)
                tmp = path + '.tmp'
                with open(tmp, 'w', encoding='utf-8') as f:
                    json.dump(rows, f, ensure_ascii=False, indent=1)
                os.replace(tmp, path)      # atomic — a half-written ledger is worse than none
        except Exception as e:
            return self._json(500, {'ok': False, 'err': str(e)[:120]})
        return self._json(200, {'ok': True, 'n': len(rows)})

    def _handle_retrace(self):
        """POST /retrace {c, ph} — the worker's bad-number button parks a case here after a
        number proved wrong/dead. The nightly skiptrace consumes retrace_queue.json and
        re-traces those cases even though they are cached; when a fresh number lands, the
        next build re-queues the lead for a second message."""
        ln = int(self.headers.get('Content-Length') or 0)
        if ln <= 0 or ln > 10_000:
            return self._json(400, {'ok': False, 'err': 'missing or oversized body'})
        try:
            d = json.loads(self.rfile.read(ln).decode('utf-8'))
        except Exception:
            return self._json(400, {'ok': False, 'err': 'bad json'})
        case = str(d.get('c') or '').strip()
        if not case:
            return self._json(400, {'ok': False, 'err': 'no case'})
        qp = os.path.join(HERE, 'retrace_queue.json')
        try:
            q = json.load(open(qp, encoding='utf-8')) if os.path.exists(qp) else []
        except Exception:
            q = []
        if not any(str(x.get('c')) == case for x in q if isinstance(x, dict)):
            q.append({'c': case, 'ph': str(d.get('ph') or ''),
                      'd': dt.date.today().isoformat()})
            tmp = qp + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(q, f, indent=1)
            os.replace(tmp, qp)
        return self._json(200, {'ok': True, 'queued': len(q)})

    def _handle_notes(self):
        """POST /notes — persist the tracker's full localStorage state to disk.

        Body cap is 25 MB: fcSentArchive keeps up to 300 full email bodies and fcLeadNotes grows
        with every touch, so the 200 KB /send cap would reject a healthy payload within weeks.
        The `_dealflow_notes` flag is required so a stray POST can never overwrite the ledger
        with junk.
        """
        length = int(self.headers.get('Content-Length', 0) or 0)
        if length <= 0 or length > 25_000_000:
            return self._json(400, {'ok': False, 'err': 'missing or oversized body'})
        try:
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
        except Exception as e:
            return self._json(400, {'ok': False, 'err': f'bad json: {e}'})
        if not (isinstance(payload, dict) and payload.get('_dealflow_notes')):
            return self._json(400, {'ok': False, 'err': 'not a dealflow notes payload'})
        payload['received_utc'] = dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            size = _write_notes(payload)
        except Exception as e:
            return self._json(500, {'ok': False, 'err': f'write failed: {e}'})
        # HARD NO -> LEDGER (2026-09-25). A "stop calling me" tapped in Call Mode wrote
        # status='DO NOT CONTACT' into the notes, synced to the board, and landed here -- and then
        # went nowhere: cadence, the CLI and this bridge's own /send gate read optouts.json, which
        # nothing on that path ever wrote. The person kept getting touches 2-4. Every DNC in the
        # push is ledgered now, add-only, through the one writer.
        _ledgered = 0
        try:
            from optout_sync import ledger_from_notes
            _added, _ = ledger_from_notes(payload, src='call-mode/board notes push (%s)'
                                          % str(payload.get('device') or 'device')[:24])
            _ledgered = len(_added)
        except Exception as e:
            self.log_message('notes push: ledger sync FAILED (%s) -- DNCs in this push are not in '
                             'optouts.json yet; optout_sync.py sweeps them nightly', str(e)[:120])
        n_notes = len(payload.get('notes') or {})
        saved = bool(_WROTE.get('ok', True))
        self.log_message('notes push: %d leads, %d log entries, %d KB — %s',
                         n_notes, len(payload.get('workerLog') or []), size // 1024,
                         'saved' if saved else 'REFUSED (poorer than the backup on disk)')
        out = {'ok': True, 'saved': saved, 'notes_count': n_notes, 'bytes': size,
               'ledgered_dnc': _ledgered}
        # What actually LANDED, not just what was sent. Under the merge a push always saves, so the
        # useful number is how much of it was new.
        out['merged_cases'] = _WROTE.get('new_cases', 0)
        out['merged_rows'] = _WROTE.get('new_rows', 0)
        out['disk_richness'] = _WROTE.get('out', 0)
        if not saved:
            # 200, not an error: the SERVER did the right thing. But the client must be able to
            # tell "backed up" from "refused" — it could not before, and 17 refusals this month
            # went unnoticed on the devices that made them.
            out['refused'] = 'richer state already on disk'
            out['disk_richness'] = _WROTE.get('cur')
            out['push_richness'] = _WROTE.get('inc')
        return self._json(200, out)

    def do_POST(self):
        global _LAST_POST
        if not self._auth():
            return
        _LAST_POST = time.time()          # a code reload waits until POSTs have been quiet a while
        if self.path.startswith('/notes'):
            return self._handle_notes()
        if self.path.startswith('/marks/consumed'):   # BEFORE /mark — startswith('/mark') shadows it
            return self._handle_marks_consumed()
        if self.path.startswith('/mark'):
            return self._handle_mark()
        if self.path.startswith('/runlog'):
            return self._handle_runlog()
        if self.path.startswith('/retrace'):
            return self._handle_retrace()
        if self.path.startswith('/text/check'):       # BEFORE /text — startswith('/text') shadows it
            return self._handle_text_check()
        if self.path.startswith('/text'):
            return self._handle_text()
        if not self.path.startswith('/send'):
            return self._json(404, {'ok': False, 'err': 'unknown path'})

        # ---- parse body ----
        length = int(self.headers.get('Content-Length', 0) or 0)
        if length <= 0 or length > 200_000:
            return self._json(400, {'ok': False, 'err': 'missing or oversized body'})
        try:
            payload = json.loads(self.rfile.read(length).decode('utf-8'))
        except Exception as e:
            return self._json(400, {'ok': False, 'err': f'bad json: {e}'})

        to = str(payload.get('to') or '').strip().lower()
        # extra traced addresses for the same owner — validated individually so one
        # malformed skiptrace result cannot poison the whole send.
        bcc = ', '.join(a for a in (x.strip().lower() for x in
                        str(payload.get('bcc') or '').split(',')) if _EMAIL_RE.match(a))
        # ---- FOLLOW-UP TRIM: fan out on FIRST contact only ------------------------------------
        # BCC carries the owner's other traced inboxes so touch #1 lands wherever they actually
        # read mail (~2.7 recipients per send). Spending that fan-out on touches #2-3 tripled
        # recipient burn for people we already reached — it is why 2026-08-17 stopped at 451/450
        # recipients with ~200 emailable leads still queued. If the primary address has EVER been
        # mailed by this system, this send is a follow-up: To-only. Coverage was already spent
        # where it counts, and the reclaimed budget nearly triples cadence-day capacity.
        if bcc:
            _tl = to
            for _e in _load_ledger():
                if _e.get('ch') != 'email' or not _e.get('message_id'):
                    continue
                _all = [str(_e.get('to') or '')] + str(_e.get('bcc') or '').split(',')
                if _tl in {a.strip().lower() for a in _all if a.strip()}:
                    bcc = ''
                    break
        subj = str(payload.get('subj') or '').strip()
        body = str(payload.get('body') or '')
        meta = payload.get('meta') or {}
        if not isinstance(meta, dict):
            return self._json(400, {'ok': False, 'err': 'meta must be an object'})
        # Local file paths to attach (case workups: docket PDFs, judgments, deeds). List of strings.
        attach = payload.get('attach') or []
        if isinstance(attach, str):
            attach = [attach]
        if not isinstance(attach, list) or any(not isinstance(x, str) for x in attach):
            return self._json(400, {'ok': False, 'err': 'attach must be a string or list of file paths'})
        # Documents only. A path is caller-supplied, so without this a request could mail out a key
        # file, a ledger or a credential by naming it (2026-11-14 audit).
        if any(os.path.splitext(x)[1].lower() not in _ATTACH_EXT for x in attach):
            return self._json(400, {'ok': False, 'err': 'attach: only pdf, png, jpg, jpeg and docx files'})

        # ---- ON-FILE SEND (Call Mode one-tap, 2026-11-13) ------------------------------------
        # meta.onfile with no `to`: the page does not hold the lead's addresses, so it names the
        # case and the bridge looks them up. The first becomes `to`, the rest `bcc`, exactly the
        # shape the Morning Worker posts; every check below then runs on them unchanged (opt-out,
        # stay, the pick of ONE address, caps, dedupe, mail_guard). A test send never takes this path.
        _onfile = False
        if not to and meta.get('onfile') and not meta.get('test'):
            _of = _onfile_emails(meta.get('c'))
            if not _of:
                return self._json(200, {
                    'ok': False, 'skip': True, 'blocked': 'no_onfile_email',
                    'err': 'No email address on file for this lead. Find one on Whitepages and paste it.'})
            to, bcc = _of[0], ', '.join(_of[1:])
            _onfile = True

        if not _EMAIL_RE.match(to):
            return self._json(400, {'ok': False, 'err': 'invalid to address'})
        if not subj or not body:
            return self._json(400, {'ok': False, 'err': 'subj and body required'})

        # ---- LEDGER STALENESS (2026-09-05 desktop incident) — fail closed ----------------------
        # A stale (or missing) optouts.json means the opt-out gate below is checking against a
        # ledger that may lack recent STOPs. Refuse owner sends outright rather than send through
        # it. meta.test sends (1:1 to the advisor/operator, never an owner) stay allowed — the
        # email-level opt-out match below still applies to them.
        _age = _optout_age_days()
        _is_test = bool(meta.get('test'))
        # Checked against the BCC as the client sent it, before the follow-up trim above dropped
        # it: a test flag offered with any owner address on it is refused, trimmed or not.
        if _is_test and not _operator_recipients(
                [to] + str(payload.get('bcc') or '').split(','),
                (_load_credentials() or (None, None))[0]):
            self.log_message('SEND REFUSED [test_not_operator] case=%s',
                             str(meta.get('c') or '-')[:40])
            return self._json(451, {
                'ok': False, 'blocked': 'test_not_operator', 'skip': True,
                'err': ('send refused: meta.test is only for the advisor or the sending account; '
                        'a send to anyone else goes through every owner check')})
        if not _is_test and (_age is None or _age > OPTOUT_MAX_AGE_DAYS):
            return self._json(200, {
                'ok': False, 'blocked': 'optout_stale',
                'err': ('DO-NOT-CONTACT ledger is %s (max %.0fd) — refresh optouts.json '
                        '(optout_sync.py, or sync from the operator machine) before sending'
                        % ('MISSING' if _age is None else '%.1f days old' % _age,
                           OPTOUT_MAX_AGE_DAYS))})
        # UNREADABLE is not the same as stale. A file that exists and was touched today but does
        # not parse used to fall through to an empty opt-out set — a pass. Refuse every send,
        # including meta.test: there is no list to check the address against.
        if not _optout_readable():
            return self._json(200, {
                'ok': False, 'blocked': 'optout_stale',
                'err': 'DO-NOT-CONTACT ledger is UNREADABLE — refusing every send until '
                       'optouts.json parses'})

        # ---- TODAY'S 07:15 OPT-OUT SYNC (2026-09-26 decision) — fail closed, ALL sends ------------
        # optouts.json has one writer, the 07:15 sync (morning_sync.py: replies.py -> optout_sync's
        # ledger_add -> ledger_sync.py). If that has not finished OK TODAY, a STOP that came in
        # overnight may not be in the list yet, so EVERY send holds - test sends too - rather than
        # mail against yesterday's list. `blocked: optout_stale` on purpose: it is the one refusal
        # today's Morning Worker already answers by PAUSING the run with the queue intact (and it
        # logs the err, which names the real cause). Cleared by a clean sync run, nothing else.
        _sg = _sync_verdict()
        if not _sg.get('ok'):
            self.log_message('SEND HELD [sync] — %s', _sg.get('reason', ''))
            return self._json(200, {'ok': False, 'blocked': 'optout_stale', 'hold': 'sync',
                                    'err': _sg.get('reason') or 'HOLD - opt-out sync not confirmed today'})

        # ---- OPT-OUT BACKSTOP (2026-08-19 stress-test CRITICAL) --------------------------------
        # Refuse to email anyone on the DO-NOT-CONTACT ledger, matched by recipient email OR by the
        # meta.c case. meta.test sends are 1:1 to the advisor/operator (Brief Jesse, case workups),
        # never to an owner — those bypass the CASE check, but the EMAIL check still applies so even
        # a test can't reach an opted-out address. A written STOP followed by another email is the
        # exact FTSA/FDUTPA fact pattern that ends this business.
        _oo_cases, _oo_emails = _optout_set()
        _every = [to] + [a.strip().lower() for a in bcc.split(',') if a.strip()]
        _hit_email = next((a for a in _every if a in _oo_emails), None)
        _case = str((meta or {}).get('c') or '').strip().lower()
        # SAME OWNER, OTHER CASE (2026-10-08). The ledger is keyed by case, so a stop on one of an
        # owner's cases did not refuse a send for another unless they shared the exact address.
        # The board hands over the owner's other cases (meta.pcs) and any portfolio cases riding in
        # this one message (meta.portfolio); a stop on ANY of them refuses the send. It can only
        # add a refusal: a missing or forged list leaves today's checks exactly as they were.
        _sibs = []
        if not _is_test:
            for _k in ('pcs', 'portfolio'):
                _v = (meta or {}).get(_k)
                if isinstance(_v, list):
                    _sibs += [str(x).strip().lower() for x in _v[:60] if isinstance(x, str) and x.strip()]
        _hit_sib = next((c for c in _sibs if c in _oo_cases), None)
        if _hit_email or (_case and _case in _oo_cases and not _is_test) or _hit_sib:
            return self._json(200, {
                'ok': False, 'blocked': 'optout',
                'err': ('recipient is on the DO-NOT-CONTACT ledger (%s) — send refused'
                        % ('email ' + _hit_email if _hit_email
                           else ('case ' + _case if (_case and _case in _oo_cases)
                                 else 'same owner, case ' + _hit_sib)))})

        # ---- §362 BANKRUPTCY-STAY GATE (2026-09-26) — fail closed --------------------------------
        # The case's stay status is decided HERE, from sale_history_cache.json, never from what the
        # board page says. A board is a snapshot: a tab left open overnight, or a build from before
        # sale_history.py read the petition, still shows a stayed case as workable, and three Miami
        # cases were emailed under a live stay the week of 2026-09-21 exactly that way. Every other
        # sender (outreach_email, outreach_mail, morning_planner, cadence) already refused them.
        #
        # Refused: an active stay not lifted; no case on the request; a number with no Miami-Dade
        # stem (no durable stay source exists for it); a stem the cache has never read; a cache that
        # is missing or will not parse. See stay_gate.py for why each of those is a refusal.
        #
        # 451 + skip for a per-case verdict: today's worker logs the err and advances to the next
        # lead (its generic non-2xx branch), and a 403 would trip its bounce-breaker branches. 503
        # when the stay data itself is unreadable — that refuses EVERY owner send until fixed.
        # meta.test sends are 1:1 to the advisor/operator (Brief Jesse, workups), never to an owner,
        # and skip this gate the same way they skip the case-level opt-out match above.
        if not _is_test:
            _sv = _stay_gate((meta or {}).get('c'))
            if not _sv.get('ok'):
                _code = _sv.get('code') or 'stay_data_unavailable'
                _log_refusal({'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
                              'd': dt.date.today().isoformat(), 'gate': 'stay', 'code': _code,
                              'case': str((meta or {}).get('c') or '')[:40],
                              'matched': _sv.get('matched') or [],
                              'wl': str((meta or {}).get('wl') or ''), 'why': _sv.get('why', '')})
                self.log_message('SEND REFUSED [%s] case=%s — %s', _code,
                                 str((meta or {}).get('c') or '-')[:40], _sv.get('why', ''))
                return self._json(503 if _code == 'stay_data_unavailable' else 451, {
                    'ok': False, 'blocked': _code, 'skip': _code != 'stay_data_unavailable',
                    'case': _sv.get('case', ''), 'matched': _sv.get('matched') or [],
                    'err': 'send refused — %s' % _sv.get('why', 'bankruptcy-stay status unknown')})

        # ---- FIRST-TOUCH DELIVERABILITY GATE + ONE ADDRESS PER PERSON (2026-09-26) ------------
        # See _recipient_verdict. Runs after the opt-out backstop (which refuses the whole send if
        # ANY offered address is on the ledger) and before every cap, so a held send spends nothing.
        # The first address in [to] + bcc with delivery evidence becomes the only recipient; the
        # rest are dropped. No address with evidence = held: 451 + skip, the per-lead refusal the
        # worker already logs and advances past (a 403 would trip its bounce-breaker branch).
        # meta.test sends (1:1 to the advisor/operator) are exempt, as they are from the breaker.
        _gate = None
        _first_touch = False
        _ft_slot = ''                # the first-touch sender slot this send holds (released once counted)
        if not _is_test:
            _offered = _norm_addrs(to, bcc)
            _ev = _deliverability_evidence()
            _pick, _verdicts = _pick_recipient(_offered, _ev)
            if not _pick:
                _first = not any(a in _ev['last_mailed'] for a in _offered)
                _codes = sorted({c for _a, c, _w in _verdicts})
                _log_refusal({'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
                              'd': dt.date.today().isoformat(), 'gate': 'deliverability',
                              'code': 'unverified_first_touch' if _first else 'unverified_recipient',
                              'case': str((meta or {}).get('c') or '')[:40],
                              'verdicts': _codes, 'n': len(_verdicts),
                              'wl': str((meta or {}).get('wl') or '')})
                self.log_message('SEND HELD [deliverability] case=%s — %d address(es): %s',
                                 str((meta or {}).get('c') or '-')[:40], len(_verdicts), ', '.join(_codes))
                return self._json(451, {
                    'ok': False, 'skip': True, 'hold': 'deliverability',
                    'blocked': 'unverified_first_touch' if _first else 'unverified_recipient',
                    'verdicts': [{'addr': a, 'verdict': c, 'why': w} for a, c, w in _verdicts],
                    'err': ('HELD — every address on file for this owner is known dead (%s). '
                            'Nothing was sent.'
                            % '; '.join('%s: %s' % (c, w) for _a, c, w in _verdicts[:3]))})
            _gate = {'to': _pick, 'verdict': next(c for a, c, _w in _verdicts if a == _pick),
                     'dropped': len(_verdicts) - 1}
            to, bcc = _pick, ''
            # first touch = this address has never been mailed. An owner who wrote to us from an
            # address we never mailed is a conversation, not a first touch.
            _first_touch = _pick not in _ev['last_mailed'] and _gate['verdict'] != 'replied'
            # FOLLOW-UP vs A STALE BOUNCE LIST (2026-10-19). The verdict above read
            # bounced_emails.json; this asks whether that list has been refreshed since the last
            # email to this address. First touches are not touched here (the pause is separate).
            if not _first_touch:
                _fbh = _followup_bounce_hold(_pick, _gate['verdict'], _ev['bounced'])
                if _fbh:
                    _log_refusal({'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
                                  'd': dt.date.today().isoformat(), 'gate': 'bounce_scan',
                                  'code': 'bounce_scan_stale',
                                  'case': str((meta or {}).get('c') or '')[:40],
                                  'wl': str((meta or {}).get('wl') or '')})
                    self.log_message('SEND HELD [bounce_scan] case=%s — %s',
                                     str((meta or {}).get('c') or '-')[:40], _fbh)
                    return self._json(451, {'ok': False, 'skip': True, 'hold': 'bounce_scan',
                                            'blocked': 'bounce_scan_stale', 'err': _fbh})

        # (The 10-a-day cap on unverified first emails was removed 2026-11-13, Alejandro.)

        # ---- daily cap ----
        rcpt = _recipients_today()
        if rcpt >= self.recipient_cap:
            return self._json(429, {
                'ok': False,
                'err': (f'daily RECIPIENT cap reached ({rcpt}/{self.recipient_cap}) — '
                        f'BCC fan-out counts toward the 500/day Gmail limit'),
                'sent_today': _sent_today_count(), 'cap': self.daily_cap,
                'recipients_today': rcpt, 'recipient_cap': self.recipient_cap})
        n = _sent_today_count()
        if n >= self.daily_cap:
            return self._json(429, {
                'ok': False, 'err': f'daily cap reached ({n}/{self.daily_cap})',
                'sent_today': n, 'cap': self.daily_cap,
            })

        # ---- BOUNCE CIRCUIT BREAKER ----
        # Hard stop on BULK outreach when the trailing bounce rate is unsafe. 1:1 replies to a
        # human who wrote to us are exempt (meta.test) -- gagging a live conversation to protect
        # deliverability would be the wrong trade, and one message cannot move the rate.
        # An unreadable list is not that exemption: there is no list to check, so every send
        # holds, including meta.test.
        # A throw while reading the pause is a hold too. Sending because the check crashed is
        # how a first touch leaves during an outage of the one file that is supposed to stop it.
        try:
            _hb = _bounce_health()
        except Exception as _bhe:
            if meta.get('test'):
                _hb = {'blocked': False, 'list_unreadable': False, 'ft_rule': 'unmeasured',
                       'ft_measured': False}
            else:
                return self._json(403, {
                    'ok': False, 'blocked': 'bounce_rate', 'skip': True,
                    'err': ('BLOCKED: the bounce list could not be read (%s). Nothing was sent.'
                            % str(_bhe)[:80])})
        if _hb.get('list_unreadable'):
            return self._json(200, {
                'ok': False, 'blocked': 'bounce_rate',
                'err': 'bounce list is UNREADABLE — refusing every send until '
                       'bounced_emails.json parses'})
        # FIRST-EMAIL GATES REMOVED 2026-11-13 (Alejandro): the post-cutoff bounce pause, the
        # slow-restart cap that followed it, and verified-only mode (the trailing-rate breaker with
        # its proven and probe lanes) no longer refuse anything. What still holds a send here: an
        # unreadable bounce list (above), an unreadable ledger (below), the opt-out ledger, the
        # bankruptcy stay, mail_guard, the daily caps and each warm-up sender's own daily cap.
        if not meta.get('test'):
            # A ledger that exists but will not parse reads as zero sends, which would lift every
            # cap and the 24h dedupe. A first email holds until it parses.
            if _first_touch and _ledger_unreadable():
                return self._json(409, {
                    'ok': False, 'skip': True, 'first_touch_cap': True,
                    'err': 'first touch held: mail ledger unreadable'})

        # ---- 24h per-recipient dedupe + in-flight claim (unless test flag set) ----
        # Covers `to` AND every BCC, and reserves them atomically so a concurrent request cannot
        # slip between the check and the ledger write. See _claim_recipients.
        _claimed = []
        if not meta.get('test'):
            _want = _norm_addrs(to, bcc)
            ok_claim, blocker, why = _claim_recipients(_want, hours=24)
            if not ok_claim:
                return self._json(409, {
                    'ok': False, 'err': f'{blocker} {why}',
                    'skip': True,
                })
            _claimed = _want

        # ---- credentials ----
        user, pw = _load_credentials()
        if not (user and pw):
            _release_recipients(_claimed)
            return self._json(500, {'ok': False, 'err': 'no gmail.key credentials'})
        snd = _load_sender()
        from_display = (snd.get('name') or '').strip()
        # BALLOON LANE SIGNS AS THE ADVISOR (2026-09-08). The investor refi pitch's whole asset is
        # Jesse's name (vault: Refi Lane note). From display and body signature must be the SAME
        # person or the mail reads as forged; both read sender.json balloon_signer. Alias unchanged.
        if str(meta.get('wl') or '').lower() == 'balloon' and (snd.get('balloon_signer') or '').strip():
            from_display = str(snd['balloon_signer']).strip()

        # ---- LANE -> FROM ADDRESS + per-alias warm-up cap (senders.json, 2026-09-07) ----------
        # meta.wl is the Morning Worker lane (replied/urgent/active/early/balloon). Test sends (advisor
        # briefs, workups) are 1:1 and always leave from the login, never a warming alias.
        _cfg = _load_senders()
        from_addr = None
        _ft_senders = _first_touch_senders(_cfg)
        if _first_touch and _ft_senders:
            # FIRST TOUCH FROM THE WARM-UP DOMAINS (2026-09-26): rotate across first_touch.from,
            # each under its first-touch cap AND its alias ramp cap. The main domain rests. 409+skip
            # like the alias cap below: the worker logs it and advances (follow-ups still send).
            if not _senders_active(user, _cfg):
                _release_recipients(_claimed)
                return self._json(409, {
                    'ok': False, 'skip': True, 'first_touch_cap': True,
                    'err': ('first touch HELD — the login %s cannot send as the warm-up domains '
                            '(%s), and first touches no longer leave from the main domain'
                            % (user, ', '.join(_ft_senders)))})
            _ftp, _ftst = _reserve_first_touch_from(_cfg)
            if not _ftp:
                _release_recipients(_claimed)
                return self._json(409, {
                    'ok': False, 'skip': True, 'alias_cap': True, 'first_touch_cap': True,
                    'err': ('first-touch capacity used up today — %s; first touches resume tomorrow, '
                            'follow-ups still send' % '; '.join(
                                '%s %d/%d first touches, %d/%d sends' % (x['addr'], x['first_touch_today'],
                                x['first_touch_cap'], x['sent_today'], x['alias_cap']) for x in _ftst)),
                    'sent_today': _sent_today_count(), 'cap': self.daily_cap})
            from_addr = _ftp if _ftp != user else None
            _ft_slot = _ftp
            meta['touch'] = 'first'
        elif _senders_active(user, _cfg) and not meta.get('test'):
            _wl = str(meta.get('wl') or '').lower()
            # a follow-up leaves from whichever address last mailed this recipient (same thread);
            # otherwise the lane map, exactly as before
            _cand = _thread_from(to, _cfg, user) or _lane_from(_cfg, _wl)
            # THE CAP IS METERED ON THE ADDRESS, NOT ON WHETHER IT IS THE LOGIN (fixed 2026-09-18).
            #
            # This check used to live inside `if _cand != user`, so the one address that is BOTH a
            # lane target and the login -- alejandro@bsgflorida.com -- was the only address in the
            # system with no daily ceiling but the global 300. That mattered from 2026-09-11, when
            # _lane_from() started routing every lane to the main domain while the warming aliases
            # sit at zero: from that day every lane resolved to the login and every send took the
            # uncapped branch. On the morning of 2026-09-18 the Morning Worker delivered 182
            # messages from a domain senders.json caps at 40, in sixteen minutes, and nothing
            # refused one. _lane_from's own docstring promised "this can never push bsgflorida.com
            # past 40" -- it was true of the routing and false of the enforcement.
            #
            # `from_addr` still stays None when the lane address IS the login (there is nothing to
            # rewrite in the From: header), but the ceiling is now read and enforced either way.
            if _cand:
                _acap = _ramp_cap(_cfg, _cand)
                _asent = _alias_sent_today(_cand)
                if _asent >= _acap:
                    _release_recipients(_claimed)
                    # 409+skip: the worker logs the sentence and advances to the next lead. It is a
                    # skip, not a stop, because other lanes may still have room on their own alias.
                    return self._json(409, {
                        'ok': False, 'skip': True, 'alias_cap': True,
                        'err': (f'{_cand} is at its daily cap ({_asent}/{_acap}) — '
                                f'the {_wl or "default"} lane resumes tomorrow'),
                        'sent_today': _sent_today_count(), 'cap': self.daily_cap})
                # Only rewrite From: when the lane address differs from the login. Same address =
                # nothing to rewrite, but it was still metered above.
                from_addr = _cand if _cand != user else None

        # ---- FOLLOW-UPS SWITCH ---------------------------------------------------------------
        # After the 24h claim, immediately before SMTP. A first touch (never mailed, and
        # not a Re:/Fwd:/Fw: subject) does not consult this. Unset is a dry run: case and
        # step on stdout, no ledger row, claim released. Any value other than exactly 1,
        # or an environment that cannot be read, refuses the same way and says so.
        _blk = followup_block(_first_touch, subj, _is_test, None)
        if _blk:
            _release_recipients(_claimed)
            _release_first_touch_slot(_ft_slot)
            _mode, _why = _blk
            _case = str((meta or {}).get('c') or '').strip()
            _line = followup_list_line(
                _case, followup_step_number(meta, _followup_prior_sends(_case)))
            print(_line, flush=True)
            self.log_message('follow-up %s %s', 'off' if _mode == 'off' else 'refused', _line)
            if _mode == 'off':
                return self._json(200, {
                    'ok': False, 'blocked': 'followups_off', 'dry_run': True, 'skip': False,
                    'err': 'follow-ups are off (DEALFLOW_FOLLOWUPS_ON is not set). Nothing sent.'})
            return self._json(503, {
                'ok': False, 'blocked': 'followups_bad', 'skip': False,
                'err': 'follow-ups refused: %s. Nothing sent.' % _why})

        # ---- send ----
        try:
            import mail_guard as _MG
            with _MG.gated('send_server'):
                mid = _smtp_send(user, pw, from_display, to, subj, body, bcc, attach, from_addr=from_addr)
        except smtplib.SMTPAuthenticationError as e:
            _release_recipients(_claimed)
            _release_first_touch_slot(_ft_slot)      # nothing left: the slot is free again
            return self._json(401, {'ok': False, 'err': f'SMTP AUTH failed: {e}'})
        except Exception as e:
            # A merge-field refusal is raised before SMTP. Nothing was accepted, so the claim
            # and the first-touch slot are free, and this must not look like a maybe-sent:
            # a 502 plus _mark_memory_only() froze the bridge on a message that never left.
            try:
                import mail_guard as _MGerr
                _merge_refuse = isinstance(e, _MGerr.UnsendableError)
            except Exception:
                _merge_refuse = False
            # The seed-test pause (deliverability.PlacementHold) is the same kind of refusal:
            # raised before SMTP, so it is a skip with the claim released.
            if _merge_refuse and type(e).__name__ == 'PlacementHold':
                _release_recipients(_claimed)
                _release_first_touch_slot(_ft_slot)
                print('SEND SKIP [placement] %s — %s' % (to, str(e)[:200]), flush=True)
                return self._json(451, {
                    'ok': False, 'skip': True, 'blocked': 'placement',
                    'err': str(e)[:300]})
            if _merge_refuse:
                _release_recipients(_claimed)
                _release_first_touch_slot(_ft_slot)
                print('SEND SKIP [merge] %s — %s' % (to, str(e)[:200]), flush=True)
                return self._json(451, {
                    'ok': False, 'skip': True, 'blocked': 'merge_fields',
                    'err': str(e)[:300]})
            # NOTE: the claim is deliberately NOT released on a generic send failure — the SMTP
            # exception can arrive after Gmail already accepted the message, and re-sending on a
            # maybe-delivered address is exactly the duplicate this guard exists to prevent. The
            # 24h ledger entry written just below keeps it blocked; a real retry is tomorrow.
            _mark_memory_only()                       # outcome unknown: no code reload today
            _append_ledger({
                'd': dt.date.today().isoformat(),
                'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
                'ch': 'email', 'from': user, 'to': to,
                'owner': meta.get('owner') or '',
                'case': meta.get('c') or '',
                'error': str(e)[:200],
                'test_mode': bool(meta.get('test')),
                # Same field as the success row. An errored row counts toward no quota (every
                # counter requires message_id and no error), but SMTP can fail AFTER Gmail accepted
                # the message, so this row may describe a delivered email — worth knowing which
                # evidence let it out.
                'gate': (_gate or {}).get('verdict') or '',
            })
            return self._json(502, {'ok': False, 'err': f'send failed: {e}'})

        # The email is ALREADY SENT at this point (mid came back from a real SMTP transaction).
        # Everything below is bookkeeping. If it throws — even after _append_ledger's own retries
        # — that must never surface to the client as a send failure: the worker's catch() branch
        # treats a broken /send response as "the bridge is down" and (correctly, for an ACTUAL
        # outage) pauses the whole auto-run. A logging hiccup is not an outage, and pausing a
        # healthy unattended run on one is a worse bug than the log gap it would be protecting
        # against. Caught live 2026-08-05: exactly this ordering turned one transient ledger-write
        # error into "the morning worker looks like it's failing" — the send had gone through fine.
        ledger_err = ''
        try:
            _append_ledger({
                'd': dt.date.today().isoformat(),
                'ts_utc': dt.datetime.now(dt.timezone.utc).isoformat(),
                'ch': 'email',
                # bcc is recorded because _recipients_today() meters Gmail's real limit off it.
                # Without it every multi-address send would count as one recipient and the ceiling
                # would never bind — the exact failure the ceiling exists to prevent.
                # 'from' is the address the recipient SAW (the lane alias when one applied) —
                # _alias_sent_today meters the per-alias warm-up cap off this field.
                'from': from_addr or user, 'to': to, 'bcc': bcc,
                'login': user,
                'owner': meta.get('owner') or '',
                'case': meta.get('c') or '',
                'addr': meta.get('addr') or '',
                'lang': meta.get('lang') or 'en',
                'portfolio': meta.get('portfolio') or [],
                'subj': subj, 'body_len': len(body),
                'message_id': mid,
                'test_mode': bool(meta.get('test')),
                # 'proven' = passed the breaker on acceptance evidence; 'probe' = one of
                # today's quota of unknown-address verification sends. Absent on normal sends.
                'lane': meta.get('lane') or '',
                # WHICH EVIDENCE ADMITTED THIS SEND (_recipient_verdict's code for the address
                # actually mailed): 'delivered' / 'replied' = OBSERVED acceptance; 'zerobounce_valid'
                # = a paid API assertion and nothing more. Empty on a meta.test send, which skips the
                # gate. Recorded because the ledger had no way to tell those apart after the fact:
                # reconstructing the 2026-10-21 wave (43 sends, 42 to never-mailed addresses, 5
                # hard bounces) needed first-send dates per address to infer what the gate had done,
                # and inference is not a basis for metering. `gate_dropped` is how many of the
                # owner's other addresses the one-address-per-person rule discarded.
                'gate': (_gate or {}).get('verdict') or '',
                'gate_dropped': int((_gate or {}).get('dropped') or 0),
                'wl': str(meta.get('wl') or ''),          # worker lane the send came from
                # 'first' = a first touch from a warm-up sender; _first_touch_sent_today meters it
                'touch': meta.get('touch') or '',
            })
            _release_first_touch_slot(_ft_slot)      # the ledger row counts it from here on
            # The ledger row (to + bcc, ts_utc) is now the 24h dedupe for every claimed address, so
            # the in-flight claim has done its job. Holding it longer turned every later follow-up
            # to these addresses into a 409 "already in flight" skip for the life of the bridge
            # process (2026-10-03 review). Not released when the write fails: then the claim is
            # the only record, and keeping it is the duplicate-safe side.
            _release_recipients(_claimed)
        except Exception as e:
            # Loud on the server side (operator can grep the log) — this is the one real gap the
            # skipped write leaves: this send won't count toward today's cap and its 24h dedupe
            # record is missing, so the same lead COULD be re-queued and re-emailed by a later run
            # before the day rolls over. Worth a manual mail_sent.json check if this ever fires
            # more than once in a row (would mean the retries above are landing on a persistent
            # lock, not a transient one).
            ledger_err = str(e)[:200]
            _mark_memory_only()                       # dedupe is memory-only now: no reload today
            print(f'WARNING: {to} was emailed successfully (mid={mid}) but the ledger write '
                  f'failed — this send is UNRECORDED: {ledger_err}', file=sys.stderr)

        resp = {'ok': True, 'message_id': mid, 'sent_today': _sent_today_count(), 'cap': self.daily_cap}
        if _gate:
            # which address actually got the mail (the gate may have picked a later one) and how
            # many offered addresses were dropped under one-address-per-person
            resp.update(to=_gate['to'], gate=_gate['verdict'], dropped=_gate['dropped'],
                        first_touch=_first_touch, sent_from=from_addr or user)
        if ledger_err:
            resp['ledger_warn'] = ledger_err
        return self._json(200, resp)


# ---------------------------------------------------------------- code reload
# 2026-10-07, Alejandro chose "Self-restart" on the decision card ("i need it to be done
# automatically"). The bridge is started once at logon and then runs for days, so a git pull (the
# 05:30 refresh pulls main) changed the files on disk and left the OLD code answering /health and
# /text. That is how #172 and #173 merged and texting still showed the Quo hold that no longer
# exists. Now the bridge restarts itself on new code, and only when that is safe:
#   - the trigger is a new git commit that IS origin/main (a pull), never a scratch .py, an edit in
#     progress, or a branch someone checked out, and it must stay put for one poll;
#   - the new code must compile AND import in a separate python first;
#   - only when the pull changed a .py file and no .py file has uncommitted changes;
#   - not while a send could be lost: no request being handled, no POST in the last RELOAD_IDLE_S,
#     no first-touch sender slot held in memory, and never again in this process's life once a
#     send's outcome or ledger row was lost (_MEMORY_ONLY): its in-memory claim is then the only
#     dedupe for that address, so only a person restarts that bridge;
#   - shutdown stops new requests, then waits with NO time limit for the ones running to finish,
#     and only then closes the port and starts the new bridge, so os._exit never lands mid-send;
#   - the new bridge must answer /health with its own pid within RELOAD_UP_S, or the old code takes
#     the port back and that commit is not tried again.
# Every hold (opt-out ledger, 07:15 sync, §362, hours, caps) is still read per request from disk.
# DEALFLOW_BRIDGE_RELOAD_POLL_S=0 turns this off.
def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return float(default)


RELOAD_POLL_S = _env_float('DEALFLOW_BRIDGE_RELOAD_POLL_S', '60')
RELOAD_IDLE_S = _env_float('DEALFLOW_BRIDGE_RELOAD_IDLE_S', '300')
RELOAD_UP_S = _env_float('DEALFLOW_BRIDGE_RELOAD_UP_S', '30')
_RELOAD_COMPILE = ('send_server.py', 'text_hold.py', 'sync_gate.py')
# Everything the bridge imports from this repo, most of it lazily inside a request. The preflight
# imports all of them, so a broken dependency is caught while the old bridge (which may still hold
# the old module in memory) is serving, not on the first send after the handover.
_RELOAD_IMPORT = ('send_server', 'text_hold', 'sync_gate', 'stay_gate', 'optout_sync', 'pacer_stay',
                  'outreach_copy', 'mail_guard', 'bk_lookup', 'deliverability')
# Requests being handled right now, counted on the server thread before the request thread starts
# (see _BridgeServer). Not _INFLIGHT: that name is the per-address send dedupe set.
_REQS_ACTIVE = 0
_REQS_LOCK = threading.Lock()
_LAST_POST = 0.0              # time.time() of the last POST (sends, texts, notes, marks)
_MEMORY_ONLY = False          # a send's outcome or ledger row was lost in this process


def _mark_memory_only():
    """A send's dedupe now lives only in this process's memory: it must never self-restart."""
    global _MEMORY_ONLY
    _MEMORY_ONLY = True


def _memory_held():
    """Why restarting now would forget dedupe state, or ''. Checked before and after the drain."""
    if _MEMORY_ONLY:
        return 'a send lost its outcome or ledger row; its dedupe is only in memory (restart by hand)'
    today = dt.date.today().isoformat()
    with _FT_SLOT_LOCK:
        if any(k[0] == today for k in _FT_SLOTS):
            return 'a first-touch sender slot is held in memory'
    return ''


class _BridgeServer(ThreadingHTTPServer):
    def process_request(self, request, client_address):
        global _REQS_ACTIVE
        with _REQS_LOCK:
            _REQS_ACTIVE += 1
        try:
            super().process_request(request, client_address)
        except Exception:
            with _REQS_LOCK:
                _REQS_ACTIVE -= 1
            raise

    def process_request_thread(self, request, client_address):
        global _REQS_ACTIVE
        try:
            super().process_request_thread(request, client_address)
        finally:
            with _REQS_LOCK:
                _REQS_ACTIVE -= 1


def _git(folder, *args):
    import subprocess
    kw = {'cwd': folder, 'capture_output': True, 'text': True, 'timeout': 20}
    if os.name == 'nt':
        kw['creationflags'] = 0x08000000                 # CREATE_NO_WINDOW
    try:
        p = subprocess.run(['git'] + list(args), **kw)
    except Exception:
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def _git_heads(folder=HERE):
    """(HEAD, origin/main) commit ids, or (None, None) when git cannot say."""
    return _git(folder, 'rev-parse', 'HEAD'), _git(folder, 'rev-parse', 'origin/main')


def _py_change(folder, boot, head):
    """(changed .py files boot..head, dirty): dirty = a tracked .py has uncommitted changes.
    None for either when git cannot say (treated as no restart)."""
    diff = _git(folder, 'diff', '--name-only', boot, head, '--', '*.py')
    st = _git(folder, 'status', '--porcelain', '--untracked-files=no', '--', '*.py')
    return (None if diff is None else [n for n in diff.splitlines() if n.strip()]), \
        (None if st is None else bool(st))


def _code_compiles(folder=HERE, also=()):
    """(ok, err) for the bridge files plus every changed .py (`also`). In memory; writes no .pyc."""
    for n in list(_RELOAD_COMPILE) + [a for a in also if a not in _RELOAD_COMPILE]:
        f = os.path.join(folder, n)
        if not os.path.exists(f):
            continue
        try:
            with open(f, 'rb') as fh:
                compile(fh.read(), f, 'exec')
        except Exception as e:
            return False, '%s: %s' % (n, str(e)[:160])
    return True, ''


def _code_imports(folder=HERE):
    """(ok, err). Imports the new modules in a separate python, so a module-level error is caught
    while the running bridge is still up."""
    import subprocess
    kw = {'cwd': folder, 'capture_output': True, 'text': True, 'timeout': 120}
    if os.name == 'nt':
        kw['creationflags'] = 0x08000000
    try:
        mods = [m for m in _RELOAD_IMPORT if os.path.exists(os.path.join(folder, m + '.py'))]
        p = subprocess.run([sys.executable, '-c',
                            'import sys; sys.path.insert(0, "."); import ' + ', '.join(mods)], **kw)
    except Exception as e:
        return False, str(e)[:160]
    return p.returncode == 0, ((p.stderr or '').strip().splitlines() or [''])[-1][:160]


def _reload_log(msg, folder=HERE):
    line = '%s  [reload] %s\n' % (dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), msg)
    try:
        with open(os.path.join(folder, 'send_server.log'), 'a', encoding='utf-8') as fh:
            fh.write(line)
    except Exception:
        pass


def _boot_log(msg, folder=HERE):
    """One line per bridge start/stop in send_server.log. The log only ever recorded reloads, so a
    bridge that launched at 07:45 and was gone by 08:00 (2026-10-21) left nothing to find."""
    line = '%s  [boot] %s\n' % (dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), msg)
    try:
        with open(os.path.join(folder, 'send_server.log'), 'a', encoding='utf-8') as fh:
            fh.write(line)
    except Exception:
        pass


def _reload_blocker(now=None):
    """Why a restart must wait right now, or '' when nothing in memory would be lost."""
    now = time.time() if now is None else now
    held = _memory_held()
    if held:
        return held
    if _REQS_ACTIVE > 0:
        return 'a request is being handled'
    if now - _LAST_POST < RELOAD_IDLE_S:
        return 'sends were made in the last %d seconds' % int(RELOAD_IDLE_S)
    return ''


def _code_watch(srv, state, boot, bad=(), poll_s=None, folder=HERE, sleep=time.sleep,
                heads=None, imports=None, blocker=None, pychange=None):
    """Poll git; when a settled pull of origin/main is safe to load, stop serve_forever() and put
    the new commit in state['reload'] so main() can hand over. `boot` is {'head': ...} shared across
    main()'s rebinds; the first watcher fills it (after the port is bound, so git never delays it)."""
    poll_s = RELOAD_POLL_S if poll_s is None else poll_s
    heads = heads or _git_heads
    imports = imports or _code_imports
    blocker = blocker or _reload_blocker
    pychange = pychange or _py_change
    if not boot.get('head'):
        boot['head'] = heads(folder)[0]
        if not boot['head']:
            _reload_log('off: git cannot read this folder, so new code needs a manual restart', folder)
            return
    boot_head = boot['head']
    prev = boot_head
    said = {}
    while True:
        sleep(poll_s)
        head, origin = heads(folder)
        settled = head == prev
        prev = head
        if not head or head == boot_head or head != origin or head in bad or not settled:
            continue
        why = ''
        changed, dirty = pychange(folder, boot_head, head)
        if not changed:
            continue                              # docs/ publishes and the like: nothing to load
        ok, err = _code_compiles(folder, changed)
        if dirty or dirty is None:
            why = 'a .py file has uncommitted changes'
        elif not ok:
            why = 'does not compile (%s)' % err
        else:
            why = blocker()
            if not why:
                ok, err = imports(folder)
                if not ok:
                    why = 'does not import (%s)' % err
                    bad = set(bad) | {head}
        if why:
            if said.get(head) != why:
                _reload_log('new code %s is waiting: %s' % (head[:8], why), folder)
                said[head] = why
            continue
        _reload_log('new code %s; restarting the bridge on it' % head[:8], folder)
        state['reload'] = head
        srv.shutdown()
        return


def _handover_why(new, folder=HERE, heads=None, pychange=None, blocker=None):
    """Re-checked after the drain, right before the port closes: the tree must still be the commit
    that was validated, and nothing may have become unsafe while the preflight or drain ran (a POST
    that arrived meanwhile restarts the quiet period). '' when the handover may go ahead."""
    heads = heads or _git_heads
    pychange = pychange or _py_change
    blocker = blocker or _reload_blocker
    why = blocker()
    if why:
        return why
    head, origin = heads(folder)
    if head != new or origin != new:
        return 'the checkout moved after it was checked'
    _changed, dirty = pychange(folder, new, new)
    if dirty or dirty is None:
        return 'a .py file has uncommitted changes'
    return ''


def _respawn():
    """Start a fresh bridge on the same interpreter and arguments, detached from this one."""
    import subprocess
    kw = {'cwd': HERE, 'close_fds': True,
          'env': dict(os.environ, DEALFLOW_BRIDGE_RESPAWNED='1')}
    if os.name == 'nt':
        kw['creationflags'] = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw['start_new_session'] = True
    return subprocess.Popen([sys.executable, os.path.abspath(__file__)] + sys.argv[1:], **kw)


def _child_up(child, host, port, wait_s=None):
    """True once the new bridge answers /pid with its own pid, or is alive and holding the port
    when the wait runs out (a slow bridge that is serving is never killed)."""
    end = time.time() + (RELOAD_UP_S if wait_s is None else wait_s)
    while time.time() < end:
        if child.poll() is not None:
            return False
        try:
            with urllib.request.urlopen('http://%s:%d/pid' % (host, port), timeout=5) as r:
                if json.loads(r.read().decode()).get('pid') == child.pid:
                    return True
        except Exception:
            pass
        time.sleep(0.5)
    if child.poll() is None:
        try:
            socket.create_connection((host, port), timeout=3).close()
            return True
        except OSError:
            pass
    return False


# ---------------------------------------------------------------- main
def _already_running(host, port, timeout=2.5):
    """True when a HEALTHY DealFlow bridge already owns this port.

    Windows lets a SECOND process bind a port that is already in use when SO_REUSEADDR is set —
    and http.server sets it via allow_reuse_address. Verified 2026-08-07: two sockets bound
    127.0.0.1:9977 simultaneously with no error. Two live bridges would each keep their own view of
    mail_sent.json's daily count, so the 150/day cap would be enforced twice at half strength and a
    lead could be mailed by both.

    Autostart now fires from TWO places (the Startup folder at logon, and a scheduled task at logon
    plus again before the 8am worker), so a duplicate launch is the EXPECTED case, not an edge one.
    Probe /health and step aside instead of racing for the socket."""
    try:
        with urllib.request.urlopen(f'http://{host}:{port}/health', timeout=timeout) as r:
            return bool(json.loads(r.read().decode()).get('ok'))
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--host', default='127.0.0.1',
                    help='bind address (default 127.0.0.1). A non-loopback address (e.g. a Tailscale IP) is '
                         'refused unless a device key exists (bridge_auth.py), and a wildcard never.')
    ap.add_argument('--port', type=int, default=8823)
    # NOTE: this default SILENTLY OVERRODE Handler.daily_cap — raising the class attribute alone
    # did nothing because main() always reassigns from args. Keep the two in sync.
    ap.add_argument('--limit', type=int, default=Handler.daily_cap,
                    help=f'daily MESSAGE cap (default {Handler.daily_cap}). A separate '
                         f'{Handler.recipient_cap}-RECIPIENT ceiling also applies, because BCC '
                         f'fan-out is what Gmail actually meters.')
    args = ap.parse_args()

    Handler.daily_cap = args.limit
    try:
        import bridge_auth as _BA
        _hs_ok, _hs_why = _BA.host_is_safe(args.host)
    except Exception as e:
        _hs_ok, _hs_why = False, 'bridge_auth.py could not be loaded (%s)' % str(e)[:80]
    if not _hs_ok:
        print('  refusing to start: ' + _hs_why)
        raise SystemExit(2)

    # Idempotent start — see _already_running(). Exit 0, not an error: a duplicate launch means the
    # bridge is up, which is the desired end state.
    if _already_running(args.host, args.port):
        _boot_log('launch skipped, a healthy bridge already owns %s:%s' % (args.host, args.port))
        print(f'  a healthy bridge already owns {args.host}:{args.port} — leaving it alone.')
        return

    user, pw = _load_credentials()
    print()
    print('=' * 62)
    print(f'  DealFlow send bridge — http://{args.host}:{args.port}')
    print('=' * 62)
    print(f'  account:      {user or "(gmail.key missing)"}')
    print(f'  credential:   {"OK" if pw else "MISSING"}')
    print(f'  sent today:   {_sent_today_count()}')
    print(f'  daily cap:    {args.limit}')
    print(f'  ledger:       {SENT_LEDGER}')
    print()
    print('  health:  curl http://127.0.0.1:{}/health'.format(args.port))
    print('  stop:    Ctrl+C')
    print()

    if os.environ.get('DEALFLOW_BRIDGE_RESPAWNED') == '1':
        _reload_log('new bridge serving, pid %d' % os.getpid())
    else:
        _boot_log('bridge starting, pid %d, credential %s' % (os.getpid(), 'ok' if pw else 'MISSING'))
    boot = {'head': None}
    bad = set()
    while True:
        try:
            srv = _BridgeServer((args.host, args.port), Handler)
        except Exception as e:
            _boot_log('could not bind %s:%s: %s' % (args.host, args.port, str(e)[:120]))
            raise
        state = {'reload': None}
        if RELOAD_POLL_S > 0:
            threading.Thread(target=_code_watch, args=(srv, state, boot, frozenset(bad)),
                             daemon=True).start()
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            print('\nstopping...')
            srv.shutdown()
        new = state.get('reload')
        if not new:
            _boot_log('bridge stopped, pid %d' % os.getpid())
            break
        while _REQS_ACTIVE > 0:                  # no time limit: never exit in the middle of a send
            time.sleep(0.2)
        held = _handover_why(new)                # a request in the last loop, or a later pull, may
        if held:                                 # have changed things since the watcher said go
            srv.server_close()
            _reload_log('new code %s not loaded: %s; the old bridge keeps serving' % (new[:8], held))
            continue
        srv.server_close()                       # free the port for the new bridge
        child = _respawn()
        if _child_up(child, args.host, args.port):
            os._exit(0)
        try:
            child.kill()
        except Exception:
            pass
        if _already_running(args.host, args.port):
            # another launcher (logon, the 07:45 task) took the port meanwhile: never run two.
            _reload_log('new code %s did not come up; another bridge owns the port, exiting' % new[:8])
            os._exit(0)
        bad.add(new)
        _reload_log('new code %s did not come up; the old bridge is serving again' % new[:8])


if __name__ == '__main__':
    main()
