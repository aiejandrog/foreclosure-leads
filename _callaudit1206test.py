"""_callaudit1206test -- Call Mode audit 2026-12-06: Find a number save paths and two dead regexes.

Run:  python _callaudit1206test.py   (exit 0 = safe; invented leads, 555-01xx numbers, *.invented.test
      emails, no network)

Pins:
  - call_mode.py carries no BACKSPACE byte (three were written where \\b was meant):
      * _flWords strips ordinals again, so "157" is a whole-word hit on "157th" in Find a lead
      * an owner's mailing address spelled ", FLORIDA" / ", FL" with no ZIP still gets its
        Whitepages link
  - Paste & call with one person's block ("Name / number / Landline") saves an OWNER number
    (n.phone + wpm) and opens the card on it, keeping the Whitepages name; it is not a page capture
    that files the number as Not sure
  - a single number under a relatives heading is still a capture (relative, call only)
  - a capture that saved only relative / Not sure emails leaves the lead on Find a number, focused
  - a Has equity lead from the other seat's half that becomes a dial row through lkSave or the
    capture is stamped onto THIS seat (same as promoteLookups), so it stays openable here
  - the lead card's paste box reads the one number out of a copied Whitepages block (it refused any
    text with more than ten digits); two numbers ask for one
  - "Who texted me?" offers no Call back / Text for a number saved on a coverage lead the build holds
    (client, opted out, stay): the probe it gated on did not carry those flags
"""
import datetime as _dt
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_T = tempfile.mkdtemp(prefix='audit1206_')
os.environ['DEALFLOW_BK_CACHE'] = os.path.join(_T, 'no_bk_cache.json')
import call_mode  # noqa: E402

FAILS = []


def rec(name, ok, extra=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' | ' + str(extra)[:500]) if extra and not ok else ''))
    if not ok:
        FAILS.append(name)


raw = open(os.path.join(HERE, 'call_mode.py'), 'rb').read()
rec('call_mode.py has no BACKSPACE byte (a \\b written as a control character)', b'\x08' not in raw, raw.count(b'\x08'))

_AUC = (_dt.date.today() + _dt.timedelta(days=29)).strftime('%m/%d/%Y')


def lead(case, **kw):
    d = {'case': case, 'county': 'MIAMI-DADE', 'st': 'FC', 'auction': _AUC, 'days': 29,
         'tier': 'B', 'score': 50, 'value': 400000, 'owners': 'TEST OWNER ' + case,
         'oname': 'Test Owner', 'addr': '100 NW 1 ST, MIAMI, FL 33101', 'pkey': 'C' + case}
    d.update(kw)
    return d


SLIM = [lead('2026-000951-CA-0%d' % i) for i in range(6)]
sink = []
rows, _ = call_mode.call_rows(SLIM, None, None, lookup=sink)
cov, _ = call_mode.coverage_rows(SLIM, [r['c'] for r in rows])
call_mode.mark_lookup(cov, sink, {r['pk']: r['sb'] for r in rows})
lk = [c for c in cov if c.get('lk')]
rec('setup: six leads on Find a number', len(lk) == 6, len(lk))

try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as _p:
        _p.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None).close()
except Exception as e:
    print('SKIP browser half (%s)' % str(e).splitlines()[0][:200])
    sys.exit(1 if FAILS else 0)

tpl = open(os.path.join(HERE, 'tracker_template.html'), encoding='utf-8').read()
html = call_mode.build_html([], 0, {'ct': 'x', 'k': 'y'}, 'built', 'sig', 'bsig',
                            sync_js=call_mode.extract_sync_js(tpl), funnel_js=call_mode.extract_funnel_js(tpl),
                            text_js=call_mode.extract_text_js(tpl),
                            mail_js=call_mode.bake_mail_js(call_mode.extract_mail_js(tpl), 'test'),
                            histcov='{"ledgers_ok": true, "why": "", "capped": false, "total": 6, "shipped": 6}')
path = os.path.join(_T, 'call.html')
open(path, 'w', encoding='utf-8').write(html)
C = [c['c'] for c in lk]

SETUP = """([cov, seat]) => {
  try { localStorage.clear(); if (seat) localStorage.setItem('fcSeat', JSON.stringify({n: 2, i: 0, w: 'A'})); } catch(e) {}
  notes = {}; ROWS = []; COV = cov; LKDONE = {}; WPC = null;
  start();
  BLANE = '__lk'; SCREEN = 'lead'; render();
  return lkRows().map(r => r.c); }"""

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None)
    pg = b.new_page(viewport={'width': 390, 'height': 800})
    errs = []
    pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto('file://' + path)
    pg.wait_for_timeout(400)

    # 1. the two regexes the backspace bytes had killed
    rx = pg.evaluate("""() => {
      const o = {};
      o.words = _flWords('NW 44th AVE, Lauderhill');
      const mk = (mw) => (fileLinks({a: '100 NW 1 ST, MIAMI, FL 33101', o: 'X Y', ct: 'MI', fo: '', mw: mw})
                          .filter(x => x[0] === "Whitepages owner's mailing addr")[0] || [null, null])[1];
      o.mwFlorida = mk('55 NE 3 ST, ORLANDO, FLORIDA');
      o.mwFl = mk('55 NE 3 ST, ORLANDO, FL');
      o.mwZip = mk('55 NE 3 ST, ORLANDO, FL 32801');
      o.mwOut = mk('55 MAIN ST, ATLANTA, GA');
      o.mwFlNoComma = mk('55 MAIN ST, FLINT, MI');
      return o; }""")
    rec('_flWords drops the ordinal ending ("44th" == "44")', rx['words'] == ' nw 44 ave lauderhill ', rx)
    rec("mailing address ending ', FLORIDA' (no ZIP) gets the owner's mailing Whitepages link", bool(rx['mwFlorida']), rx)
    rec("mailing address ending ', FL' (no ZIP) gets it too", bool(rx['mwFl']), rx)
    rec('...the ZIP form still does', bool(rx['mwZip']), rx)
    rec('...an out-of-state one does not (Florida only)', rx['mwOut'] is None and rx['mwFlNoComma'] is None, rx)

    pg.evaluate(SETUP, [lk, False])
    srch = pg.evaluate("""() => {
      COV.push({c: '2025-000777-CA-01', o: 'ALPHA, ANN', a: '8123 SW 157th AVE, MIAMI, FL 33193', d: 30, ct: 'MI'});
      COV.push({c: '2025-000778-CA-01', o: 'BETA, BO', a: '1575 NW 2nd ST, MIAMI, FL 33125', d: 5, ct: 'MI'});
      const r = flSearch('sw 157').map(e => e.c), r2 = flSearch('157').map(e => e.c);
      COV.splice(COV.length - 2, 2);
      return {sw: r, bare: r2}; }""")
    rec('Find a lead: "157" ranks the 157th street (whole word) above a sooner 1575 house number',
        srch['bare'][:1] == ['2025-000777-CA-01'], srch)

    # 2. Paste & call: one person's block is an owner number, not a Not sure capture
    pg.evaluate(SETUP, [lk, False])
    r2 = pg.evaluate("""async (c) => {
      BLANE = '__lk'; SCREEN = 'lead'; render();
      Object.defineProperty(navigator, 'clipboard', {configurable: true,
        value: {readText: () => Promise.resolve('Mary Test\\n(786) 555-0182\\nLandline')}});
      document.querySelector('button.lkclip[data-c="' + c + '"]').click();
      await new Promise(r => setTimeout(r, 200));
      const n = notes[c] || {}, row = ROWS.filter(x => x.c === c)[0];
      return {phone: n.phone || '', wpm: n.wpm || [], wpr: (n.wpr || []).map(e => e.n), cur: cur && cur.c,
              num: row ? row.p[phIdx] : null, name: row ? wpContactName(row, (row.p || []).indexOf('7865550182')) : ''}; }""", C[1])
    rec('Paste & call "Name / number / Landline" saves the OWNER number (n.phone)', r2['phone'] == '7865550182', r2)
    rec('...in notes.wpm, not as Not sure in notes.wpr', r2['wpm'] == ['7865550182'] and r2['wpr'] == [], r2)
    rec('...opens that lead on that number', r2['cur'] == C[1] and r2['num'] == '7865550182', r2)
    rec('...and keeps the Whitepages name on the number', r2['name'] == 'Mary Test', r2)

    # 3. one number under a relatives heading is still a relative capture
    pg.evaluate(SETUP, [lk, False])
    r3 = pg.evaluate("""(c) => {
      BLANE = '__lk'; SCREEN = 'lead'; render();
      lkSave(c, 'Possible Relatives\\nJane Roe\\n(305) 555-0185\\nLandline');
      const n = notes[c] || {};
      return {phone: n.phone || '', wpm: n.wpm || [], wpr: (n.wpr || []).map(e => e.n + ':' + e.k)}; }""", C[2])
    rec('a single number under a relatives heading is saved as a relative, not an owner number',
        r3['phone'] == '' and r3['wpm'] == [] and r3['wpr'] == ['3055550185:r'], r3)

    # 4. relative-email-only capture: the card stays on Find a number
    pg.evaluate(SETUP, [lk, False])
    r4 = pg.evaluate("""(c) => {
      BLANE = '__lk'; SCREEN = 'lead'; render();
      WPC = {c: c, items: [{t: 'e', v: 'kin@roe.invented.test', k: 'r', nm: 'Jane Roe'}], back: null, from: 'lk', txt: ''};
      const res = wpcSave(c);
      return {rel: res && res.rel, onList: lkRows().some(r => r.c === c), blane: BLANE, focus: LKFOCUS,
              card: !!document.querySelector('.lkcard[data-lkc="' + c + '"]'),
              wpre: ((notes[c] || {}).wpre || []).map(e => e.e)}; }""", C[3])
    rec('a relative email is logged (notes.wpre)', r4['rel'] == 1 and r4['wpre'] == ['kin@roe.invented.test'], r4)
    rec('...and the lead stays on Find a number, its card on screen and focused',
        r4['onList'] and r4['blane'] == '__lk' and r4['focus'] == C[3] and r4['card'], r4)

    # 5. Has equity lead from the other seat's half: the dial row is stamped onto this seat
    eq = {'st': 'priced', 'f': 1, 'q': 1, 'n': 80000}
    seat_cov = [dict(x, sb=(1 if x['c'] in (C[4], C[5]) else 0), eqc=eq) if x['c'] in (C[4], C[5]) else dict(x, sb=0) for x in lk]
    listed = pg.evaluate(SETUP, [seat_cov, True])
    rec('setup: the other seat\'s Has equity leads are on this phone\'s Find a number', C[4] in listed and C[5] in listed, listed)
    r5 = pg.evaluate("""(c) => {
      BLANE = '__lk'; SCREEN = 'lead'; render();
      lkSave(c, '3055550186');
      const row = ROWS.filter(x => x.c === c)[0];
      const o = {sb: row ? row.sb : null, cur: cur && cur.c};
      _wpWorkRelease(c);                 /* the call is over: the 90-minute hold is gone */
      o.mineAfter = row ? _seatMine(row) : null;
      return o; }""", C[4])
    rec("lkSave on the other seat's Has equity lead: the dial row is on THIS seat", r5['sb'] == 0 and r5['cur'] == C[4], r5)
    rec('...and stays this phone\'s after the work hold ends', r5['mineAfter'] is True, r5)
    r6 = pg.evaluate("""(c) => {
      BLANE = '__lk'; SCREEN = 'lead'; render();
      WPC = {c: c, items: [{t: 'p', v: '3055550187', k: 'r', nm: 'Jane Roe'}], back: null, from: 'lk', txt: ''};
      wpcSave(c);
      const row = ROWS.filter(x => x.c === c)[0];
      return {sb: row ? row.sb : null, mine: row ? _seatMine(row) : null}; }""", C[5])
    rec("a relative-only capture on the other seat's Has equity lead lands on THIS seat (no work hold taken)",
        r6['sb'] == 0 and r6['mine'] is True, r6)

    # 6. the card's paste box reads a copied Whitepages block
    pc = pg.evaluate("""() => {
      const r = {c: 'PC-1', p: [], r: []};
      const v = (t) => { const x = pasteCheck(r, t); return {num: x.num || '', why: x.why || ''}; };
      return {block: v('Mary Test, Age 54\\n(786) 555-0183 Mobile\\nMiami FL 33101'),
              two: v('(305) 555-0183 Mobile  (954) 555-0184 Landline'),
              bare: v('3055550111'), plus1: v('1-305-555-0112'), none: v('Age 54 33172')}; }""")
    rec("card paste box: a Whitepages block with age and ZIP reads its one number", pc['block'] == {'num': '7865550183', 'why': ''}, pc)
    rec('...two numbers ask for one, nothing read', pc['two']['num'] == '' and 'numbers' in pc['two']['why'], pc)
    rec('...bare digits and a +1 form still read', pc['bare']['num'] == '3055550111' and pc['plus1']['num'] == '3055550112', pc)
    rec('...an age and a ZIP are not a number', pc['none']['num'] == '', pc)

    # 7. "Who texted me?" on a number saved on a coverage lead the build holds
    pg.evaluate(SETUP, [lk, False])
    wt = pg.evaluate("""() => {
      const o = {};
      const held = [{c: '2025-000781-CA-01', o: 'GAMMA, GIA', a: '9 NE 9 ST, MIAMI, FL 33132', d: 30, ct: 'MI', client: 1, n: '3055550161'},
                    {c: '2025-000782-CA-01', o: 'DELTA, DEV', a: '8 NE 8 ST, MIAMI, FL 33132', d: 30, ct: 'MI', oo: 1, n: '3055550162'},
                    {c: '2025-000783-CA-01', o: 'EPS, EVA', a: '7 NE 7 ST, MIAMI, FL 33132', d: 30, ct: 'MI', n: '3055550163'}];
      held.forEach(h => { COV.push(h); notes[h.c] = {phone: h.n}; });
      held.forEach(h => {
        screenLookup(h.n);
        const box = document.getElementById('lkout').innerHTML;
        o[h.c] = {tel: box.indexOf('tel:') >= 0, sms: box.indexOf('sms:') >= 0, found: box.indexOf(h.c) >= 0};
      });
      COV.splice(COV.length - 3, 3); SCREEN = 'lead';
      return o; }""")
    rec('Who texted me: a saved number on a CLIENT coverage lead offers no Call back / Text',
        wt['2025-000781-CA-01']['found'] and not wt['2025-000781-CA-01']['tel'] and not wt['2025-000781-CA-01']['sms'], wt)
    rec('...nor on an opted-out (oo) coverage lead',
        wt['2025-000782-CA-01']['found'] and not wt['2025-000782-CA-01']['tel'] and not wt['2025-000782-CA-01']['sms'], wt)
    rec('...a saved number on an unheld coverage lead still offers Call back',
        wt['2025-000783-CA-01']['found'] and wt['2025-000783-CA-01']['tel'], wt)

    rec('no script error', not errs, errs[:3])
    b.close()

print('\n%d failure(s)' % len(FAILS) if FAILS else '\nall passed')
sys.exit(1 if FAILS else 0)
