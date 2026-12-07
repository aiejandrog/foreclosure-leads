"""Call Coach 12-07 fix round 2 (after the blind pass 2). Offline only: the model and the network are faked, the keys are
dummies, the playbook is a small invented note in a temp folder, and every homeowner line here is written for the test
(nothing is a real homeowner's words).

What pass 2 found, and what this pins:
- ROUTING: "any hint -> fast model" put 38 of 50 lines on the fast model; hard objections now go to the judgment model
  (fast_simple / hard_topics), simple turns (a booking, busy, stop, a grunt, the opener, ...) stay fast.
- ARTIFACT: "The five minutes is free, nothing up front" was glued onto paid-off / selling / can't-afford lines: code
  adds it only when they asked about OUR cost (_AI_COSTQ), and "the money" / a realtor's "fees" are not pay questions.
- LENGTH: one_breath keeps at most two sentences before the close, whole sentences only, English and Spanish.
- BLANK: a never-say or fact hit with no clean re-ask drops the offending clause (repair_clause) instead of blanking.
- hint content: driving gets one short line, "what can you do" never dictates "before the sale date" on a call with no
  date, how-did-you-get-my-number answers where, "who is the advisor" is answered.
- the gold section is wired and its heading never falls into core.
"""
import io
import os
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix='coachfix2_')
PB = os.path.join(TMP, 'pb.md')
with open(PB, 'w', encoding='utf-8') as f:
    f.write('---\ndate: x\n---\n\n# For people\n\n---\n\n'
            '## What this call sells\nSELLS five minutes with the senior advisor.\n\n'
            '## Never say\n- A promised outcome.\n\n'
            '## How the caller talks\n- Slow.\n\n'
            "## Jesse's own lines, gold: expert moves by class (test)\n\nIntro GOLD-INTRO.\n\n"
            "Gold, what can you do for me:\n- MARK-GOLD-VALUE the move.\n\n"
            "Gold, how did you get my number:\n- MARK-GOLD-SOURCE the move.\n\n"
            "Gold, the bank is working with them:\n- MARK-GOLD-BANK the move.\n\n"
            "Gold, they're driving or at work:\n- MARK-GOLD-BUSY the move.\n\n"
            "Gold, a spouse, an ex or a relative has a say:\n- MARK-GOLD-SPOUSE the move.\n\n"
            "## Jesse's own lines, from the sessions (test)\n\nAn attorney already in place:\n- MARK-ATTY-OLD the move.\n")
os.environ['VENICE_API_KEY'] = 'test-not-a-real-key'
os.environ['DEEPGRAM_API_KEY'] = 'test-not-a-real-key'
os.environ['COACH_PLAYBOOK'] = PB
os.environ['COACH_AI_URL'] = 'http://127.0.0.1:9/never-called'
os.environ.pop('COACH_AI_FAST_MODEL', None)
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
    def __init__(self, *outs):
        self.outs, self.bodies = list(outs), []

    def __call__(self, body, key, st):
        self.bodies.append(body)
        st['tries'] = st.get('tries', 0) + 1
        st['finish'] = ''
        return self.outs.pop(0) if self.outs else ''


def run(lines, model, asked=None, days=12, lane='auction', eq='', lang=''):
    st, err = {}, io.StringIO()
    with mock.patch.object(cs, '_ai_post', model), mock.patch.object(cs, 'venice_key', lambda: 'k'), \
            mock.patch.object(cs.sys, 'stderr', err):
        res = cs.ai_line(lines, lang, '', asked or [], days, lane, eq, stat=st)
    return res, st


T = lambda t, spk='them': {'spk': spk, 'text': t}
U = lambda m, i=0: (m.bodies[i]['messages'][0]['content'] + m.bodies[i]['messages'][1]['content']) if len(m.bodies) > i else ''
OK = reply("Fair question. Later today or first thing tomorrow?", 'objection', 'close')
PRIOR = ['Hi, this is Alejandro with Biscayne Solutions Group, five minutes with our senior advisor.', 'b']

# ------------------------------------------------------------------ A. routing
chk(cs.AI_FAST_MODEL and cs.AI_MODEL != cs.AI_FAST_MODEL, 'two models configured (test needs both)')
HARD = [
    "Is this some kind of scam? Who are you people?",
    "So what's the catch? What do you guys get out of it?",
    "What can you even do for me?",
    "And who is this advisor guy? Why can't you just tell me yourself?",
    "Hold on, who's your boss, and are you licensed in Florida?",
    "My attorney already deals with all of that for us.",
    "The bank is working on a modification with us right now.",
    "That bill got paid in full on Friday.",
    "We're looking to sell it, we've got a realtor.",
    "Wait, who gave you this phone number?",
    "Everybody's been calling us about this.",
    "My house is not in foreclosure, you have the wrong house.",
    "We split up last year, that place is his headache now.",
    "My grandmother died in the spring, it was her place.",
    "I think I'll just go bankrupt, honestly.",
    "How much will you give me for the house?",
    "Talk to my husband, he handles all of this.",
    "Estamos en una modificación con el banco ahora mismo.",
    "Mi abogado ya está viendo todo eso.",
    ("First the shop closed, then my truck broke down, then my aunt moved in with us and needs care all day, and "
     "honestly the envelopes just pile up on the counter, and my neighbor says I should just let it go, I don't know."),
]
for said in HARD:
    m = Model(OK)
    run([T('This is Alejandro.', 'you'), T(said)], m, asked=PRIOR)
    chk(m.bodies and m.bodies[0]['model'] == cs.AI_MODEL, 'hard objection goes to the judgment model: %s' % said[:55],
        m.bodies and m.bodies[0]['model'])
SIMPLE = [
    ("I'm driving right now, can't talk.", PRIOR),
    ("Call me back later, I'm at work.", PRIOR),
    ("Mhm.", PRIOR),
    ("Tomorrow at three works.", PRIOR + ['Would later today or first thing tomorrow work better?']),
    ("Stop calling me.", PRIOR),
    ("Sorry, I gotta go.", PRIOR),
    ("Hello?", []),
    ("Not interested.", PRIOR),
    ("I just rent here.", PRIOR),
]
for said, asked in SIMPLE:
    m = Model(reply("Got it. What time today works best for you?", 'time', 'close'))
    run([T(said)], m, asked=asked)
    chk(m.bodies and m.bodies[0]['model'] == cs.AI_FAST_MODEL, 'simple turn stays on the fast model: %s' % said,
        m.bodies and m.bodies[0]['model'])
chk(cs.fast_simple("Tomorrow works, but my wife has to be on the call.", ['x'], booked=True) == '',
    'a booking that brings in a spouse is not simple')
chk(cs.fast_simple("Not interested, I have a lawyer.", ['x'], challenge=True) == 'challenge',
    'the first plain not-interested is fast whatever rides with it: code replaces the line')
chk('payq' in cs.hard_topics("How much do you guys charge?") and cs.hard_topics("Okay.") == [],
    'hard_topics names the money question and is empty for a plain okay')
with mock.patch.object(cs, 'AI_FAST_MODEL', ''):
    m = Model(reply("Drive safe. What time are you off the road today?", 'objection', 'close'))
    run([T("I'm driving.")], m, asked=PRIOR)
    chk(m.bodies[0]['model'] == cs.AI_MODEL, 'COACH_AI_FAST_MODEL="" still turns the fast lane off')
m = Model(OK)
res, st = run([T('This is Alejandro.', 'you'), T("Is this a scam?")], m, asked=PRIOR)
chk(st.get('lane') == 'main' and 'scam' in st.get('lane_why', ''), 'the stat names the lane and why', st.get('lane_why'))

# ------------------------------------------------------------------ B. the money prefix only on a cost question
for said in ["My brother lent us what we owed, we pay it Monday.", "Our agent says his fees come out at closing, we just want it sold.",
             "How much is the house worth, do you know?"]:
    chk(not cs._AI_COSTQ.search(said) and not cs._AI_PAYQ.search(said), 'not a pay question: %s' % said)
for said in ["Okay, and what's the catch here?", "So you do this with no money upfront?",
             "How much do you charge for this?", "He won't take any fees until it's sold. Would you do the same?",
             "¿Cuánto me cobra?", "Is this free?"]:
    chk(bool(cs._AI_COSTQ.search(said)), 'a cost question: %s' % said)
chk(bool(cs._AI_PAYQ.search("We're broke, the law office got the last of our money")) and
    not cs._AI_COSTQ.search("We're broke, the law office got the last of our money"),
    'hardship gets the pay answer in the prompt but no code prefix')
m = Model(reply("Good. Did anyone confirm in writing that the payoff closed the court case, not just the balance?", 'answer', 'solution'))
res, st = run([T("My brother lent us what we owed, we pay it Monday.")], m, asked=PRIOR)
chk('free' not in res.get('line', '').lower() and not st.get('payfirst') and 'HOW WE GET PAID' not in U(m),
    'paid off: no money prefix, no pay answer in the prompt', res.get('line'))
m = Model(reply("Selling is the plan, got it. That is exactly what our senior advisor looks at. Later today or first thing tomorrow?",
                'answer', 'close'))
res, st = run([T("Our agent says his fees come out at closing, we just want it sold.")], m, asked=PRIOR)
chk(not res.get('line', '').startswith('The five minutes is free') and not st.get('payfirst'),
    'a realtor\'s fees beside a buying signal: no glued prefix', res.get('line'))
m = Model(reply("Then the last thing you need is another bill. Later today or first thing tomorrow?", 'objection', 'close'))
res, st = run([T("We're broke, the law office got the last of our money.")], m, asked=PRIOR)
chk(not st.get('payfirst') and 'HOW WE GET PAID' in U(m), 'hardship: the prompt carries the pay answer, code glues nothing', res.get('line'))
m = Model(reply("Fair question. Later today or first thing tomorrow?", 'objection', 'close'))
res, st = run([T("Okay, and what's the catch here?")], m, asked=PRIOR)
chk(st.get('payfirst') and 'free' in res.get('line', '').lower(), 'a real cost question still gets the money said, in code',
    res.get('line'))

m = Model(reply("Okay, so selling is the plan, got it. Five minutes with our senior advisor lays out how. Later today or first "
                "thing tomorrow?", 'answer', 'close'))
res, st = run([T("We want it sold, and the realtor takes no fees till it closes. Unless you guys would do the same.")], m,
              asked=PRIOR)
chk(res.get('line', '').startswith('Okay, so selling is the plan, got it. And nothing is paid up front. Five minutes')
    and res['line'].lower().count('five minutes') == 1, 'the money goes after their pick-up, short, five minutes said once',
    res.get('line'))

# ------------------------------------------------------------------ C. one breath
L4 = ("Makes sense, I'm Alejandro with Biscayne Solutions Group. Most people who call about a case want your house cheap. "
      "You can judge our senior advisor yourself in five minutes. Would later today or first thing tomorrow work better?")
o = cs.one_breath(L4)
chk(o == ("Makes sense, I'm Alejandro with Biscayne Solutions Group. You can judge our senior advisor yourself in five "
          "minutes. Would later today or first thing tomorrow work better?"), 'four sentences -> the first, the lead-in, the close', o)
chk(cs.one_breath("Fair. Not the bank, not a buyer. Later today or first thing tomorrow?") ==
    "Fair. Not the bank, not a buyer. Later today or first thing tomorrow?", 'a short line is untouched')
chk(cs.one_breath("Drive safe. I get it. You're busy right now. What time are you off today?") ==
    "Drive safe. I get it. You're busy right now. What time are you off today?", 'short beats do not count against the limit')
L5 = ("Okay, I hear you. The sale is set in about a week and nobody has told you that. Interest and fees keep piling on. "
      "He lays out every option in five minutes. What time are you done today?")
o = cs.one_breath(L5)
chk(len(cs._sentences(o)) <= 3 and o.endswith('What time are you done today?') and 'five minutes' in o,
    'five sentences -> at most two before the close, the five-minutes one kept', o)
MONEY = ("The five minutes is free, nothing up front. Okay, so selling is what you want. That is exactly what our senior "
         "advisor looks at. Would later today or first thing tomorrow work better?")
o = cs.one_breath(MONEY, cost_asked=True)
chk(o.startswith('The five minutes is free') and len(cs._sentences(o)) == 3, 'a cost question keeps the money sentence', o)
ES = ("Qué bueno que el banco esté viendo eso. Siga con ellos, eso no se toca. Muchas veces la aprobación llega tarde. "
      "Nuestro asesor revisa eso en cinco minutos. ¿Hoy más tarde o mañana a primera hora?")
o = cs.one_breath(ES)
chk(len(cs._sentences(o)) == 3 and o.endswith('¿Hoy más tarde o mañana a primera hora?') and 'cinco minutos' in o,
    'Spanish: two sentences before the close, the cinco-minutos one kept', o)
chk(all(s in L5 for s in cs._sentences(cs.one_breath(L5))), 'whole sentences only, never a cut mid-clause')
m = Model(reply(L4, 'objection', 'opener'))
res, st = run([T('This is Alejandro.', 'you'), T("Why would I trust a stranger on the phone with this?")], m, asked=PRIOR)
chk(len(cs._sentences(res.get('line', ''))) <= 3 and st.get('breath'), 'ai_line applies the one-breath guard', res.get('line'))
m = Model(reply("Perfect, ten tomorrow. He calls you right then. Save my number. Read it back to me.", 'time', 'booked'))
res, st = run([T("Ten tomorrow works.")], m, asked=PRIOR + ['Would later today or first thing tomorrow work better?'])
chk(not st.get('breath'), 'a booking line (TYPE time) is left alone', res.get('line'))

# ------------------------------------------------------------------ D. repair over blank
chk_fn = lambda line: cs.never_say(line) if cs.never_say(line)[0] else cs.fact_check(line, None, 'filing', '', 'what can you do')
bad_line = ("Fair question. He looks at a buyer who closes before the sale date, or new terms with the bank. "
            "Later today or first thing tomorrow?")
chk(chk_fn(bad_line)[0] == 'sale_date', 'fixture: the sale-date clause trips the fact rule on a call with no date', chk_fn(bad_line))
rep = cs.repair_clause(bad_line, chk_fn)
chk(rep and 'sale' not in rep and 'new terms with the bank' in rep.lower() and rep.endswith('first thing tomorrow?')
    and not chk_fn(rep)[0],
    'the offending clause is dropped, the answer and the ask stay', rep)
chk(cs.repair_clause("We will save your home. Later today or first thing tomorrow?", cs.never_say) == '',
    'nothing but the bare close left: not a repair (re-ask or blank instead)')
chk(cs.repair_clause("Before the sale next week, he needs to see it.", chk_fn) == '', 'no ask left: not a repair')
# in ai_line: the re-ask breaks the rule again -> the clause is dropped instead of a blank box
m = Model(reply(bad_line, 'answer', 'close'), reply(bad_line, 'answer', 'close'))
res, st = run([T('This is Alejandro.', 'you'), T("What can you even do for me?")], m, asked=PRIOR, days=None, lane='filing')
chk(res.get('line') and 'sale' not in res['line'] and st.get('clausefix') == 'sale_date', 'never blank when a clause can go',
    (res, st.get('why')))
# no budget left for a re-ask: repaired in place
m = Model(reply(bad_line, 'answer', 'close'))
with mock.patch.object(cs, 'AI_REASK_MIN', 999):
    res, st = run([T('This is Alejandro.', 'you'), T("What can you even do for me?")], m, asked=PRIOR, days=None, lane='filing')
chk(res.get('line') and len(m.bodies) == 1 and st.get('clausefix'), 'no time to re-ask: the clause goes, the line shows',
    (res, st.get('why')))

# ------------------------------------------------------------------ hint content
vh = cs.plan_hint("What can you even do for me?", ['a'], when="")
chk('before the case moves' in vh and 'sale date' not in vh, 'what-can-you-do on a call with no date never dictates a sale date')
chk('before the sale' in cs.plan_hint("What can you even do for me?", ['a'], when="in about a week"), 'with a date it may')
dh = cs.plan_hint("Can't talk, I'm driving to work.", ['a'], when="in about a week")
chk('DRIVING' in dh and 'sale takes the house' not in dh and 'no sale talk' in dh, 'driving: one short line, no fear dump')
bh = cs.plan_hint("I'm busy right now.", ['a'], when="in about a week")
chk('BUSY / NO TIME' in bh and 'Never say the sale takes the house' in bh, 'busy: no "the sale takes the house"')
src = dict((n, t) for n, _, t in cs.EXPERT_HINTS)['source']
chk('public records and listings' in src, 'how-did-you-get-my-number answers where')
chk('reads their actual case' in dict((n, t) for n, _, t in cs.EXPERT_HINTS)['interrogate'], '"who is the advisor" gets answered')
for q in ("Drive safe. What time are you off the road today, so he calls you right then?",
          "Fair question, the case is a public court record and the number comes from public records and listings."):
    chk(not cs.never_say(q)[0] and not cs.fact_check(q, 12, 'auction', '', '')[0], 'dictated wording passes the filters: %s' % q[:50])

# ------------------------------------------------------------------ gold section wiring
pb = cs.playbook_parts()
chk('GOLD-INTRO' not in pb['core'] and 'MARK-GOLD' not in pb['core'], 'the gold section never goes into core')
for said, mark in [("What can you even do for me?", 'MARK-GOLD-VALUE'), ("Who gave you my number?", 'MARK-GOLD-SOURCE'),
                   ("The bank is doing a modification.", 'MARK-GOLD-BANK'), ("I'm driving.", 'MARK-GOLD-BUSY'),
                   ("Talk to my husband.", 'MARK-GOLD-SPOUSE')]:
    txt, _ = cs.situational(['THEM: ' + said], ['a', 'b', 'c'], pb)
    others = [x for x in ('MARK-GOLD-VALUE', 'MARK-GOLD-SOURCE', 'MARK-GOLD-BANK', 'MARK-GOLD-BUSY', 'MARK-GOLD-SPOUSE') if x != mark]
    chk(mark in txt and not any(o in txt for o in others), 'only the matching gold move rides: %s' % mark)
chk(cs._pb_spec("Jesse's own lines, gold: expert moves (x)") == ('groups', ()) and
    cs._pb_spec("Jesse's own lines, from the sessions") == ('groups', ()), 'the gold heading is a groups section')
labels = [x[0] for x in cs.PB_GROUPS]
chk(sum(1 for x in labels if x.startswith('^gold, ')) >= 15, 'every gold label is wired in PB_GROUPS')

print('\nALL OK' if not bad else '\n%d FAILED' % len(bad))
sys.exit(1 if bad else 0)
