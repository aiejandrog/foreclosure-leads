"""Call Coach 12-07 fix round (after the blind A/B pass 1). Offline only: the model and the network are faked, the keys
are dummies, the playbook is a small invented note in a temp folder, and every homeowner line here is written for the
test (nothing is a real homeowner's words).

What pass 1 found in the new branch, by class, and what this pins:
- money questions: "what does it cost / the catch / fees after it sells / I gave my last money to the lawyer" were
  missed or answered with a five-fact speech that read as a promise -> the pay route hears them, the answer is short,
  money comes first, and no plan fact or attorney beat rides with it.
- "how many times do I have to tell you people" got the canned not-interested challenge -> a fed-up move instead.
- a plain "not interested" with a known sale -> the challenge carries the sale timing.
- "I don't understand what you could do for me" got a re-introduction -> it is a what-do-I-get question.
- "I'd like to hang up" said plainly -> no pitch, one ask for the best number.
- confused / elderly -> confirm the owner first; "you know what?" is not confusion.
- silence -> never keep-it-or-give-it-up (never_say catches it too).
- "make it quick" -> the want question, never a quiz.
- grilled for a last name / license -> answer what is known, consultants not lawyers.
- listed / buyers interested -> qualify (signed, in writing, closes before the date) or name the gap and close.
- a long story -> acknowledge the load, pick the buried want, close.
- "I have money, I can move, not worried" -> believe them, no invented association.
- a compound "..., and is any of it in writing?" is two questions -> one.
"""
import io
import os
import re
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix='coachfix_')
PB = os.path.join(TMP, 'pb.md')
with open(PB, 'w', encoding='utf-8') as f:
    f.write('---\ndate: x\n---\n\n# For people\n\n---\n\n'
            '## What this call sells\nSELLS five minutes with the senior advisor.\n\n'
            '## Never say\n- A promised outcome.\n\n'
            '## How the caller talks\n- Slow.\n\n'
            "## Jesse's own lines, part two: every objection (test)\n\nIntro.\n\n"
            "They say it's listed, or they have buyers:\n- MARK-LISTED the move.\n\n"
            "They're fed up with the calls (test):\n- MARK-FEDUP the move.\n\n"
            "They say they'll be fine without the house (test):\n- MARK-FINE the move.\n\n"
            "They go quiet, or only say mm:\n- MARK-QUIET the move.\n")
os.environ['VENICE_API_KEY'] = 'test-not-a-real-key'
os.environ['DEEPGRAM_API_KEY'] = 'test-not-a-real-key'
os.environ['COACH_PLAYBOOK'] = PB
os.environ['COACH_AI_URL'] = 'http://127.0.0.1:9/never-called'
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

# ------------------------------------------------------------------ 1. routing: which move each class gets
X = lambda t: cs.expert_hint(t, [])[0]
for said, want in [
    ("Seriously, how many times do I have to tell you guys? Not interested.", 'fedup'),
    ("I told you people already, stop bugging me about it.", 'fedup'),
    ("Look, it's fine. I've got money, I can move somewhere else, I'm not worried.", 'covered'),
    ("It's on the market with an agent. It'll be sold way before then.", 'listed'),
    ("Nothing's signed yet, but we've got a few buyers interested in it.", 'listed'),
    ("Hold on, what? Sorry, I can't hear you very well.", 'confused'),
    ("Mhm.", 'silence'),
    ("What the hell is this? Make it fast.", 'hostile'),
    ("What's your last name? And are you licensed?", 'interrogate'),
    ("I'm not able to talk about this right now, I'd like to hang up.", 'leaving'),
]:
    chk(X(said) == want, 'routed to %s: %s' % (want, said[:60]), X(said))
chk(X("Well, you know what? We spent everything we had on the lawyer already.") != 'confused',
    '"you know what?" in the middle of a sentence is not confusion')
chk(X("I'm selling it myself. What can you offer me for it?") != 'listed', 'asking for our offer is not the listed move')
chk(X("I'd like an offer now, so if you don't have an offer for me then I'm good.") != 'listed',
    '"if you don\'t have an offer" is not "we have buyers"')
story = ("So it started when my hours got cut at work, then my dad got sick and I had to drive up every weekend to help, "
         "and the letters kept coming and I just stopped reading them, and my sister keeps saying sell it, I don't know.")
chk(X(story) == 'story', 'a long story gets the acknowledge-and-pick-the-want move')
chk(X(story + " And what would you even charge for all this?") != 'story', 'a long story with a money question gets the pay answer')
firm = cs.expert_hint("I'd like to hang up now.", [])[1]
soft = cs.expert_hint("Sorry, I gotta go.", [])[1]
chk('MORE THAN ONCE, OR PLAINLY' in firm and 'best number' in firm and 'MORE THAN ONCE' not in soft,
    'a plain "I\'d like to hang up" gets the no-pitch best-number ask; a first "gotta go" keeps the time close')
chk('owner of the house' in cs.expert_hint("I don't understand, what?", [])[1], 'confused: confirm the owner first')
chk('son, a daughter' in cs.expert_hint("I don't understand, what?", [])[1], 'confused: never a relative on that line')
chk('what they want' in cs.expert_hint("What the hell do you want? Make it quick.", [])[1] and 'Never quiz' in
    cs.expert_hint("What the hell do you want? Make it quick.", [])[1], 'hostile "make it quick": the want question, never a quiz')
chk('not lawyers' in cs.expert_hint("Are you licensed? Who's your boss?", [])[1], 'grilled: consultants, not lawyers, no license claim')
chk('money question is never skipped' in cs.expert_hint("How much do you charge, and how do I know you're not a scam?", [])[1],
    'stacked with a money question: the money is never skipped')

# value / pay hearing
for said in ["I still don't understand what you could do for me.", "I don't get what you guys do, honestly."]:
    chk(bool(cs._AI_VALUE.search(said)) and cs.plan_hint(said, ['a']).startswith('\n\nTHEY ASKED WHAT THEY GET'),
        'a what-could-you-do question is a what-do-I-get question: %s' % said)
for said in ["He won't take any fees until it's sold. Would you do the same?",
             "Honestly I gave the last money we had to the lawyer.", "We're broke, there's no money left at all."]:
    chk(bool(cs._AI_PAYQ.search(said)), 'the pay route hears: %s' % said)

# ------------------------------------------------------------------ 2. the pay answer: short, money first
chk('programs' not in cs.AI_PAY_ANSWER.split('no \'programs\'')[0] and 'both sides win' in cs.AI_PAY_ANSWER
    and 'Twenty-five words at most' in cs.AI_PAY_ANSWER, 'the pay answer bans the programs line and caps the length')
m = Model(reply("Keep him. The five minutes is free, nothing up front. Later today or first thing tomorrow?", 'objection', 'close'))
res, st = run([T("Even if I wanted to, I gave the last money we had to the attorney.")], m)
u = U(m)
chk('HOW WE GET PAID, OR SAID THEY HAVE NO MONEY' in u and 'ATTORNEY, FIRST TIME' not in u and 'PLAN FACT' not in u,
    'no money + attorney: the pay answer rides, the attorney beats do not')
chk(res.get('line', '').startswith('Keep him.'), 'and the line is shown', res)
long_pay = ("You're right, nobody works for free. The five minutes is free and you never pay anything up front, and he works "
            "with people in exactly your spot every single week, all over the county, year after year, in every kind of case "
            "you can think of, from the simple ones to the ugly ones. How it would work for your case is exactly what he "
            "lays out on the call. Would later today or first thing tomorrow work better?")
m = Model(reply(long_pay, 'objection', 'close'), reply("Fair. The five minutes is free, nothing up front. Later today or first "
                                                         "thing tomorrow?", 'objection', 'close'))
res, st = run([T("So what's the catch, what do you guys get out of it?")], m)
chk(len(res.get('line', '').split()) <= 45, 'a long pay answer is cut or re-asked like any other line now (%d words)'
    % len(res.get('line', '').split()), res.get('line'))

m = Model(reply("Okay, so selling is exactly what he looks at. Would later today or first thing tomorrow work better?",
                'answer', 'close'))
res, st = run([T("We want it sold, and our realtor takes no fees until it closes. Unless you guys would do that too.")], m)
chk(res.get('line', '').startswith('Five minutes with our senior advisor, free, nothing up front. Okay, so selling')
    and st.get('payfirst'),
    'a fee question beside a buying signal is answered first, in code', res.get('line'))
m = Model(reply("You're right, nobody works for free. The five minutes is free, nothing up front. Later today or first thing "
                "tomorrow?", 'objection', 'close'))
res, st = run([T("And you do all that with nothing up front, or after it's settled?")], m)
chk(res.get('line', '').startswith('The five minutes is free, nothing up front.') and 'nobody works' not in res['line'],
    '"nobody works for free" is cut when they never said free', res.get('line'))
m = Model(reply("You're right, nobody works for free. The five minutes is free, nothing up front. Later today or first thing "
                "tomorrow?", 'objection', 'close'))
res, st = run([T("Come on, nobody works for free. What's in it for you?")], m)
chk(res.get('line', '').startswith("You're right, nobody works for free."), 'and kept when they said it', res.get('line'))

# ------------------------------------------------------------------ 3. the not-interested challenge
m = Model(reply('x', 'objection', 'close'))
res, st = run([T("Not interested.")], m, days=8)
chk(res.get('line', '').startswith('With the sale in about a week, you') and res['line'].endswith('right?'),
    'plain not interested, sale known: the challenge carries the timing', res.get('line'))
chk(not cs.never_say(res['line'])[0] and not cs.fact_check(res['line'], 8, 'auction', '', '')[0],
    'and the timed challenge passes never_say and fact_check')
m = Model(reply('x', 'objection', 'close'))
res, st = run([T("Not interested.")], m, days=None, lane='filing')
chk(res.get('line') == cs.AI_CHALLENGE[0], 'no sale date: the challenge word for word', res.get('line'))
m = Model(reply('x', 'objection', 'close'))
res, st = run([T("No es que no me interesa.")], m, days=8, lang='es')
chk(res.get('line') == cs.AI_CHALLENGE[1], 'Spanish: the challenge word for word', res.get('line'))
m = Model(reply("Sorry for the repeat calls. Has anybody told you where the case actually stands?", 'objection', 'problem'))
res, st = run([T("How many times do I have to tell you people? I'm NOT interested.")], m, days=8)
chk(len(m.bodies) == 1 and 'FED UP' in U(m) and res.get('line', '').startswith('Sorry for the repeat calls'),
    'fed up + not interested: the model line with the fed-up move, not the canned challenge', res.get('line'))

# ------------------------------------------------------------------ 4. filters
chk(cs.never_say("Do you want to keep it or hand it over?")[0] == 'either_or', 'keep it or hand it over is an either/or')
chk(cs.never_say("Would you rather keep the house or sell it?")[0] == 'either_or', 'keep the house or sell it is an either/or')
chk(not cs.never_say("Is keeping it what you want?")[0], 'an assumed yes-or-no is clean')
chk(not cs.never_say("Would later today or first thing tomorrow work better?")[0], 'the time close is still the allowed either/or')
chk(cs.one_question("You did. So who's working on that modification right now, and is any of it in writing?")
    == "You did. So who's working on that modification right now?", 'a compound question keeps its first question')
chk(cs.one_question("Okay. Is it signed, and does it close before the date?") == "Okay. Is it signed, and does it close before the date?",
    'a short head (under four words) is left alone')
chk(cs.one_question("Got it. Later today or first thing tomorrow?") == "Got it. Later today or first thing tomorrow?",
    'the time close is left alone')
atty = cs.plan_hint('I have a lawyer handling it.', ['a'])
chk('in writing that the sale is stopped' in atty and 'only on an association lead' in atty,
    'the attorney beat asks for it in writing and names the association only on an association lead')

# every quoted fragment the new hints dictate passes the coach's own filters
Q = re.compile(r"(?<![A-Za-z])'([^\n]{12,}?)'(?![A-Za-z])")
for name, _, text in cs.EXPERT_HINTS:
    if name in ('fedup', 'covered', 'listed', 'story', 'silence', 'confused', 'hostile', 'interrogate', 'stacked'):
        for q in Q.findall(text):
            if len(q.split()) >= 4 and not q.lower().startswith(('do you know', 'did you know')):
                chk(not cs.never_say(q)[0] and not cs.fact_check(q, 12, 'auction', '', '')[0], 'clean: %s' % q[:60])

# the new playbook labels are wired (a "## " heading is not added, so core is unchanged)
labels = [x[0] for x in cs.PB_GROUPS]
for lab in (r"^they say it.s listed", r"^they.re fed up", r"^they say they.ll be fine"):
    chk(lab in labels, 'playbook group wired: %s' % lab)
sit, _ = cs.situational(["THEM: It's listed with a realtor, we'll sell before anything happens."], [], cs.playbook_parts())
chk('MARK-LISTED' in sit, 'a listed house pulls the listed group into SITUATIONAL')

print('\nALL OK' if not bad else '\n%d FAILED' % len(bad))
sys.exit(1 if bad else 0)
