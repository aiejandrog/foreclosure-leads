"""Reply inbox: replies whose lead left the board are shown, sealed text merged on unlock (2026-11-28).
Runs against the real gated build in docs/ (no network beyond localhost). Counts only are printed."""
import functools
import http.server
import os
import socketserver
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import paths as P  # noqa: E402

FAIL = []


def check(name, cond, extra=''):
    print(('  ok   ' if cond else '  FAIL ') + name + (('  | %s' % extra) if extra and not cond else ''))
    if not cond:
        FAIL.append(name)


page = open(os.path.join(HERE, 'docs', 'index.html'), encoding='utf-8').read()
check('the published page carries no raw __REPLIES_OFF__ token', '__REPLIES_OFF__' not in page)
check('no reply excerpt key ships in the clear on the locked page', '"excerpt"' not in page)

try:
    from playwright.sync_api import sync_playwright
except Exception as e:
    print('SKIP browser half (%s)' % e)
    sync_playwright = None

if sync_playwright and P.live_code():
    class Q(socketserver.TCPServer):
        allow_reuse_address = True
    srv = Q(('127.0.0.1', 8897), functools.partial(http.server.SimpleHTTPRequestHandler,
                                                   directory=os.path.join(HERE, 'docs')))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    errs = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.goto('http://127.0.0.1:8897/index.html', wait_until='domcontentloaded')
        locked = pg.evaluate("() => (typeof REPLIES_OFF !== 'undefined') ? REPLIES_OFF.map(o => !!o.excerpt) : null")
        check('locked page: off-board list exists without its text', isinstance(locked, list) and not any(locked), locked)
        pg.wait_for_selector('#gatepw', timeout=12000)
        pg.fill('#gatepw', P.live_code())
        pg.click('#gatego')
        pg.wait_for_function("() => getComputedStyle(document.getElementById('gate')).display === 'none'", timeout=15000)
        o = pg.evaluate("""() => {
          const off = REPLIES_OFF || [];
          const html = genReplyInbox();
          return {n: off.length, withText: off.filter(x => x.excerpt || x.subject).length,
                  anyAt: off.some(x => /@/.test(JSON.stringify(x))),
                  heading: html.indexOf('lead no longer on the board') >= 0,
                  cards: (html.match(/class="rbcard/g) || []).length,
                  onBoard: _replyList().length};
        }""")
        b.close()
    srv.shutdown()
    print('  counts:', {k: o[k] for k in ('n', 'withText', 'cards', 'onBoard')})
    check('unlocked: off-board replies present', o['n'] > 0, o)
    check('unlocked: their sealed text was merged in', o['withText'] > 0, o)
    check('no email address anywhere in an off-board entry', not o['anyAt'], o)
    check('Reply inbox shows the "no longer on the board" section', o['heading'], o)
    check('Reply inbox renders a card for every reply (on board + off board)', o['cards'] == o['n'] + o['onBoard'], o)
    check('no page error', not errs, errs[:2])

print('\n%s' % ('all passed' if not FAIL else '%d FAILED' % len(FAIL)))
sys.exit(1 if FAIL else 0)
