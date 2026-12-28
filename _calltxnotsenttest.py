"""Call Mode 2026-12-09: "No, I did not send it" undoes the open and brings back the Text button.
(base: 2026-12-08 email mid-text returns to the after-call panel with "Did it actually send?" still up.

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
rec('after-call email returns to afterCall (still)', "screenMail(r, $('aem').getAttribute('data-em'), function(){ afterCall(r, o, nextC); })" in SRC)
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
  flClock = function(){ return {ok:true, txt:'noon'}; };
  textingHeld = function(){ return false; };
  textPreflight = function(){ return Promise.resolve({ok:true}); };
  let opens = 0; callTextLedger = function(r, d, confirmed){ if(!confirmed) opens++; };
  const o = {};
  _openCase(A); delete cur.tx0;
  const oc = OUTCOMES.find(x => x.k === 'noanswer');
  notes[A] = notes[A] || {status:'', note:''}; notes[A].textopen = '2026-11-01';
  afterCall(cur, oc, null);
  document.getElementById('tx').click();
  await new Promise(res => setTimeout(res, 60));
  o.opened = notes[A].textopen === today();
  o.panel1 = !!document.getElementById('txn');
  /* round trip through the email first, then No */
  afterCall(cur, oc, null);
  document.getElementById('txn').click();
  await new Promise(res => setTimeout(res, 40));
  o.screen = SCREEN;
  o.txBack = !!document.getElementById('tx');
  o.panelGone = !document.getElementById('txconf0');
  o.pend = _txPend;
  o.openRestored = notes[A].textopen;
  o.texts = ((notes[A].touches)||[]).filter(t => t.ch === 'text').length;
  o.txno = (notes[A].txno||[]).length;
  o.ph4 = (notes[A].txno||[{}])[0].ph4;
  o.opens = opens;
  /* the Text button works again: open + Yes logs one text */
  document.getElementById('tx').click();
  await new Promise(res => setTimeout(res, 60));
  window._tapShieldUntil = 0;
  document.getElementById('txy').click();
  await new Promise(res => setTimeout(res, 40));
  o.textsAfter = ((notes[A].touches)||[]).filter(t => t.ch === 'text').length;
  /* no earlier open stamp: No removes it entirely */
  delete notes[A].textopen; afterCall(cur, oc, null);
  document.getElementById('tx').click();
  await new Promise(res => setTimeout(res, 60));
  document.getElementById('txn').click();
  await new Promise(res => setTimeout(res, 40));
  o.openGone = !('textopen' in notes[A]);
  return o; }"""
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None)
    pg = b.new_page(); pg.goto('file:///' + path.replace(chr(92), '/'))
    o = pg.evaluate(JS, [rows, cov, rows[0]['c']]); b.close()
rec('open stamps the lead', o['opened'] and o['panel1'], o)
rec('No returns to the after-call screen with the Text button', o['screen'] == 'after' and o['txBack'] and o['panelGone'], o)
rec('No clears the pending question', o['pend'] is None, o)
rec('No puts the earlier open stamp back', o['openRestored'] == '2026-11-01', o)
rec('No logs no text touch', o['texts'] == 0, o)
rec('No keeps one not-sent row with the last 4', o['txno'] == 1 and o['ph4'] == '0141', o)
rec('Text works again after No', o['textsAfter'] == 1, o)
rec('No with no earlier stamp removes it', o['openGone'], o)
print('%d failure(s)' % len(FAILS)); sys.exit(1 if FAILS else 0)
