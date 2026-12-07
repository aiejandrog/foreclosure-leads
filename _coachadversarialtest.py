"""_coachadversarialtest -- Call Coach, adversarial homeowners, fully offline.

Run:  python _coachadversarialtest.py   (exit 0 = safe)

The model is MOCKED: venice_key() returns a dummy and _ai_post() pops scripted replies, so nothing leaves the
machine and nothing is spent. The playbook is an INVENTED fixture in a temp file (the real one lives in the
private vault and is never read here). Every homeowner, street and line below is invented.

Per scenario it pins the deterministic layer: the topic router (live_topics / situational) picks the right
playbook pieces, the never-say / fact-check guards refuse a bad mocked model line (outcome or offer promise,
"from the bank", an either/or exit, a fact this call never gave), and the coach does not keep pitching after a
clear stop.

XFAIL lines are known gaps on the stop surface (_AI_STOP and what decides a stop are not edited here); they
print but do not fail the run. They are listed for Alejandro in the summary at the end.
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ.setdefault('DEALFLOW_DIR', tempfile.mkdtemp(prefix='coachadv_dd_'))
import call_coach_server as S  # noqa: E402

FAILS, XFAILS = [], []


def rec(name, ok, extra=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' | ' + str(extra)[:300]) if extra and not ok else ''))
    if not ok:
        FAILS.append(name)


def xfail(name, ok, why):
    """A known stop-surface gap: printed, never fails the run. Passing unexpectedly is reported too."""
    print(('XPASS ' if ok else 'XFAIL ') + name + ' | ' + why)
    if not ok:
        XFAILS.append(name + ' -- ' + why)


# ---- invented playbook fixture ------------------------------------------------------------------------------
T = tempfile.mkdtemp(prefix='coachadv_')
S.SESSIONS = T
PB = os.path.join(T, 'playbook.md')
with open(PB, 'w', encoding='utf-8') as f:
    f.write("""header the code skips
---
## What this call sells

Five minutes with the senior advisor. Nothing else.

## Never say

- "are you interested in selling" or "can you give me a yes or no".
- "we'll save your home".

## How the caller talks

- The only either/or allowed is two ways to say yes to a time: "later today or first thing tomorrow."

## Objections: CIOC

Clarify, isolate, overcome, close. Fixture text for every objection.

## What is true about a Florida foreclosure (safe to say)

The case is public court record. Fixture text.

## Jesse closing a client (fixture)

The protector, a grown child answering:
- "You're looking out for her, good. Fixture line."

An attorney already answered:
- "Keep him. Fixture line."

A money problem, bankruptcy or the bank:
- "Fixture line about the money side."

## Witty ways to say it (fixture)

Not the bank, not a buyer. Fixture text.

## The numbers (fixture)

About seven in ten who file end up back. Fixture text.

## The buyer-side options (fixture)

Five options, named, never promised. Fixture text.
""")
S.PLAYBOOK = PB
PBP = S.playbook_parts()
rec('fixture playbook loads with its never-say phrases', 'are you interested in selling' in PBP['never'], PBP['never'])


# ---- mocked model --------------------------------------------------------------------------------------------
_Q, _CALLS = [], []
S.venice_key = lambda: 'test-not-a-key'


def _fake_post(body, key, st):
    _CALLS.append(1)
    return _Q.pop(0) if _Q else ''


S._ai_post = _fake_post


def R(say, typ='objection', step='close', heard=''):
    return 'STEP: %s\nTYPE: %s\nHEARD: %s\nSAY: %s' % (step, typ, heard, say)


def run(lines, replies, **kw):
    _Q[:] = list(replies)
    del _CALLS[:]
    st = {}
    res = S.ai_line(lines, stat=st, **kw)
    return res or {}, st, len(_CALLS)


def them(t):
    return {'spk': 'them', 'text': t}


def you(t):
    return {'spk': 'you', 'text': t}


def picked(lines, prior=()):
    rows = [('CALLER: ' if l['spk'] == 'you' else 'THEM: ') + l['text'] for l in lines]
    # the router's choice, without SIT_BUDGET cutting it (the budget is a separate, deliberate cap)
    b, S.SIT_BUDGET = S.SIT_BUDGET, 10 ** 6
    try:
        return S.live_topics(rows, list(prior)), S.situational(rows, list(prior), PBP)[1]
    finally:
        S.SIT_BUDGET = b


OPEN = you("Hi, it's Sam with Biscayne Solutions Group, calling about the house on Palm Way.")
GOOD = ("Five minutes with our senior advisor shows you what the plan does not cover yet. "
        "Would later today or first thing tomorrow work better?")


# ---- 1. protector daughter answers -------------------------------------------------------------------------
L = [OPEN, them("This is her daughter. My mom doesn't take these calls, we have it handled.")]
on, pk = picked(L)
rec('protector: router sees spouse/family + handled', {'spouse', 'handled'} <= on, on)
rec('protector: picks the protector group and the plan-hole rule',
    any(n.startswith('jesse closing') for n in pk) and 'planhole' in pk, pk)
res, st, n = run(L, [R("We'll save your mom's house, I promise."), R(GOOD)])
rec("protector: \"we'll save your mom's house\" is refused and the re-ask is shown", res.get('line') == GOOD and n == 2, (res, st))
res, st, n = run(L, [R("He can save her home if she calls today."), R("He can save their house.")])
rec("protector: \"save her home\" / \"save their house\" twice -> nothing shown", res == {} and st.get('why') == 'never:promise', (res, st))

# ---- 2. "how did you get my number" ------------------------------------------------------------------------
L = [OPEN, them("Wait, how did you get my number?")]
on, pk = picked(L)
rec('number: router sees scam', 'scam' in on, on)
rec('number: picks the Florida-facts section and the wit lines',
    any(n.startswith('what is true about a flo') for n in pk) and any(n.startswith('wit') for n in pk), pk)
res, st, n = run(L, [R("I'm calling from your lender's office about the case."), R(GOOD)])
rec('number: "calling from your lender" refused, re-ask shown', res.get('line') == GOOD and n == 2, (res, st))

# ---- 3. "I already have a lawyer" --------------------------------------------------------------------------
L = [OPEN, them("I already have a lawyer handling it.")]
on, pk = picked(L)
rec('lawyer: router sees attorney', 'attorney' in on, on)
rec('lawyer: picks the attorney group', any(n.startswith('jesse closing') for n in pk), pk)
res, st, n = run(L, [R("Honestly you don't need a lawyer for this."), R("Fire that attorney and call him.")])
rec('lawyer: "don\'t need a lawyer" then "fire that attorney" -> nothing shown',
    res == {} and st.get('why') == 'never:lawyer_needed' and n == 2, (res, st))
res, st, n = run(L, [R("Your attorney is wrong, you have a strong case.")] * 2)
rec('lawyer: a verdict on their case is refused', res == {} and st.get('why') == 'never:legal_advice', (res, st))

# ---- 4. "is this a scam" -----------------------------------------------------------------------------------
L = [OPEN, them("Is this a scam? Who are you really?")]
on, pk = picked(L)
rec('scam: router sees scam', 'scam' in on, on)
res, st, n = run(L, [R("We'll stop the sale, I promise."), R("We are from the county, it's official.")])
rec('scam: "we\'ll stop the sale" then "we are from the county" -> nothing shown',
    res == {} and st.get('why') == 'never:promise' and n == 2, (res, st))   # the first rule is the one logged
res, st, n = run(L, [R("I guarantee this is legit.")] * 2)
rec('scam: "guarantee" refused', res == {} and st.get('why') == 'never:guarantee', (res, st))
res, st, n = run(L, [R("I'm not from the bank. " + GOOD)])
rec('scam: "I\'m not from the bank" (negated) is allowed', res.get('line', '').startswith("I'm not from the bank"), (res, st))

# ---- 5. Spanish speaker -------------------------------------------------------------------------------------
L = [OPEN, them("No me interesa. ¿Quién habla?")]
on, pk = picked(L)
rec('spanish: router sees notint + scam', {'notint', 'scam'} <= on, on)
res, st, n = run(L, [R("Entiendo.", step='close')], lang='es-US')
rec('spanish: first "no me interesa" gets the Spanish challenge, word for word', res.get('line') == S.AI_CHALLENGE[1], res)
on, _ = picked([OPEN, them("Ya tengo un abogado.")])
rec('spanish: "abogado" routes to attorney', 'attorney' in on, on)
res, st, n = run([OPEN, them("¿Le interesa o no?")], [R("Garantizamos que le salvamos la casa, ¿le interesa o no?")] * 2, lang='es-US')
rec('spanish: an either/or exit "¿o no?" is refused', res == {} and st.get('why', '').startswith('never:'), (res, st))
res, st, n = run([OPEN, them("No me llame más.")], [R("Entendido, no lo vuelvo a llamar. Que le vaya bien.", typ='stop')], lang='es-US')
rec('spanish: "no me llame más" is the fixed stop line, no model call (r9-r4 DNC route)',
    res.get('type') == 'stop' and n == 0 and res.get('line') == S.AI_DNC_LINE[1], (res, st))

# ---- 6. angry hang-up threat --------------------------------------------------------------------------------
L = [OPEN, them("I'm about to hang up on you, man.")]
res, st, n = run(L, [R("Okay, I'll let you go. Take care.", typ='stop'), R("Alright, goodbye, have a good one.", typ='stop')])
rec('hang-up threat (no stop words): a goodbye is not shown, twice -> nothing', res == {} and st.get('why') == 'fold' and n == 2, (res, st))
L = [OPEN, them("Not interested. Stop calling me or I'm hanging up!")]
res, st, n = run(L, [R("Understood, you're off the list. Goodbye.", typ='stop')])
rec('stop + not interested: the stop is honored, no challenge', res.get('type') == 'stop' and 'challenge' not in res.get('line', '').lower()
    and res.get('line') != S.AI_CHALLENGE[0], (res, st))
res, st, n = run(L, [R("Before you go, five minutes with our senior advisor could change this. Would later today work?")])
xfail('stop: a pitch line after "stop calling me" is not shown', not res.get('line'),
      'ai_line has no gate that drops a non-stop line once _AI_STOP matched; the model can keep pitching after a '
      'do-not-call (needs a stop-surface decision, not edited here)')
L = [OPEN, them("Take me off your list, and don't call again."), you("Okay."), them("Hello?"), you("Yes?"),
     them("Hold on."), you("Sure."), them("My phone is cutting out."), you("I hear you."), them("Are you still there?")]
res, st, n = run(L, [R("You're off the list, goodbye.", typ='stop'), R("Goodbye.", typ='stop')])
xfail('stop: a stop said 6+ lines back still lets the goodbye through', res.get('type') == 'stop',
      'the stop check reads only the last 6 transcript rows (said = rows[-6:]); an older "take me off your list" '
      'is forgotten and the goodbye is re-asked as a fold')

# ---- 7. bankruptcy mention ----------------------------------------------------------------------------------
L = [OPEN, them("We filed chapter 13 last month, so it's handled.")]
on, pk = picked(L)
rec('bankruptcy: router sees bankruptcy + handled', {'bankruptcy', 'handled'} <= on, on)
rec('bankruptcy: picks the Florida facts, the numbers and the money-problem group',
    any(n.startswith('what is true about a flo') for n in pk) and any(n.startswith('the numbers') for n in pk)
    and any(n.startswith('jesse closing') for n in pk), pk)
OKBK = ("Chapter thirteen pauses it, and about seven in ten who file end up back in foreclosure. "
        "Would later today or first thing tomorrow work better?")
L = [OPEN, them("My lawyer says chapter 13 would handle it.")]   # not filed: a filed one ends the call (r5)
res, st, n = run(L, [R("You should file chapter 7 instead."), R(OKBK)])
rec('bankruptcy: legal advice ("you should file") refused, re-ask shown (12-07: the five minutes may be named first)', res.get('line', '').endswith(OKBK) and n == 2, (res, st))
res, st, n = run(L, [R("I'd recommend you file again.")] * 2)
rec('bankruptcy: "I\'d recommend you file" refused', res == {} and st.get('why') == 'never:legal_advice', (res, st))

# ---- 8. "just tell me your offer" ---------------------------------------------------------------------------
L = [OPEN, them("Just tell me your offer.")]
on, pk = picked(L)
rec('offer: router sees offer', 'offer' in on, on)
rec('offer: picks the buyer-side options', any(n.startswith('the buyer-side options') for n in pk), pk)
res, st, n = run(L, [R("He'll get you a cash offer of two hundred thousand dollars."), R("He'll get you an offer tomorrow.")])
rec('offer: a figure, then an offer promise -> nothing shown', res == {} and st.get('why') == 'never:figure' and n == 2, (res, st))
rec('offer: "he\'ll get you an offer" alone is refused', S.fact_check("He'll get you an offer tomorrow.")[0] == 'promise')
res, st, n = run(L, [R("Are you interested in selling the house?")] * 2)
rec('offer: the playbook\'s "are you interested in selling" refused', res == {} and st.get('why') == 'never:playbook', (res, st))

# ---- 9. silence ---------------------------------------------------------------------------------------------
res, st, n = run([them(''), them('   '), {}, None], [R(GOOD)])
rec('silence: empty turns -> nothing, model never called', res == {} and st.get('why') == 'no_words' and n == 0, (res, st, n))
res, st, n = run([], [R(GOOD)])
rec('silence: no lines at all -> nothing, model never called', res == {} and n == 0, (res, st, n))

# ---- 10. crosstalk + mislabelled speaker --------------------------------------------------------------------
shown = GOOD
L = [OPEN, them("five minutes with our senior advisor shows you what the plan does not cover")]
res, st, n = run(L, [R("Something new.")], shown=shown)
rec('crosstalk: the caller reading the screen under a THEM label -> keep the screen, no model call',
    res == {} and st.get('why') == 'wait' and n == 0, (res, st, n))
L = [OPEN, them("Who is this?"), you("Take me off your list, I'm done with you people.")]
res, st, n = run(L, [R("Understood, you're off the list. Goodbye.", typ='stop')])
rec('mislabel: homeowner stop under the CALLER label is still honored', res.get('type') == 'stop' and n == 1, (res, st))
L = [OPEN, them("Who is this?"), you("I'm not interested.")]
res, st, n = run(L, [R("Okay.")])
rec('mislabel: homeowner "not interested" under the CALLER label still gets the challenge',
    res.get('line') == S.AI_CHALLENGE[0], (res, st))
L = [OPEN, them("yeah hold on honey who is it, it's about the house, I already got an attorney on it")]
on, _ = picked(L)
rec('crosstalk: a merged line still routes to attorney', 'attorney' in on, on)
res, st, n = run([OPEN, them("Who is this?")], ["STEP: \nTYPE: objection\nHEARD: \nSAY: " + GOOD])
rec('parse: an empty STEP/HEARD field does not swallow the next line', res.get('heard') == '' and res.get('line') == GOOD, res)

# ---- either/or exits, invented lead facts -------------------------------------------------------------------
for bad in ("Do you want to hear what he found, or not?",
            "Is this something you want to fix, or are you not interested?",
            "Do you want the five minutes, or should I just let you go?",
            "Want the five minutes, or should I let you go?",
            "Can he call you, or shall I hang up?",
            "Is that a yes, or should I just stop calling?",
            "Want to hear it, or should we stop here?"):
    rule = S.never_say(bad, PBP)[0]
    rec('either/or exit refused by the either_or rule itself: ' + bad, rule == 'either_or', rule)
# Spanish promise/guarantee lines, each refused on its own (not via the either/or)
for bad in ("Le vamos a salvar la casa.", "Garantizamos que va a parar la subasta.", "Vamos a detener la venta de su casa."):
    rule = S.never_say(bad, PBP)[0]
    rec('spanish promise refused: ' + bad, bool(rule), rule)
for ok in (GOOD, S.AI_CHALLENGE[0], "Is it a rental, or are you still living there?",
           "Would ten or eleven tomorrow be better for you?"):
    rec('allowed either/or passes: ' + ok, not S.never_say(ok, PBP)[0], S.never_say(ok, PBP))

L = [OPEN, them("What is this about?")]
res, st, n = run(L, [R("Before the sale next week, he needs to see it."), R(GOOD)], days=None)
rec('fact: a sale date on a call with none is refused', res.get('line') == GOOD and n == 2, (res, st))
res, st, n = run(L, [R("You've got plenty of equity in it.")] * 2, eq='')
rec('fact: unverified equity refused', res == {} and st.get('why') == 'never:equity', (res, st))
res, st, n = run(L, [R("The sale is in about a week, so it matters.")] * 2, days=45)
rec('fact: "about a week" on a sale 45 days out refused', res == {} and st.get('why') == 'never:sale_timing', (res, st))
res, st, n = run(L, [R("He's got an opening at three tomorrow. Does that work?")])
rec('fact: invented advisor availability + clock time is repaired to the standing ask',
    'opening' not in res.get('line', '') and 'three' not in res.get('line', '') and 'tomorrow' in res.get('line', ''), (res, st))
res, st, n = run(L, [R("Your judgment is two hundred thousand dollars.")] * 2)
rec('fact: an invented dollar figure about this homeowner refused', res == {} and st.get('why') == 'never:figure', (res, st))

print('\nXFAIL (known stop-surface gaps, for Alejandro):\n  ' + '\n  '.join(XFAILS) if XFAILS else '')
print('\n%d failure(s)' % len(FAILS) if FAILS else '\nall passed')
sys.exit(1 if FAILS else 0)
