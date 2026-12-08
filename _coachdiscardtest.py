"""Coach 2026-12-08: Discard & start over moves the recording out of call_sessions, never anything else."""
import os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import call_coach_server as cs
F = []
def rec(n, ok, x=''):
    print(('ok   ' if ok else 'FAIL ') + n + ((' | ' + str(x)) if x and not ok else '')); ok or F.append(n)
T = tempfile.mkdtemp(prefix='discard_'); cs.SESSIONS = os.path.join(T, 'call_sessions'); os.makedirs(cs.SESSIONS)
sid = cs.new_session({'case': '2026-000941-CA-01', 'consent_ack': True})
cs.append_audio(sid, b'x' * 10)
keep = cs.new_session({'case': 'other'})
dest = cs.discard_session(sid)
rec('discarded session leaves call_sessions', not os.path.exists(os.path.join(cs.SESSIONS, sid)))
rec('it lands in call_sessions_discarded with its audio', dest and os.path.isfile(os.path.join(T, 'call_sessions_discarded', sid, 'audio.webm')), dest)
rec('the other session is untouched', os.path.isdir(os.path.join(cs.SESSIONS, keep)))
for bad in ['.', '..', '', '../call_sessions', keep + '/..', 'call_sessions']:
    rec('refuses sid %r' % bad, cs.discard_session(bad) is None)
rec('call_sessions itself still there', os.path.isdir(cs.SESSIONS))
rec('unknown sid -> None', cs.discard_session('2026-01-01_000000_nope') is None)
H = open(os.path.join(HERE, 'call_coach_live.html'), encoding='utf-8').read()
rec('top bar button', 'onclick="Coach.discardCall()">Discard &amp; start over (X)' in H)
rec('outcome box button', 'Discard this recording &amp; start a new one' in H)
rec('exported', 'discardCall:discardCall' in H)
rec('asks first', "confirm('Discard this recording?" in H)
S = open(os.path.join(HERE, 'call_coach_server.py'), encoding='utf-8').read()
i = S.find('if verb == "discard":'); rec('route is same-origin only', i > 0 and 'same-origin only' in S[i:i + 700])
print('%d failure(s)' % len(F)); sys.exit(1 if F else 0)
