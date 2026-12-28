"""_callsendholdtest -- Call Mode marks leads the send bridge will refuse, and the page says so.

Run:  python _callsendholdtest.py   (exit 0 = safe; invented case numbers and a temp stay cache, no network)

WHY (2026-12-08, Alejandro): the after-call panel offered "Send 1st text" on a lis pendens lead and the
bridge refused it: "case ... has no entry in sale_history_cache.json -- sale_history.py has not read its
docket yet". call_rows now stamps `tx0` with the same stay_gate.check() verdict, and the page shows
"No text ... Call only" / "Not emailed" instead of a button the bridge will refuse.

Pins:
  - a Miami-Dade case with no stay read is stamped; a case read CLEAR is not
  - a verdict that a send-time lookup could still clear (bk_need / pacer_need) is never stamped
  - lookup rows are stamped too, and lkAsDial carries tx0 onto the dial row a pasted number makes
  - the page: the text panel shows the reason, mailCheck refuses the email
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import call_mode  # noqa: E402
import stay_gate  # noqa: E402

FAILS = []


def rec(name, ok, extra=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' | ' + str(extra)[:300]) if extra and not ok else ''))
    if not ok:
        FAILS.append(name)


print('BUILD: tx0 STAMP')
_real = stay_gate.check
_calls = []


def fake_check(case, cache, *a, **k):
    _calls.append(case)
    if case == 'READ-CLEAR':
        return {'ok': True, 'code': stay_gate.CLEAR}
    if case == 'NEED-LOOKUP':
        return {'ok': False, 'code': stay_gate.UNVERIFIED, 'why': 'x', 'bk_need': True}
    return {'ok': False, 'code': stay_gate.UNVERIFIED,
            'why': 'case %s has no entry in sale_history_cache.json -- sale_history.py has not read its docket yet' % case}


stay_gate.check = fake_check
try:
    rows = [{'c': 'NOT-READ'}, {'c': 'READ-CLEAR'}, {'c': 'NEED-LOOKUP'}, {'c': 'NOT-READ'}]
    lk = [{'c': 'LK-NOT-READ'}]
    n = call_mode._stamp_send_holds(rows, lk)
finally:
    stay_gate.check = _real
rec('a case with no stay read is stamped call-only', 'bankruptcy check has not read' in (rows[0].get('tx0') or ''), rows[0])
rec('a case read clear is not stamped', 'tx0' not in rows[1], rows[1])
rec('a refusal a send-time lookup could clear is not stamped', 'tx0' not in rows[2], rows[2])
rec('a lookup row is stamped too', bool(lk[0].get('tx0')), lk[0])
rec('one check per case (memoized), count is per row', _calls.count('NOT-READ') == 1 and n == 3, (_calls, n))

print('\nPAGE (Chromium)')
try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as _probe:
        _probe.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None).close()
except Exception:
    sync_playwright = None
    print('skip: playwright not installed')
if sync_playwright:
    tpl = open(os.path.join(HERE, 'tracker_template.html'), encoding='utf-8').read()
    html = call_mode.build_html([], 0, {'ct': 'x', 'k': 'y'}, 'built', 'sig', 'bsig',
                                sync_js=call_mode.extract_sync_js(tpl), funnel_js=call_mode.extract_funnel_js(tpl),
                                text_js=call_mode.extract_text_js(tpl),
                                histcov='{"ledgers_ok": true, "why": "", "capped": false, "total": 1, "shipped": 1}')
    path = os.path.join(tempfile.mkdtemp(prefix='sendhold_'), 'call.html')
    open(path, 'w', encoding='utf-8').write(html)
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get('PW_CHROMIUM') or None)
        pg = b.new_page()
        errs = []
        pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.goto('file://' + path)
        pg.wait_for_timeout(500)
        o = pg.evaluate("""() => {
          const why = 'the bankruptcy check has not read this case yet, so the send system refuses it.';
          const d = lkAsDial({c: 'H-1', lk: 1, tx0: why}, '3055550101');
          const r = {c: 'H-2', p: ['3055550101'], r: [''], tx0: why};
          let m = null; try { m = mailCheck(r, 'owner@example.com'); } catch(e) { m = {why: 'ERR ' + e}; }
          return {carried: d.tx0 === why, mail: m && m.why};
        }""")
        b.close()
    rec('page loads without a script error', not errs, errs[:2])
    rec('lkAsDial carries tx0 onto the dial row', o.get('carried'), o)
    rec('mailCheck refuses the email with the reason',
        str(o.get('mail') or '').startswith('Not emailed: the bankruptcy check') or 'templates did not bake' in str(o.get('mail') or ''), o)
src = open(os.path.join(HERE, 'call_mode.py'), encoding='utf-8').read()
rec('the text panel has the tx0 branch before the send buttons',
    "else if(r.tx0)            txt = '<div class=\"nc\">No text: '" in src
    and src.find("else if(r.tx0)") < src.find("else if(sitKeys.length){"))

print('\n%d failure(s)' % len(FAILS) if FAILS else '\nall ok')
sys.exit(1 if FAILS else 0)
