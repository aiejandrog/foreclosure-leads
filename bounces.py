"""Harvest hard bounces out of the sending inbox and blacklist those addresses forever.

WHY THIS EXISTS (2026-08-02). The first real Morning Worker run sent 41 cold emails. Nineteen of
them bounced within four minutes:

    554 30 Sorry, your message to jtarara@aol.com cannot be delivered.
    This mailbox is disabled (554.30).

That is a ~46% hard-bounce rate. Two consequences, and the second is the one that ends the channel:

  1. Half the outreach never reached a human, so "no replies" was never a copy problem.
  2. Mailbox providers read bounce rate as the primary signal of a sender working a purchased or
     stale list. The tolerated ceiling is ~2%; sustained double-digit bounce rates get a sender
     throttled, then spam-foldered, then blocked -- and this is the operator's PERSONAL Gmail, the
     inbox his business actually runs on. Every additional send to a dead address makes the good
     addresses less likely to land.

The addresses come from BatchData skip-trace, which returns whatever it has on file including
decade-old AOL accounts. There is no way to tell a live address from a dead one before sending, so
the only defence is to never send twice: bounce once, blacklisted permanently.

    python bounces.py                 # scan the last 14 days, update bounced_emails.json
    python bounces.py --days 60       # wider sweep
    python bounces.py --dry-run       # report only, write nothing

The board reads bounced_emails.json at build time (make_tracker) and strips those addresses, so a
bounced lead falls back to phone/door instead of burning another send.
"""
import argparse, email, imaplib, json, os, re, sys, time
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header, make_header

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'bounced_emails.json')     # gitignored: real homeowner addresses
sys.path.insert(0, HERE)
import replies as R                                  # reuse the audited gmail.key loader

# A hard bounce means the mailbox does not exist / is disabled -- permanent, never retry.
# A soft bounce (full mailbox, greylisting, temporary defer) is NOT included: those recover, and
# blacklisting a live owner over a transient 4xx would throw away a real lead.
HARD = re.compile(
    r'\b(550|551|553|554|5\.1\.1|5\.1\.10|5\.4\.1|554\.30)\b'
    r'|address (?:not found|couldn.t be found)'
    r'|mailbox (?:is )?(?:disabled|unavailable|not found)'
    r'|no such (?:user|mailbox|address)'
    r'|user (?:unknown|doesn.t exist)'
    r'|recipient (?:address )?rejected', re.I)
SOFT = re.compile(r'\b(4\d\d|4\.\d\.\d)\b|over quota|mailbox full|try again later|temporarily', re.I)

# 2026-11-29 audit: the bare `\b(550|551|553|554)\b` ran over the WHOLE notice, quoted original included,
# so a street number such as "554" (or any 5xx in a delay notice) read as a hard bounce and blacklisted a
# live address. A permanent failure is now decided from the machine part (RFC 3464 Action/Status) when the
# notice has one; the text fallback ignores quoted lines and needs the 5xx beside an enhanced status or a
# rejection phrase.
_HARD_TEXT = re.compile(
    r'\b5\.[0-9]\.[0-9]{1,3}\b'
    r'|\b55[0-4][ -]+(?:5\.\d|the email account|mailbox|user|recipient|no such|address)'
    r'|address (?:not found|couldn.t be found)'
    r'|mailbox (?:is )?(?:disabled|unavailable|not found)'
    r'|no such (?:user|mailbox|address)'
    r'|user (?:unknown|doesn.t exist)'
    r'|recipient (?:address )?rejected', re.I)
_QUOTE_CUT = re.compile(r'^(?:-{2,}.*(?:original|forwarded).*|Received:|Message-ID:|Return-Path:)', re.I)


def _notice_head(text):
    keep = []
    for ln in (text or '').splitlines():
        if _QUOTE_CUT.match(ln.strip()):
            break
        if ln.lstrip().startswith('>'):
            continue
        keep.append(ln)
    return chr(10).join(keep)


def _hard_reason(msg, text):
    """-> reason string for a PERMANENT failure, '' otherwise (soft, delayed, or no evidence)."""
    saw_dsn = False
    for part in msg.walk():
        if part.get_content_type() == 'message/delivery-status':
            for sub in (part.get_payload() or []):
                try:
                    action = (sub.get('Action') or '').strip().lower()
                    status = (sub.get('Status') or '').strip()
                except Exception:
                    continue
                if not action and not status:
                    continue
                saw_dsn = True
                if action == 'failed' or status.startswith('5.'):
                    return 'Status ' + (status or '5.x.x')
    if saw_dsn:
        return ''
    m = _HARD_TEXT.search(_notice_head(text))
    return m.group(0) if m else ''



EMAIL_RE = re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}')


def _body_text(msg):
    out = []
    for part in msg.walk():
        if part.get_content_maintype() == 'multipart':
            continue
        try:
            payload = part.get_payload(decode=True) or b''
            out.append(payload.decode(part.get_content_charset() or 'utf-8', errors='replace'))
        except Exception:
            continue
    return '\n'.join(out)


def _failed_recipients(msg, text, sender_addr):
    """Prefer the RFC 3464 machine-readable part; fall back to scraping the human text."""
    hits = set()
    for part in msg.walk():
        if part.get_content_type() == 'message/delivery-status':
            for sub in (part.get_payload() or []):
                try:
                    fa = sub.get('Final-Recipient') or sub.get('Original-Recipient') or ''
                    action = (sub.get('Action') or '').lower()
                    if fa and action in ('', 'failed'):
                        m = EMAIL_RE.search(fa)
                        if m:
                            hits.add(m.group(0).lower())
                except Exception:
                    continue
    if not hits:
        for m in EMAIL_RE.finditer(text or ''):
            a = m.group(0).lower()
            # never blacklist ourselves or the postmaster reporting the failure
            if a == (sender_addr or '').lower():   continue
            if a.startswith(('mailer-daemon@', 'postmaster@')): continue
            # @mail.gmail.com is the MESSAGE-ID domain, not a recipient. The quoted original is
            # included in every bounce, so its Message-ID looks exactly like an address to a plain
            # regex — blacklisting one would be harmless but it inflates the "dead addresses"
            # count, which is the number this whole file exists to report honestly.
            if a.endswith(('googlemail.com', 'google.com', 'mail.gmail.com')): continue
            hits.add(a)
    return hits


def _mailboxes(account):
    """Every (user, password) to scan. --account or an env credential = that one mailbox.

    2026-10-19: this used to open only the FIRST mailbox in replies._cred_map(). A box holding both
    bsg_gmail.key and a gmail.key for a different login never read the second inbox's notices, so
    a bounce that landed there never reached bounced_emails.json and a follow-up went out to it."""
    if account or (os.environ.get('GMAIL_APP_PASSWORD') or '').strip():
        c = R.load_key(account or None)
        return [c] if c and c[0] and c[1] else []
    return [(u, pw) for u, pw in R._cred_map().items() if u and pw]


def _retry_secs():
    try:
        return int(os.environ.get('DEALFLOW_BOUNCE_RETRY_S', '120'))
    except ValueError:
        return 120


def _imap_timeout():
    try:
        return float(os.environ.get('DEALFLOW_BOUNCE_IMAP_TIMEOUT_S', '60'))
    except ValueError:
        return 60.0


FETCH_CHUNK = 100


def _fetch_batched(M, ids):
    """Yield each notice as a parsed message, FETCH_CHUNK per IMAP round trip.

    2026-11-25: one FETCH per message made the 180-day scan (~1,750 notices) take over 8 minutes,
    and morning_sync killed it every day ("killed after 8m"), so no clean scan was recorded and
    follow-ups stayed held. Same strictness as before: a short or failed batch raises, so a
    partial scan can never be recorded as clean."""
    for k in range(0, len(ids), FETCH_CHUNK):
        chunk = ids[k:k + FETCH_CHUNK]
        typ, data = M.fetch(b','.join(chunk), '(BODY.PEEK[])')
        if typ != 'OK' or not data:
            raise imaplib.IMAP4.error('fetch returned %s' % typ)
        parts = [d for d in data if isinstance(d, tuple) and len(d) > 1 and d[1]]
        if len(parts) != len(chunk):
            raise imaplib.IMAP4.error('fetch returned %d of %d messages' % (len(parts), len(chunk)))
        for d in parts:
            yield email.message_from_bytes(d[1])


def _scan_mailbox(user, pw, since, found):
    """Add this mailbox's hard bounces to found. Returns (notices, soft_only). Raises on IMAP failure."""
    # Socket timeout (2026-11-25): a hung connection fails in 60s and gets the retry pass,
    # instead of eating morning_sync's 8-minute budget and getting the whole step killed.
    M = imaplib.IMAP4_SSL('imap.gmail.com', timeout=_imap_timeout())
    soft_only = 0
    try:
        M.login(user, pw)
        M.select('"[Gmail]/All Mail"', readonly=True)
        # Gmail and most providers sign notices as mailer-daemon; Microsoft (outlook/hotmail/live)
        # and some hosts send them as postmaster, which this search used to skip.
        typ, data = M.search(None, f'(SINCE {since} OR FROM "mailer-daemon" FROM "postmaster")')
        if typ != 'OK':
            raise imaplib.IMAP4.error('search returned %s' % typ)
        ids = (data[0].split() if data and data[0] else [])
        print(f'scanning {len(ids)} delivery notice(s) since {since} as {user}')
        for msg in _fetch_batched(M, ids):
            text = _body_text(msg)
            _why = _hard_reason(msg, text)
            if not _why:
                if SOFT.search(_notice_head(text)):
                    soft_only += 1          # transient — the address may still be good
                continue
            for addr in _failed_recipients(msg, text, user):
                if addr not in found:
                    found[addr] = {
                        'first_seen': str(date.today()),
                        'reason': _why or 'hard bounce',
                    }
        return len(ids), soft_only
    finally:
        try: M.logout()
        except Exception: pass


def _record_scan(started, since, boxes, failed, notices, hard, new, days, listed=None, list_ok=True,
                 errors=None):
    """bounce_scan_status.json: what the follow-up gate (bounce_scan.py) trusts.

    Per MAILBOX, not per run: a scan of one inbox says nothing about another, so an --account run
    moves only that inbox's record. A mailbox that failed, or any run whose list write failed,
    records last_run_ok false (which holds every follow-up from it) and keeps its last clean time.
    `listed` = every address on the list as written; stored as hashes so a send can prove the list
    it read is not older than this record. Mailbox logins, dates and counts only."""
    import bounce_scan as BS
    prev, _why = BS.read_status(HERE)
    prev = prev or {'mailboxes': {}, 'list_hashes': []}
    mbs = {k: dict(v or {}) for k, v in prev['mailboxes'].items()}
    for user in list(boxes) + list(failed):
        if '@' not in user:
            continue
        clean = list_ok and user in boxes
        r = mbs.setdefault(user.strip().lower(), {})
        r['last_run_started_utc'] = started
        r['last_run_ok'] = clean
        # Error class + message only (an IMAP error never carries the password).
        if user in (errors or {}):
            r['last_error'] = errors[user]
        elif clean:
            r.pop('last_error', None)
        if clean:
            r['last_ok_started_utc'] = started
            r['last_ok_since'] = since.isoformat()
    rec = {'version': BS.VERSION, 'started_utc': started,
           'finished_utc': datetime.now(timezone.utc).isoformat(),
           'ok': bool(list_ok and not failed), 'scanned': list(boxes), 'failed': list(failed),
           'notices': notices, 'hard': hard, 'new': new, 'days': days, 'mailboxes': mbs,
           'list_hashes': (sorted(BS.addr_hash(a) for a in listed) if listed is not None
                           else prev.get('list_hashes') or [])}
    try:
        BS.write_status(HERE, rec)
    except Exception as e:
        print('!! could not write %s (%s); follow-ups stay held until a scan records'
              % (BS.STATUS, type(e).__name__))


def main():
    ap = argparse.ArgumentParser()
    # 180, not 14 (2026-11-18): bounce_scan.followup_hold only trusts a scan whose IMAP SINCE date
    # reaches back past the LAST email to the address. A 14-day nightly reset that window every
    # morning, so any follow-up whose previous email was older than two weeks was held forever:
    # 356 addresses on 11-18 (0 delivered on 11-17 and 11-18). The search is a few hundred notices.
    ap.add_argument('--days', type=int, default=180)
    ap.add_argument('--account', default='')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    started = datetime.now(timezone.utc).isoformat()
    since_d = date.today() - timedelta(days=a.days)
    creds = _mailboxes(a.account)
    if not creds:
        print('NO GMAIL CREDENTIAL. Put user:app_password in gmail.key or set GMAIL_APP_PASSWORD.')
        if not a.dry_run:
            _record_scan(started, since_d, [], ['no credential'], 0, 0, 0, a.days)
        sys.exit(1)

    since = since_d.strftime('%d-%b-%Y')
    found, soft_only, notices, boxes, failed, errors = {}, 0, 0, [], [], {}
    todo = list(creds)
    # One retry pass (2026-11-25). On 11-24 both mailboxes failed in 0.1s at 12:15 UTC (network,
    # not credentials) and that single failed run held every follow-up from them for a day, since
    # bounce_scan trusts only the LAST run. A failed mailbox is scanned once more after a wait;
    # only a second failure leaves it failed. DEALFLOW_BOUNCE_RETRY_S=0 turns the retry off.
    retry_s = max(0, _retry_secs())
    for attempt in (1, 2):
        again = []
        for user, pw in todo:
            try:
                n, soft = _scan_mailbox(user, pw, since, found)
                notices += n
                soft_only += soft
                boxes.append(user)
                errors.pop(user, None)
            except Exception as e:
                # Keep going: the other mailboxes' bounces are still real and still get written.
                # The run is not clean, so the follow-up gate does not move past it.
                errors[user] = f'{type(e).__name__}: {str(e)[:120]}'
                print(f'IMAP failed for {user} (attempt {attempt}): {errors[user]}')
                again.append((user, pw))
        if not again or attempt == 2 or not retry_s:
            failed = [u for u, _ in again]
            break
        print(f'retrying {len(again)} mailbox(es) in {retry_s}s', flush=True)
        time.sleep(retry_s)
        todo = again

    try:
        prior = load_bounce_list(OUT)
    except Exception as e:
        # A torn list must not become {}. Replacing it would drop every harvested bounce and
        # the send-time block that reads this file. The backup sits beside the original.
        print('!! bounced_emails.json is unreadable (%s). Original left in place. Nothing written.'
              % type(e).__name__)
        if not a.dry_run:
            _record_scan(started, since_d, boxes, failed, notices, len(found), 0, a.days,
                         list_ok=False, errors=errors)
        return 1

    new = {k: v for k, v in found.items() if k not in prior}
    merged = dict(prior); merged.update(found)

    print(f'\nhard bounces: {len(found)} found, {len(new)} new '
          f'({len(merged)} blacklisted total). soft/transient ignored: {soft_only}')
    for addr in list(new)[:20]:
        print(f'  NEW  {addr}   [{new[addr]["reason"]}]')

    if a.dry_run:
        print('(dry run — bounced_emails.json not written)')
        return 0

    save_bounce_list(OUT, merged)
    print(f'-> {OUT} (gitignored)')
    # Recorded only AFTER the list is on disk: a clean status must never precede the bounces it covers.
    _record_scan(started, since_d, boxes, failed, notices, len(found), len(new), a.days,
                 listed=merged, errors=errors)
    if failed:
        print('!! not a clean scan (%s); follow-ups to addresses mailed since the last clean scan '
              'stay held.' % ', '.join(failed))
    if new:
        print('Rebuild the board so these stop being queued: '
              'python -c "import json,foreclosure_leads as F; '
              'F.make_tracker(json.load(open(\'leads_final.json\',encoding=\'utf-8\')))"')
    return 2 if failed else 0


def load_bounce_list(path=None):
    """The current list, or {} when the file does not exist yet.

    Exists-but-unreadable raises after a timestamped backup. The caller must not replace it."""
    path = path or OUT
    if not os.path.exists(path):
        return {}
    from optout_sync import _read_ledger_for_write, _refuse_unreadable_ledger
    d = _read_ledger_for_write(path)
    if d is None:
        return {}
    if isinstance(d, list):
        return {str(x).strip().lower(): {'type': 'legacy'} for x in d if x}
    if not isinstance(d, dict):
        _refuse_unreadable_ledger(path, 'parsed but is not an object or a list (%s)' % type(d).__name__)
    return d


def save_bounce_list(path, data):
    """Atomic replace. A crash mid-write leaves the previous file in place."""
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


if __name__ == '__main__':
    raise SystemExit(main() or 0)
