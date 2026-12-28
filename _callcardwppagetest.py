"""Call Mode 2026-12-08: a whole Whitepages page pasted into the prospect card's box (and the after-call box)
is captured, not refused. Carlos: copies the entire page, presses paste and go, gets an error. Runs on a
one-caller build and on Carlos's half (seat 1 of 2). Invented numbers/emails; harness from _callwpcapturetest."""
import datetime as dt
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_T = tempfile.mkdtemp(prefix='wpcap_')
os.environ['DEALFLOW_BK_CACHE'] = os.path.join(_T, 'no_bk_cache.json')
import call_mode  # noqa: E402

FAILS = []
AUC = (dt.date.today() + dt.timedelta(days=29)).strftime('%m/%d/%Y')


def rec(name, ok, extra=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' | ' + str(extra)[:300]) if extra and not ok else ''))
    if not ok:
        FAILS.append(name)


def lead(case, phones, **kw):
    d = {'case': case, 'county': 'MIAMI-DADE', 'st': 'FC', 'auction': AUC, 'days': 29, 'tier': 'B', 'score': 50,
         'value': 400000, 'owners': 'TESTOWNER TOM Q', 'oname': 'Tom Testowner', 'addr': '100 SW 1 WAY, MIRAMAR, FL 33027',
         'pkey': 'C' + case, 'phones': phones, 'phdnc': [False] * len(phones), 'phsrc': ['st'] * len(phones),
         'phtype': ['mobile'] * len(phones)}
    d.update(kw)
    return d


A = lead('2026-000954-CA-01', [])                       # Find a number: no phone, no email
E = lead('2026-000952-CA-01', [], owners='EMAILONLY EVE', oname='Eve Emailonly')
B = lead('2026-000956-CA-01', ['3055550111'], owners='DIALER DAN', oname='Dan Dialer')
SLIM = [A, E, B]
LK = []
rows, _ = call_mode.call_rows(SLIM, None, None, lookup=LK)
cov, _ = call_mode.coverage_rows(SLIM, [r['c'] for r in rows])
call_mode.mark_lookup(cov, LK)      # stamps lk=1 on the no-number leads, as the build does
lk = [r['c'] for r in cov if r.get('lk')]
rec('setup: the two no-phone leads are on the Find a number list', A['case'] in lk and E['case'] in lk, lk)

PAGE = "\n".join([
    "Whitepages - Serving the US since '97Menu", "100 SW 1st Way, Miramar, FL 33027", "Silver Falls",
    "Get Owner Info", "Owners & Residents",
    "Tom Q Testowner", ", age 36", "Owner", "Resident", "FL, Miramar (0 mi away)",
    "Cell Phone", "(954) 555-0101", "Landline", "(305) 555-0102", "Email Address", "tomq_owner@invented.test",
    "Ann X Other", "Resident", "Cell Phone", "(954) 555-0101", "Landline", "(305) 555-0102", "Email Address", "—",
    "Cara Simin Baker", ", age 33", "Resident", "Cell Phone", "(954) 555-0103", "Email Address", "cara_b@invented.test",
    "Free and Clear", "Census Tract", "1103651004", "Neighbors", "Sandra Nextdoor", "Age 65+", "24 Phones"])

try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as _probe:
        _probe.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None).close()
except Exception as e:
    print('SKIP browser half: %s' % e); sys.exit(1 if FAILS else 0)
tpl = open(os.path.join(HERE, 'tracker_template.html'), encoding='utf-8').read()
JS = """async ([rows, cov, B, PAGE]) => {
  try { localStorage.clear(); } catch(e) {}
  notes = {}; ROWS = rows; COV = cov; start();
  const o = {};
  _openCase(B); o.open = cur && cur.c === B;
  const inp = document.getElementById('pcnum'), go = document.getElementById('pcgo');
  const paste = (el) => { const dt = new DataTransfer(); dt.setData('text', PAGE);
    el.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true}));
    el.value = PAGE; el.dispatchEvent(new Event('input')); };
  paste(inp); o.flat = inp.value.indexOf(String.fromCharCode(10)) < 0;
  o.label = go.textContent; o.disabled = go.disabled; o.mailish = /Email/.test(go.textContent);
  go.click();
  await new Promise(res => setTimeout(res, 60));
  const n = notes[B] || {};
  o.owner = (n.wpm || []).indexOf('9545550101') >= 0 || (n.wpm || []).indexOf('3055550102') >= 0;
  o.screen = SCREEN; o.onB = cur && cur.c === B;
  o.dialNum = (document.getElementById('dial') || {}).textContent || '';
  o.newOnButton = /555-010[12]/.test(o.dialNum);
  /* after-call box */
  notes[B] = {status:'', note:''}; _openCase(B);
  afterCall(cur, OUTCOMES.find(x => x.k === 'noanswer'), null);
  const ai = document.getElementById('apnum'), ag = document.getElementById('apgo');
  o.after = !!(ai && ag);
  if(ai){ paste(ai); o.alabel = ag.textContent; o.adis = ag.disabled; ag.click();
    await new Promise(res => setTimeout(res, 60)); o.aowner = ((notes[B] || {}).wpm || []).length > 0; }
  return o; }"""
for seat, sub, name in ((None, '', 'one caller'), ((2, 1, 'Carlos'), 'carlos', 'Carlos half')):
    html = call_mode.build_html([], 0, {'ct': 'x', 'k': 'y'}, 'built', 'sig', 'bsig',
        sync_js=call_mode.extract_sync_js(tpl), funnel_js=call_mode.extract_funnel_js(tpl), text_js=call_mode.extract_text_js(tpl),
        mail_js=call_mode.bake_mail_js(call_mode.extract_mail_js(tpl), 'wppage test'),
        histcov='{"ledgers_ok": true, "why": "", "capped": false, "total": 3, "shipped": 3}', seat=seat, subdir=sub)
    path = os.path.join(_T, 'call_%s.html' % (sub or 'main')); open(path, 'w', encoding='utf-8').write(html)
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None)
        pg = b.new_page(); errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.goto('file:///' + path.replace(chr(92), '/'))
        o = pg.evaluate(JS, [rows, cov, B['case'], PAGE]); b.close()
    rec(name + ': the box flattens the pasted page to one line (the bug condition)', o['flat'], o)
    rec(name + ': the dial lead opens', o['open'], o)
    rec(name + ': a pasted page lights "Save the Whitepages page", not email and not refused', o['label'].startswith('Save the Whitepages page') and not o['disabled'] and not o['mailish'], o)
    rec(name + ': the owner number is saved on the lead', o['owner'], o)
    rec(name + ': lands on the same card with the new owner number on the dial button', o['screen'] == 'lead' and o['onB'] and o['newOnButton'], o)
    rec(name + ': after-call box captures the page too', o['after'] and o.get('alabel', '').startswith('Save the Whitepages page') and not o.get('adis') and o.get('aowner'), o)
    rec(name + ': no script error', not errs, errs)
print('%d failure(s)' % len(FAILS)); sys.exit(1 if FAILS else 0)
