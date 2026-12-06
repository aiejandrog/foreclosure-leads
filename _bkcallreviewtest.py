"""_bkcallreviewtest -- Call Mode "Bankruptcy check" list, end to end (2026-12-06).

Run:  python _bkcallreviewtest.py   (exit 0 = safe; invented leads, 555-01xx numbers, no network)

Pins:
  A. build: a lead held as a POSSIBLE bankruptcy rides the encrypted payload (`bk`) with each open
     plausible case (number, court, filed, CourtListener link, resolver reason), and nowhere else:
     not a dial row, not on Find a number, no name or case number outside the ciphertext. Exact,
     clear and opted-out leads are not listed.
  B. page: the button shows the lead count; Not them / It's them save notes[c].bkrev[case] through
     saveNotes; It's them is permanent; Skip saves nothing; a lead with every case decided leaves the
     list. The send bridge merge unions bkrev by case and 'is' wins.
  C. engine: bk_review --from-notes writes bk_overrides.json only for still-plausible pairs, makes
     'is' an exact hold, ignores stale decisions (exact / closed / unknown case), is idempotent, and
     never touches an unreadable overrides file. The nightly run applies it too.
  D. a lead whose last plausible case was cleared appears in call_rows on the next build.
"""
import base64
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_T = tempfile.mkdtemp(prefix='bkcallrev_')
os.environ['DEALFLOW_DIR'] = _T
os.environ['DEALFLOW_BK_CACHE'] = os.path.join(_T, 'bk_lead_cache.json')
os.environ['DEALFLOW_BK_OVERRIDES'] = os.path.join(_T, 'bk_overrides.json')
os.environ['DEALFLOW_WORKER_NOTES'] = os.path.join(_T, 'worker_notes.json')
for _k in ('CALLMODE_EQ_FLOOR', 'DEALFLOW_BK_OVERRIDES_AUTO', 'DEALFLOW_CLERK_BK', 'COURTLISTENER_TOKEN'):
    os.environ.pop(_k, None)
import bk_lookup as BK   # noqa: E402
import bk_review as R    # noqa: E402
import call_mode         # noqa: E402

FAILS = []


def rec(name, ok, extra=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' | ' + str(extra)[:400]) if extra and not ok else ''))
    if not ok:
        FAILS.append(name)


AUC = (dt.date.today() + dt.timedelta(days=30)).strftime('%m/%d/%Y')
NOW = time.time()


def lead(case, n, phones=(), **kw):
    phones = list(phones)
    d = {'case': case, 'county': 'MIAMI-DADE', 'st': 'FC', 'auction': AUC, 'days': 30, 'tier': 'B',
         'score': 50, 'value': 400000, 'owners': 'BKTEST OWNER%d' % n, 'oname': 'Owner%d Bktest' % n,
         'addr': '%d NW 9 ST, MIAMI, FL 33101' % (200 + n), 'pkey': 'C' + case, 'phones': phones,
         'phdnc': [False] * len(phones), 'phsrc': ['st'] * len(phones), 'phtype': ['mobile'] * len(phones)}
    d.update(kw)
    return d


def ent(cases, **kw):
    e = {'searched': True, 'ok_check': True, 'err': '', 't': NOW, 'cases': cases}
    e.update(kw)
    v, why = BK.verdict_of(cases, True, True, '')
    e['verdict'], e['why'] = v, why
    return e


def case(no, court, match, open_=True, filed='2025-03-04'):
    return {'no': no, 'court': court, 'match': match, 'open': open_, 'filed': filed}


P = lead('2026-071001-CA-01', 1, ['3055550171'])      # possible: two out-of-state namesakes
X = lead('2026-071002-CA-01', 2, ['3055550172'])      # exact Florida match: hard hold, never listed
C = lead('2026-071003-CA-01', 3, ['3055550173'])      # clear: a normal dial row
O = lead('2026-071004-CA-01', 4, ['3055550174'])      # possible but opted out: left off the list
SLIM = [P, X, C, O]
CACHE = {
    P['case']: ent([case('26-30001', 'txsb', 'plausible'), case('25-40002', 'nysb', 'plausible', filed='2025-07-08')]),
    X['case']: ent([case('26-10003', 'flsb', 'exact')]),
    C['case']: ent([]),
    O['case']: ent([case('26-30004', 'gasb', 'plausible')]),
}
BK._dump(BK.cache_path(), CACHE)
BK._dump(BK.auto_overrides_path(), {'clears': [], 'held': [
    {'lead_id': P['case'], 'case_number': '26-30001', 'why': 'mail outside Florida / debtor address not fetched'}]})
BK._HOLD_MEMO = None
OPTOUTS = {O['case']: {'ts': '2026-12-01'}}


def fake_encrypt(plaintext, codes):
    return {'k': [], 'ct': base64.b64encode(plaintext.encode('utf-8')).decode('ascii')}


def payload_of(html):
    m = re.search(r'var ENC=(\{.*?\}), OUTCOMES=', html, re.S)
    return json.loads(base64.b64decode(json.loads(m.group(1))['ct']).decode('utf-8'))


# ---- A. build ------------------------------------------------------------------------------------
print('A. build')
_real_here = call_mode.HERE
_pg = tempfile.mkdtemp(prefix='bkcallrev_page_')
shutil.copyfile(os.path.join(_real_here, 'tracker_template.html'), os.path.join(_pg, 'tracker_template.html'))
html = ''
try:
    call_mode.HERE = _pg
    call_mode.make_callmode(SLIM, ['TESTCODE'], fake_encrypt, '2026-12-06T00:00', 'bsig', optouts=OPTOUTS)
    html = open(os.path.join(_pg, 'docs', 'call', 'index.html'), encoding='utf-8').read()
except Exception as e:
    rec('page builds with the bankruptcy list in it', False, repr(e))
finally:
    call_mode.HERE = _real_here
    shutil.rmtree(_pg, ignore_errors=True)
pay = payload_of(html) if html else {}
bk = pay.get('bk') or []
byc = {r['c']: r for r in bk}
rec('payload carries the possible-bankruptcy lead', list(byc) == [P['case']], list(byc))
pr = byc.get(P['case']) or {}
ks = {k['n']: k for k in pr.get('k') or []}
rec('...with each open plausible case', sorted(ks) == ['25-40002', '26-30001'], sorted(ks))
k1 = ks.get('26-30001') or {}
rec('...case row: court, filed date, CourtListener search link',
    k1.get('ct') == 'txsb' and k1.get('f') == '2025-03-04'
    and k1.get('u') == R.search_link('26-30001') and 'courtlistener.com' in k1.get('u', ''), k1)
rec('...the resolver reason it is still held', 'mail outside Florida' in (k1.get('w') or ''), k1)
rec('...owner and property for the card', bool(pr.get('on')) and (pr.get('a') or '').startswith('201 '), pr)
rec('exact (hard hold), clear and opted-out leads are not listed',
    X['case'] not in byc and C['case'] not in byc and O['case'] not in byc)
rec('the held lead is not a dial row', P['case'] not in {r['c'] for r in pay.get('r') or []})
cv = {r['c']: r for r in pay.get('b') or []}
rec('...and not on Find a number', P['case'] in cv and not cv[P['case']].get('lk'), cv.get(P['case']))
rec('setup: the clear lead dials', C['case'] in {r['c'] for r in pay.get('r') or []})
_enc = re.search(r'var ENC=(\{.*?\}), OUTCOMES=', html, re.S)
body = html.replace(_enc.group(1), '') if _enc else html
rec('nothing about the held lead outside the ciphertext (owner, case numbers, address)',
    bool(html) and 'BKTEST' not in body and '26-30001' not in body and '25-40002' not in body
    and '201 NW 9' not in body)
rec('no 10-digit number outside the ciphertext', not re.findall(r'(?<!\d)\d{10}(?!\d)', body))
src = open(os.path.join(HERE, 'call_mode.py'), encoding='utf-8').read()
rec('the build reads the list the engine accepts (bk_review.open_plausible)',
    'br.open_plausible(key, data.get(key), overrides)' in src)

# ---- B. page -------------------------------------------------------------------------------------
print('B. page')
import send_server  # noqa: E402
m1, _ = send_server._merge_note({'bkrev': {'26-1': {'d': 'not', 'ts': 'a'}}},
                                {'bkrev': {'26-1': {'d': 'is', 'ts': 'b'}, '26-2': {'d': 'not', 'ts': 'b'}}})
rec('bridge merge: union by case, It\'s them wins', m1.get('bkrev', {}).get('26-1', {}).get('d') == 'is'
    and m1['bkrev'].get('26-2', {}).get('d') == 'not', m1)
m2, _ = send_server._merge_note({'bkrev': {'26-1': {'d': 'is'}}}, {'bkrev': {'26-1': {'d': 'not'}, '26-3': 'bogus'}})
rec('bridge merge: a later Not them never undoes It\'s them; junk dropped',
    m2['bkrev'] == {'26-1': {'d': 'is'}}, m2)
try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as _p:
        _p.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None).close()
    _have_pw = True
except Exception as e:
    print('SKIP browser half (Chromium will not launch: %s)' % str(e).splitlines()[0][:200])
    _have_pw = False
if _have_pw and bk:
    tpl = open(os.path.join(HERE, 'tracker_template.html'), encoding='utf-8').read()
    page = call_mode.build_html([], 0, {'ct': 'x', 'k': 'y'}, 'built', 'sig', 'bsig',
                                sync_js=call_mode.extract_sync_js(tpl), funnel_js=call_mode.extract_funnel_js(tpl),
                                text_js=call_mode.extract_text_js(tpl),
                                mail_js=call_mode.bake_mail_js(call_mode.extract_mail_js(tpl), 'bkcallrev test'),
                                histcov='{"ledgers_ok": true, "why": "", "capped": false, "total": 4, "shipped": 4}')
    ppath = os.path.join(_T, 'call.html')
    open(ppath, 'w', encoding='utf-8').write(page)
    JS = """([rows, cov, bk, P]) => {
      try { localStorage.clear(); } catch(e) {}
      notes = {}; ROWS = rows; COV = cov; BKR = bk;
      start();
      const o = {};
      BLANE = null; SCREEN = 'lead'; render();
      const btn = document.querySelector('.lane button[data-bkr]');
      o.btn = btn ? btn.textContent : '';
      btn.click();
      o.blane = BLANE;
      o.cards = document.querySelectorAll('button.bkdec').length;
      o.link = !!document.querySelector('a[href*="courtlistener.com"]');
      o.why = document.body.textContent.indexOf('mail outside Florida') >= 0;
      document.querySelector('button.bkskip[data-n="26-30001"]').click();
      o.skipNotes = JSON.stringify(notes[P] || {});
      o.skipShown = document.querySelectorAll('button.bkdec').length;
      document.querySelector('button.bkdec[data-n="26-30001"][data-d="not"]').click();
      o.not = (notes[P].bkrev || {})['26-30001'];
      o.left = document.querySelectorAll('button.bkdec').length;
      o.btn2 = document.querySelector('.lane button[data-bkr]').textContent;
      document.querySelector('button.bkdec[data-n="25-40002"][data-d="is"]').click();
      o.is = (notes[P].bkrev || {})['25-40002'];
      bkrSave(P, '25-40002', 'not');
      o.isStays = notes[P].bkrev['25-40002'].d;
      o.rows = bkrRows().length;
      o.empty = document.body.textContent.indexOf('Nothing to check right now') >= 0;
      o.stored = (localStorage.getItem(LS) || '').indexOf('bkrev') >= 0;
      return o; }"""
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None)
        pg = b.new_page(viewport={'width': 390, 'height': 900})
        errs = []
        pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.goto('file://' + ppath)
        pg.wait_for_timeout(300)
        out = pg.evaluate(JS, [pay.get('r') or [], pay.get('b') or [], bk, P['case']])
        b.close()
    rec('page runs without a script error', not errs, errs)
    rec('Bankruptcy check button with the lead count', '⚖' in out['btn'] and out['btn'].strip().endswith('1'), out['btn'])
    rec('opens the list: two cases, two decision buttons each', out['blane'] == '__bk' and out['cards'] == 4, out)
    rec('CourtListener link and the held reason on the card', out['link'] and out['why'], out)
    rec('Skip saves nothing and keeps the case on the list', out['skipNotes'] == '{}' and out['skipShown'] == 4, out)
    rec('Not them saves notes[c].bkrev[case] = not, with time and caller',
        isinstance(out['not'], dict) and out['not'].get('d') == 'not' and out['not'].get('ts') and 'by' in out['not'], out['not'])
    rec('...that case leaves the card, the other stays', out['left'] == 2, out['left'])
    rec('It\'s them saves is', isinstance(out['is'], dict) and out['is'].get('d') == 'is', out['is'])
    rec('It\'s them is permanent (a later Not them is refused)', out['isStays'] == 'is', out['isStays'])
    rec('a lead with every case decided leaves the list', out['rows'] == 0 and out['empty'], out)
    rec('taps reach phone storage (saveNotes), the store the bridge sync pushes', out['stored'])
psrc = src
rec('taps go through saveNotes() and queueSync()', 'saveNotes(); try{ queueSync(); }catch(e){}\n  toast(d === \'is\'' in psrc)

# ---- C. engine -----------------------------------------------------------------------------------
print('C. engine')
os.environ['DEALFLOW_DIR'] = _E = tempfile.mkdtemp(prefix='bkcallrev_eng_')
os.environ['DEALFLOW_BK_CACHE'] = os.path.join(_E, 'bk_lead_cache.json')
os.environ['DEALFLOW_BK_OVERRIDES'] = OV = os.path.join(_E, 'bk_overrides.json')
os.environ['DEALFLOW_WORKER_NOTES'] = NF = os.path.join(_E, 'worker_notes.json')
Q, S, T, U, V = ('2026-072001-CA-01', '2026-072002-CA-01', '2026-072003-CA-01', '2026-072004-CA-01',
                 '2026-072005-CA-01')
ECACHE = {
    P['case']: ent([case('26-30001', 'txsb', 'plausible'), case('25-40002', 'nysb', 'plausible')]),
    Q: ent([case('26-50001', 'txsb', 'exact')]),                 # stale: now exact
    S: ent([case('26-50002', 'nysb', 'plausible')]),             # It's them
    T: ent([case('26-50003', 'casb', 'plausible', open_=False), case('26-50004', 'casb', 'plausible')]),
    U: ent([case('26-50005', 'azb', 'plausible')]),              # auto-cleared by the resolver, then It's them
    V: ent([case('26-50006', 'nvb', 'plausible')]),              # Not them and It's them on one pair
}
BK._dump(BK.cache_path(), ECACHE)
BK._dump(BK.auto_overrides_path(), {'clears': [{'lead_id': U, 'case_number': '26-50005', 'reason': 'domicile'}]})
NOTES = {'notes': {
    P['case']: {'bkrev': {'26-30001': {'d': 'not', 'ts': '2026-12-06 10:00', 'by': 'Tester'},
                          '25-40002': {'d': 'not', 'ts': '2026-12-06 10:01', 'by': 'Tester'}}},
    Q: {'bkrev': {'26-50001': {'d': 'not'}}},
    S: {'bkrev': {'26-50002': {'d': 'is'}}},
    T: {'bkrev': {'26-50003': {'d': 'not'}, '26-99999': {'d': 'not'}}},
    U: {'bkrev': {'26-50005': {'d': 'is'}}},
    V: {'bkrev': {'26-50006': {'d': 'not'}, '26 - 50006': {'d': 'is'}}},
    'NOT-A-CASE': {'bkrev': 'junk'},
}}
BK._dump(NF, NOTES)
r1 = R.apply_notes()
ov = BK._load(OV)[0] or {}
pairs = sorted((c['lead_id'], c['case_number']) for c in ov.get('clears') or [])
rec('Not them on still-plausible pairs lands in bk_overrides.json',
    pairs == [(P['case'], '25-40002'), (P['case'], '26-30001')], pairs)
rec('...marked as a Call Mode decision with who', all(c.get('src') == 'callmode' and c.get('by') == 'Tester'
                                                       for c in ov.get('clears') or []), ov)
ec = BK.load_cache()
rec('It\'s them makes the row exact: a hard hold (stay_active)',
    ec[S]['cases'][0]['match'] == 'exact' and ec[S]['verdict'] == 'active'
    and (BK.entry_opinion(S, ec[S], BK.load_overrides(), time.time()) or {}).get('code') == 'stay_active', ec[S])
rec('It\'s them beats a resolver auto-clear on the same pair',
    ec[U]['cases'][0]['match'] == 'exact'
    and (BK.entry_opinion(U, ec[U], BK.load_overrides(), time.time()) or {}).get('code') == 'stay_active', ec[U])
rec('It\'s them beats Not them on one pair (no override written, row exact)',
    ec[V]['cases'][0]['match'] == 'exact' and V not in {c['lead_id'] for c in ov.get('clears') or []}, ec[V])
rec('stale decisions ignored: now exact, closed, unknown case', ec[Q]['cases'][0]['match'] == 'exact'
    and Q not in {c['lead_id'] for c in ov.get('clears') or []} and T not in {c['lead_id'] for c in ov.get('clears') or []})
rec('counts', r1 == {'cleared': 2, 'upgraded': 3, 'already': 0, 'ignored': 3, 'error': ''}, r1)
r2 = R.apply_notes()
rec('a second run changes nothing (applied before)', r2['cleared'] == 0 and r2['upgraded'] == 0
    and r2['already'] == 5 and len((BK._load(OV)[0] or {}).get('clears') or []) == 2, r2)
rec('the cleared lead leaves the review list', R.open_plausible(P['case'], BK.load_cache()[P['case']], BK.load_overrides()) == [])
# unreadable overrides: never rewritten
NOTES['notes'][T]['bkrev']['26-50004'] = {'d': 'not'}
BK._dump(NF, NOTES)
open(OV, 'w', encoding='utf-8').write('{ "clears": [ torn')
r3 = R.apply_notes()
rec('an unreadable bk_overrides.json is left exactly as it is', open(OV, encoding='utf-8').read() == '{ "clears": [ torn'
    and r3['cleared'] == 0 and 'does not parse' in r3['error'], r3)
open(NF, 'w', encoding='utf-8').write('{ torn')
r4 = R.apply_notes()
rec('an unreadable worker_notes.json applies nothing', r4['cleared'] == 0 and r4['upgraded'] == 0 and r4['error'], r4)
# the nightly run applies the taps (no token: nothing searched, the review stage still runs)
os.remove(OV)
W = '2026-072006-CA-01'
c2 = BK.load_cache()
c2[W] = ent([case('26-50007', 'mdb', 'plausible')])
BK._dump(BK.cache_path(), c2)
BK._dump(NF, {'notes': {W: {'bkrev': {'26-50007': {'d': 'not', 'by': 'Tester'}}}}})
_here = tempfile.mkdtemp(prefix='bkcallrev_here_')
try:
    BK.run_nightly(here=_here, env={})
except Exception as e:
    rec('nightly run', False, repr(e))
ov5 = BK._load(OV)[0] or {}
rec('the nightly bk_lookup run applies Call Mode taps', [(c['lead_id'], c['case_number']) for c in ov5.get('clears') or []]
    == [(W, '26-50007')], ov5)

# the resolver says per pair why it could not clear one (the card's "Why it is held" line)
_rc = {'2026-073001-CA-01': ent([case('26-50008', 'txsb', 'plausible')])}
BK.resolve_possible(leads={'2026-073001-CA-01': {'owners_raw': [('BKTEST OWNER', 'last_first')], 'county': 'MIAMI-DADE'}},
                    cache=_rc, network=False)
rec('resolver writes a per-pair held reason to bk_overrides_auto.json, read by held_reasons()',
    R.held_reasons().get(('2026-073001-CA-01', '26-50008')) == 'no residence evidence / debtor address not fetched',
    R.held_reasons())

# ---- D. release ----------------------------------------------------------------------------------
print('D. release')
os.environ['DEALFLOW_DIR'] = _D = tempfile.mkdtemp(prefix='bkcallrev_rel_')
os.environ['DEALFLOW_BK_CACHE'] = os.path.join(_D, 'bk_lead_cache.json')
os.environ['DEALFLOW_BK_OVERRIDES'] = os.path.join(_D, 'bk_overrides.json')
os.environ['DEALFLOW_WORKER_NOTES'] = os.path.join(_D, 'worker_notes.json')
BK._dump(BK.cache_path(), {P['case']: ent([case('26-30001', 'txsb', 'plausible')]), C['case']: ent([])})
BK._HOLD_MEMO = None
rows0, _ = call_mode.call_rows([P, C], None, None, lookup=[])
rec('before: the possible-bankruptcy lead is held off call_rows', P['case'] not in {r['c'] for r in rows0}
    and C['case'] in {r['c'] for r in rows0}, sorted(r['c'] for r in rows0))
BK._dump(os.environ['DEALFLOW_WORKER_NOTES'], {'notes': {P['case']: {'bkrev': {'26-30001': {'d': 'not'}}}}})
rr = R.apply_notes()
BK._HOLD_MEMO = None
rows1, _ = call_mode.call_rows([P, C], None, None, lookup=[])
rec('after Not them on its last case: the lead is in call_rows', rr['cleared'] == 1 and P['case'] in {r['c'] for r in rows1},
    (rr, sorted(r['c'] for r in rows1)))
rec('...and off the Bankruptcy check list', call_mode.bk_review_rows([P, C]) == [])

for d in (_T, _E, _D):
    shutil.rmtree(d, ignore_errors=True)
print('\n%d failure(s)' % len(FAILS))
sys.exit(1 if FAILS else 0)
