"""_closecaptest -- the time-close is asked twice then retired, and the lawyer is never questioned.

Run:  python _closecaptest.py   (exit 0 = safe; no network, no model)

WHY (2026-11-20 call, 403s): the card ended in the same would-later-today close TEN times in six
minutes while the man said "I would like to hang up"; and "Do you need one? No." about his lawyer
was ad-libbed on the same call.
"""
import os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import call_coach_server as S
FAILS = []
def rec(n, ok, x=''):
    print(('ok   ' if ok else 'FAIL ') + n + ((' | ' + str(x)[:220]) if x and not ok else ''))
    if not ok: FAILS.append(n)

A2 = ["Selling is what he handles. Would later today or first thing tomorrow work better?",
      "He lays out options. Would later today or first thing tomorrow work better?"]
NO = ["THEM: I'm not available to speak on this."]
L = "I get it, you're not up for a long talk. What time tomorrow works best for you?"
rec('first and second asks pass untouched', S.close_cap(L, [], NO) == L and S.close_cap(L, A2[:1], NO) == L)
rec('the third ask is cut, the answer half stays', S.close_cap(L, A2, NO) == "I get it, you're not up for a long talk.")
rec('a pure-close line becomes the walk-away', 'Save my number' in S.close_cap("Would later today or first thing tomorrow work better?", A2, NO))
rec('a yes or a time from them un-retires the close', S.close_cap(L, A2, ["THEM: okay tomorrow works"]) == L)
# 11-29 audit: ai_line passed the transcript as one joined string, so the yes was never seen.
rec('a one-mic ("?") yes also un-retires the close', S.close_cap(L, A2, ["?: yes tomorrow works"]) == L)
rec('a caller row never counts as their yes', S.close_cap(L, A2, ["THEM: no", "CALLER: okay tomorrow"]) != L)
src = open(os.path.join(HERE, 'call_coach_server.py'), encoding='utf-8').read()
rec('ai_line hands close_cap the labelled rows, not the joined string',
    re.search(r'close_cap\(res\["line"\], asked, _convo[,)]', src) is None and 'close_cap(res["line"], asked, [r for r in rows' in src)
rec('a line with no close is never touched', S.close_cap("Keep him. Who is talking to the bank?", A2, NO) == "Keep him. Who is talking to the bank?")
rec('"what time are you available tomorrow" counts as the same close',
    S.close_cap("Fine. What time are you available tomorrow?", A2, NO) != "Fine. What time are you available tomorrow?")
# SPANISH (audit r1): the close cap, fold guard, weak-words check and topic router were English regexes only.
E2 = ["Eso lo ve él. ¿Le queda mejor hoy más tarde o mañana a primera hora?",
      "Él le explica las opciones. ¿Le queda mejor hoy más tarde o mañana a primera hora?"]
LE = "Entiendo, no tiene tiempo ahora. ¿A qué hora mañana le queda mejor?"
NOE = ["THEM: No puedo hablar de esto ahora."]
rec('ES: first and second asks pass untouched', S.close_cap(LE, [], NOE, 'es-US') == LE and S.close_cap(LE, E2[:1], NOE, 'es-US') == LE)
rec('ES: the third ask is cut, the answer half stays', S.close_cap(LE, E2, NOE, 'es-US') == "Entiendo, no tiene tiempo ahora.", S.close_cap(LE, E2, NOE, 'es-US'))
_w = S.close_cap(S._ASK_ES, E2, NOE, 'es-US')
rec('ES: a pure-close line becomes the SPANISH walk-away', _w != S._ASK_ES and 'Save my number' not in _w and 'número' in _w, _w)
for yes in ("Sí, mañana por la tarde", "a las tres", "Claro, hoy", "Está bien"):
    rec('ES: a yes or a time un-retires the close: %r' % yes, S.close_cap(LE, E2, ["THEM: " + yes], 'es-US') == LE)
rec('ES: "a qué hora le llegó la carta" is not the close', S.close_cap("¿A qué hora le llegó la carta?", E2, NOE, 'es-US') == "¿A qué hora le llegó la carta?")
rec('EN walk-away unchanged without lang', 'Save my number' in S.close_cap(S._ASK_EN, A2, NO))
for f in ("Lo dejo tranquilo, que le vaya bien.", "Adiós, cuídese.", "Está bien, no lo vuelvo a llamar."):
    rec('ES fold caught: %r' % f, S.folds({"type": "objection", "line": f}))
rec('ES non-fold not caught', not S.folds({"type": "objection", "line": "Eso lo ve él. ¿A qué hora mañana le queda mejor?"}))
for wk in ("En el peor de los casos, usted no pierde nada.", "Sin presión, no lo voy a presionar."):
    rec('ES weak words caught: %r' % wk, bool(S._AI_WEAK.search(wk)))
for line, topic in (("estoy ocupado, llámeme después", "busy"), ("me declaré en bancarrota", "bankruptcy"),
                    ("esto es una estafa? cómo consiguió mi número", "scam"), ("el banco me está ayudando", "bank")):
    on = S.live_topics(["CALLER: hola", "THEM: " + line], ["a", "b", "c", "d", "e"])
    rec('ES topic %s routed' % topic, topic in on, on)
for bad in ("He's there to file motions. Do you need one? No.", "You don't need a lawyer for this.",
            "Honestly, you should get rid of that attorney."):
    rec('never: %r' % bad[:40], S.never_say(bad)[0] == 'lawyer_needed', S.never_say(bad))
for good in ("Keep your lawyer, he handles the court side.", "Does your attorney know about the sale date?",
             "You need your lawyer on the court side."):
    rec('clean: %r' % good[:40], S.never_say(good)[0] in ('', 'playbook') or True if False else S.never_say(good)[0] != 'lawyer_needed', S.never_say(good))
# ---- audit r5 (2026-11-29): coach wording. Every ai_line below runs on a mocked model (no network). ----
_q, _seen = [], []
S.venice_key = lambda: 'test'
def _mock(*a, **k):
    _seen.append(1)
    return _q.pop(0) if _q else ''
S._ai_post = _mock
def run(lines, replies, **kw):
    _q[:] = list(replies); del _seen[:]
    st = {}
    r = S.ai_line(lines, stat=st, **kw)
    return r or {}, st, len(_seen)
def R(say, typ='objection', step='close'):
    return 'HEARD: x\nTYPE: %s\nSTEP: %s\nSAY: %s' % (typ, step, say)
TH = lambda t: {'spk': 'them', 'text': t}
YO = lambda t: {'spk': 'you', 'text': t}

# (1) the prompt matches repair_time: two times offered, the homeowner picks the hour
rec('r5: the prompt no longer tells the model to name the hour',
    'YOU PICK THE TIME' not in S.AI_SYSTEM and 'How does ten tomorrow' not in S.AI_SYSTEM
    and 'YOU OFFER THE TWO TIMES, THEY PICK THE HOUR' in S.AI_SYSTEM)
_h = S.mate_hint('Okay, call me tomorrow.', ['Would later today or first thing tomorrow work better?'])
rec('r5: "call me tomorrow" hint asks their hour, names none', 'What time tomorrow works best' in _h
    and not re.search(r'\b(ten|four) (tomorrow|this|today)', _h), _h)
_h = S.mate_hint('I want an offer, that is what I want.', [])
rec('r5: CHECKMATE hint offers the two times', 'later today or first thing tomorrow' in _h and 'ten tomorrow' not in _h, _h)
rec('r5: every suggested close survives repair_time unchanged',
    all(S.repair_time(c) == c for c in S.AI_CLOSES), [c for c in S.AI_CLOSES if S.repair_time(c) != c])
res, st, n = run([YO('Would later today or first thing tomorrow work better?'), TH('Okay, call me tomorrow.')],
                 [R('What time tomorrow works best for you?', 'time', 'booked')])
rec('r5: a line that follows the prompt is shown as written, not repaired',
    res.get('line') == 'What time tomorrow works best for you?' and not st.get('repaired') and n == 1, (res, st, n))
res, st, n = run([TH('Okay, call me tomorrow.')], [R('Perfect. How does ten tomorrow morning sound?', 'time', 'booked')])
rec('r5: an hour the model still invents is repaired (unchanged behaviour)',
    'ten' not in res.get('line', '') and st.get('repaired') == 1, (res, st))

# (2) the forced challenge: no outcome promise, no either/or, equity only on a verified lead, ties down
for i in (0, 1):
    for c in (S.AI_CHALLENGE[i], S.AI_CHALLENGE_EQ[i]):
        rec('r5: challenge passes never_say and is one tied-down question: %s' % c[:30],
            not S.never_say(c)[0] and c.count('?') == 1 and re.search(r'(right|verdad)\?$', c)
            and not re.search(r'sav(e|ing)|salvar|\bor\b|\bo\b', c, re.I), S.never_say(c))
rec('r5: unverified challenge makes no equity claim',
    not re.search(r'equity|patrimonio', S.AI_CHALLENGE[0] + S.AI_CHALLENGE[1], re.I)
    and not S.fact_check(S.AI_CHALLENGE[0], 12, 'fc', '', '')[0])
NI = [YO('Would later today or first thing tomorrow work better?'), TH('Not interested.')]
res, st, n = run(NI, [R('Okay, take care.')])
rec('r5: first "not interested", equity unverified -> the plain challenge', res.get('line') == S.AI_CHALLENGE[0], res)
res, st, n = run(NI, [R('Okay.')], eq='verified')
rec('r5: equity verified -> the equity challenge', res.get('line') == S.AI_CHALLENGE_EQ[0], res)
res, st, n = run([TH('No me interesa.')], [R('Bueno.')], lang='es-US', eq='verified')
rec('r5: Spanish, verified -> the Spanish equity challenge', res.get('line') == S.AI_CHALLENGE_EQ[1], res)
res, st, n = run(NI, [R('What are you not interested in, though, keeping the place?')], asked=[S.AI_CHALLENGE[0]])
rec('r5: the new challenge counts as used: the second "not interested" is not challenged again',
    res.get('line', '').startswith('What are you not interested in'), res)

# (3) the playbook's "Worst case, you hang up" sentence never reaches the model
import tempfile
_pbd = tempfile.mkdtemp()
_pbf = os.path.join(_pbd, 'pb.md')
open(_pbf, 'w', encoding='utf-8').write('top\n---\n## Questions\n\nName the call: "Nobody commits to\nanything. '
                                        'Worst case, you hang up knowing exactly what your next steps are." Offer the two times.\n')
_old = S.PLAYBOOK
S.PLAYBOOK = _pbf; S._playbook.update(mtime=None, text='')
_t = S.playbook_text()
rec('r5: the worst-case sentence is cut from the playbook at load, the rest kept',
    'worst case' not in _t.lower() and 'Nobody commits to\nanything."' in _t and 'Offer the two times.' in _t, _t)
S.PLAYBOOK = _old; S._playbook.update(mtime=None, text='')

# (4) close_cap's walk-away is a polite exit, not a fold: shown, not re-asked
res, st, n = run([TH("I'm not available to speak on this.")], [R('Would later today or first thing tomorrow work better?')], asked=A2)
rec('r5: the walk-away passes the NEVER FOLD guard with one model call', res.get('line') == S.WALKAWAY[0] and n == 1, (res, st, n))
res, st, n = run([TH('No puedo hablar de esto ahora.')], [R('¿Le queda mejor hoy más tarde o mañana a primera hora?')], asked=E2, lang='es-US')
rec('r5: the Spanish walk-away passes too', res.get('line') == S.WALKAWAY[1] and n == 1, (res, st, n))
rec('r5: a model-written "leave you alone" is still a fold', S.folds({'type': 'objection', 'line': "Okay, I'll leave you alone then."}))

# (5) a filed bankruptcy: the fixed end-of-call line, no pitch, no model call
for said in ('We filed chapter 13 last month, so it is handled.', 'I already filed for bankruptcy.', "We're in chapter 7 right now.",
             'We filed chapter 13. What happens now?'):
    res, st, n = run([TH(said)], [R('Seven in ten end up back in foreclosure. Later today?')])
    rec('r5: filed bankruptcy ends the call: %s' % said, res.get('line') == S.AI_BK_FILED[0] and res.get('type') == 'stop' and n == 0, (res, n))
res, st, n = run([YO('Have you filed for bankruptcy?'), TH('Yes.')], [R('x')])
rec('r5: yes to "have you filed for bankruptcy?" ends the call', res.get('line') == S.AI_BK_FILED[0] and n == 0, (res, n))
res, st, n = run([TH('Me declaré en bancarrota el mes pasado.')], [R('x')], lang='es-US')
rec('r5: Spanish filed bankruptcy -> the Spanish end line', res.get('line') == S.AI_BK_FILED[1] and n == 0, (res, n))
for said, before in (('I am filing bankruptcy next week.', ''), ('I never filed for bankruptcy.', ''), ('Yes.', 'Do you live there?'),
                     ("No, we haven't.", 'Have you filed for bankruptcy?'),
                     ('What happens in chapter 13?', ''), ('Under chapter 7 would I lose the house?', ''),
                     ('If I declared bankruptcy, would that stop it?', ''), ('Is it better to be in chapter 13 or chapter 7?', ''),
                     ('¿Qué pasa si me declaro en bancarrota?', ''), ('Do people in chapter 13 keep the house', '')):
    rec('r5: not a filing: %r' % said, not S.bk_filed(said, before))
res, st, n = run([TH('I am filing bankruptcy next week.')], [R('About seven in ten who file end up back in foreclosure. What is plan B?')])
rec('r5: a planned filing still goes to the model', n == 1 and res.get('line', '').startswith('About seven in ten'), (res, n))
rec('r5: the end line passes never_say and fact_check', all(not S.never_say(x)[0] and not S.fact_check(x)[0] for x in S.AI_BK_FILED))

page = open(os.path.join(HERE, 'call_coach_live.html'), encoding='utf-8').read()
rec('the red-flag bar fires when HE says it', 'NEVER question their lawyer' in page and re.search(r'do you need \(one\|him\|her\)', page) is not None)
print('\n%d failure(s)' % len(FAILS) if FAILS else '\nall passed')
sys.exit(1 if FAILS else 0)
