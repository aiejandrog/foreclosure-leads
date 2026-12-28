"""Call Mode 2026-12-09: a Whitepages number refused as do-not-call stays on the card with the reason.
(old header: undoes the open and brings back the Text button.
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
JS = r"""async ([rows, cov, A]) => {
  try { localStorage.clear(); } catch(e) {}
  notes = {}; ROWS = rows; COV = cov; start();
  DNCALL = ['7145550199'];
  const o = {};
  _openCase(A);
  const page = 'OWNERS & RESIDENTS\nTest Owner, age 55\nOWNER\nCell Phone\n(714) 555-0199\nLandline\n(305) 555-0177\nEmail Address\nowner.test@mailtest.net\n';
  o.raw = JSON.stringify(wpParse(page, "x", A)); const items = _wpCaptureItems(cur, page); if(!items) return o;
  o.parsed = (items||[]).map(x => x.v);
  let msg = ''; const _t = toast; toast = function(m){ msg = m; };
  WPC = {c: A, items: items, back: null, from: 'card', txt: page};
  wpcSave(A);
  toast = _t;
  o.msg = msg;
  o.wpdn = (notes[A].wpdn||[]).map(e => e.n);
  o.dialable = cur.p.map(x => String(x).replace(/\D/g,''));
  screenLead();
  const row = document.querySelector('.wpdnrow');
  o.row = row ? row.textContent : '';
  o.hdr = (document.querySelector('.numlist .ltag')||{}).textContent || '';
  return o; }"""
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None)
    pg = b.new_page(); pg.goto('file:///' + path.replace(chr(92), '/'))
    o = pg.evaluate(JS, [rows, cov, rows[0]['c']]); b.close()
rec('parser reads both numbers', '7145550199' in o['parsed'] and '3055550177' in o['parsed'], o)
rec('toast names the refused number and why', '(714) 555-0199' in o['msg'] and 'do-not-call' in o['msg'], o)
rec('refused number kept on the lead', o['wpdn'] == ['7145550199'], o)
rec('refused number is never dialable', '7145550199' not in o['dialable'], o)
rec('the owner landline was saved', '3055550177' in o['dialable'], o)
rec('card lists it struck through with the reason', '(714) 555-0199' in o['row'] and 'do-not-call' in o['row'], o)
rec('header counts it', 'refused' in o['hdr'], o)
print('%d failure(s)' % len(FAILS)); sys.exit(1 if FAILS else 0)
