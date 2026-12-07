"""Call Coach 12-07: does the coach HEAR every kind of objection, and are its own fixed words clean? Offline only.

1. Every class of the 12-07 call corpus (42 kinds, English and Spanish, stacked, sarcastic, buried) said in
   SYNTHETIC words through live_topics(): the right topics come on, and situational() hands over the matching
   "part two" playbook group.
2. Every line the code itself writes or dictates (reframes, hints, the challenge, closes, the voicemail, wrong-number
   and walk-away lines) passes never_say() and fact_check() on a verified AND an unverified lead. The 12-07 audit
   found the coach's own lawyer line failing both, on every first lawyer objection.
3. The fixed routes: voicemail / screener / dead number / wrong number (no model call), half a turn waits, the
   caller's own question waits, "a later time" is not a booking, "up front" gets the pay answer, the expert move for
   each new class reaches the prompt, the five minutes is named before any close, a move made twice is not made a
   third time, the opener trim keeps the sentence its question points at, exit questions are caught.

The model and the network are faked; keys are dummies; the playbook is a small invented note in a temp folder.
Nothing here is a real homeowner's words.
"""
import io
import os
import re
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix='coachhear_')
PB = os.path.join(TMP, 'pb.md')
LABELS = [
    "They already paid, caught up, or say it was an error", "They have to go, or want to hang up",
    "They don't know what's going to happen", "They say the owner passed away, or it's in probate",
    "They say wrong number, or that's not me", "They rent the place", "They ask how you got their number",
    "They want it mailed or emailed", "They ask if you're a lawyer", "They curse at you", "They're sarcastic",
    "They're annoyed you said it again", "They can't hear, or they're confused", "They grill you (licensed, your boss)",
    "They ask for a guarantee", "They want an offer or your price", "They ask how it works, or tell you what they want",
    "They stack two or three objections at once", "They answer for the owner", "They switch to Spanish",
    "They say they can't afford anything", "They say the house is not in foreclosure",
    "They say call me next week", "They tell you to stop calling", "They go quiet, or only say mm",
]
with open(PB, 'w', encoding='utf-8') as f:
    f.write('---\ndate: x\n---\n\n# For people\n\n---\n\n'
            '## What this call sells\nSELLS five minutes with the senior advisor.\n\n'
            '## Never say\n- A promised outcome. "Options," never "we\'ll save your home."\n\n'
            '## How the caller talks\n- Slow.\n\n'
            "## Jesse's own lines, part two: every objection (test)\n\nIntro paragraph.\n\n"
            + ''.join('%s:\n- MARK-%02d the move.\n\n' % (lab, i) for i, lab in enumerate(LABELS))
            + "## Jesse's own lines, from the sessions\n\nAn attorney:\n- OLDATTY keep him.\n")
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


# ------------------------------------------------------------------ 1. hearing: class -> topics -> playbook group
# (class, synthetic words, topics of which at least one must be on, label index in LABELS or None, topics that must be off)
HEAR = [
    ('already_handled', "We've got the whole thing handled, thanks.", {'handled'}, None, ()),
    ('busy_callback', "I'm at work right now, I can't talk.", {'busy'}, None, ()),
    ('has_attorney', 'My attorney is taking care of all of it.', {'attorney'}, None, ()),
    ('not_interested', 'Nah, not interested at all.', {'notint'}, None, ()),
    ('bank_working', 'The bank put me on a forbearance plan.', {'bank'}, None, ()),
    ('pitch_request', 'So what exactly are you guys offering me?', {'value'}, None, ()),
    ('third_party_relative', "It's my grandmother's house, I can't decide anything.", {'proxy'}, 18, ()),
    ('selling_listed', 'We already have it listed with an agent.', {'realtor'}, None, ()),
    ('fee_catch', 'Do you charge anything up front?', {'pay'}, 20, ()),
    ('wants_offer_price', 'Just tell me, how much would you give me for it?', {'offer'}, 15, ()),
    ('paid_off_reinstated', "We already paid it, we're current now.", {'paidoff'}, 0, ()),
    ('scam_legit', 'This sounds like a scam to me.', {'scam'}, None, ()),
    ('source_how_got_number', 'Who gave you this number anyway?', {'source'}, 6, ()),
    ('time_negotiation', "Three isn't going to work for me.", {'time'}, None, ()),
    ('apathy_let_it_go', "Whatever happens happens, I'm over it.", {'giveup'}, None, ()),
    ('who_is_this', "Who's calling, please?", {'scam'}, None, ()),
    ('many_callers_distrust', 'Another company already called me about this.', {'others'}, None, ()),
    ('denial_not_in_foreclosure', "My house is paid off, there's no foreclosure on it.", {'wronghouse'}, 21, ()),
    ('stacked_double', "I'm busy, I have an attorney, and I don't trust you.", {'stacked'}, 17, ()),
    ('hostile_profanity', 'Go to hell, you vultures.', {'hostile'}, 9, ()),
    ('want_pain_reveal', "I'd like to keep it, I have three kids.", {'want'}, 16, ()),
    ('buying_signal', 'Okay, so how does this work?', {'howworks'}, 16, ()),
    ('cant_afford', "I don't have a dime to pay anybody.", {'pay'}, 20, ()),
    ('exit_attempt', "I'm going to hang up now, have a nice day.", {'leaving'}, 1, ()),
    ('wrong_person_number', "You've got the wrong number.", {'wrongnum'}, 4, ('wronghouse',)),
    ('send_info', 'Just email me the info.', {'sendinfo'}, 7, ()),
    ('tenant', "I'm just the tenant here.", {'tenant'}, 5, ()),
    ('stop_calling_dnc', "If you call again I'm reporting you.", {'stop'}, 23, ()),
    ('deceased_probate', "The owner died last spring, it's in probate.", {'deceased'}, 3, ()),
    ('privacy_pushback', "Why do you need to know that? That's personal.", {'business'}, None, ()),
    ('repetition_annoyance', 'You already said that.', {'repeat'}, 11, ()),
    ('divorce_coowner', "We're going through a divorce and she's still on the title.", {'spouse', 'fear'}, None, ()),
    ('interrogates_caller', "Are you licensed? Who's your boss?", {'interrogate'}, 13, ()),
    ('rambling_buried', 'Well I lost my job and then my mom got sick and the bank kept sending letters and honestly '
                        'I just want to keep the house for my kids.', {'want'}, 16, ()),
    ('rambling_buried', 'Yeah yeah it is fine, my lawyer has it, anyway what was it you wanted?', {'attorney'}, None, ()),
    ('are_you_a_lawyer', 'Wait, are you an attorney?', {'arelawyer'}, 8, ('attorney',)),
    ('callback_later_date', 'Call me back next month.', {'busy'}, 22, ()),
    ('bankruptcy_plan', "I'll just file chapter thirteen.", {'bankruptcy'}, None, ()),
    ('language_switch_es', 'No hablo mucho inglés, ¿habla español?', {'spanish'}, 19, ()),
    ('silence_minimal', 'Mm.', {'silence'}, 24, ()),
    ('elderly_confused', "What? I can't hear you, say that again.", {'confused'}, 12, ()),
    ('sarcasm', 'Oh great, you must be a saint.', {'sarcasm'}, 10, ()),
    ('sarcasm', "Oh sure, you're the good guy. And how much does that cost me?", {'sarcasm', 'pay'}, None, ()),
    ('promise_test', 'Can you guarantee it, yes or no?', {'promiseq'}, 14, ()),
    ('unsure', "Honestly I don't know what's going to happen.", {'unsure'}, 2, ()),
    # Spanish
    ('busy_es', 'Estoy manejando, no puedo hablar.', {'busy'}, None, ()),
    ('attorney_es', 'Ya tengo abogado.', {'attorney'}, None, ()),
    ('notint_es', 'No me interesa.', {'notint'}, None, ()),
    ('paid_es', 'Ya pagué todo lo atrasado.', {'paidoff'}, 0, ()),
    ('pay_es', '¿Cuánto cobran ustedes?', {'pay'}, None, ()),
    ('scam_es', 'Esto es una estafa.', {'scam'}, None, ()),
    ('source_es', '¿De dónde sacó mi número?', {'source'}, 6, ()),
    ('proxy_es', 'La casa es de mi abuela.', {'proxy'}, 18, ()),
    ('giveup_es', 'Que se la lleven, ya no me importa.', {'giveup'}, None, ()),
    ('deceased_es', 'Mi papá falleció.', {'deceased'}, 3, ()),
    ('tenant_es', 'Yo nada más rento aquí.', {'tenant'}, 5, ()),
    ('offer_es', '¿Ustedes compran casas? ¿Cuánto me dan?', {'offer'}, 15, ()),
    ('sendinfo_es', 'Mándeme algo por correo.', {'sendinfo'}, 7, ()),
    ('bankruptcy_es', 'Me voy a declarar en bancarrota.', {'bankruptcy'}, None, ()),
    ('hostile_es', 'Váyase al carajo.', {'hostile'}, 9, ()),
    ('wrongnum_es', 'Número equivocado.', {'wrongnum'}, 4, ()),
]
for cls, said, want, lab, off in HEAR:
    rows = ['CALLER: Hi, this is the caller.', 'THEM: ' + said]
    on = cs.live_topics(rows, ['a', 'b', 'c'])
    chk(bool(on & want), 'hears %s -> %s' % (cls, '/'.join(sorted(want))), sorted(on - {'always'}))
    for k in off:
        chk(k not in on, 'and %s is not read as %s' % (cls, k), sorted(on))
    if lab is not None:
        txt, picked = cs.situational(rows, ['a', 'b', 'c'])
        chk('MARK-%02d' % lab in txt, '  %s brings its part-two playbook group (%s)' % (cls, LABELS[lab][:40]), picked)

# the classes routed nowhere before 12-07 must not fall back to nothing
on = cs.live_topics(['THEM: Could I ring you back at a later time?'], ['a', 'b'])
chk('time' not in on and 'busy' in on, '"a later time" is a stall (busy), not a day', sorted(on))
chk(cs.mate_hint('Could I ring you back at a later time?', ['Five minutes with our senior advisor. Later today or first thing tomorrow?']) == '',
    '"a later time" after the ask is not booked as a time')
chk('THEY GAVE YOU A DAY' in cs.mate_hint('Later today works.', ['Five minutes. Later today or first thing tomorrow?']),
    '"later today" still books')
chk(cs._AI_PAYQ.search('Is there a payment up front with you people?'), '"up front" is a pay question (the pay answer rides along)')
# "?" rows that are the caller's ad-libs do not drive the topics when a THEM row is recent
on = cs.live_topics(['THEM: I really have to go.', '?: Have you spoken with a lawyer about it?'], ['a', 'b'])
chk('attorney' not in on, "the caller's own lawyer question does not pull the attorney reframe", sorted(on))

# ------------------------------------------------------------------ 2. the coach's own words pass its own filters
QUOTE = re.compile(r"(?<![A-Za-z])'([^\n]{12,}?)'(?![A-Za-z])")


def quoted(text):
    return [q for q in QUOTE.findall(text) if len(q.split()) >= 4]


lines = []
for blob in (cs.AI_SIT_REFRAMES, cs.AI_SIT_PLANHOLE, cs.AI_SIT_BUSYVOICE):
    lines += quoted(blob)
lines += [ln.split(': ', 1)[1] for ln in cs.AI_SIT_SHAPE.splitlines()[1:] if ': ' in ln]
lines += list(cs.AI_CHALLENGE) + list(cs.AI_CLOSES) + list(cs.WALKAWAY) + list(cs.AI_BK_FILED) + list(cs.AI_WIT_NOT)
lines += [x for v in cs.AI_VM_LINES.values() for x in v] + list(cs.AI_WRONGNUM)
for _, _, text in cs.EXPERT_HINTS:
    lines += quoted(text)
hints = [cs.plan_hint('I have a lawyer on it.', ['a']), cs.plan_hint('Who is your lawyer talking to?', ['money problem']),
         cs.mate_hint('I want to sell it.', ['a']), cs.plan_hint("I'm busy.", ['a']), cs.plan_hint('What can you even do?', ['a'])]
for h in hints:
    lines += quoted(h)
chk(len(lines) > 45, 'collected the hard-coded lines (%d)' % len(lines))
for eq in ('verified', ''):
    for ln in lines:
        r = cs.never_say(ln)
        f = cs.fact_check(ln, 12, 'auction', eq, '')
        chk(not r[0] and not f[0], 'clean on a%s lead: %s' % (' verified' if eq else 'n unverified', ln[:70]), (r[0], f[0]))
for ln in cs.AI_CHALLENGE_EQ:
    chk(not cs.never_say(ln)[0] and not cs.fact_check(ln, 12, 'auction', 'verified', '')[0], 'the equity challenge is clean on a verified lead')
atty = cs.plan_hint('I have a lawyer handling it.', ['a'])
chk('crime' not in atty.lower() and 'your equity' not in atty.lower() and "whatever you've got in the place" in atty,
    'the first-lawyer beats carry no crime line and no unverified equity', atty)
chk('crime' not in cs.AI_SIT_REFRAMES.lower(), 'the lawyer reframe carries no crime line')
cm = cs.mate_hint('Honestly I just want to sell it.', ['a'])
chk('Five minutes with our senior advisor' in cm and 'whether that is a real option' in cm and 'exactly what he does' not in cm,
    'CHECKMATE names the five minutes and the want as an option, never "exactly what he does"', cm)

# ------------------------------------------------------------------ 3. filters and fixed routes
for ln, rule in [('Selling is exactly what he handles, he brings the buyers and gets it closed.', 'promise'),
                 ("It's exactly what he does. Later today or first thing tomorrow?", 'promise'),
                 ("I'll line it up with your lawyer's schedule too.", 'promise')]:
    chk(cs.fact_check(ln, 12, 'auction', 'verified', '')[0] == rule, 'promise wording caught: %s' % ln[:50])
chk(not cs.fact_check('If selling is the move, he brings buyers who show up with money, not stories.', 12, 'auction', 'verified', '')[0],
    'the wit line about buyers who show up with money still passes')
for ln in ['Hey, it is Alejandro with Biscayne. Is now a bad time?', 'Got a quick second?', 'Is this an okay time?']:
    chk(cs.never_say(ln)[0] == 'exit_q', 'exit question caught: %s' % ln)
chk(cs.never_say('Is now a bad time, or should I call back?')[0] == 'either_or', 'the either/or form keeps its own rule')
chk(not cs.never_say('Did you know about that?')[0], 'the case question passes')
op = ("Hey, it's Alejandro with Biscayne Solutions Group. I'm not the bank and I'm not a we-buy-houses guy. I don't even have "
      "a sign on a telephone pole, and nobody is paying me to bother you today either. I'm calling because there's a case filed "
      "on your place. Did you know about that?")
t = cs.trim_line(op, 40)
chk("case filed on your place" in t and t.endswith('Did you know about that?') and len(t.split()) <= 40,
    'the trim keeps the sentence the question points at', t)
chk(cs.no_praise("Okay, so if it's settled, good. Who's making sure it gets cleared?") == "Who's making sure it gets cleared?",
    'no_praise drops a conditional clause it left standing alone')
chk(cs.no_praise("Check us out, that's smart. Our advisor calls you.") == 'Check us out. Our advisor calls you.',
    'no_praise still cuts plain praise')
fam = cs.spent_families(["What happens if the check lands a day late?", "And if the bank says no first, what's your move?",
                         "Okay."])
chk(fam == ['consequence'], 'two reworded consequence questions spend the move', fam)
chk('MOVES USED UP' in cs.variety_note(["What if it comes a day late, what then?", "So what's plan B if they say no?"]),
    'a spent move is named in the prompt')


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


def run(lines, model, asked=None, shown='', lang='', eq=''):
    st, err = {}, io.StringIO()
    with mock.patch.object(cs, '_ai_post', model), mock.patch.object(cs, 'venice_key', lambda: 'k'), \
            mock.patch.object(cs.sys, 'stderr', err):
        res = cs.ai_line(lines, lang, shown, asked or [], 12, 'auction', eq, stat=st)
    return res, st


T = lambda t, spk='them': {'spk': spk, 'text': t}
U = lambda m: m.bodies[0]['messages'][1]['content'] if m.bodies else ''

for said, kind in [('Your call has been forwarded to an automated voice messaging system.', 'voicemail'),
                   ('Please leave your message after the tone.', 'voicemail'),
                   ('Please record your name and reason for calling.', 'screen'),
                   ("Hi, the person you're calling is using a screening service from Google. Go ahead and say your name.", 'screen')]:
    m = Model(reply('Did you know about the case?', 'unclear', 'opener'))
    res, st = run([T(said, '')], m)
    chk(not m.bodies and res.get('vm') == kind and res.get('line') and st.get('vm') == kind,
        '%s answered with the fixed %s line, no model call: %s' % (kind, kind, said[:40]), res)
m = Model(reply('x'))
res, st = run([T('The number you have dialed is not in service.', '')], m)
chk(not m.bodies and res == {} and st.get('why') == 'dead_number', 'a dead number: nothing shown, no model call', st.get('why'))
m = Model(reply('x'))
res, st = run([T("He is not available, and I need to get off the phone.")], m)
chk(not res.get('vm') and res.get('line'), 'a person saying "not available" is not a voicemail')
# 12-07 16:48: "HE is not available" is someone other than the owner: the not-the-owner line, no booking push.
chk(st.get('third_party') == 1 and not m.bodies and 'advisor' not in res.get('line', ''),
    'and, being someone other than the owner, gets the owner-contact line, not a booking', res)
m = Model(reply('x'))
res, st = run([T("Nope, nobody here by that name, wrong number.")], m)
chk(not m.bodies and res.get('line') == cs.AI_WRONGNUM[0] and res.get('type') == 'stop', 'wrong number: the polite exit, no model call', res)
chk(not re.search(r'\bor\b', cs.AI_WRONGNUM[0]), 'the wrong-number exit has no either/or')
for half in ['Tomorrow at', 'Yeah, maybe around the']:
    m = Model(reply('What time tomorrow works best for you?', 'time', 'booked'))
    res, st = run([T('Five minutes with our senior advisor. Later today or first thing tomorrow?', 'you'), T(half)], m)
    chk(not m.bodies and st.get('why') == 'wait', 'half a turn waits for the rest: %r' % half, st.get('why'))
m = Model(reply('x'))
res, st = run([T('I have to hang up.'), T('Have you spoken with a lawyer about this?', '')], m)
chk(not m.bodies and st.get('why') == 'wait', "the caller's own question (labelled ?) waits for the homeowner", st.get('why'))

EXPECT = [("I already paid it, the check is posting.", 'ALREADY PAID'), ("I don't know what's going to happen.", "DON'T KNOW WHAT HAPPENS"),
          ('My dad passed away, it was his house.', 'PASSED AWAY'), ("I'm just renting here.", 'THEY RENT'),
          ('Are you a lawyer?', 'ARE A LAWYER'), ("Can you guarantee you'll stop the sale?", 'GUARANTEE'),
          ('What the hell do you want? Make it quick.', 'ANGRY OR CURSING'), ('How did you get my number?', 'HOW YOU GOT'),
          ('Just mail me something.', 'MAILED OR EMAILED'), ('You already said that.', 'SAID IT AGAIN'),
          ('Oh great, another guy who wants to save me.', 'SARCASTIC'), ("Are you licensed? What's your last name?", 'GRILLING'),
          ("I'm not giving you her number.", 'ANSWERING FOR THE OWNER'), ("What? I don't understand.", 'DID NOT HEAR'),
          ('Okay, so how does this work?', 'LEANING IN'), ("I'm busy, I have an attorney, and I don't trust you people.", 'STACKED')]
# r9-r4: "If you call me again I'm reporting you" no longer reaches the model at all: the DNC route answers it (below).
for said, mark in EXPECT:
    m = Model(reply('Okay. Who handles it now?', 'objection', 'situation'))
    res, st = run([T('Hi, this is the caller about the property.', 'you'), T(said)], m, asked=['a', 'b'])
    chk(mark in U(m), 'the expert move reaches the prompt: %s' % said[:45], st.get('expert'))
m = Model(reply('Understood, I will make a note of it. Sorry for the bother, goodbye.', 'stop', 'close'))
res, st = run([T("If you call me again I'm reporting you.")], m)
chk(res.get('line', '') == cs.AI_DNC_LINE[0] and len(m.bodies) == 0, 'a do-not-call in other words ends the call: fixed line, no model call (r9-r4)', res)
m = Model(reply('Claro. Le habla Alejandro.', 'answer', 'opener'))
res, st = run([T('Sorry, my English no good. Habla español?')], m)
chk('Write the SAY line in Spanish.' in U(m), 'asking for Spanish switches the line to Spanish')
m = Model(reply('Later today or first thing tomorrow?', 'question', 'close'))
res, st = run([T('Okay, go on.')], m, asked=['Did you know about the case?'])
chk(res.get('line', '').startswith('Five minutes with our senior advisor.'), 'a close before the five minutes was named gets it named first', res)
m = Model(reply('Later today or first thing tomorrow?', 'question', 'close'))
res, st = run([T('Okay, go on.')], m, asked=['Five minutes with our senior advisor would cover it.'])
chk(res.get('line') == 'Later today or first thing tomorrow?', 'and not when it was already said', res)
m = Model(reply("And what if the money lands a day late, what's your move?", 'question', 'consequence'),
          reply("Who on your side is actually talking to the bank about what you owe?", 'question', 'problem'))
res, st = run([T('We are getting the money from family.')], m,
              asked=['What happens if the check comes a day late?', "So what's plan B if it falls through?"])
chk(len(m.bodies) == 2 and 'talking to the bank' in res.get('line', '') and st.get('family'),
    'a move made twice is asked again, not shown a third time', res)

for ln in ['Selling first means your equity goes to you, not the auction.', 'You could walk away with money in hand.',
           'The equity you have built in the house is the point.']:
    o = cs.repair_equity(ln, '')
    chk(not cs.fact_check(o, 8, 'hoa', '', '')[0] and o[:1].isupper(), 'equity words repaired on an unverified lead: %s' % o)
chk(cs.repair_equity('Your equity stays yours.', 'verified') == 'Your equity stays yours.', 'and left alone on a verified lead')
chk(cs.plan_hint("Sorry, what is this call about? I still do not see how you would help.", ['a']).startswith('\n\nTHEY ASKED WHAT THEY GET'),
    '"how you would help" is a what-do-I-get question')
chk('CHECKMATE' in cs.mate_hint('Mostly I want to make some money out of the place.', ['a']), 'wanting money out of it is the close')

m = Model(reply('That is exactly what he does. Five minutes with our senior advisor. Would later today or first thing tomorrow work better?',
                'answer', 'close'))
res, st = run([T('So it would be like a safety net for us?')], m, asked=['What would change all of that for you?'])
chk(res.get('line', '').startswith('That is exactly what he looks at.') and len(m.bodies) == 1,
    '"exactly what he does" is swapped for "looks at" in code, no blank and no re-ask', res)

print('\nALL OK' if not bad else '\n%d FAILED' % len(bad))
sys.exit(1 if bad else 0)
