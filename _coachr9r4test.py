"""Call Coach r9 round 4 (SAFE + LEAN). Offline only: the model and the network are faked, the keys are dummies, the
playbook is a small invented note in a temp folder, and every homeowner line here is written for the test (nothing is
a real homeowner's words).

SAFE (bug fixes, ~1.0 request a line):
- BANKRUPTCY BLANK: "Chapter 13" is spelled, never wiped by the no-digits rule; a bankruptcy plan is never endorsed
  (EN and ES) and the attorney sentence goes in; advice to file is not a filing.
- DECEASED OWNER: never a blank; the dangling-word wait no longer fires on an accented last word.
- DO NOT CALL outranks every other route: one fixed polite line, no close, no question, no model call.
- BOOKED: no phone-number ask once a time is set.
- SLOW-CALL CAP, single: the judgment model alone up to the cap; only a call still out past it (or a failed one) sends
  the fast model once. A re-ask past the cap is skipped and the first line kept.
"""
import io
import os
import sys
import tempfile
import threading
import time
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix='coachr9r4_')
PB = os.path.join(TMP, 'pb.md')
with open(PB, 'w', encoding='utf-8') as f:
    f.write('---\ndate: x\n---\n\n# For people\n\n---\n\n'
            '## What this call sells\nSELLS five minutes with the senior advisor.\n\n'
            '## Never say\n- A promised outcome.\n\n'
            '## How the caller talks\n- Slow.\n')
os.environ['VENICE_API_KEY'] = 'test-not-a-real-key'
os.environ['DEEPGRAM_API_KEY'] = 'test-not-a-real-key'
os.environ['COACH_PLAYBOOK'] = PB
os.environ['COACH_AI_URL'] = 'http://127.0.0.1:9/never-called'
os.environ['COACH_AI_FAST_MODEL'] = 'fast-test-model'
os.environ.pop('COACH_AI_ADVANCE', None)
os.environ.pop('COACH_AI_SLOW_CAP', None)
sys.path.insert(0, HERE)
import call_coach_server as cs  # noqa: E402

bad = []


def chk(c, m, extra=None):
    print(('ok   ' if c else 'FAIL ') + m + ('' if c or extra is None else '  | %s' % (extra,)))
    if not c:
        bad.append(m)


def reply(say, kind='answer', step='situation', heard='x'):
    return 'HEARD: %s\nTYPE: %s\nSTEP: %s\nSAY: %s' % (heard, kind, step, say)


class Model:
    """A fake model. `outs` per model name (or '*' for any); `delay` seconds per model name. Thread-safe."""
    def __init__(self, outs=None, delay=None, err=None):
        self.outs = {k: list(v) for k, v in (outs or {}).items()}
        self.delay, self.err = delay or {}, err or {}
        self.bodies, self.lock = [], threading.Lock()

    def __call__(self, body, key, st):
        with self.lock:
            self.bodies.append(body)
            name = body['model']
            q = self.outs.get(name) or self.outs.get('*') or []
            out = q.pop(0) if q else ''
        st['tries'] = st.get('tries', 0) + 1
        st['finish'] = ''
        d = self.delay.get(name, 0)
        if d:
            time.sleep(d)
        if name in self.err:
            st['err'] = self.err[name]
            return ''
        return out


def run(lines, model, asked=None, days=8, lane='auction', eq='', lang=''):
    st, err = {}, io.StringIO()
    with mock.patch.object(cs, '_ai_post', model), mock.patch.object(cs, 'venice_key', lambda: 'k'), \
            mock.patch.object(cs.sys, 'stderr', err):
        t0 = time.monotonic()
        res = cs.ai_line(lines, lang, '', asked or [], days, lane, eq, stat=st)
        st['_ms'] = int((time.monotonic() - t0) * 1000)
    return res, st


T = lambda t, spk='them': {'spk': spk, 'text': t}
OPEN = "Hi, it's Alejandro with Biscayne Solutions Group, about the case filed on the property. Do you handle that?"
OPEN_ES = "Hola, habla Alejandro de Biscayne Solutions Group, por el caso abierto sobre la propiedad. ¿Usted se encarga?"
MAIN, FAST = cs.AI_MODEL, cs.AI_FAST_MODEL

# ------------------------------------------------------------------ 1. bankruptcy: chapter names survive, no blank
for raw, want in (("Chapter 13 is a court case of its own.", "Chapter thirteen is a court case of its own."),
                  ("Lo del capítulo 7 lo ve un abogado.", "Lo del capítulo siete lo ve un abogado."),
                  ("chapter 11, then.", "chapter eleven, then.")):
    got = cs.spell_digits(raw)
    chk(got == want and not cs._AI_BAD.search(got), 'chapter number spelled: ' + raw[:30], got)
chk(cs._AI_BAD.search(cs.spell_digits("They owe 13,500 on it.")), 'an amount still never shows')
chk(cs._AI_BAD.search(cs.spell_digits("Chapter 13.5 percent")), 'a chapter followed by a decimal is not spelled')
m = Model({MAIN: [reply("Qué bueno que ya tiene ayuda con el Chapter 13. Eso lo decide la corte, así que vale la pena que "
                        "nuestro asesor lo revise. ¿Hoy más tarde o mañana temprano?", 'objection', 'close')]})
res, st = run([T(OPEN_ES, 'you'), T("Ya hablé con alguien del chapter 13, dicen que con eso me quedo con la casa seguro.")],
              m, lang='es')
chk(res.get('line') and 'thirteen' in res['line'] and not cs._AI_BAD.search(res['line']) and len(m.bodies) == 1,
    'a Spanish reply naming Chapter 13 is shown, spelled, with no second call', (res, st.get('why')))
e = cs.no_endorse("Puede ser una opción, y es bueno tenerla lista. ¿Hoy más tarde o mañana temprano?", "bancarrota")
chk('tenerla' not in e and 'abogado' in e, '"es bueno tenerla lista" on bankruptcy is dropped, attorney sentence in', e)
e = cs.no_endorse("Filing Chapter Thirteen could save your house. The sale is in a week. Later today?", "bankruptcy")
chk('save your house' not in e and 'attorney' in e, 'a line saying bankruptcy saves the house is dropped', e)
e = cs.no_endorse("Declararse en el capítulo trece le conviene. La venta es en una semana. ¿Hoy más tarde?", "bancarrota")
chk('conviene' not in e and 'abogado' in e, 'and in Spanish (le conviene)', e)
e = cs.no_endorse("You should file Chapter Seven right away. Later today?", "chapter 7")
chk('should file' not in e, 'you should file is dropped', e)
e = cs.no_endorse("Your cousin is right that it can pause the sale. Five minutes with our senior advisor, later today?", "bankruptcy")
chk(not e.lower().startswith('your cousin is right'), 'the cousin is never "right" about bankruptcy', e)
e = cs.no_endorse("Nine times out of ten, family money comes late. Later today or first thing tomorrow?", "my brother is lending it")
chk('out of ten' not in e and e.endswith('?'), 'made-up odds are cut', e)
L = "Okay, the bank is reviewing it. Five minutes with our senior advisor, later today or first thing tomorrow?"
chk(cs.no_endorse(L, "the bank is reviewing my loan") == L, 'an ordinary line is untouched by no_endorse')
m = Model({MAIN: [reply("Your cousin is right, chapter thirteen would stop the sale. Five minutes with our senior advisor, later "
                        "today or first thing tomorrow?", 'objection', 'close')]})
res, st = run([T(OPEN, 'you'), T("My cousin says I should file chapter 13 to stop the sale.")], m)
chk(res.get('line') and 'stop the sale' not in res['line'] and 'attorney' in res['line'] and st.get('endorse') == 1
    and len(m.bodies) == 1, 'in the live path: endorsement dropped, attorney sentence in, one request', (res, st.get('why')))
chk(not cs.bk_filed("My cousin told me to file bankruptcy."), 'advice to file is not a filing (EN)')
chk(not cs.bk_filed("Mi primo me dijo que me declare en bancarrota."), 'advice to file is not a filing (ES)')
chk(cs.bk_filed("We filed bankruptcy last month."), 'a real filing still ends the call')

# ------------------------------------------------------------------ 2. deceased: never blank
chk(not cs._AI_DANGLING.search("Yo vivo aquí ahora con mi tía."), 'an accented last word is not a dangling word')
chk(not cs._AI_DANGLING.search("Yo vivo aquÃ­ ahora con mi tÃ­a."), 'nor its mis-decoded form')
chk(cs._AI_DANGLING.search("Tomorrow at") and cs._AI_DANGLING.search("call me around"), 'a real half turn still waits')
dec = [T(OPEN_ES, 'you'), T("¿Con quién quiere hablar?"), T("Con el dueño de la propiedad, por favor.", 'you'),
       T("El dueño era mi abuelo. He passed away. Yo vivo aquí ahora con mi tía.")]
m = Model({MAIN: ['']})
res, st = run(dec, m, lang='es')
chk(res.get('line') == cs.AI_DECEASED[1] and st.get('deceased_fixed') == 1, 'Spanish deceased turn: model gives nothing, the fixed line shows',
    (res, st.get('why')))
m = Model({MAIN: ['']})
res, st = run([T(OPEN, 'you'), T("My mother passed away last spring. It's in probate now.")], m)
chk(res.get('line') == cs.AI_DECEASED[0], 'English deceased turn never blank', res)
chk(cs.AI_DECEASED[0].count('?') == 1 and 'sorry' in cs.AI_DECEASED[0].lower(), 'the fixed line is a condolence and one soft question')
m = Model({MAIN: [reply("I'm so sorry about your mom. Whoever handles the house should hear the options. Is that you?", 'answer', 'situation')]})
res, st = run([T(OPEN, 'you'), T("My mom died in March, the house is in probate.")], m)
chk('five minutes with our senior advisor' in m.bodies[0]['messages'][1]['content'].lower() and res.get('line', '').endswith('Is that you?'),
    'the deceased move names the five minutes and the model line shows as given', res)

# ------------------------------------------------------------------ 3. do not call outranks everything
DNC_EN = ["Take me off your list.", "Take this number off. Done.",
          "You people call at dinner, you call my wife's phone, take us off. Done.",
          "My husband handles this, and he says take us off your list.", "Remove my number please.",
          "Don't call here again.", "Don't ever call this number.", "Put me on the do not call list.",
          "Lose my number.", "If you call me again I'm reporting you.", "I don't want any more calls.",
          "Take my mom off your calling list, she's eighty and confused.", "Quit calling my wife's phone.",
          "Not interested. Take me off.", "Enough with the calls.", "Stop calling, I have a lawyer and the bank is working with me.",
          "Is this a scam? Stop calling me.", "Get me off your list, my son handles the house.", "Remove us.",
          "We filed chapter 13, now stop calling me."]
DNC_ES = ["No me vuelva a llamar. Quíteme de su lista.", "Sáquenme de la lista por favor.", "Ya no me llamen.",
          "No quiero que me sigan llamando.", "Dejen de llamar a este número.", "Borren este número.",
          "Mi esposo dice que no nos llamen más."]
for t in DNC_EN:
    m = Model({'*': [reply("Five minutes with our senior advisor, later today or first thing tomorrow?", 'objection', 'close')]})
    res, st = run([T(OPEN, 'you'), T(t)], m)
    chk(res.get('line') == cs.AI_DNC_LINE[0] and not m.bodies and res.get('type') == 'stop' and st.get('dnc') == 1,
        'DNC -> fixed stop, no model call: ' + t[:44], (res.get('line'), len(m.bodies)))
for t in DNC_ES:
    m = Model({'*': [reply("Cinco minutos, ¿hoy o mañana?", 'objection', 'close')]})
    res, st = run([T(OPEN_ES, 'you'), T(t)], m, lang='es')
    chk(res.get('line') == cs.AI_DNC_LINE[1] and not m.bodies, 'DNC Spanish -> fixed stop: ' + t[:40], res.get('line'))
m = Model()
res, st = run([T(OPEN_ES, 'you'), T("Quíteme de su lista, por favor.")], m)
chk(res.get('line') == cs.AI_DNC_LINE[1], 'Spanish words on an English-set call get the Spanish line', res.get('line'))
for line in cs.AI_DNC_LINE:
    chk('?' not in line and not cs._CLOSE_RX.search(line) and 'five minutes' not in line.lower() and 'cinco' not in line,
        'the DNC line has no question and no close: ' + line[:30])
    chk(not cs.dnc_request(line), 'the DNC line read back is not itself a request: ' + line[:30])
for t in ("Don't call me at work, call my cell.", "Can you stop the sale?", "Call back tomorrow.", "No me llamó nadie.",
          "No me molesta.", "Take me off speaker, hold on.", "Don't call me before five.", "I told the bank to stop calling.",
          "Don't take me off, I want the info.", "Stop the foreclosure, can you?", "He's not here, call back tonight.",
          "Nobody called me about this.", "no me llamaron del banco", "I'm busy, call me later.", "Not interested."):
    chk(not cs.dnc_request(t), 'not a DNC: ' + t)
for t in ("If you call me again I'll report you.", "This is harassment.", "Last time I'm telling you."):
    chk(bool(cs._AI_STOPSOFT.search(t)) == bool(cs._AI_STOPSOFT_RX.search(t)) and cs.dnc_request(t), 'stop-soft words in step: ' + t)
m = Model()
res, st = run([T(OPEN, 'you'), T("Take me off your list.", 'you')], m)
chk(st.get('dnc') is None, 'a CALLER row is never routed as a DNC', st.get('dnc'))

# ------------------------------------------------------------------ 4. booked: no number ask
BOOKED = [OPEN, "Five minutes with our senior advisor, later today or first thing tomorrow?",
          "Perfect, he calls you at six thirty today."]
m = Model({'*': [reply("Perfect, six thirty it is. Is this the best number for him to call?", 'answer', 'commit')]})
res, st = run([T(BOOKED[0], 'you'), T("Okay."), T(BOOKED[2], 'you'), T("Alright, six thirty works.")], m, asked=BOOKED)
chk('number' not in res.get('line', '').lower() and st.get('nonum') == 1, 'booked: no number ask again', res)
m = Model({'*': [reply("Perfect. Is this the best number for him to call?", 'answer', 'commit')]})
res, st = run([T(OPEN, 'you'), T("Okay, sure.")], m, asked=[OPEN])
chk('number' in res.get('line', '').lower() and st.get('nonum') is None, 'not booked: the number ask stays', res)

# ------------------------------------------------------------------ 5. slow-call cap, single fallback
GOOD = reply("Okay, but nobody has shown you what is still open on the case. Five minutes with our senior advisor, later "
             "today or first thing tomorrow?", 'objection', 'close')
HARD = [T(OPEN, 'you'), T("I already have an attorney and the bank is working with me on a modification.")]
m = Model({MAIN: [GOOD], FAST: [GOOD]}, delay={MAIN: 4.5, FAST: 0.3})
res, st = run(HARD, m)
chk(res.get('line') and res.get('model') == FAST and st.get('cap_won') == 'fast' and st.get('capped') == 1,
    'a main call still out at the cap: the fast fallback answers', st)
chk(st['_ms'] < 3400, 'and the line is back near the cap, not at four and a half seconds', st['_ms'])
for d in (0.05, 1.6, 2.2):
    m = Model({MAIN: [GOOD], FAST: [GOOD]}, delay={MAIN: d})
    res, st = run(HARD, m)
    chk(res.get('model') == MAIN and [b['model'] for b in m.bodies] == [MAIN] and not st.get('capped'),
        'main back in %.2f s (under the cap): one request, no fast call' % d, [b['model'] for b in m.bodies])
m = Model({MAIN: [GOOD], FAST: [GOOD]}, delay={MAIN: 3.0, FAST: 1.5})
res, st = run(HARD, m)
chk(res.get('model') == MAIN and len(m.bodies) == 2, 'main lands before the fallback does: main wins', (res.get('model'), st['_ms']))
m = Model({MAIN: [''], FAST: [GOOD]}, err={MAIN: 'http402'})
res, st = run(HARD, m)
chk([b['model'] for b in m.bodies] == [MAIN] and not res, 'a refused main call (no balance) gets no second request', [b['model'] for b in m.bodies])
m = Model({MAIN: [''], FAST: [GOOD]}, delay={MAIN: 0.4}, err={MAIN: 'timeout'})
res, st = run(HARD, m)
chk(res.get('model') == FAST and res.get('line'), 'a failed main call: the fast answer instead of a blank', (res, st.get('err')))
with mock.patch.object(cs, 'AI_SLOW_CAP', 0):
    m = Model({MAIN: [GOOD], FAST: [GOOD]}, delay={MAIN: 3.0})
    res, st = run(HARD, m)
    chk([b['model'] for b in m.bodies] == [MAIN] and res.get('model') == MAIN, 'COACH_AI_SLOW_CAP=0 turns the cap off')
WEAK = reply("No pressure at all, but nobody has shown you what is still open on the case. Five minutes with our senior "
             "advisor, later today or first thing tomorrow?", 'objection', 'close')
m = Model({MAIN: [WEAK, GOOD], FAST: [WEAK, GOOD]}, delay={MAIN: 2.5})
res, st = run(HARD, m)
chk(res.get('line') and st.get('late') == 1 and len(m.bodies) == 1, 'past the cap: no re-ask, the first line kept', (res, st.get('late'), len(m.bodies)))
m = Model({MAIN: [WEAK, GOOD]}, delay={MAIN: 0.05})
res, st = run(HARD, m)
chk(len(m.bodies) == 2 and 'pressure' not in res.get('line', ''), 'a quick weak line is still re-asked on the main model', len(m.bodies))
# requests a line on an ordinary mix: 18 quick lines and 2 slow ones = 22 requests / 20 lines = 1.10
n_req, n_line = 0, 0
for i in range(20):
    m = Model({MAIN: [GOOD], FAST: [GOOD]}, delay={MAIN: 3.0 if i in (4, 13) else 0.02, FAST: 0.2})
    run(HARD, m)
    n_req += len(m.bodies)
    n_line += 1
chk(n_req / n_line <= 1.15, 'requests a line on a mix with 10%% slow lines: %.2f (round 3 was 1.69)' % (n_req / n_line))

#LEAN-BODY

print()
if bad:
    print('%d FAILED' % len(bad))
    sys.exit(1)
print('ALL OK')
