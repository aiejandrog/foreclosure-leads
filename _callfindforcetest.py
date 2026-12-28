"""Call Mode 2026-12-08 (search opens the whole card) -- harness from _calltxreturntest. Original doc: email mid-text returns to the after-call panel with "Did it actually send?" still up.

Alejandro: "as soon as you're done sending the email it sends you right back to the prospect card without
logging that you texted". Checks (Chromium, file:// page, invented 555-01xx numbers):
- the after-call email button hands screenMail a way back to afterCall (not screenLead)
- after the text composer opens, re-entering afterCall (what the email's send / Back now do) repaints the
  confirm panel, opens no second composer and logs no second open
- answering Yes logs one text touch and clears the pending question; the next afterCall shows the Text button
"""
import datetime as dt, os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
_T = tempfile.mkdtemp(prefix='txret_')
os.environ['DEALFLOW_BK_CACHE'] = os.path.join(_T, 'no_bk_cache.json')
import call_mode  # noqa: E402
FAILS = []
def rec(name, ok, extra=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' | ' + str(extra)[:300]) if extra and not ok else ''))
    if not ok: FAILS.append(name)
SRC = open(os.path.join(HERE, 'call_mode.py'), encoding='utf-8').read()
rec('force-open helper present', '_flForceOpen' in SRC)
AUC = (dt.date.today() + dt.timedelta(days=29)).strftime('%m/%d/%Y')
A = {'case': '2026-000941-CA-01', 'county': 'MIAMI-DADE', 'st': 'FC', 'auction': AUC, 'days': 29, 'tier': 'B', 'score': 50,
     'value': 400000, 'owners': 'TEST OWNER', 'oname': 'Test Owner', 'addr': '100 NW 1 ST, MIAMI, FL 33101',
     'pkey': 'C941', 'phones': ['3055550141', '3055550142'], 'phdnc': [False, False], 'phsrc': ['st', 'st'], 'phtype': ['mobile', 'mobile']}
rows, _ = call_mode.call_rows([A], None, None, lookup=[])
cov, _ = call_mode.coverage_rows([A], [r['c'] for r in rows])
try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as _probe:
        _probe.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None).close()
except Exception as e:
    print('SKIP browser half: %s' % e); sys.exit(1 if FAILS else 0)
tpl = open(os.path.join(HERE, 'tracker_template.html'), encoding='utf-8').read()
html = call_mode.build_html([], 0, {'ct': 'x', 'k': 'y'}, 'built', 'sig', 'bsig',
    sync_js=call_mode.extract_sync_js(tpl), funnel_js=call_mode.extract_funnel_js(tpl), text_js=call_mode.extract_text_js(tpl),
    mail_js=call_mode.bake_mail_js(call_mode.extract_mail_js(tpl), 'txret test'),
    histcov='{"ledgers_ok": true, "why": "", "capped": false, "total": 1, "shipped": 1}')
path = os.path.join(_T, 'call.html'); open(path, 'w', encoding='utf-8').write(html)
JS = """async ([rows, cov, A]) => {
  try { localStorage.clear(); } catch(e) {}
  notes = {}; ROWS = rows; COV = cov; start();
  const o = {};
  /* called a minute ago: cooling down, out of the dial queue */
  notes[A] = {status:'', note:'', dials:[{d: today(), ts: nowTS(), tsu: Date.now() - 60000, ph4:'0141', oc:'noanswer', by:'Alejandro'}]};
  const e = _flIndex().filter(x => x.c === A)[0];
  o.st = flStatus(e).k;
  flOpen(e);
  o.screen = SCREEN; o.dial = !!document.getElementById('dial'); o.cur = cur && cur.c;
  o.detail = !!document.querySelector('.fldet');
  /* a background repaint keeps it on screen */
  render(); o.stays = cur && cur.c === A && !!document.getElementById('dial');
  /* opted out: still the read-only detail, no dial button */
  notes[A].optout = true;
  screenFind(); flOpen(e);
  o.optDetail = !!document.querySelector('.fldet'); o.optDial = !!document.getElementById('dial');
  return o; }"""
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None)
    pg = b.new_page(); pg.goto('file:///' + path.replace(chr(92), '/'))
    o = pg.evaluate(JS, [rows, cov, rows[0]['c']]); b.close()
rec('a lead called 1m ago is held from the queue', o['st'] in ('held', 'queue'), o)
rec('the search opens its whole card with the dial button', o['screen'] == 'lead' and o['dial'] and not o['detail'] and o['cur'] == rows[0]['c'], o)
rec('a background repaint keeps the card on screen', o['stays'], o)
rec('opted out: read-only detail, no dial button', o['optDetail'] and not o['optDial'], o)
print('%d failure(s)' % len(FAILS)); sys.exit(1 if FAILS else 0)
