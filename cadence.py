"""kimi: email cadence engine — the 4-touch owner sequence that auto-cancels on reply.

How it works end to end:
  1. In the tracker, enroll owners from any row: Links -> Cadence, then Cadence (header) ->
     Export queue. That produces cadence_queue.json next to this script.
  2. Run `python cadence.py` on this machine (double-click cadence-run.bat, or schedule it).
     It sends every step that's DUE today over Gmail SMTP (gmail.key, gitignored), schedules the
     next touch (day 0/2/4/7), and advances the state in cadence_state.json. One run sends at
     most one note per case, and per owner across sibling cases or the same email or property
     address. Any other due step stays active and waits out that same spacing.
  3. Every run also polls the inbox (IMAP) for anything FROM an enrolled owner. The moment a
     reply lands, that sequence is CANCELLED for good — the lead goes warm and no more touches
     go out. Replies containing stop/unsubscribe/para/detener are additionally ledgered straight
     into optouts.json (add-only, both the case key and the '@email' key) and onto the
     bounced_emails.json hard-suppression list the send bridge enforces.
  4. Before any of that, every run re-reads the opt-out ledger and drops anyone suppressed since
     the queue was exported. The queue is a snapshot; the ledger is the truth.
  5. cadence_skip.json is a tracked list of case numbers to hold out of follow-ups. Matching uses
     case_key() (uppercase, no spaces or dashes, Palm Beach division suffix dropped). A listed
     case is not enrolled and is not mailed, including a queue that was built before the line was
     added. Removing that case's line is the whole undo. A file that will not parse holds every send.

The company name in the signature comes from entity.display_llc() — the " LLC" suffix prints only
on a strict ACTIVE Sunbiz match. Never sign with a raw sender.llc string; see safe_llc() below.

Run `python cadence.py --dry-run` first: prints exactly what it would send, to whom, and what the
reply check would do — without touching the mail server. gmail.key = one line:  you@gmail.com:apppassword

Follow-ups leave only when DEALFLOW_FOLLOWUPS_ON is exactly the characters 1. Unset, a run
prints each due follow-up as "<case> <step>" and exits 0 without sending or advancing that
step. Any other value, or an environment that cannot be read, exits 2 and sends no follow-up.
First touches are not gated by this switch. cadence-run.bat and cadence-daily.bat both start
this file, so a hand run and the scheduled run read the same switch.
"""
import argparse, json, os, re, smtplib, ssl, sys, time
from datetime import date, datetime, timedelta, timezone
from email.mime.text import MIMEText
from email.utils import formataddr, parseaddr

import entity
import outreach_email as _oe
import mail_guard as _MG
import sibling_optout as _sibling_optout

HERE = os.path.dirname(os.path.abspath(__file__))
QUEUE = os.path.join(HERE, 'cadence_queue.json')
STATE = os.path.join(HERE, 'cadence_state.json')
# Case numbers only, each with a reason. Tracked on purpose: deleting a line is the undo,
# and both this file and build_cadence_queue.py read it. Not a homeowner record.
SKIP = os.path.join(HERE, 'cadence_skip.json')
# Prefer the company login, exactly as send_server.py:72 does (added 2026-09-18). This constant is
# why the 2026-09-07 lane wiring below was only half a fix: the lane MAP came from senders.json,
# but the LOGIN still came from whatever gmail.key happened to hold. If gmail.key ever points back
# at a non-bsgflorida account, send_server._senders_active flips false, the lane map silently
# disengages, and every follow-up leaves as the login address again — the same split 09-07 fixed.
# Reading bsg_gmail.key first makes that impossible rather than merely unlikely.
_BSG_KEY = os.path.join(HERE, 'bsg_gmail.key')
KEY = _BSG_KEY if os.path.exists(_BSG_KEY) else os.path.join(HERE, 'gmail.key')
OPTOUTS = os.path.join(HERE, 'optouts.json')

# ── LANE MAP (wired 2026-09-07) ────────────────────────────────────────────────────────────────
# Until today this module sent every follow-up as whatever `gmail.key` held, which for a month was
# the PERSONAL Gmail — so the same owner got a cold email from a BSG domain and its follow-up from
# a personal address. Now it uses senders.json exactly like the bridge does.
#
# 🔴 THE REASON THIS IMPORTS INSTEAD OF COPYING. The per-alias warm-up cap is metered off
# mail_sent.json by _alias_sent_today(): it counts rows whose `from` is the alias. cadence has never
# written to that ledger at all, so a private copy of the lane logic would send from bsgfl.com while
# the bridge still reported 0/5 — two independent senders on one warming alias, and the ramp becomes
# a number nobody is enforcing. Sharing the FUNCTIONS is not enough; the ledger WRITE below is what
# makes the cap real. Same reason the mail/text ledgers exist at all.
#
# send_server only binds a port under `if __name__ == '__main__'`, so importing it is side-effect
# free. If the import ever fails this module falls back to its original behaviour rather than
# breaking a scheduled job — announced loudly, because silence would look like the lanes are on.
try:
    import send_server as _ss
    _LANES_OK = True
except Exception as _e:                                    # pragma: no cover - defensive
    _ss, _LANES_OK = None, False
    print('cadence: send_server import failed (%s) — NO deliverability gate, so every due step is '
          'HELD this run (fail closed; nothing is sent).' % (str(_e)[:80],))


def _followups_status():
    """('on', '') | ('off', '') | ('bad', why). The rule lives in send_server.followups_status.

    Absent is off. Exactly 1 is on. Anything else, or an environment that cannot be
    read, is fail-closed. If send_server did not import, the same reading is done here
    so a bad value still exits non-zero. The deliverability hold already stops every
    send in that case.
    """
    if _LANES_OK:
        return _ss.followups_status()
    try:
        env = os.environ
        present = 'DEALFLOW_FOLLOWUPS_ON' in env
        raw = env.get('DEALFLOW_FOLLOWUPS_ON') if present else None
    except Exception as e:
        return 'bad', 'DEALFLOW_FOLLOWUPS_ON unreadable (%s)' % type(e).__name__
    if not present:
        return 'off', ''
    if raw == '1':
        return 'on', ''
    return 'bad', 'DEALFLOW_FOLLOWUPS_ON is not exactly 1'


def _followup_line(case, step_number):
    if _LANES_OK:
        return _ss.followup_list_line(case, step_number)
    c = str(case or '').strip()
    if (not c) or ('@' in c) or any(ch.isspace() for ch in c):
        c = '-'
    return '%s %s' % (c, int(step_number))


def _save_state(state):
    """Atomic write of cadence_state.json. tmp + os.replace, the same shape the opt-out ledger
    uses: this file is now written after EVERY send, so a crash mid-write must never be able to
    leave a truncated state behind — that would lose the whole sequence, not one step."""
    tmp = STATE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, STATE)


def _cadence_lane(entry, today):
    """Sale-date proximity -> Morning Worker lane, so a follow-up leaves from the SAME domain the
    lead's cold email did. Mirrors WORKER_LANES: urgent <=7d, active 8d and beyond, early = no date.

    'replied' is deliberately unreachable here: a reply CANCELS the sequence (status 'replied'), so
    by construction nothing cadence sends is going to someone who wrote back. No auction date, an
    unparseable one, or one already passed falls to `early` — the coldest lane and the slowest ramp,
    the conservative direction for a lead whose timeline we cannot read.

    2026-09-08: a sale beyond 45 days is ACTIVE, not early. It is still a dated, cold sale-date lead;
    `early` is for fresh filings with no date at all. outreach_email._lane_of makes the same call, so
    a lead's cold email and its follow-ups leave from the same alias whichever path sends them."""
    raw = str(entry.get('auction') or '').strip()
    if not raw:
        return 'early'
    d = None
    for f in ('%Y-%m-%d', '%m/%d/%Y', '%m-%d-%Y'):
        try:
            d = datetime.strptime(raw, f).date()
            break
        except ValueError:
            continue
    if not d:
        return 'early'
    days = (d - today).days
    if days < 0:
        return 'early'
    if days <= 7:
        return 'urgent'
    return 'active'          # 8 days and beyond, 45 included — see docstring


# Day 0 / 2 / 4 / 7. Index is the step about to be sent: days that must have passed since the
# previous note. Touch 1 has no previous cadence note, so its gap is 0. The send loop below
# used to apply this only when it scheduled the NEXT step, which let a second due sequence for
# the same owner leave in the same run.
TOUCH_GAPS = (0, 2, 2, 3)
_MIN_GAP = min(g for g in TOUCH_GAPS if g > 0)
# Same ceiling sibling_optout uses. An email, owner label, or property address on more cases
# than this is a firm or a building, not one homeowner, and must not tie those cases together.
_MAX_SHARED = 8


def _norm_email(value):
    return str(value or '').strip().lower()


def _norm_owner(value):
    """Token-sorted owner label, so 'PERSON, SAMPLE' and 'Sample Person' are one owner."""
    return ' '.join(sorted(re.findall(r'[a-z0-9]+', str(value or '').lower())))


def _norm_addr(value):
    return ' '.join(re.findall(r'[a-z0-9]+', str(value or '').lower()))


def _touch_index(state):
    """Case -> identity keys (email, owner, property address), dropping keys on too many cases."""
    per, buckets = {}, {}
    for c, s in (state or {}).items():
        keys = []
        for pref, val in (('em', _norm_email(s.get('email'))),
                          ('ow', _norm_owner(s.get('owner'))),
                          ('ad', _norm_addr(s.get('addr')))):
            if val:
                keys.append(pref + ':' + val)
        per[c] = keys
        for k in keys:
            buckets.setdefault(k, set()).add(c)
    wide = {k for k, cs in buckets.items() if len(cs) > _MAX_SHARED}
    return {c: [k for k in ks if k not in wide] for c, ks in per.items()}


def _related_cases(index, case):
    """This case plus every case that shares one of its identity keys."""
    mine = set((index or {}).get(case) or [])
    if not mine:
        return {case}
    out = {case}
    for c, ks in index.items():
        if mine.intersection(ks):
            out.add(c)
    return out


def _last_sent(state, cases):
    """Latest date a 'sent step' was logged on any of these cases. Deferred lines do not count."""
    last = None
    for c in cases:
        for ev in ((state.get(c) or {}).get('log') or []):
            if not str(ev.get('ev') or '').startswith('sent step'):
                continue
            try:
                d = datetime.strptime(str(ev.get('d') or '')[:10], '%Y-%m-%d').date()
            except ValueError:
                continue
            if last is None or d > last:
                last = d
    return last


def _next_touch(step, today, last, same_run):
    """Date this step may send, or None if it may send now.

    `step` is the 0-based step about to go. `last` is the latest cadence send to this case
    or to the same owner, email, or property address. `same_run` means this process already
    sent one of those. The wait is TOUCH_GAPS. A same-run collision waits at least the
    smallest positive gap, so a step whose own gap is 0 still cannot leave the same day."""
    try:
        step = int(step)
    except (TypeError, ValueError):
        step = 0
    if step < 0:
        step = 0
    need = TOUCH_GAPS[step] if step < len(TOUCH_GAPS) else TOUCH_GAPS[-1]
    if same_run:
        need = max(need, _MIN_GAP)
        last = today if last is None else (today if last < today else last)
    if last is None or need <= 0:
        return None
    if (today - last).days >= need:
        return None
    return last + timedelta(days=need)

# STOP DETECTION IS NOT LOCAL ANY MORE. This module used to own the regex below, and earlier today
# (d53955d) I made its verdict permanent: a detected stop now writes optouts.json and the
# bounced_emails.json hard-suppression list, which every channel reads. That change is only as good
# as the detector behind it, and hours later replies.py proved this exact pattern wrong in BOTH
# directions (f80f5e6): `\bstop\b` matched "Can you stop the foreclosure?" and "Is there any way to
# stop the sale?" -- the most motivated reply a homeowner in foreclosure can send, and the central
# phrase of the business -- while missing "take me off your list", "opt me out" and "leave me
# alone" entirely. So the naive version was auto-suppressing the hottest leads across every channel
# and letting real opt-outs through, and my commit is what promoted that mistake from a local status
# flag to a permanent cross-channel ledger entry.
#
# replies.is_stop_text() separates the two readings (explicit opt-out phrasing wins; a bare "stop"
# counts unless every occurrence is followed by a case-object) and is covered by _suppressiontest.
# Call it. Do not re-implement it here -- a second detector is how the two drift apart, and the half
# that drifts is the half nobody is testing.
def _is_stop(text):
    try:
        from replies import is_stop_text
    except Exception:
        # Fail CLOSED toward suppression: if the shared detector cannot be imported, treat an
        # explicit opt-out word as a stop rather than silently contacting someone who asked to end.
        return bool(re.search(r'\b(unsubscribe|remove me|do not contact|no contactar)\b', text or '', re.I))
    return bool(is_stop_text(text))


def safe_llc(raw):
    """The company name as it may legally be signed, per the Sunbiz gate in entity.py.

    ADDED 2026-08-26. cadence.py was the ONE owner-facing channel that never consulted the gate.
    Every other surface does -- bsg_letter, bsg_flyer, outreach_mail, call_mode,
    carlos_letter_packet, foreclosure_leads -- but cadence builds its own signature block from
    cadence_queue.json's sender dict, and that queue was exported 2026-08-23 10:43, hours BEFORE
    the gate landed. So it carried "Biscayne Solutions Group LLC" while entity_status.json said
    NOT_FOUND, and signed 59 emails with it on 08-24 and 08-25.

    A queue is a frozen snapshot of a sender profile, so it can also still hold the retired
    'Miami Solutions Group' -- which belongs to a DIFFERENT Florida company. display_llc() maps
    retired names forward itself (entity.RETIRED) before deciding about the suffix, so a stale
    queue is covered by the same gate as a stale sender.json.
    Fail-closed: on any doubt this returns the bare name, never the entity claim."""
    name, _doc, warn = entity.display_llc((raw or '').strip())
    return name, warn

# ---- the 4-touch sequence (EN, with the ES block every owner expects from this operation) ------
def steps(lead, sender):
    # An empty or comma-only owner used to raise IndexError here and take the whole run down
    # (state unsaved for every step already sent). Fall back to 'there' like the texts do.
    _fw = (lead.get('owner') or '').split(',')[0].split()
    first = (_fw[0].title() if _fw else '') or 'there'
    # The board stores addresses as "455 NE 210 TER, MIAMI, FL- 33179". That stray hyphen after the
    # state, and the shouted city, appear in every message and are the most machine-looking thing on
    # the page. Nobody writes their own address that way. Tidy it for display only.
    # FALLBACK AFTER THE CLEAN, NOT BEFORE. This block used to open `addr = lead.get('addr') or
    # 'your property'` and then tidy it — but a whitespace- or comma-only address is TRUTHY, so the
    # fallback never fired, and the tidy's own `if p` filter then dropped every part and left an
    # empty string. That is what sent a homeowner "This is my last note about ." on 2026-09-07.
    # safe_addr does the same tidying and decides afterwards whether anything survived.
    addr = _MG.safe_addr(lead.get('addr'))
    auc = lead.get('auction') or 'the scheduled date'
    sn = sender.get('name') or ''
    sp = sender.get('phone') or ''
    # Contact line only. A blank or the retired personal Gmail prints the business inbox.
    # The From address is the lane map, not this line.
    try:
        from outreach_copy import signature_email as _signature_email
        se = _signature_email(sender.get('email'))
    except Exception:
        se = 'alejandro@bsgflorida.com'
    sllc = safe_llc(sender.get('llc'))[0]
    sig = f"\n\n{sn}" + (f"\n{sllc}" if sllc else '') + (f"\n{sp}" if sp else '') + (f"\n{se}" if se else '')
    # ADDED 2026-08-22. All four touches shipped with a STOP line and NOTHING else — no
    # not-an-attorney, no not-a-rescue-company, no fee statement. Every other outward channel
    # carries this: msg_letter and msg_flyer run the full MARS/Reg O block, outreach_mail says
    # "not a lender, not a foreclosure-rescue company, and not an attorney", and outreach_email
    # was given the same line earlier today. cadence.py builds its own bodies in this function,
    # so none of that reached it.
    #
    # It matters most HERE. Touch 2 tells an owner in foreclosure there may be "real money left
    # over ... that belongs to you" and offers a call about it. FS 501.1377 turns on holding
    # yourself out as offering a foreclosure-related service for a fee, so the denial and the
    # "no fee" statement are the two sentences that keep that pitch on the right side of it.
    # VOICE, rewritten 2026-08-22. Every touch used to lean on em dashes, five per message, which
    # is the single loudest tell that a machine wrote it. call_mode.py's TEXT_T templates already
    # solved this for SMS on 08-18 with the note "no em dashes (reads as AI in a text)", so the
    # house voice already existed and only the email side had missed it: short declaratives, commas
    # instead of dashes, a cushion before the ask, one ask per message. These now match.
    disc = ("\n\nI am not your lender, not the government, not a foreclosure-rescue company, and "
            "not an attorney. Nothing here is legal advice, and there is never a fee to talk to me.")
    # The approved opt-out line (2026-09-26), from outreach_copy -- one source for every email
    # body. The literal is the fallback for a checkout where outreach_copy cannot be imported, so
    # a touch never leaves without it.
    try:
        from outreach_copy import OPTOUT_LINE_EN as _OPTOUT_LINE
    except Exception:
        _OPTOUT_LINE = "If now's not a good time, just tell me and I won't reach out again."
    unsub = "\n\n" + _OPTOUT_LINE
    s0 = (f"Hi {first},\n\nMy name is {sn}. I work with a small local team that helps owners in "
          f"foreclosure. Your property at {addr} has an auction scheduled for {auc}.\n\n"
          f"I'm not calling to pressure you. I just want to make sure you've seen your options before "
          f"that date, because most of them close when the sale happens. If you already have a plan, "
          f"keep it. If you want a second look at the numbers, it costs you nothing."
          + sig + disc + unsub)
    s1 = (f"Hi {first},\n\nFollowing up on {addr}. Public records suggest there may be money left "
          f"over after the loan is paid off. If there is, it belongs to you and not the bank, but it "
          f"has to be handled before {auc}.\n\nFive minutes on the phone is usually enough to tell "
          f"whether your numbers work that way. It costs you nothing, and I'd rather you know than "
          f"guess." + sig + disc + unsub)
    s2 = (f"Hi {first},\n\nA few details before {auc}, in plain terms. Owners in your situation "
          f"usually have three real options.\n\n"
          f"  1) Stop the sale and buy time, usually 60 to 90 days, to regroup.\n"
          f"  2) Sell before the auction and keep the equity yourself.\n"
          f"  3) Borrow against the equity and stay in the home.\n\n"
          f"Which one fits comes down to your numbers. I can walk you through all three against your actual "
          f"property at {addr}, and it costs you nothing." + sig + disc + unsub)
    s3 = (f"Hi {first},\n\nThis is my last note about {addr}. The {auc} date is close, and once the "
          f"sale happens the options close with it.\n\nWhatever you decide, including deciding to let "
          f"it go, decide it with your own numbers in front of you instead of the bank's. If a 10 "
          f"minute call helps, I'm around." + sig + disc + unsub)
    _street = _MG.safe_street(lead.get('addr'))
    subj = [f"About {_street} before the auction date",
            f"the part of {_street} that belongs to you",
            f"3 options before {auc} for {_street}",
            f"last note on {_street} before {auc}"]
    es = ("\n\n---\n\n(ES) Hablo español con gusto. Si le es más cómodo, respóndame en español "
          "y seguimos por escrito o por teléfono. No soy su prestamista, no soy del gobierno, "
          "no soy una empresa de rescate de ejecuciones, y no soy abogado; esto no es asesoría "
          "legal y nunca hay cargo por hablar conmigo.\n")
    bodies = [s0 + es, s1 + es, s2 + es, s3 + es]
    return list(zip(subj, bodies))


def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        return json.load(open(path, encoding='utf-8'))
    except Exception:
        return default


# Palm Beach UCN: county 50, four-digit year, CA or CC, six-digit sequence, then a
# division suffix (XXXAMB, XXXXMB, XXXASB, ...) that is not part of the case identity.
_PB_CORE = re.compile(r'(50\d{4}(?:CA|CC)\d{6})')


def case_key(case):
    """One comparable form of a case number.

    Uppercase, with spaces and dashes removed. A Palm Beach 50YYYYCA or 50YYYYCC
    number also drops whatever follows the 6-digit sequence, so 502025CA009919,
    502025CA009919XXXAMB and 50-2025-CA-009919 are one case. Miami
    (2025-005697-CA-01 -> 2025005697CA01) and Broward (CACE-25-009495 ->
    CACE25009495) keep the rest, so a different year, sequence, local suffix or
    prefix stays a different case."""
    s = re.sub(r'[\s\-]', '', str(case or '')).upper()
    m = _PB_CORE.match(s)
    return m.group(1) if m else s


def load_skip(path=None):
    """(cases, problem). cases is a set of case_key() values.

    A missing file skips nobody. A file that exists and will not parse, is not an object,
    or has a blank reason is a problem string: the caller holds every follow-up, because a
    listed case must not go out on the strength of a list we could not read. A trailing
    comma is ignored so deleting one line — the undo — still parses. Keys starting with
    '_' are notes, not cases."""
    path = SKIP if path is None else path
    if not path or not os.path.exists(path):
        return set(), ''
    try:
        with open(path, encoding='utf-8') as fh:
            raw = fh.read()
        d = json.loads(re.sub(r',\s*([}\]])', r'\1', raw))
    except Exception as e:
        return set(), 'cadence skip list is UNREADABLE (%s)' % type(e).__name__
    if not isinstance(d, dict):
        return set(), 'cadence skip list is UNREADABLE (not an object)'
    cases = set()
    for k, v in d.items():
        if str(k).startswith('_'):
            continue
        c = case_key(k)
        if not c:
            return set(), 'cadence skip list entry has no case number'
        if not isinstance(v, str) or not v.strip():
            return set(), 'cadence skip list entry %s has no reason' % c
        cases.add(c)
    return cases, ''


def _bounce_addrs(raw):
    """Lowercased addresses on a bounced_emails.json object or a legacy bare list.

    The send-time sweep used to keep only dict keys. _bounce_send_block already treats a
    list as a readable file, and an older bounce file is a list of addresses, so ignoring
    it mailed every one of them. An unreadable file never reaches this: the caller holds."""
    if isinstance(raw, dict):
        keys = raw
    elif isinstance(raw, list):
        keys = raw
    else:
        return set()
    return {str(k).strip().lower() for k in keys if str(k).strip()}


def _ledger_send_block():
    """'' when optouts.json is present, parseable, and fresh enough to send against.

    A missing, unreadable, or stale ledger blocks the send loop. Steps stay due. load_json()
    above returns a default on a bad file, and outreach_email._load_optouts() returns an empty
    set — both of those are a pass if nobody asks this question first."""
    try:
        _max = float(_ss.OPTOUT_MAX_AGE_DAYS) if _LANES_OK else 2.0
    except Exception:
        _max = 2.0
    if not os.path.exists(OPTOUTS):
        return 'opt-out ledger is MISSING'
    try:
        with open(OPTOUTS, encoding='utf-8') as fh:
            d = json.load(fh)
    except Exception as e:
        return 'opt-out ledger is UNREADABLE (%s)' % str(e)[:80]
    if not isinstance(d, (dict, list)):
        return 'opt-out ledger is UNREADABLE (not an object)'
    try:
        age = (time.time() - os.path.getmtime(OPTOUTS)) / 86400.0
    except OSError:
        return 'opt-out ledger is UNREADABLE (no mtime)'
    if age > _max:
        return 'opt-out ledger is %.1f days old (max %.0f)' % (age, _max)
    return ''


def _sync_send_block():
    """'' when today's 07:15 opt-out sync finished OK. The same marker cadence-daily.bat reads.

    The bat holds first so a missed window does not mail at 3am. This holds too, so
    `python cadence.py` on its own cannot skip that check. Any doubt is a hold."""
    try:
        import sync_gate
        v = sync_gate.verdict(path=os.path.join(HERE, 'sync_status.json'))
    except Exception as e:
        return ('HOLD - the opt-out sync gate could not be evaluated (%s); holding every send'
                % str(e)[:80])
    if v.get('ok'):
        return ''
    return v.get('reason') or 'HOLD - opt-out sync not confirmed today'


def _bounce_send_block():
    """'' when bounced_emails.json is missing, a dict, or a legacy list of addresses.

    A file that exists and will not parse used to come back as an empty set, and the send
    loop then treated every address as not-bounced. Hold the run instead. A missing file is
    a machine that has not harvested yet, which is the existing permissive case."""
    path = os.path.join(HERE, 'bounced_emails.json')
    if not os.path.exists(path):
        return ''
    try:
        with open(path, encoding='utf-8') as fh:
            d = json.load(fh)
    except Exception as e:
        return 'bounce list is UNREADABLE (%s)' % type(e).__name__
    if isinstance(d, list):
        return ''
    if not isinstance(d, dict):
        return 'bounce list is UNREADABLE (not an object)'
    return ''


def load_key():
    if not os.path.exists(KEY):
        return None
    line = open(KEY, encoding='utf-8').read().strip()
    if ':' not in line:
        return None
    user, pw = line.split(':', 1)
    return user.strip(), pw.strip()


def load_keys():
    """EVERY mailbox with a working password, company first (2026-11-27). The reply check read
    only `KEY` (the company inbox once bsg_gmail.key existed), while 81% of first touches left
    from the personal Gmail -- so an owner who replied there kept getting follow-ups, the exact
    thing the auto-cancel exists to stop. Same fix replies.py and bounces.py already carry."""
    out, seen = [], set()
    for fn in ('bsg_gmail.key', 'gmail.key'):
        p = os.path.join(HERE, fn)
        if not os.path.exists(p):
            continue
        try:
            line = open(p, encoding='utf-8').read().strip()
        except Exception:
            continue
        if ':' not in line:
            continue
        user, pw = line.split(':', 1)
        user, pw = user.strip().lower(), pw.strip()
        if user and pw and user not in seen:
            seen.add(user)
            out.append((user, pw))
    return out


_REPLY_CHECK_FAILED = []     # mailboxes whose reply check could not run this process (2026-11-29)


def imap_replies(cred, emails, dry, since=None):
    """Return {email: 'replied'|'stopped'} for anything found in the inbox from these addresses.

    ONLY THE FRESH TEXT IS SCANNED (2026-09-25). This used to run the stop detector over the raw
    RFC822.TEXT -- every MIME part, quoted original included. Our own touch ends "reply 'stop' and
    you won't hear from me again", and Gmail quotes it under every reply, so any owner who replied
    "Yes, call me" with the quote attached was classified 'stopped' and ledgered DO NOT CONTACT for
    good. replies.reply_text() is the one quote-cutter; it is used here and nowhere else re-typed.
    `since` = {email: 'YYYY-MM-DD'} -- only messages on/after that date count, so a thread from
    before the sequence started cannot end it."""
    if not emails:
        return {}
    if dry:
        print(f'  [dry-run] would IMAP-search {len(emails)} owner addresses for replies/STOP words')
        return {}
    # Every mailbox, merged; 'stopped' always wins over 'replied' for the same address.
    creds = cred if isinstance(cred, list) else [cred]
    out = {}
    for _c in creds:
        got = _imap_replies_one(_c, emails, since)
        for _em, _st in got.items():
            if out.get(_em) != 'stopped':
                out[_em] = _st
    return out


def _imap_replies_one(cred, emails, since=None):
    import imaplib
    out = {}
    user, pw = cred
    try:
        M = imaplib.IMAP4_SSL('imap.gmail.com')
        M.login(user, pw)
        M.select('INBOX')
        try:
            from replies import reply_text as _reply_text
        except Exception:
            _reply_text = None
        for em in emails:
            crit = f'(FROM "{em}")'
            _s = (since or {}).get(em)
            if _s:
                try:
                    crit = f'(FROM "{em}" SINCE {datetime.strptime(_s[:10], "%Y-%m-%d").strftime("%d-%b-%Y")})'
                except Exception:
                    pass
            typ, data = M.search(None, crit)
            if typ != 'OK' or not data or not data[0].split():
                continue
            out[em] = 'replied'
            # read the latest one for STOP words -- fresh text only
            latest = data[0].split()[-1]
            typ, body = M.fetch(latest, '(RFC822)')
            if typ == 'OK' and body and body[0] and isinstance(body[0], tuple):
                raw = body[0][1]
                if _reply_text is not None:
                    subj, fresh = _reply_text(raw)
                    if _is_stop(subj) or _is_stop(fresh):
                        out[em] = 'stopped'
                else:
                    # detector import failed: fail CLOSED on explicit words only (see _is_stop)
                    if _is_stop(raw.decode('utf-8', 'ignore')):
                        out[em] = 'stopped'
        M.logout()
    except Exception as e:
        _REPLY_CHECK_FAILED.append(user)
        print('  IMAP check failed for %s (skipping that mailbox):' % user, str(e)[:90])
    return out


def _lock_dir():
    try:
        import paths as _P
        return _P.out('cadence.lock')
    except Exception:
        return os.path.join(HERE, 'cadence.lock')


class _RunLock:
    """One cadence at a time on this box. mkdir is atomic; a lock older than 6h is treated as
    abandoned (a killed run) and taken over. Two overlapping runs read one state file and each
    sends the step the other just sent -- the duplicate-send incident of 2026-08-25/26 had that
    shape. This does not protect against a SECOND MACHINE (state files are gitignored); that
    remains the arming rule in MACHINE-HANDOFF.md §1."""
    def __init__(self):
        self.d = _lock_dir()
        self.held = False

    def __enter__(self):
        try:
            if os.path.isdir(self.d) and (time.time() - os.path.getmtime(self.d)) > 6 * 3600:
                os.rmdir(self.d)
        except OSError:
            pass
        try:
            os.makedirs(os.path.dirname(self.d) or '.', exist_ok=True)
            os.mkdir(self.d)
            self.held = True
        except FileExistsError:
            self.held = False
        return self

    def __exit__(self, *a):
        if self.held:
            try:
                os.rmdir(self.d)
            except OSError:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true', help='render and report only — no mail sent')
    args = ap.parse_args()
    with _RunLock() as _lk:
        if not _lk.held:
            print('another cadence run holds %s — not starting a second one.' % _lk.d)
            return 3
        return _run(args)


def _run(args):
    today = date.today()

    payload = load_json(QUEUE, None)
    if not payload or 'queue' not in payload:
        print('no cadence_queue.json — export it from the tracker (Cadence button) first.')
        return 1
    sender = payload.get('sender') or {}
    queue = payload['queue']
    # Re-read every run, including a hand-started `python cadence.py` and a queue that already
    # exists. A listed case is not enrolled and is not mailed. Removing its line is the undo.
    # An unreadable list holds every due step: we cannot tell who is on it.
    _skip_cases, _skip_hold = load_skip()
    # Surface the entity gate's verdict in the run log. This is a scheduled job -- if the warning
    # is only a return value nobody reads it, and "why is my company name missing its LLC" becomes
    # a mystery instead of a one-line answer sitting in cadence-run.log.
    _llc, _llcwarn = safe_llc(sender.get('llc'))
    if _llcwarn:
        print('  ENTITY GATE: signing as %r — %s' % (_llc, _llcwarn))
    state = load_json(STATE, {})
    cred = load_key()
    if not cred and not args.dry_run:
        print('gmail.key missing (you@gmail.com:apppassword) — running as dry-run.')

    # enroll fresh queue entries into state (idempotent — an already-known case keeps its progress)
    for lead in queue:
        c = lead.get('case')
        if not c:
            continue
        if c not in state and (_skip_hold or case_key(c) in _skip_cases):
            if not _skip_hold:
                print('  SKIP (not enrolled) -> %s — cadence skip list' % c)
            continue
        if c not in state:
            state[c] = {'step': lead.get('step', 0), 'next': lead.get('next') or str(today),
                        'status': 'active', 'owner': lead.get('owner'), 'addr': lead.get('addr'),
                        'email': lead.get('email'), 'auction': lead.get('auction'), 'log': []}
        elif state[c].get('status') in ('stopped', 'suppressed', 'replied', 'cancelled', 'completed'):
            state[c] = state[c]   # never resurrect a finished sequence by re-exporting
        elif state[c].get('status') == 'held':
            # A hold is WORK, not a verdict (see the diligence sweep below). Re-exporting the queue
            # after clearing the reason is how a held sequence resumes; until 2026-09-25 nothing
            # ever flipped it back, so 'held' was a silent 'cancelled'.
            state[c]['status'] = 'active'
            state[c]['log'].append({'d': str(today), 'ev': 'resumed — re-exported after a hold'})
            state[c]['owner'] = lead.get('owner'); state[c]['addr'] = lead.get('addr')
            state[c]['email'] = lead.get('email'); state[c]['auction'] = lead.get('auction')
        else:
            state[c]['owner'] = lead.get('owner'); state[c]['addr'] = lead.get('addr')
            state[c]['email'] = lead.get('email'); state[c]['auction'] = lead.get('auction')

    active = {c: s for c, s in state.items() if s.get('status') == 'active' and s.get('email')}

    # 0) SUPPRESSION SWEEP, at send time.
    #
    # ADDED 2026-08-26. Until now cadence checked opt-outs exactly once: at queue-EXPORT time, on
    # the board, on whichever machine built cadence_queue.json. Everything after that ran blind.
    # An owner who told Carlos to stop at the door, said stop on the phone, or whose STOP reply was
    # ledgered by optout_sync overnight, stayed enrolled and kept receiving touches -- and this
    # engine is scheduled, so nobody is watching when it sends. The queue in use here was exported
    # 2026-08-23 and drives sends for a week or more; a one-time filter cannot hold that long.
    #
    # Reuses outreach_email._load_optouts(), which unwraps the {_dealflow_notes, exported, device,
    # notes:{...}} envelope correctly and returns lowercased keys with the '@' stripped, so a case
    # number and an email address both match. That function carries its own war story: it was dead
    # code until 2026-08-19 and a written STOP was followed by a fresh cold email. Call it, do not
    # re-implement it.
    _oo = _oe._load_optouts()
    _sup = _bounce_addrs(load_json(os.path.join(HERE, 'bounced_emails.json'), {}))
    for c, s in list(active.items()):
        em = (s.get('email') or '').strip().lower()
        why = ('opt-out ledger' if (c.strip().lower() in _oo or em in _oo)
               else 'hard-suppression list' if em in _sup else '')
        if why:
            # NOT 'stopped' -- that status means "this engine heard a stop word" and feeds the
            # ledger write below. These are already suppressed elsewhere; re-ledgering them under
            # cadence's provenance would forge the record of how we learned.
            s['status'] = 'suppressed'
            s['log'].append({'d': str(today), 'ev': f'suppressed before send ({why})'})
            active.pop(c)
            print(f'  SUPPRESSED (not sent) -> {em or c}  ({s.get("owner")}) — {why}')

    # 0a) SAME OWNER, OTHER CASE (2026-10-09). The sweep above matches this case's own key and this
    # sequence's own address, so a stop on another of the owner's cases (or on an address the owner
    # also uses) left this one enrolled. The raw lead rows carry no person key; sibling_optout links
    # them through a shared email or phone. It only adds suppressions, and a failure to read the
    # lead files leaves the checks above exactly as they were.
    try:
        try:
            from optout_sync import notes_dnc_keys as _ndk
            _nk = _ndk()
        except Exception:
            _nk = ()
        _pk = _sibling_optout.ledger_phone_keys(OPTOUTS, _nk)
        _sibs = _sibling_optout.sibling_cases(_oe._load_leads() or [], _oo, _oe._case, phone_keys=_pk)
    except Exception as _e:
        _sibs = set()
        print('  sibling opt-out check skipped (%s)' % _e)
    for c, s in list(active.items()):
        if c.strip().lower() in _sibs:
            s['status'] = 'suppressed'
            s['log'].append({'d': str(today), 'ev': 'suppressed before send (same owner, other case on the opt-out ledger)'})
            active.pop(c)
            print(f'  SUPPRESSED (not sent) -> {(s.get("email") or c)}  ({s.get("owner")}) — same owner, other case')

    # 0b) DILIGENCE SWEEP, also at send time, and for the same reason as the sweep above.
    #
    # build_cadence_queue gates enrolment, which is correct and is not sufficient. A cadence_queue
    # entry is {case, owner, addr, email, auction, step, next} — no value, no judgment, no parties,
    # no sale year — so nothing in it can be diligence-checked on its own, and cadence_state.json
    # keeps a sequence ALIVE across rebuilds by design (an already-known case keeps its progress).
    # An owner enrolled before the gate existed therefore keeps receiving touches 2, 3 and 4 forever
    # no matter what the gate later concludes, and this engine has no cap, no throttle and no
    # --limit. So look the case back up in the lead files and re-ask, every run.
    #
    # 'held' is its own status, NOT 'suppressed': suppressed means a human said stop and it is
    # permanent. A diligence hold is WORK — clear the reason, rebuild the queue, and the sequence
    # resumes. Conflating the two would quietly convert a verification task into a dead lead.
    _compliance_hold = False
    try:
        import diligence_gate as _dg
        _rows = {}
        for _r in (_oe._load_leads() or []):
            _c = _oe._case(_r)
            if _c and _c not in _rows:
                _rows[_c] = _r
        _held = 0
        _nolookup = 0
        _wn = {}
        try:
            _wnd = load_json(os.path.join(HERE, 'worker_notes.json'), {})
            _wn = _wnd.get('notes') if isinstance(_wnd, dict) and isinstance(_wnd.get('notes'), dict) else {}
        except Exception:
            _wn = {}
        for c, s in list(active.items()):
            _row = _rows.get(c)
            if _row is None:
                # OFF THE BOARD. Until 2026-09-25 this was "left running": a case whose auction
                # passed or whose file rotated kept receiving "before the sale date" touches with
                # nothing able to check it. Hold it; a re-export resumes it if it is back.
                _nolookup += 1
                s['status'] = 'held'
                s['log'].append({'d': str(today), 'ev': 'held before send — case not on the board'})
                active.pop(c)
                continue
            # SEND-TIME COMPLIANCE, the checks build_cadence_queue runs at ENROLMENT and this loop
            # never re-asked: a §362 stay filed after enrolment, a sale that already happened, a
            # dismissed case, a rep's Dead / wrong-number mark. (2026-09-25)
            _why = ''
            if (_row.get('saleBkAct') or _row.get('sale_bk_active')) and not _row.get('saleLift'):
                _why = 'active §362 bankruptcy stay'
            elif _row.get('sibclaimed'):
                _why = 'sibling case sold'
            elif str(_row.get('cstatus') or _row.get('case_status') or '').strip().upper().startswith('DISM') \
                    or _row.get('lpDismissed'):
                _why = 'case dismissed'
            else:
                try:
                    _d = _oe._days(_row)
                except Exception:
                    _d = 0
                if _d is not None and _d < 0:
                    _why = 'auction already passed'
            if not _why:
                # THE SEND BRIDGE'S OWN STAY VERDICT (2026-09-29). The row flags above come from
                # outreach_email's cache merge, which reads a missing or corrupt
                # sale_history_cache.json as "no stays", and this loop sends through _smtp_send,
                # not /send, so nothing else asks. contact_blocked_reason is stay_gate.check: docket
                # stays read from the cache itself, federal, never-contact, and a refusal whenever
                # any of that data is unavailable. It does not raise; an import failure lands in
                # the except below and holds the whole run.
                import bk_lookup as _BKL
                _bh, _bw = _BKL.contact_blocked_reason(c, here=HERE)
                if _bh:
                    _why = 'bankruptcy stay check: %s' % (_bw or 'not cleared')
            if not _why:
                _n = _wn.get(c) or {}
                _st = str(_n.get('status') or '').strip().lower()
                if _st in ('dead', 'wrong number') or _n.get('wrongown'):
                    _why = 'rep marked %s on the board' % (_st or 'wrong number')
            if _why:
                _held += 1
                s['status'] = 'cancelled' if _why in ('auction already passed', 'case dismissed') else 'held'
                s['log'].append({'d': str(today), 'ev': '%s before send — %s' % (s['status'], _why)})
                active.pop(c)
                print('  %s (not sent) -> %s  (%s) — %s' % (s['status'].upper(), s.get('email') or c,
                                                           s.get('owner'), _why))
                continue
            _g = _dg.gate(_row)
            if _g['hold']:
                _held += 1
                s['status'] = 'held'
                s['log'].append({'d': str(today),
                                 'ev': 'held before send — diligence %s: %s' % (_g['code'],
                                                                               _dg._clip(_g['why'], 160))})
                active.pop(c)
                print('  HELD (not sent) -> %s  (%s) — diligence %s: %s'
                      % (s.get('email') or c, s.get('owner'), _g['code'], _dg._clip(_g['why'], 120)))
        if _held or _nolookup:
            print('  diligence sweep: %d sequence(s) held/cancelled, %d case(s) not found in the '
                  'lead files (off-board, HELD until re-exported)' % (_held, _nolookup))
    except Exception as _dge:
        # The sweep is also the §362 / auction / dismissed re-check. If it cannot run, sending
        # anyway is how a stayed case gets touch 2. Hold the run. The opt-out sweep and the reply
        # check above already happened; nothing below is mailed.
        _compliance_hold = True
        print('  !! send-time compliance sweep FAILED (%s) — every due step HELD this run '
              '(fail closed).' % str(_dge)[:120])

    # 1) reply check FIRST — never send another touch to someone who already wrote back
    _since = {}
    for s in active.values():
        for ev in (s.get('log') or []):
            if str(ev.get('ev') or '').startswith('sent step 1'):
                _since[s['email']] = ev.get('d')
                break
    # THE REPLY CHECK READS EVERY INBOX (load_keys); `cred` stays the ONE SMTP login the send
    # path uses as a (user, pw) tuple everywhere below -- smtp.login(*cred), cred[0], cred[1].
    replies = imap_replies(load_keys() or cred, [s['email'] for s in active.values()],
                           args.dry_run or not cred, since=_since)
    _reply_hold = bool(_REPLY_CHECK_FAILED) and not (args.dry_run or not cred)
    if _reply_hold:
        print('  !! REPLY CHECK FAILED for %s -- no touch is sent this run (a reply or STOP could be unread).' % ', '.join(_REPLY_CHECK_FAILED))
    for c, s in active.items():
        got = replies.get(s['email'])
        if got == 'replied':
            s['status'] = 'replied'; s['log'].append({'d': str(today), 'ev': 'reply — sequence auto-cancelled'})
        elif got == 'stopped':
            s['status'] = 'stopped'; s['log'].append({'d': str(today), 'ev': 'STOP word — opt-out'})
    if any(r == 'replied' for r in replies.values()):
        print(f"  auto-cancelled on reply: {sum(1 for r in replies.values() if r=='replied')}")

    # write opt-outs into the SERVER LEDGER, add-only (the board, call_list, carlos_* routes,
    # morning_planner and outreach_email all read this file).
    #
    # REWRITTEN 2026-08-26. This used to be `json.dump({'notes': notes}, open(OPTOUTS, 'w'))` --
    # a full-file OVERWRITE with only cadence's own stop-word set. It would have dropped the
    # {_dealflow_notes, exported, device} envelope every other consumer unwraps, and erased every
    # opt-out this engine did not personally detect: Norma Hendy, gil_sosa (a wrong-person hit),
    # and the rest. It had not fired yet only because no enrolled owner had replied STOP. Same
    # one-way posture as optout_sync.py: ADD only, never clear, never downgrade, never rewrite an
    # entry a human left. Re-running is a no-op.
    #
    # BOTH KEYS, same reason optout_sync writes both: the ledger is case-keyed but replies are
    # email-keyed, and suppressing one key and not the other is exactly how a handled opt-out
    # comes back. The raw address also goes on the hard-suppression list the send bridge enforces.
    stopped = {c: s for c, s in state.items() if s.get('status') == 'stopped'}
    if stopped and args.dry_run:
        print(f'  [dry-run] would ledger {len(stopped)} opt-out(s): {", ".join(stopped)}')
    elif stopped:
        # ONE WRITER (2026-09-25): optout_sync.ledger_add owns the file. This block used to be the
        # third copy of the write.
        from optout_sync import ledger_add
        added, sup_new = [], []
        for c, s in stopped.items():
            em = (s.get('email') or '').strip().lower()
            _a, _ = ledger_add([c] + (['@' + em] if em else []),
                               ('AUTO-LEDGERED by cadence.py: the owner replied with a stop word to '
                                'the 4-touch sequence. Covers ALL channels: no email, no call, no '
                                'text, no door. Owner %s, %s.' % (s.get('owner') or '?', s.get('addr') or '?')),
                               'cadence stop-word (IMAP reply)', emails=[em] if em else ())
            added += _a
            if em:
                sup_new.append(em)
        print(f'  optouts.json: {len(added)} key(s) ledgered for {len(stopped)} owner(s), '
              f'{len(sup_new)} address(es) hard-suppressed')

    # 2) send due steps
    # LEDGER GATE and the 07:15 SYNC GATE. The bat still runs sync_gate.py before this process.
    # This process asks the same question, so a hand-started `python cadence.py` is held too.
    _ledger_hold = ''
    _sync_hold = ''
    _bounce_hold = ''
    if not args.dry_run:
        _sync_hold = _sync_send_block()
        if _sync_hold:
            print('  HELD every due step — %s. Nothing sent; steps stay due.' % _sync_hold)
        _ledger_hold = _ledger_send_block()
        if _ledger_hold:
            print('  HELD every due step — %s. Nothing sent; steps stay due.' % _ledger_hold)
        _bounce_hold = _bounce_send_block()
        if _bounce_hold:
            print('  HELD every due step — %s. Nothing sent; steps stay due.' % _bounce_hold)
    if _skip_hold:
        print('  HELD every due step — %s. Nothing sent; steps stay due.' % _skip_hold)
    elif _skip_cases:
        # After the opt-out and diligence sweeps, so a real suppression still sticks. Status
        # stays active: the step is not consumed, and deleting the line lets the next run send.
        for c, s in list(active.items()):
            if case_key(c) not in _skip_cases:
                continue
            active.pop(c, None)
            ev = 'not sent — cadence skip list'
            log = s.setdefault('log', [])
            if not any(isinstance(x, dict) and x.get('d') == str(today) and x.get('ev') == ev
                       for x in log):
                log.append({'d': str(today), 'ev': ev})
            print('  SKIP (not sent) -> %s — cadence skip list' % c)
    sent = 0
    capped = {}
    ctx = ssl.create_default_context()
    smtp = None
    # The legacy connection is only built when the lane path is unavailable — _smtp_send opens its
    # own per message (what the bridge does), and the ramp caps bound the daily volume anyway.
    if cred and not args.dry_run and not _LANES_OK:
        smtp = smtplib.SMTP_SSL('smtp.gmail.com', 465, context=ctx)
        smtp.login(*cred)
    _cfg = _ss._load_senders() if _LANES_OK else {}
    # The map only applies when the LOGIN can send as the aliases (bsg_gmail.key). On the old
    # personal gmail.key Google rewrites From, so senders_active is False and this stays as it was.
    _map_on = bool(_LANES_OK and cred and _cfg and _ss._senders_active(cred[0], _cfg))
    if _LANES_OK and cred and not _map_on:
        print(f'  lane map OFF — login {cred[0]} cannot send as the aliases; '
              f'everything leaves as the login (copy bsg_gmail.key to enable).')
    # THE SAME VERIFIED-ADDRESS GATE AS /send (#83 follow-up, Greptile P1, 2026-09-26). Cadence
    # mails through _smtp_send directly, so it never passed the bridge's deliverability gate or its
    # warm-up first-touch routing: an enrolled step-0 touch could go to an address with no delivery
    # evidence, from a lane sender. Now every due step asks send_server's own gate first
    # (_pick_recipient on the evidence loaded once per run). No evidence = HELD: the step is NOT
    # advanced, so it goes out the day evidence exists, never silently consumed. A first touch (an
    # address never mailed) leaves only from the first_touch.from senders under their cap, through
    # the same atomic slot reservation the bridge uses. If send_server cannot be imported the gate
    # cannot run, and that is a hold too (fail closed), not a pass.
    _ev = None
    if _LANES_OK:
        try:
            _ev = _ss._deliverability_evidence()
        except Exception as e:
            print(f'  deliverability evidence unreadable ({str(e)[:80]}) — every step HELD this run')
    try:
        _fu_mode, _fu_why = _followups_status()
    except Exception as _fue:
        _fu_mode, _fu_why = ('bad', 'DEALFLOW_FOLLOWUPS_ON unreadable (%s)' % type(_fue).__name__)
    _fu_lines = []
    held = 0
    # Built from the whole state, not just active: a sibling that already finished still
    # counts as a recent note to that owner.
    _touch_of = _touch_index(state)
    _mailed = set()
    for c, s in active.items():
        # `active` was built before the inbox check above, which marks a reply or a stop word on
        # the same dict. Without this line that person still got this run's step.
        if s.get('status') != 'active':
            continue
        due = s.get('next') or str(today)
        if due > str(today):
            continue
        step = int(s.get('step', 0))
        if step >= 4:
            s['status'] = 'completed'
            continue
        if _compliance_hold or _ledger_hold or _sync_hold or _bounce_hold or _skip_hold or _reply_hold:
            held += 1
            continue
        # FOLLOW-UPS SWITCH. Step 2 and later never leave unless DEALFLOW_FOLLOWUPS_ON
        # is exactly 1. Checked before the body is built, so the dry-run line is the
        # case number and the step, and the step is not consumed.
        if step >= 1 and _fu_mode != 'on':
            _fu_lines.append(_followup_line(c, step + 1))
            continue
        _keys = list(_touch_of.get(c) or [])
        _same = (c in _mailed) or bool(set(_keys) & _mailed)
        _nxt = _next_touch(step, today, _last_sent(state, _related_cases(_touch_of, c)), _same)
        if _nxt is not None:
            # Not consumed. A second hand run today must not send it either, so next moves
            # off today by the cadence gap. Status stays active.
            s['next'] = str(_nxt)
            s.setdefault('log', []).append({
                'd': str(today),
                'ev': 'deferred — one note per owner, next %s' % _nxt})
            _why = ('already sent this owner a note in this run' if _same
                    else 'last note is inside the cadence gap')
            print(f"  DEFERRED step {step+1}/4 -> {s.get('email') or c}: {_why}. "
                  f"Next {_nxt}. Step stays due.")
            if not args.dry_run:
                try:
                    _save_state(state)
                except Exception as e:
                    print(f'  !! deferred {s.get("email") or c} but cadence_state.json could not '
                          f'be written ({str(e)[:80]}).')
            continue
        subj, body = steps(s, sender)[step]
        lane = _cadence_lane(s, today)
        alias = _ss._lane_from(_cfg, lane) if _map_on else ''
        _addr = (s.get('email') or '').strip().lower()
        if _ev is None:
            held += 1
            print(f"  HELD step {step+1}/4 -> {s['email']}: the deliverability gate could not run")
            continue
        _pk, _vd = _ss._pick_recipient([_addr], _ev)
        if not _pk:
            held += 1
            print(f"  HELD step {step+1}/4 -> {s['email']}: known-dead address ("
                  + '; '.join(f'{_c}: {_w}' for _a, _c, _w in _vd[:1]) + ') — step stays due')
            continue
        _first = _pk not in _ev['last_mailed'] and next(_c for _a, _c, _w in _vd if _a == _pk) != 'replied'
        # The first-email bounce pause was removed 2026-11-13 (Alejandro), here as at /send and
        # in outreach_email: a first touch is no longer held on the bounce rate.
        # A follow-up waits until bounces.py has scanned cleanly since the last email to this
        # address (bounce_scan.py, 2026-10-19). Same check as /send. The step stays due.
        if not _first:
            _fbh = _ss._followup_bounce_hold(_pk, next(_c for _a, _c, _w in _vd if _a == _pk),
                                             _ev.get('bounced'))
            if _fbh:
                held += 1
                print(f"  HELD step {step+1}/4 -> {s['email']}: {_fbh}")
                continue
        _ft_slot = ''
        _ft_senders = _ss._first_touch_senders(_cfg) if _cfg else []
        if _first and _ft_senders:
            if not _map_on:
                held += 1
                print(f"  HELD step {step+1}/4 -> {s['email']}: first touch, and the login cannot send "
                      f"as the warm-up senders ({', '.join(_ft_senders)})")
                continue
            if args.dry_run or not cred:
                _ftp, _st = _ss._pick_first_touch_from(_cfg)
            else:
                _ftp, _st = _ss._reserve_first_touch_from(_cfg)
                _ft_slot = _ftp
            if not _ftp:
                capped['first-touch'] = capped.get('first-touch', 0) + 1
                continue
            alias = _ftp if _ftp != cred[0] else ''
        # A step-1 touch that is not a first touch, or any Re:/Fwd:/Fw: subject, is a
        # follow-up too. Release a warm-up slot if one was reserved before this was known.
        if _fu_mode != 'on' and _LANES_OK and _ss.followup_due(step, _first, subj):
            if _ft_slot:
                _ss._release_first_touch_slot(_ft_slot)
            _fu_lines.append(_followup_line(c, step + 1))
            continue
        if args.dry_run or not cred:
            _as = f'  [{lane} -> {alias}]' if alias else f'  [{lane} -> login]'
            print(f"  [dry-run] {s['email']}  step {step+1}/4  '{subj}'{_as}")
            print('    ' + body.replace('\n', ' ')[:130] + '…')
            # The guard lives in _smtp_send, which a dry run never reaches — so without this the
            # one command whose entire job is "show me what would go out" was the one command that
            # could not see a hole in it. Report here, do not raise: a dry run should list every
            # problem in the batch, not stop at the first.
            _refused = False
            for _why in _MG.check(subj, body, s['email']):
                print(f'    !! WOULD BE REFUSED — {_why}')
                _refused = True
            if not _refused:
                _mailed.add(c)
                _mailed.update(_keys)
            continue
        # WARM-UP CAP, metered off the SHARED ledger so cadence and the bridge draw on one budget.
        # Skipped WITHOUT advancing the step: the touch stays due and goes out tomorrow rather than
        # being silently consumed. That is the whole difference between a paced ramp and a lost step.
        if alias:
            used, cap = _ss._alias_sent_today(alias), _ss._ramp_cap(_cfg, alias)
            if used >= cap:
                capped[alias] = capped.get(alias, 0) + 1
                continue
        mid = ''
        if _LANES_OK:
            # Reuses the bridge's own sender: alias in From AND the envelope, Message-ID stamped
            # with the alias domain. from_addr=None reproduces the old login-From behaviour exactly.
            # UnsendableError is raised before SMTP. Continue without advancing the step, and
            # release a reserved warm-up slot: nothing left. A generic SMTP error still aborts
            # the way it always did — that one may already have been accepted.
            try:
                with _MG.gated('cadence'):
                    mid = _ss._smtp_send(cred[0], cred[1], sender.get('name') or '', s['email'],
                                         subj, body, from_addr=alias or None)
            except _MG.UnsendableError as _ue:
                _ss._release_first_touch_slot(_ft_slot)
                print(f"  !! REFUSED {s['email']} — {_ue}. Step {step+1}/4 was NOT "
                      f"consumed; it stays due. Fix the lead data or the template.")
                continue
        else:
            # LEGACY FALLBACK -- reached only when `import send_server` failed at the top of this
            # file (carried over from #46, 2026-09-26). The lane path above goes through
            # _ss._smtp_send, which sets List-Unsubscribe and runs mail_guard itself; this branch
            # built the message by hand and did neither. The LOGIN, not a lane alias:
            # unsubscribe_header's mailto arm has to land in the mailbox replies.py opens, and this
            # branch sends as the login anyway.
            msg = MIMEText(body, 'plain', 'utf-8')
            msg['Subject'] = subj
            msg['From'] = formataddr((sender.get('name') or cred[0], cred[0]))
            msg['To'] = s['email']
            _unsub_hdr = _MG.unsubscribe_header(cred[0])
            if _unsub_hdr:
                msg['List-Unsubscribe'] = _unsub_hdr
            # PRE-SEND GUARD, check() and continue rather than assert_sendable() and raise: nothing
            # in this loop catches an exception, so a raise would abort the run and every other
            # owner due today would go unmailed over one bad row. `continue` skips `sent += 1` and
            # the step advance below, so the touch stays due -- exactly what mail_guard's refusal
            # text promises ("the message was NOT sent and the step was NOT consumed").
            _bad = _MG.check(subj, body, s['email'], unsub=_unsub_hdr)
            if _bad:
                print(f"  !! REFUSED {s['email']} — {'; '.join(_bad)}. Step {step+1}/4 was NOT "
                      f"consumed; it stays due. Fix the lead data or the template.")
                continue
            smtp.send_message(msg)
        sent += 1
        # THE LEDGER ROW — same shape the bridge writes, and the reason the cap above can work at
        # all. `from` is what _alias_sent_today counts; `message_id` is what makes the row count as
        # a real send (_mail_ledger ignores rows without one). Never fatal: the mail is already
        # delivered by this point, so a ledger failure is reported, not raised.
        if _LANES_OK:
            try:
                _ss._append_ledger({
                    'd': str(today),
                    'ts_utc': datetime.now(timezone.utc).isoformat(),
                    'ch': 'email',
                    'from': alias or cred[0], 'to': s['email'], 'bcc': '',
                    'login': cred[0],
                    'owner': s.get('owner') or '', 'case': c, 'addr': s.get('addr') or '',
                    'lang': 'en', 'portfolio': [],
                    'subj': subj, 'body_len': len(body),
                    'message_id': mid,
                    'test_mode': False,
                    'lane': 'cadence', 'wl': lane,
                    'touch': 'first' if _first and _ft_senders else '',
                })
                _ss._release_first_touch_slot(_ft_slot)   # the ledger row counts it from here on
            except Exception as e:
                print(f'  WARNING: {s["email"]} was emailed (mid={mid}) but the ledger write '
                      f'failed ({str(e)[:90]}) — this send will not count toward the alias cap.')
        print(f"  sent step {step+1}/4 -> {s['email']}  ({s['owner']})"
              + (f'  as {alias} [{lane}]' if alias else ''))
        s['log'].append({'d': str(today), 'ev': f'sent step {step+1}'})
        _mailed.add(c)
        _mailed.update(_keys)
        s['step'] = step + 1
        if s['step'] >= 4:
            s['status'] = 'completed'
        else:
            # TOUCH_GAPS[new step] is the wait before that upcoming step. Same days as before.
            s['next'] = str(today + timedelta(days=TOUCH_GAPS[s['step']]))
        # PERSIST AFTER EVERY SEND, not once at the end of the run.
        # The step advance above was in MEMORY only, and the single json.dump lived past the end of
        # this loop — so a run that died, was killed, hit an SMTP error or was closed mid-batch
        # threw away the record of every mail it had already delivered, and the next run re-sent
        # them. That is not hypothetical: one owner received the identical step-2 follow-up on
        # 2026-08-25 16:14 and again on 2026-08-26 12:39. The mail is already gone by this line, so
        # the only question is whether we remember it, and a write failure here must be LOUD rather
        # than leave a delivered mail unrecorded.
        try:
            _save_state(state)
        except Exception as e:
            print(f'  !! {s["email"]} WAS EMAILED but cadence_state.json could not be written '
                  f'({str(e)[:80]}) — this step may be RE-SENT on the next run. Fix the file now.')
    if smtp:
        smtp.quit()
    if held:
        print(f'  deliverability gate: {held} step(s) HELD (not consumed; they stay due).')
    for a, n in sorted(capped.items()):
        print(f'  warm-up cap reached on {a} — {n} step(s) held for tomorrow (not consumed).')

    if not args.dry_run:
        _save_state(state)
    else:
        print('  [dry-run] state NOT written (status flips above are for display only)')
    if _fu_mode == 'bad':
        print('  FOLLOW-UPS REFUSED — %s. Follow-ups were not sent and their steps were not advanced.'
              % _fu_why)
    elif _fu_lines:
        print('  follow-ups off (set DEALFLOW_FOLLOWUPS_ON=1 to send). '
              'Follow-ups were not sent and their steps were not advanced:')
    for _line in _fu_lines:
        print(_line)
    print(f'done. {sent} sent, {sum(1 for s in state.values() if s.get("status")=="active")} active, '
          f'{sum(1 for s in state.values() if s.get("status")=="replied")} replied-cancelled, '
          f'{sum(1 for s in state.values() if s.get("status")=="suppressed")} suppressed, '
          f'{sum(1 for s in state.values() if s.get("status")=="stopped")} opted-out.')
    if _fu_mode == 'bad':
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
