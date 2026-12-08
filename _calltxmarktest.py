"""Pins 2026-12-08: 'We spoke' fast button on the outcome screen and 'Mark texted' on the lead card."""
import sys
SRC = open('call_mode.py', encoding='utf-8').read()
fails = 0
def rec(name, ok):
    global fails
    print(('ok   ' if ok else 'FAIL ') + name)
    fails += 0 if ok else 1
rec('We spoke button is first in the fast row', SRC.find('id="ocspoke"') > 0 and SRC.find('id="ocspoke"') < SRC.find('data-fast="noanswer">'))
rec('We spoke proxies the grid Talked button', '.oc button[data-oc="talked"]' in SRC and "$('ocspoke').onclick" in SRC)
rec('Talked is still an outcome', "('talked',    'Talked'" in SRC)
rec('lead card renders the mark-texted button under the dial', "+   _txMarkBtn(r, d)\n    +   _numChecks(r, phIdx)" in SRC.replace('\r\n', '\n'))
rec('mark-texted is wired on every lead paint', '_wireTxMark(r, d);' in SRC)
i = SRC.find('function _wireTxMark'); body = SRC[i:SRC.find('\n}\n', i)]
rec('mark-texted writes a text touch with ph4 and src manual', "ch:'text', src:'manual', mk:'text'" in body and 'ph4:' in body)
rec('mark-texted records the text ledger as confirmed', "callTextLedger(r, d, true, 'manual'" in body)
rec('mark-texted never opens a composer', 'sms:' not in body and 'location.href' not in body)
rec('mark-texted dedupes per number per day', '_txMarkedToday(r, d)' in body)
print('%d failure(s)' % fails); sys.exit(1 if fails else 0)
