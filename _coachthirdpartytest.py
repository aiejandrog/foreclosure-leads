"""Call Coach 12-07 16:48 call: a relative answered, and after a goodbye the coach pushed a booking.
Offline only: the model and the network are faked, keys are dummies, the playbook is a small invented note in a temp
folder, and every line here is written for the test (no real homeowner's words or names).

1. NOT THE OWNER: once the words say someone else answered, the coach gives only fixed lines whose one goal is the
   owner's number or a time he is home. No foreclosure, court, bank, sale words, no question about the owner's plans,
   no booking, no model call. The owner saying "speaking" turns it off; a spouse, a proxy who handles the owner's affairs,
   and an heir keep their own routes.
2. GOODBYE: words that end on a goodbye, from either side, get no new line (a signing-off voicemail still gets its line).
"""
import io
import os
import re
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix='coachtp_')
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
sys.path.insert(0, HERE)
import call_coach_server as cs  # noqa: E402

bad = []


def chk(c, m, extra=None):
    print(('ok   ' if c else 'FAIL ') + m + ('' if c or extra is None else '  | %s' % (extra,)))
    if not c:
        bad.append(m)


BOOK = ("HEARD: x\nTYPE: answer\nSTEP: close\nSAY: Five minutes with our senior advisor about the foreclosure, "
        "later today or first thing tomorrow?")


class Model:
    def __init__(self):
        self.calls = 0

    def __call__(self, body, key, st):
        self.calls += 1
        st['tries'] = st.get('tries', 0) + 1
        st['finish'] = ''
        return BOOK


def run(lines, asked=None, lang=''):
    st, m = {}, Model()
    with mock.patch.object(cs, '_ai_post', m), mock.patch.object(cs, 'venice_key', lambda: 'k'), \
            mock.patch.object(cs.sys, 'stderr', io.StringIO()):
        res = cs.ai_line(lines, lang, '', asked or [], 20, 'auction', '', stat=st)
    return res, st, m.calls


T = lambda t, spk='?': {'spk': spk, 'text': t}
BANNED = re.compile(r"foreclos|court|\bcase\b|auction|\bsale\b(?!,)|the bank|lender|equity|advisor|what time|today or tomorrow|"
                    r"hoping|plan for|want(?:s)? to do|keep the (?:house|place)|ejecuci|subasta|tribunal|asesor", re.I)
NOT_A_SALE = "it's not a sale"

# --- the 16:48 call, line by line (shape only, invented words)
call = [T("Hello? Hey, what's going on?"), T("Who's speaking? This is Alejandro."),
        T("This is about Marcus, I couldn't really get a hold of him.", 'them'),
        T("Sorry. Marcus who?")]
res, st, n = run(call)
line = res.get('line', '')
chk(st.get('third_party') == 1 and n == 0, 'a relative asking "Marcus who?" goes to the not-the-owner route, no model call',
    (st, n))
chk(line and ('number' in line or 'home' in line) and 'him' in line, 'the line asks for his number or when he is home', line)
chk(not BANNED.search(line.replace(NOT_A_SALE, '')), 'no foreclosure, court, bank, booking or plans words', line)

asked = [line]
res, st, n = run(call + [T("No. That's not true. That's just a scam.", 'them')], asked)
line2 = res.get('line', '')
chk(line2 and 'careful' in line2 and 'not asking you for anything' in line2 and n == 0,
    'scam from a relative: the careful line that leaves a message, no model call', line2)
chk(not BANNED.search(line2), 'the scam line has no banned words', line2)
chk(line2 != line, 'never the same line twice')

res, st, n = run(call + [T("That's just a scam."), T("Fine, I'll tell him you called.", 'them')], [line, line2])
chk('thank you' in res.get('line', '').lower() and n == 0, '"I\'ll tell him": thank them, message only', res)

res, st, n = run(call + [T("That's a scam."), T("Okay."), T("Whatever.")],
                 [line, line2, cs.tp_line(['him'], "I'll tell him", [])])
chk(not res.get('line') and st.get('why') == 'third_party_done' and n == 0, 'every line given: nothing new, no model call',
    (res, st.get('why')))

# the model is never asked in this route, so the old "what's he hoping happens with the place" can't come back
res, st, n = run(call + [T("He's not home right now.", 'them')], [line])
chk(n == 0 and not BANNED.search(res.get('line', '')), 'he is not home: still fixed, still clean', res)

# she / them pronouns
res, st, n = run([T("Is Dana there?", 'you'), T("She's not here, who is this?", 'them')])
chk("her" in res.get('line', '') and ' him' not in res.get('line', ''), 'she: the line says her', res)
res, st, n = run([T("Hi, I'm looking for the owner."), T("I'm the roommate, who are you looking for?", 'them')])
chk(res.get('line') and (' them' in res['line'] or 'their' in res['line']), 'no pronoun: them', res)

# Spanish
res, st, n = run([T("Busco al señor."), T("No está aquí, soy su hijo.", 'them')], lang='es')
chk(res.get('line', '').startswith('No se preocupe') and n == 0 and not BANNED.search(res['line'].replace('no es una venta', '')),
    'Spanish: the Spanish fixed line', res)

# --- turns the route OFF
res, st, n = run([T("Is Marcus there?", 'you'), T("Speaking, what's this about?", 'them')])
chk(not st.get('third_party') and n >= 1, 'the owner says "speaking": normal coach', (st, n))
res, st, n = run([T("Hi, about the property."), T("Calling for my husband? He handles the mortgage.", 'them')])
chk(not st.get('third_party'), 'a spouse is not routed here', st)
res, st, n = run([T("Is she there?", 'you'), T("She's not here, she's in a nursing home. I handle her bills.", 'them')])
chk(not st.get('third_party'), 'a proxy who handles her affairs keeps the proxy route', st)
res, st, n = run([T("Is he there?", 'you'), T("He passed away last year, I'm his son.", 'them')])
chk(not st.get('third_party'), 'an heir keeps the deceased route', st)
res, st, n = run([T("Hi, it's Alejandro with Biscayne Solutions Group."), T("Sorry who? What company?", 'them')])
chk(not st.get('third_party'), '"sorry who?" from the owner is not a relative', st)
res, st, n = run([T("Hi, it's Alejandro with Biscayne Solutions Group."), T("Yeah who? What is this?", 'them')])
chk(not st.get('third_party'), '"yeah who?" is not a relative either', st)

# --- GOODBYE
for bye in ("K. Have a good day. Bye.", "That's just a scam. Have a good day.", "Okay, goodbye!", "Take care.",
            "Bye bye.", "Que tenga buen día.", "Adiós."):
    res, st, n = run([T("Hi, it's Alejandro with Biscayne Solutions Group, about the property."), T(bye, 'them')])
    chk(not res.get('line') and st.get('why') == 'goodbye' and n == 0, 'goodbye, no new line: ' + bye, (res, st.get('why')))
res, st, n = run([T("Five minutes with our senior advisor, later today?"), T("Alright, have a good one.", 'you')])
chk(not res.get('line') and st.get('why') == 'goodbye', "the caller's own goodbye: nothing either", (res, st))
res, st, n = run(call + [T("That's a scam. Have a good day. Bye.", 'them')], [line])
chk(not res.get('line') and st.get('why') == 'goodbye', 'goodbye beats the not-the-owner route', (res, st))
res, st, n = run([T("Hi, about the property."), T("Have a good day but what is this about?", 'them')])
chk(st.get('why') != 'goodbye', 'a goodbye mid-sentence followed by a question is not a goodbye', st)
res, st, n = run([T("Hi, about the property."), T("Take me off your list. Bye.", 'them')])
chk(st.get('dnc') == 1 and res.get('line'), 'take me off the list, bye: the do-not-call line still shows', (res, st))
res, st, n = run([T("Hi."), T("You've reached the voicemail of 3 0 5. Please leave a message after the tone. Have a great day.",
                                 'them')])
chk(st.get('why') != 'goodbye', 'a voicemail greeting that signs off is not a goodbye', (res, st.get('why')))
chk(not cs._AI_BYE.search("I'll be bye the house later"), 'bye inside a sentence is not a goodbye')
chk(not cs._AI_BYE.search("Standby."), 'standby is not bye')

print('\n%d failed' % len(bad) if bad else '\nall passed')
sys.exit(1 if bad else 0)
