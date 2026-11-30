"""Call Coach r8: four guards tightened (either/or exits, promised outcomes, bank/lender authority, a filed
bankruptcy). Offline only, invented lines only. Every probe must be CAUGHT; every control must PASS."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import call_coach_server as C

PB = {"nums": [], "never": []}   # no playbook: only the fixed rules are under test
passed = failed = 0


def check(ok, label):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + label)
    else:
        failed += 1
        print("FAIL " + label)


def rule(line):
    return C.never_say(line, PB)[0]


CAUGHT = {
    "either_or": [
        "Should I call you back another time, or would you rather pass?",
        "Is now a bad time, or should I call back?",
        "Are you open to it, or are you all set?",
        "Do you want the five minutes or is it not worth it to you?",
        "Can we set up the five minutes, or is this a bad time?",
        "Are you interested or not?",
    ],
    "promise": [
        "He can help you save your home.",
        "Let's save your home.",
        "He'll get you a loan.",
        "You'll qualify for a refinance.",
        "He can get you approved.",
        "He'll make you an offer.",
        "We'll get you more time.",
        "He'll get the sale cancelled.",
        "You will not lose the house.",
        "We're going to save the house.",
        "We’re going to save the house.",
        "Le ayudamos a salvar su casa.",
        "We'll save your home.",
    ],
    "authority": [
        "I'm calling from your mortgage company.",
        "We work with your lender.",
        "I'm calling on behalf of your servicer.",
        "I work for the bank.",
        "Llamo de parte del banco.",
        "I'm calling from the bank.",
    ],
}
for want, lines in CAUGHT.items():
    for ln in lines:
        got = rule(ln)
        check(got == want, "caught as %s: %r (got %r)" % (want, ln, got))

PASS = [
    "I am not from the bank.",
    "I'm not with your lender.",
    "We don't work for the bank.",
    "No soy del banco.",
    "No problem, call me.",
    "Have you filed? No",
    "Is Tuesday or Wednesday better?",
    "Would ten or eleven work better for you?",
    "Should I call you back another time?",
    "Do you have five minutes today?",
    "Are you open to it?",
    "He can go over your options to keep the house.",
    "He can ask the court for more time.",
    "He can't guarantee anything, he can show you options.",
    "I can't say whether you'll qualify; a licensed lender decides.",
    "If the sale goes through, you could lose the house.",
    "He can get you the numbers on the call.",
    "Llamo para ver si tiene cinco minutos.",
]
for ln in PASS:
    got = rule(ln)
    check(got == "", "passes: %r (got %r)" % (ln, got))

BK_TRUE = [
    ("We have a bankruptcy pending.", ""),
    ("I'm going through bankruptcy right now.", ""),
    ("Filed BK in May.", ""),
    ("My bankruptcy case is open.", ""),
    ("Yes", "Are you in bankruptcy right now?"),
    ("Si", "Esta usted en bancarrota?"),
    ("I'm not sure but I think we filed bankruptcy.", ""),
    ("We filed chapter 13 last year.", ""),
]
BK_FALSE = [
    ("No, we never filed bankruptcy", ""),
    ("We have not filed", ""),
    ("Is bankruptcy an option?", ""),
    ("No", "Are you in bankruptcy right now?"),
    ("We don't have a bankruptcy pending.", ""),
    ("We're not going through bankruptcy.", ""),
    ("Have you filed? No", ""),
    ("Yes", "Is Tuesday or Wednesday better?"),
]
for said, before in BK_TRUE:
    check(C.bk_filed(said, before) is True, "bk_filed True: %r after %r" % (said, before))
for said, before in BK_FALSE:
    check(C.bk_filed(said, before) is False, "bk_filed False: %r after %r" % (said, before))

html = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "call_coach_live.html"), encoding="utf-8").read()
check("room to save the house" not in html, "price card no longer says 'room to save the house'")

total = passed + failed
print("%d/%d passed" % (passed, total))
sys.exit(1 if failed else 0)
