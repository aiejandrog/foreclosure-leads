"""The Call Mode build signature never trips the plaintext 10-digit scan.

make_callmode bakes SIG twice outside the ciphertext and refuses any page with a 10-digit run there.
SIG was 12 hex chars of the (random) encrypted payload's hash, so about 1 build in 120 it was a
10-digit run and the page was skipped: Carlos's page on 11-20 and twice on 11-29, "2 plaintext 10-digit
number(s)". The payload below is invented and chosen so its plain-hex signature is exactly that.
Run: python _callsigtest.py
"""
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import call_mode  # noqa: E402

FAIL = []


def rec(name, ok, detail=''):
    if not ok:
        FAIL.append(name)
    print(('  ok   ' if ok else '  FAIL ') + name + (('  - ' + str(detail)) if detail else ''))


DIGITS10 = re.compile(r'(?<!\d)\d{10}(?!\d)')
PAYLOAD = {'enc': 2, 'ct': 'FAKE438', 'keys': []}      # invented; plain hex sig = 10 digits + 2 hex
_hex = hashlib.sha256(json.dumps(PAYLOAD, sort_keys=True).encode('utf-8')).hexdigest()[:12]
rec('fixture: the old hex signature is a 10-digit run', bool(DIGITS10.search(_hex)))

sig = call_mode._page_sig(PAYLOAD)
rec('signature has no digit at all', not re.search(r'\d', sig), sig)
rec('signature still matches freshCheck /SIG="([A-Za-z0-9]+)"/', bool(re.fullmatch(r'[A-Za-z0-9]{12}', sig)))
rec('signature is deterministic per payload', sig == call_mode._page_sig(json.loads(json.dumps(PAYLOAD))))
rec('signature changes with the payload', sig != call_mode._page_sig({'enc': 2, 'ct': 'FAKE439', 'keys': []}))

# End to end: the Carlos seat page builds with that payload instead of being refused.
slim = [{'case': 'CASE-%04d' % i, 'folio': '%012d' % i, 'addr': '%d Test St' % i,
         'county': 'Miami-Dade', 'st': 'FC', 'auction': '12/31/2026', 'days': 30,
         'tier': 'A', 'score': 50, 'phones': [{'number': '30555501%02d' % i}]} for i in range(20)]
_real_here = call_mode.HERE
_tmp = tempfile.mkdtemp(prefix='callsigtest-')
shutil.copyfile(os.path.join(_real_here, 'tracker_template.html'), os.path.join(_tmp, 'tracker_template.html'))
try:
    call_mode.HERE = _tmp
    rows = call_mode.call_rows(slim, None, None)
    seat = call_mode.CALL_SEATS[-1]
    err = None
    # Board sig whose plain hex is a 10-digit run (invented), and a texted person whose P-hash is all
    # digits: both sit outside the payload and each used to trip the scan on its own.
    BOARD_SIG = '0123456789ab'
    PKEY = 'P0123456789'
    try:
        call_mode.make_callmode(slim, [('t', 'FAKECODE')], lambda plain, codes: dict(PAYLOAD), '2026-01-01T00:00',
                                BOARD_SIG, seat=seat, subdir=seat[2] or '', rows=rows,
                                textperson={PKEY: {'n': 2}, 'C2026-000001': {'n': 1}})
    except call_mode.CallModeError as e:
        err = str(e)
    rec('a payload whose hex sig was 10 digits still builds the seat page', err is None, err)
    dest = os.path.join(_tmp, 'docs', 'call', re.sub(r'[^a-z0-9-]', '', str(seat[2] or '').lower()), 'index.html')
    if os.path.exists(dest):
        html = open(dest, encoding='utf-8').read()
        rec('the page carries the letters-only SIG twice', html.count('"%s"' % sig) == 2)
        m = re.search(r'BSIG="([^"]*)"', html)
        rec('BSIG is baked digit-free', bool(m) and not re.search(r'\d', m.group(1)), m and m.group(1))
        rec('BSIG is the board sig through the same mapping as SIG',
            bool(m) and m.group(1) == BOARD_SIG.translate(call_mode._SIG_LETTERS))
        m = re.search(r'var TEXTPERSON=(\{[^;]*\});', html)
        rec('TEXTPERSON parses back to the real P-hash key (and drops the case key)',
            bool(m) and json.loads(m.group(1)) == {PKEY: 2}, m and len(m.group(1)))
        rec('no 10-digit run anywhere outside the payload',
            not DIGITS10.search(html.replace(json.dumps(PAYLOAD), '')))
finally:
    call_mode.HERE = _real_here
    shutil.rmtree(_tmp, ignore_errors=True)

print('\n%s' % ('FAILED: %d' % len(FAIL) if FAIL else 'ALL PASS'))
sys.exit(1 if FAIL else 0)
