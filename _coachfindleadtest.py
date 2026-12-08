"""Call Coach finds the prospect from the call (12-07). Offline: the lead files are replaced by invented cards (no real
homeowner), keys are dummies, nothing leaves the machine.

- the owner's full name, or house number + street, said on the call attaches that one lead
- a first name alone, a common surname alone, or the caller's own name never attaches
- a near tie comes back as a short list to tap
- a lead he said Not them to is never offered again
- the page saves a prospect attached mid-call on the call (meta.json), at checkpoint and at the end
- the page wiring: checks after each final line, Not them, the lead rides in the end and checkpoint bodies
"""
import json
import os
import re
import shutil
import sys
import tempfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ['VENICE_API_KEY'] = 'test-not-a-real-key'
os.environ['DEEPGRAM_API_KEY'] = 'test-not-a-real-key'
sys.path.insert(0, HERE)
import call_coach_server as cs  # noqa: E402

bad = []


def chk(c, m, extra=None):
    print(('ok   ' if c else 'FAIL ') + m + ('' if c or extra is None else '  | %s' % (extra,)))
    if not c:
        bad.append(m)


def card(case, owners, addr):
    return {"case": case, "owners": owners, "address": addr, "lane": "auction"}


CARDS = [card("T-1", "QUILLFEATHER, BARNABY", "4821 NW 7TH ST, MIAMI, FL 33126"),
         card("T-2", "OKONKWO-REYES, DELPHINE; OKONKWO-REYES, MARCUS", "1190 SW 109TH AVE APT 215, MIAMI, FL 33174"),
         card("T-3", "GONZALEZ, MARIA", "300 NE 2ND AVE, MIAMI, FL 33132"),
         card("T-4", "ZANZIBAR HOLDINGS LLC", "77 FLAGLER ST, MIAMI, FL 33130"),
         card("T-5", "THISTLEWOOD, JOSEPH", "5550 PINE TREE DR, MIAMI BEACH, FL 33140"),
         card("T-6", "THISTLEWOOD, JOSEPH", "12 PINE TREE DR, MIAMI BEACH, FL 33140"),
         card("T-7", "MARLOWE ZEPHYRINE", "16951 SW 147TH CT, MIAMI, FL 33187")]
# a common surname: 60 different owners named PEREZ
CARDS += [card("P-%d" % i, "PEREZ, NAME%d" % i, "%d NW %dTH ST, MIAMI, FL" % (100 + i, 10 + i)) for i in range(60)]
ROWS = [("", c) for c in CARDS]

with mock.patch.object(cs, 'all_cards', lambda: ROWS):
    cs._guess_ix['sig'] = None
    g = lambda text, skip=(): cs.guess_lead(text, "Alejandro", skip)

    r = g("Hi, is this Barnaby Quillfeather? This is Alejandro with Biscayne Solutions Group.")
    chk(r['pick'] and r['pick']['case'] == 'T-1' and r['why'] == 'name', 'full name said: that lead attaches', r)
    r = g("I'm calling about the place at 4821 Northwest 7th Street.")
    chk(r['pick'] and r['pick']['case'] == 'T-1' and r['why'] == 'address', 'house number + street: that lead attaches', r)
    r = g("about the property on 1190 Southwest 109th Avenue")
    chk(r['pick'] and r['pick']['case'] == 'T-2', 'a numbered street (109th) matches', r)
    r = g("the house at four eight two one, sorry, 4 8 2 1 Northwest 7th")
    chk(r['pick'] and r['pick']['case'] == 'T-1', 'a house number read as single digits matches', r)
    r = g("Is Delphine around? Delphine Okonkwo-Reyes?")
    chk(r['pick'] and r['pick']['case'] == 'T-2', 'a hyphenated surname matches', r)

    r = g("Hey Barnaby, how are you?")
    chk(not r['pick'], 'one name word is never enough to attach', r)
    r = g("Hi, this is Alejandro Gonzalez with Biscayne Solutions Group.")
    chk(not r['pick'] and not r['cands'], "the caller's own name never matches a lead (Gonzalez)", r)
    r = g("Is Mr. Perez there?")
    chk(not r['pick'] and not r['cands'], 'a common surname alone: nothing offered', r)
    r = g("This is about Joseph Thistlewood.")
    chk(not r['pick'] and {c['case'] for c in r['cands']} == {'T-5', 'T-6'},
        'two leads with the same owner name: both offered to tap, none attached', r)
    r = g("This is about Joseph Thistlewood, the house at 12 Pine Tree Drive.")
    chk(r['pick'] and r['pick']['case'] == 'T-6', 'and the address breaks the tie', r)
    r = g("Is this about Zanzibar Holdings?")
    chk(not r['pick'], 'a company with one real name word does not attach on its own', r)
    r = g("Barnaby Quillfeather, right?", skip=['T-1'])
    chk(not r['pick'] and not r['cands'], 'a lead he said Not them to is never offered again', r)
    r = g("Hello? Who's this? Okay, have a good day.")
    chk(not r['pick'] and not r['cands'], 'ordinary words match nothing', r)
    r = g("")
    chk(r['why'] == 'no_words', 'no words: nothing', r)
    # 2026-12-08 call: house number + direction, no street word, and one name heard as a close spelling
    r = g("Trying to get in contact with Zephyrin. Your property is 16951 Southwest? Yes.")
    chk(not r['pick'] and [c['case'] for c in r['cands']] == ['T-7'],
        'house number + matching direction + one close name: offered to tap, never attached', r)
    r = g("Trying to get in contact with Zephyrin. Your property is 16951 Northeast? Yes.")
    chk(not r['cands'] and not r['pick'], 'the wrong direction offers nothing', r)
    r = g("Your property is 16951 Southwest? Yes.")
    chk(not r['cands'] and not r['pick'], 'number + direction with no name heard offers nothing', r)

# --- saved on the call
tmp = tempfile.mkdtemp(prefix='coachfind_')
with mock.patch.object(cs, 'SESSIONS', tmp):
    sid = cs.new_session({"case": None, "address": None, "owners": None, "auction": None, "consent_ack": True})
    lead = {"case": "T-1", "address": "4821 NW 7TH ST", "owners": "QUILLFEATHER, BARNABY", "auction": "2026-12-20", "how": "heard"}
    cs.checkpoint_session(sid, {"coach_fires": [], "lines": [{"text": "x"}], "lead": lead})
    m = json.load(open(os.path.join(tmp, sid, 'meta.json'), encoding='utf-8'))
    chk(m.get('case') == 'T-1' and m.get('lead_how') == 'heard', 'checkpoint saves a prospect found mid-call', m)
    m = cs.end_session(sid, {"duration_s": 60, "outcome": "notint", "lead": lead})
    chk(m.get('case') == 'T-1' and m.get('owners') and m.get('lead_how') == 'heard', 'the end saves it too', m)
    sid2 = cs.new_session({"case": "T-3", "address": "300 NE 2ND AVE", "owners": "x", "auction": None})
    m2 = cs.end_session(sid2, {"duration_s": 5, "lead": None})
    chk(m2.get('case') == 'T-3', 'no lead in the body: the start lead is kept', m2)
shutil.rmtree(tmp, ignore_errors=True)

# --- the page wiring
page = open(os.path.join(HERE, 'call_coach_live.html'), encoding='utf-8').read()
chk("S.lastSpeech=now();\n  fcFindLead();" in page, 'the page checks after every final line')
chk("'/api/lead/guess'" in page and 'method:\'POST\'' in page.split("'/api/lead/guess'")[1][:40],
    'the transcript goes in a POST body, never a URL')
chk('Coach.notThem()' in page and 'notThem:notThem' in page, 'Not them is wired')
chk(page.count('lead:leadOut()') == 3, 'the lead rides in the end, roll-over and checkpoint bodies', page.count('lead:leadOut()'))
chk(re.search(r"if\(S\.plain\|\|!S\.sid\|\|S\.lead\|\|S\._guessBusy\) return;", page) is not None,
    'never runs with a lead already on, or twice at once')

print('\n%d failed' % len(bad) if bad else '\nall passed')
sys.exit(1 if bad else 0)
