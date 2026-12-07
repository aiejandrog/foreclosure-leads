"""Latency mechanisms of the call coach (12-07). No network: a local fake model server.

  1. KEEP-ALIVE: two lines in a row ride ONE connection to the model (no second TCP/TLS handshake).
  2. A kept connection the far end closed is retried once, fresh, at once, without using one of the two tries.
  3. Error codes mean the same as on the urllib path: http402 (no retry), timeout, conn.
  4. Faked urlopen (how the other suites fake the model) or COACH_AI_KEEPALIVE=0 -> the urllib path, untouched.
  5. WARM: ai_warm/_Pool.warm sends one tiny GET with NO key, and the next line reuses that connection.
  6. PAGE: Deepgram speech_final on a finished sentence shortens the pause; any later word restores it.
Run: python _coachlatencytest.py
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ['VENICE_API_KEY'] = 'test-not-a-real-key'
os.environ['DEEPGRAM_API_KEY'] = 'test-not-a-real-key'
os.environ['COACH_PLAYBOOK'] = os.path.join(HERE, 'no-such-playbook-for-tests.md')
os.environ['COACH_AI_WARM_PATH'] = '/v1/models/traits'
sys.path.insert(0, HERE)
import call_coach_server as cs  # noqa: E402

bad = []


def chk(c, m, extra=None):
    print(('ok   ' if c else 'FAIL ') + m + ('' if c or extra is None else '  | %s' % (extra,)))
    if not c:
        bad.append(m)


SEEN = {'peers': [], 'paths': [], 'auth': [], 'mode': 'ok', 'close_next': False}
REPLY = "HEARD: we got it handled\nTYPE: objection\nSTEP: solution\nSAY: Good, what part of that plan is in writing?"


class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def _out(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        if SEEN['close_next']:
            self.send_header('Connection', 'close')
            SEEN['close_next'] = False
            self.close_connection = True
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        SEEN['peers'].append(self.client_address[1])
        SEEN['paths'].append(('GET', self.path))
        SEEN['auth'].append(self.headers.get('Authorization'))
        self._out(200, {'data': {}})

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        self.rfile.read(n)
        SEEN['peers'].append(self.client_address[1])
        SEEN['paths'].append(('POST', self.path))
        SEEN['auth'].append(self.headers.get('Authorization'))
        if SEEN['mode'] == '402':
            return self._out(402, {'error': 'no credits'})
        if SEEN['mode'] == 'slow':
            time.sleep(1.5)
        self._out(200, {'choices': [{'message': {'content': REPLY}, 'finish_reason': 'stop'}],
                        'usage': {'prompt_tokens': 10, 'completion_tokens': 5}})


srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
srv.daemon_threads = True
srv.handle_error = lambda *a: None        # the closed-socket case aborts one write on purpose
threading.Thread(target=srv.serve_forever, daemon=True).start()
cs.AI_URL = 'http://127.0.0.1:%d/v1/chat/completions' % srv.server_address[1]


def post(budget=6.0):
    st = {'deadline': time.monotonic() + budget, 'tries': 0, 'err': ''}
    out = cs._ai_post({'model': 'x', 'messages': []}, 'test-not-a-real-key', st)
    return out, st


def reset():
    SEEN.update(peers=[], paths=[], auth=[], mode='ok', close_next=False)
    cs._POOL = None


# 1. keep-alive
reset()
o1, s1 = post()
o2, s2 = post()
p = cs._pool()
chk(o1 == REPLY and o2 == REPLY, 'both lines come back through the pooled path')
chk(p is not None and p.opened == 1, 'two lines, one connection opened (opened=%s)' % (p and p.opened))
chk(len(set(SEEN['peers'])) == 1 and len(SEEN['peers']) == 2, 'the server saw both requests on one client socket: %s' % SEEN['peers'])
chk(s1['tries'] == 1 and s2['tries'] == 1, 'one try each')
chk(SEEN['auth'] == ['Bearer test-not-a-real-key'] * 2, 'the key rides in the Authorization header of the POST only')

# 2. a kept connection the far end closed: silent fresh retry, still one try
reset()
post()
p = cs._pool()
c, _at = p.idle[0]
c.sock.close()                      # the far end went away while it sat idle (as Venice's edge does)
o, st = post()
chk(o == REPLY, 'a dead kept connection still gets the line')
chk(st['tries'] == 1 and st['err'] == '', 'and it did not use up a try: %s' % st)
SEEN['close_next'] = True
post()
chk(not cs._pool().idle, 'a reply marked Connection: close is not kept')

# 3. error codes
reset()
SEEN['mode'] = '402'
o, st = post()
chk(o == '' and st['err'] == 'http402' and st['tries'] == 1, 'HTTP 402 -> http402, no retry: %s' % st)
reset()
SEEN['mode'] = 'slow'
_t = cs.AI_TIMEOUT
cs.AI_TIMEOUT = 0.5
o, st = post(budget=1.2)
cs.AI_TIMEOUT = _t
chk(o == '' and st['err'] in ('timeout', 'budget'), 'a slow model is a timeout, inside the budget: %s' % st)
reset()
_u = cs.AI_URL
cs.AI_URL = 'http://127.0.0.1:9/v1/chat/completions'
o, st = post(budget=2.0)
cs.AI_KEEPALIVE = False
o0, st0 = post(budget=2.0)
cs.AI_KEEPALIVE = True
cs.AI_URL = _u
# Windows retries a refused connect for about two seconds, so both paths may call it a timeout: they must agree.
chk(o == '' and st['err'] in ('conn', 'timeout') and st['err'] == st0['err'],
    'nothing listening -> same code as the urllib path: %s vs %s' % (st['err'], st0['err']))

# 4. faked urlopen / switch off -> urllib path
reset()
with mock.patch.object(urllib.request, 'urlopen', lambda *a, **k: None):
    chk(cs._pool() is None, 'a replaced urlopen turns the pool off (the other suites fake the model that way)')
cs.AI_KEEPALIVE = False
chk(cs._pool() is None, 'COACH_AI_KEEPALIVE=0 turns the pool off')
o, st = post()
chk(o == REPLY, 'and the urllib path still works')
cs.AI_KEEPALIVE = True

# 5. warm
reset()
p = cs._pool()
chk(p.warm() is True, 'warm opens a connection')
chk(SEEN['paths'] == [('GET', '/v1/models/traits')] and SEEN['auth'] == [None], 'warm sends one GET with no key: %s %s' % (SEEN['paths'], SEEN['auth']))
chk(p.warm() is False, 'a second warm with a fresh idle connection does nothing')
post()
chk(p.opened == 1 and len(set(SEEN['peers'])) == 1, 'the next line reuses the warmed connection (opened=%s)' % p.opened)
q = cs._Pool('https://api.example.test/api/v1/chat/completions')
chk(q.warm_path == '/v1/models/traits', 'COACH_AI_WARM_PATH overrides the warm path')
os.environ.pop('COACH_AI_WARM_PATH')
q = cs._Pool('https://api.venice.ai/api/v1/chat/completions')
chk(q.warm_path == '/api/v1/models/traits', 'Venice warm path is the public traits list: %s' % q.warm_path)
chk(cs._Pool('http://127.0.0.1:1/other').warm_path == '', 'an unknown API gets no warm request')
chk(cs._Pool('http://127.0.0.1:1/other').warm() is False, 'and warm() is then a no-op')
src = open(os.path.join(HERE, 'call_coach_server.py'), encoding='utf-8').read()
chk('ai_warm()' in src.split('def new_session')[0] or src.count('ai_warm()') >= 2, 'ai_warm is called at server start and session start')

# 6. page
html = open(os.path.join(HERE, 'call_coach_live.html'), encoding='utf-8').read()
chk('aiEndMark(j, txt, true);' in html and 'aiEndMark(j, txt, ch===1);' in html, 'both Deepgram paths mark the end of a turn')
chk('var _pz=aiPause();' in html, 'aiCheck uses aiPause()')
node = shutil.which('node')
if node:
    a = html.index('var AI_PAUSE_END')
    b = html.index('function aiPause')
    b = html.index('\n', b)
    js = ('var AI_PAUSE=800; var T=1000; function now(){return T;} var S={ai:{},fc:{lastWord:0}};\n' + html[a:b] + '\n'
          'var r=[];\n'
          'S.fc.lastWord=1000; r.push(aiPause());\n'                                       # no mark: 800
          'aiEndMark({speech_final:true},"I already talked to the bank.",true); r.push(aiPause());\n'   # 400
          'T=1200; S.fc.lastWord=1200; r.push(aiPause());\n'                               # a later word: 800
          'aiEndMark({speech_final:true},"and the thing is",true); r.push(aiPause());\n'   # no full stop: 800
          'aiEndMark({speech_final:false},"Is this a scam?",true); r.push(aiPause());\n'   # not speech_final: 800
          'aiEndMark({speech_final:true},"Is this a scam?",false); r.push(aiPause());\n'   # the caller channel: 800
          'aiEndMark({speech_final:true},"Is this a scam?",true); r.push(aiPause());\n'    # 400
          'console.log(JSON.stringify(r));\n')
    out = subprocess.run([node, '-e', js], capture_output=True, text=True, timeout=20)
    got = out.stdout.strip()
    chk(got == '[800,400,800,800,800,800,400]', 'aiPause: 400 only right after a speech_final sentence end: %s %s' % (got, out.stderr[-200:]))
else:
    print('skip node not installed: page logic checked statically only')

print('\n%d failed' % len(bad) if bad else '\nALL PASS')
sys.exit(1 if bad else 0)
