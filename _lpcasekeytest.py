"""lp_leads.usable_case: placeholder case numbers never become leads (2026-12-06). Invented data.
Run: python _lpcasekeytest.py"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lp_leads as LP

fails = 0


def chk(ok, msg):
    global fails
    print(('ok   ' if ok else 'FAIL ') + msg)
    if not ok:
        fails += 1


for bad in ('NOT SHOWN', '-NOT SHOWN', 'OTHER', '-OTHER', 'UNKNOWN', '', None, 'LP-ZEPHYRQUILLON', 'CASE 12'):
    chk(not LP.usable_case(bad), 'placeholder %r is not a usable case number' % (bad,))
for good in ('2099-000123-CA-01', 'CACE-99-001234', 'COCE-99-12345', '502099CA000123XXXXMB', 'CASE NO 2099-000123-CA-01'):
    chk(LP.usable_case(good), 'real number %r is usable' % good)
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lp_leads.py'), encoding='utf-8').read()
chk('if not usable_case(case):' in src and 'nnocase += 1' in src, 'build() drops and counts rows without a usable case number')
print('\n%s (%d failure%s)' % ('PASS' if not fails else 'FAIL', fails, '' if fails == 1 else 's'))
sys.exit(1 if fails else 0)
