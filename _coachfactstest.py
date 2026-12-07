"""_coachfactstest -- Call Coach fact_check: facts the coach was never given (replay grader, 2026-11-19).

Run:  python _coachfactstest.py   (offline; no model, no network)

The replay grader's top failure classes: a sale date when none is known, the advisor's availability, a clock
time nobody said, equity that is not verified, soft outcome promises, the advisor going to court himself.
Pins each rule, its allowed twin, and that no quoted line in the playbook trips fact_check on a lead with
a known sale and verified equity.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import call_coach_server as S  # noqa: E402

FAILS = []


def rec(name, ok, extra=''):
    print(('ok   ' if ok else 'FAIL ') + name + ((' | ' + str(extra)[:300]) if extra and not ok else ''))
    if not ok:
        FAILS.append(name)


CASES = [
    ("He's open at ten tomorrow, does that work?", None, "", "", "", "availability"),
    ("Later today or first thing tomorrow, which works better?", None, "", "", "", ""),
    ("Perfect, four o'clock it is.", None, "", "", "can you do four", ""),
    ("Perfect, four o'clock it is.", None, "", "", "call me later", "time"),
    ("Perfect, three o'clock it is.", None, "", "", "call me at 3 pm", ""),
    ("Great, three thirty then.", None, "", "", "how about 3:30", ""),
    ("Great, at ten then.", None, "", "", "my case number is 2026", "time"),
    ("Before that sale date comes, let's get you five minutes with him.", None, "", "", "", "sale_date"),
    ("Before that sale date comes, let's get you five minutes with him.", 12, "fc", "", "", ""),
    ("Before the auction, let's talk.", None, "", "", "they said the auction is soon", ""),
    ("Before the auction, let's talk.", 12, "filing", "", "", "sale_date"),
    ("With all that equity, he'll show you options.", 12, "fc", "", "", "equity"),
    ("With all that equity, he'll show you options.", 12, "fc", "verified", "", ""),
    (S.AI_CHALLENGE[0], 12, "fc", "", "", ""),
    (S.AI_CHALLENGE[1], 12, "fc", "", "", ""),
    (S.AI_CHALLENGE_EQ[0], 12, "fc", "", "", "equity"),       # the equity version is only for a verified lead
    (S.AI_CHALLENGE_EQ[0], 12, "fc", "verified", "", ""),
    ("Whatever you've got in the place, he'll go over it.", 12, "fc", "", "", ""),
    ("He'll ask the court for more time for you.", 12, "fc", "", "", "advisor_acts"),
    ("One option is to ask the court for more time, he'll walk you through it.", 12, "fc", "", "", ""),
    ("He makes sure the sale closes and you walk away clean.", 12, "fc", "", "", "promise"),
    ("You'll keep the house, don't worry.", 12, "fc", "", "", "promise"),
    ("Options to keep the house are what he lays out.", 12, "fc", "", "", ""),
    ("He'll get this handled for you.", 12, "fc", "", "", "promise"),
    ("He's got ten tomorrow morning open.", 12, "fc", "", "", "availability"),
    ("I've got him free later today.", 12, "fc", "", "", "availability"),
    ("He's got more than thirty years doing this, and he's free of charge.", 12, "fc", "", "", ""),
    ("He calls you ten tomorrow.", 12, "fc", "", "", "time"),
    ("There's a way out with money in your pocket.", 12, "fc", "", "", "equity"),
    # Audit 2026-11-29: the CHECKMATE example promised an offer and no gate caught it.
    ("An offer is exactly what he brings. How does ten tomorrow morning sound?", 12, "fc", "", "ten tomorrow", "promise"),
    ("He brings the offer. How does ten sound?", 12, "fc", "", "ten", "promise"),
    ("He will bring you an offer.", 12, "fc", "", "", "promise"),
    ("He’ll bring you a cash offer.", 12, "fc", "", "", "promise"),
    ("We'll get you an offer this week.", 12, "fc", "", "", "promise"),
    ("She'll get an offer from the bank, you said?", 12, "fc", "", "", ""),
    ("Whether a buyer makes sense is exactly what he lays out.", 12, "fc", "", "", ""),
    ("That is exactly what he looks at.", 12, "fc", "", "", ""),
    # sale timing must agree with the real date (audit r1 hardcoded-about-a-week)
    ("Another day could be after the sale. It's in about a week.", 45, "fc", "", "", "sale_timing"),
    ("A week out, under control means it's in writing. Is it in writing?", 45, "fc", "", "", "sale_timing"),
    ("The sale is set for next week, so let's get you five minutes.", 60, "fc", "", "", "sale_timing"),
    ("The sale is in about two months, plenty of time to look at it.", 4, "fc", "", "", "sale_timing"),
    ("Another day could be after the sale. It's in about a week.", 8, "fc", "", "", ""),
    ("The sale is in about two months, so five minutes now.", 45, "fc", "", "", ""),
    ("The sale is in about a month, so five minutes now.", 45, "fc", "", "", ""),
    ("It's in about a week, you said, so five minutes now.", 45, "fc", "", "they told me about a week", ""),
    ("He can tell you before you lose a month finding out.", 5, "fc", "", "", ""),
    ("I'm probably the only call you get this week that isn't buying.", 45, "fc", "", "", ""),
]
for line, d, lane, eq, conv, want in CASES:
    got = S.fact_check(line, d, lane, eq, conv)[0]
    rec('%-14s %s' % (want or 'allowed', line[:70]), got == want, got)

rec('two questions keep the statement and the last question',
    S.one_question("Got it. What's the plan? And how much of it is in writing?") == "Got it. And how much of it is in writing?")
rec('one question is left alone', S.one_question("That makes sense. Later today or first thing tomorrow?") == "That makes sense. Later today or first thing tomorrow?")
pb = S.playbook_text() or ''
quoted = [q for q in re.findall(r'"([^"]{12,300})"', pb)]
hits = [(q, S.fact_check(q, 12, 'fc', 'verified', q)) for q in quoted]
hits = [(q, h) for q, h in hits if h[0]]
rec('no quoted playbook line trips fact_check on a dated, verified lead (%d checked)' % len(quoted), not hits,
    [(q[:60], h[0]) for q, h in hits[:5]])
src = open(os.path.join(HERE, 'call_coach_server.py'), encoding='utf-8').read()
rec('ai_line checks every line with never_say AND fact_check', 'return r if r[0] else fact_check(line, days, lane, eq, _convo)' in src
    and src.count('check(res["line"])') >= 2)

# STILL READING: the caller is reading the line on his screen, so no model call and the screen stays.
_calls = []
_orig = S._ai_post
S._ai_post = lambda *a, **k: _calls.append(1) or (_ for _ in ()).throw(RuntimeError('model called'))
_shown = "Makes sense. Would later today or first thing tomorrow work better for the five minutes with our senior advisor?"
try:
    _r = S.ai_line([{'spk': 'them', 'text': 'I guess so.'},
                    {'spk': 'me', 'text': 'Makes sense would later today or first thing tomorrow work better for the five minutes with our senior advisor'}],
                   shown=_shown, asked=[_shown], stat={})
except Exception as _e:
    _r = {'err': str(_e)}
S._ai_post = _orig
print(('ok   ' if (_r == {} and not _calls) else 'FAIL ') + 'caller still reading the coach line: nothing new, no model call')
if not (_r == {} and not _calls):
    FAILS.append('still reading')

rec('an invented time in the ask is swapped for the standing ask, not dropped',
    S.repair_time("I hear you. How does ten tomorrow sound?") == "I hear you. Would later today or first thing tomorrow work better?")
rec('an availability claim is swapped too',
    S.repair_time("Got it. He's got ten tomorrow morning open, does that work?") == "Got it. Would later today or first thing tomorrow work better?")
rec('a time the homeowner gave is left alone',
    S.repair_time("Perfect, three o'clock it is. Save my number.", "call me at 3 pm") == "Perfect, three o'clock it is. Save my number.")
rec('a clean line is left alone', S.repair_time("Makes sense. Later today or first thing tomorrow?") == "Makes sense. Later today or first thing tomorrow?")

# R1-1: the coach's own sale_in_words() wording must pass the sale_timing rule at every distance.
_bad = [d for d in range(0, 201)
        if S.fact_check('The sale is %s, so there is time to look at options.' % S.sale_in_words(d), d, 'fc')[0]]
rec("sale_in_words(d) wording passes fact_check for d in 0..200", not _bad, _bad[:10])
rec("'more than two months out' on a sale 20 days away is still wrong",
    S.fact_check('The sale is more than two months out.', 20, 'fc')[0] == 'sale_timing')

# R2-2: the 'handled' reframe and the opener must not tell a no-sale lead that a sale is coming.
rec("'With the sale coming' on a filing lane is a sale_date claim",
    S.fact_check("With the sale coming, under control means it's in writing.", None, 'filing')[0] == 'sale_date')
rec("'there's a sale date set on your place' with no sale is a sale_date claim",
    S.fact_check("I'm calling because there's a sale date set on your place.", None, '')[0] == 'sale_date')
rec("'With the sale coming' is fine when a sale is known",
    S.fact_check("With the sale coming, under control means it's in writing.", 30, 'fc')[0] == '')

# R2-1: a Spanish do-not-call request is a stop, so the coach's Spanish goodbye is not re-asked.
for _q in ('deje de llamarme', 'no me vuelva a llamar', 'no quiero que me llamen mas', 'borreme de su lista',
           'no me contacte', 'pare de llamar', 'basta', 'no más, gracias', 'sáqueme de su lista'):
    rec('Spanish stop recognized: ' + _q, bool(S._AI_STOP.search(_q)))
rec("'no hay problema' is not a stop", not S._AI_STOP.search('no hay problema, llámeme mañana'))
_calls = []
_ok, _okey = S._ai_post, S.venice_key
S.venice_key = lambda: 'test'
S._ai_post = lambda *a, **k: (_calls.append(1) or
                              "STEP: close\nTYPE: stop\nHEARD: deje de llamarme\nSAY: Entendido. Lo dejo tranquilo, no lo vuelvo a llamar.")
try:
    _r = S.ai_line([{'spk': 'them', 'text': 'Deje de llamarme, por favor.'}], lang='es', stat={})
except Exception as _e:
    _r = {'err': str(_e)}
S._ai_post, S.venice_key = _ok, _okey
rec("'deje de llamarme' is the fixed Spanish stop line, no model call, not re-asked (r9-r4 DNC route)",
    len(_calls) == 0 and _r.get('type') == 'stop' and _r.get('line') == S.AI_DNC_LINE[1], (_calls, _r))
print('\n%d failure(s)' % len(FAILS) if FAILS else '\nall passed')
sys.exit(1 if FAILS else 0)
