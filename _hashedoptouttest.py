"""Hashed opt-out keys are recognised by the server-side readers (2026-11-29). Invented values."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import optout_sync as O
import foreclosure_leads as F
FAIL = []
def check(n, c):
    print(('  ok   ' if c else '  FAIL ') + n)
    if not c: FAIL.append(n)
e, ph = 'test.person@example.com', '3055550142'
check('FNV matches the board hash', O.fnv_b36(e) == F._addr_key(e))
S = O.OptSet({F._addr_key(e), '#' + F._addr_key(ph), 'caseX'})
check('raw email hits its hashed key', e in S and e.upper() in S and ('@' + e) in S)
check('another email does not', 'other@example.com' not in S)
check('raw digits hit the hashed phone key', ('#' + ph) in S and ('#1' + ph) in S and ('#(305) 555-0142') in S)
check('another number does not', '#3055550143' not in S)
check('plain keys still match', 'casex' not in S and 'caseX' in S)
print('all passed' if not FAIL else '%d FAILED' % len(FAIL)); sys.exit(1 if FAIL else 0)
