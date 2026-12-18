#!/usr/bin/env python
"""call_mode — the phone-first calling page. `docs/call/index.html`.

WHY THIS EXISTS
The board is 6.4 MB and the morning worker is a desktop Blob document with no viewport meta, so on
a phone it renders at ~40% scale with ~19px tap targets. Alejandro views leads on the laptop and
dials from his iPhone: he reads a number off the screen, writes it down, calls, and never walks back
to log the outcome. Measured result — the system recorded 6 dials while he had made hundreds. Every
funnel number computed off that was measuring LOGGING FRICTION, not work.

So this page has exactly one job: make logging a call cost ONE TAP, on the device already in his
hand. Tap the number (native iOS dialer), come back, tap an outcome, next lead.

DESIGN RULES, each one load-bearing:
  * SMALL. ~490 rows ship as ~100 KB of JSON vs the board's 6.4 MB — it has to open on cell data.
  * Same gate. Reuses foreclosure_leads._encrypt_multi with the same site.codes, so there is no
    second secret and no second thing to revoke.
  * Same origin (`/foreclosure-leads/call/`), so localStorage — fcPw, fcTeamKey, fcLeadNotes — is
    SHARED with the board. That is what makes zero-typing onboarding and write-back possible.
  * DNC numbers are never serialized. Not styled, not flagged — absent. A number that is not in the
    payload cannot be rendered, cannot be tel:-linked, and cannot be recovered from view-source.
  * The outcome vocabulary is COPIED from tracker_template.html's CALL_OUTCOMES (10 entries). A
    fourth vocabulary would be a regression; there are already three in this codebase.

NEVER let a failure here break the board. foreclosure_leads calls this inside a try/except: an
exception costs the phone page, not the thing the business runs on.
"""
import datetime as _dt
import json
import os
import re

import footprint as _footprint

HERE = os.path.dirname(os.path.abspath(__file__))

# Copied verbatim from tracker_template.html CALL_OUTCOMES. Keep byte-identical: k, label, cooldown
# hours, and whether it suppresses permanently. `appt` is the one a stale 6-entry copy drops.
CALL_OUTCOMES = [
    ('noanswer',  'No answer',                24, False),
    ('voicemail', 'Left voicemail',           24, False),
    # NEW 2026-09-04: they answered and asked to be called back. 6h so it resurfaces the SAME day if
    # he does not pin a time; the after-call panel's callback chips set an exact n.next on top.
    ('callback',  'Callback requested',        6, False),
    ('talked',    'Talked',                   72, False),
    ('appt',      'APPOINTMENT SET',          72, False),
    # NEW: reached a gatekeeper / not the decision-maker. Lead stays live; try their other number.
    ('gate',      'Not the owner',            24, False),
    # NEW: this NUMBER is bad/disconnected (distinct from 'wrong', which is the wrong PERSON). The
    # person stays callable on their other numbers; the after-call panel offers the next one.
    ('badnum',    'Bad number',               24, False),
    # SOFT NO: 720h = 30 DAYS. Field report 9/2: "they're telling me no and I keep calling them".
    # A no-answer coming back tomorrow is cadence; a human who SAID NO coming back in three days is
    # harassment. 30 days rather than forever on purpose: sale dates move, and a September no can be
    # an October "thank God you called" -- but nobody's October starts three days after their no.
    ('notint',    'Soft no (call back later)', 720, False),
    ('wrong',     'Wrong number',              0, True),
    # HARD NO: permanent. "Stop calling me" is honoured immediately and forever (stopEverywhere).
    ('dnc',       'Hard no (do not call)',     0, True),
]

# VOICEMAIL (2026-10-12, Alejandro's own dictated script, cleaned for the copy law). He READS it --
# no prerecorded or ringless drop, which would need prior express written consent under the TCPA
# and is the one part of "auto-dial everything" that stays off the table.
# {sender}/{phone} resolve from the dialing phone's own identity (SENDER, fcSender), so Carlos's
# page says Carlos's name and number once his phone has them saved. {vmsale} is the whole
# sale-timing sentence, chosen per row by fillScript from VM_SALE below (live days to sale).
# Copy law: never "we stop the sale", no fee, no number, discovery framing (#57). The number is
# said twice because a voicemail is heard once, usually while driving.
VOICEMAIL_EN = ("Hi {first}, this is {sender} with Biscayne Solutions Group. {vmsale} "
                "We work with homeowners in this situation, and there may be more than one way to "
                "handle it, depending on what you want to do with the house. If you'd like to talk "
                "it through, call me at {phone}. Again, that's {phone}. If now's not a good time, "
                "just let me know and I won't reach out again. Thank you.")
VOICEMAIL_ES = ("Hola {first}, le habla {sender} de Biscayne Solutions Group. {vmsale_es} "
                "Trabajamos con propietarios en esta situación, y puede haber más de una manera de "
                "manejarlo, según lo que usted quiera hacer con la casa. Si desea conversarlo, "
                "llámeme al {phone}. Repito, {phone}. Si ahora no es buen momento, solo dígamelo y "
                "no lo vuelvo a contactar. Gracias.")

# The sale-timing sentence of the voicemail, by state. 'days' carries {n} (live days to sale, 2+);
# 'none' is a lead with no sale date (lis pendens), a passed sale, or a date the page cannot read.
# "court sale", not "foreclosure": a voicemail box is often shared, and the gatekeeper rule below
# (GATE step) is never to say "foreclosure" to anyone but the owner.
VM_SALE = {
    'en': {'days': "Public records show a court sale scheduled on your property at {st1} in about {n} days.",
           'tomorrow': "Public records show a court sale scheduled on your property at {st1} for tomorrow.",
           'today': "Public records show a court sale scheduled on your property at {st1} for today.",
           'none': "Public records show a court case filed on your property at {st1}."},
    'es': {'days': "Según los registros públicos, hay una venta judicial programada para su propiedad en {st1} en unos {n} días.",
           'tomorrow': "Según los registros públicos, hay una venta judicial programada para su propiedad en {st1} para mañana.",
           'today': "Según los registros públicos, hay una venta judicial programada para su propiedad en {st1} para hoy.",
           'none': "Según los registros públicos, hay un caso judicial presentado sobre su propiedad en {st1}."},
}

# HOW TO LEAVE IT — the tonality cue rendered right under the voicemail (2026-09-14, Alejandro). A
# voicemail lives or dies on delivery, not words: NEPQ leaves it low-status, unhurried and a little
# detached so it reads as a note, not a pitch — that softness is what earns the callback. Rendered as
# a muted coaching line above the script (like the NEPQ beat-purpose lines), NOT spoken aloud.
VM_TONE_EN = ("HOW TO SAY IT — low and unhurried, like a neighbor leaving a note, not a salesman. "
              "Pause at every period. Sound a little detached, almost unsure you've even got the right "
              "person — that softness is what earns the callback. Warm, never urgent, and slow down "
              "on the phone number so they can write it.")
VM_TONE_ES = ("CÓMO DECIRLO — bajo y sin prisa, como un vecino que deja un recado, no un vendedor. Haga "
              "pausa en cada punto. Suene un poco desapegado, casi como si no estuviera seguro de tener "
              "a la persona correcta — esa suavidad es la que gana la llamada de vuelta. Cálido, nunca "
              "con urgencia, y despacio con el número de teléfono para que lo puedan anotar.")

# TONALITY — how to say ALL of it (2026-09-14, from a live debrief: the words landed, the delivery
# killed the call). Rendered as a COLLAPSED reference at the top of the sheet (one tap), so it trains
# without pushing the opener down. These are the NEPQ delivery laws, in the order that fixes the most:
# the #1 cause of "sounding robotic" is lifting your voice at the end of a question, and filler words
# ("um/like/so") come from rushing to fill space you should be leaving as silence. EN only — coaching,
# not spoken script; a Spanish caller reads these fine and they are universal.
TONALITY = [
    ('End questions going DOWN, not up',
     'Drop your pitch on the last word — "...isn\'t it." not "...okay?" Up = needy salesman. Down = calm '
     'authority. This one fix kills half of "sounding robotic."'),
    ('The "..." means STOP',
     'Pause a full second. It feels long to you, normal to them. Pauses REPLACE filler — you say '
     '"um/like/so" because you\'re rushing to fill space. Leave it silent instead.'),
    ('Curious — most of the call',
     'Sound genuinely puzzled and interested, like you\'re working it out WITH them, not reading a form.'),
    ('Concerned — on the pain',
     'Problem and consequence beats: softer, slower, caring. A doctor delivering news, not a closer.'),
    ('Never explain — ASK',
     'The second you\'re TELLING them the interest concept, you\'ve lost. Drop ONE fact, hand it back '
     'as a question, then STOP. THEY say the pain out loud, not you. (This is the beat you over-talked.)'),
    ('One tie-down, then shut up',
     '"That\'s fair, right?" — then SILENCE. Never stack "right?...right?...fair?" — that reads '
     'desperate. Ask once, stop, let them answer first.'),
    ('Cushion before you ever push',
     'When they say "I\'ve got it handled" — AGREE first ("Good, keep working that — puts you ahead of '
     'most people I talk to..."), then ONE question. Steamroll them and you earn the reflex "no."'),
    ('Match their energy, then lower it',
     'Start near their pace, then slow yours down. They follow you. If they\'re guarded, go slower, not '
     'louder.'),
]


# ── THE SCRIPT ───────────────────────────────────────────────────────────────────────────────────
# The Jesse System has NO canonical outbound phone opener — the playbook's opener is a DOOR opener
# ("the only one knocking this week"). This is that opener adapted to a call, preserving its proven
# shape exactly: name · two nots · the reason · a tiny ask · a fairness close. Nothing else before
# they respond.
# LANGUAGE LAW (playbook lines 13-18, binding): "our senior advisor" NEVER "my supervisor" · the one
# experience sentence is his, never the company's · never "my/our clients" · we INTRODUCE licensed
# lenders, never "place loans" · money side only on attorneys, never case merits.
# 2026-09-01 -- aligned to the email. Someone who got the email and then the call has to hear ONE
# company. The email leads with their sale date, names the four nots, and asks for one small thing;
# so does this now. What did NOT change is the shape or the length: a cold call has about fifteen
# seconds before a hang-up, so this stays name, nots, reason, tiny ask, fairness close. The email
# can afford four paragraphs. This cannot.
# NEPQ rewrite 2026-09-04 (Alejandro): opener + question stack (Jeremy Miner). Lower status, ask for
# help, then let the QUESTIONS do the work -- the homeowner talks themselves into the problem instead
# of being pitched. The OPENER stays ~15 seconds (a cold call has that long before a hang-up); the
# NEPQ_Q stack below only runs if they are still talking. "Five minutes" is the advisor consult
# (matches FIFTEEN_SEC, VOICEMAIL, outreach_copy); do not introduce a conflicting ten/fifteen here,
# cross_surface_check() greps this file for it.
# 2026-10-15 (Alejandro): "i dont like how robotic the nepq one is". His own phone opener leads:
# "Do you know your property is in pre foreclosure?" It is a real question, so the page STOPS after
# it and lets them answer; the two nots and the permission ask come second, in plain words. The old
# "this might sound a little random... help me out" disarm is retired. Accuracy: {date} renders
# " with a sale date of <date>" only when an auction is actually set, and nothing otherwise, so an LP
# lead hears "pre-foreclosure" and a set sale hears its date. "Foreclosure" is said only after the
# greeting has settled that this is the owner (NEVER_SAY): the full sheet carries a [Wait for yes.]
# cue after the greeting, and the guided "who's asking?" answer re-confirms the owner first.
# 2026-10-26 (Alejandro): "always assume". The greeting now names us and assumes it is them, so the
# question no longer re-introduces the caller: _OPEN_ASK_* is the question alone.
# 2026-11-05 (Alejandro, after a live call blew up on "Do you know your property on [street] is i-"):
# naming his address and his foreclosure in the second sentence reads as "I know your business" before
# he knows who we are. The opener stays; the line after it ASKS instead of TELLS. No street, no date,
# no "foreclosure": {county} is the lead's own county ("Broward"), and "a case filed against the
# house" is the plain public-record fact. If they say they have a lawyer, that is the answer: one
# line, no argument, Do Not Contact (the 'lawyer' step). This is an either/or by design, against
# Jesse's 2026-09-04 rule below; Alejandro chose it so a represented owner has an easy way out.
_OPEN_ASK_EN = ("I work with homeowners in {county} who have a case filed against the house. Is that "
                "something you've already got handled, or worth two minutes?")
_OPEN_NOTS_EN = ("I am not your lender and I am not calling to buy your house. I help owners see what options "
                 "they have before this goes any further. Can I ask you a couple of quick questions?")
# usted register throughout — the playbook grades Spanish drills on it and every Spanish asset in the
# repo (flyer, letter, voicemail) matches. Never tú.
_OPEN_ASK_ES = ("Trabajo con dueños de casa en {county} que tienen un caso presentado contra la casa. "
                "¿Eso ya lo tiene resuelto, o vale la pena dos minutos?")
# THEY HAVE A LAWYER (2026-11-05): represented means no re-dial and no text. One line, then hang up and
# log Do Not Contact. Never ask who the lawyer is, never argue the plan, never call the lawyer.
LAWYER_EN = "Got it, then you're in good hands. I won't call you again. Take care."
LAWYER_ES = "Entendido, entonces está en buenas manos. No le vuelvo a llamar. Que esté bien."
_OPEN_NOTS_ES = ("No soy su prestamista y no le llamo para comprarle la casa. Ayudo a los dueños a ver "
                 "qué opciones tienen antes de que esto avance más. ¿Le puedo hacer un par de preguntas "
                 "rápidas?")
# If they did not know: they just heard it from a stranger. Be human first, then the nots.
_OPEN_NEWS_EN = ("I'm sorry to be the one telling you. It's in the public court records, and that's "
                 "the only reason I called.")
_OPEN_NEWS_ES = ("Siento ser yo quien se lo diga. Está en los registros públicos de la corte, y es la "
                 "única razón por la que le llamé.")
# The full sheet reads as one block, so the pause is written in as a [bracket] cue (rendered
# literally; fillScript only touches {curly}).
_OPEN_BODY_EN = _OPEN_ASK_EN + " [Stop. Let them answer.] " + _OPEN_NOTS_EN
_OPEN_BODY_ES = _OPEN_ASK_ES + " [Pare. Deje que conteste.] " + _OPEN_NOTS_ES

# THE QUESTION STACK -- NEPQ. Runs after the opener, only if they engage. Situation -> problem
# awareness -> consequence (money side only, no case merits, no promised outcome) -> what it has cost
# -> consequence (personal) -> solution-awareness + the five-minute advisor ask + fairness close.
# Rendered as its own "GET THEM TALKING" block; ES is the usted register to match every other Spanish
# asset in the repo.
#
# NO EITHER/OR THAT HANDS THEM AN EXIT (Jesse, 2026-09-04, on the "YOUR PITCH" email). Q3 shipped as
# "...would you want to look at them, OR ARE YOU PRETTY SET on how you are handling it?" -- that
# second half is a written invitation to hang up, and it was the single thing he called out. Ask
# ASSUMED, then tie down ("Right?" / "That is fair, right?"). The only either/or allowed anywhere in
# this call is two ways to say YES (a time, not a whether) and it lives in the CLOSE beat, not here.
# Same reason Q1/Q2 never ask "are you the right person" -- the OPENER already settled that. Assume.
#
# SIX BEATS, in order, and the order is the point: you do not get to beat 6 by talking, you get there
# by them answering 1 through 5. Beat 1 is the ISOLATE scalpel from CIOC ("what do you TRULY want")
# moved to the FRONT -- their answer tells you which program you are even pitching. Beats 2-3 are the
# money consequence, 4 is what it has already cost them, 5 is the personal one (the beat the 3-question
# stack was missing entirely, and the one Miner builds the whole call around), 6 asks for the advisor.
NEPQ_Q_EN = [
    # 1 · SITUATION. Keep or sell, then SILENCE (2026-10-13, Alejandro, from Chad's foreclosure
    # framework; #57 already says ask keep-or-sell first). This is an either/or, but not the kind Jesse
    # killed on 09-04: his rule bans a second half that is an exit ("or are you pretty set?"). Both
    # halves here are engagement, and whichever they pick routes the call (keep -> k1, sell -> s1).
    "One question first. Do you want to keep the house, or would you rather sell it and get a fresh "
    "start?",
    # 2 · PROBLEM AWARENESS.
    "When the bank or the attorney talked to you about that sale date, did anybody actually explain "
    "what happens to your balance every time that date gets pushed back?",
    # 3 · CONSEQUENCE, money side only (never the case, never its merits).
    "That is what I hear from just about everyone. Every time it moves, the interest and the legal "
    "fees keep stacking on top of what you already owe. Have you had a chance to see where that "
    "number is really sitting today, or is it a bit of a moving target?",
    # 4 · WHAT IT HAS ALREADY COST. Time and effort, and it surfaces the plan they already have --
    # which CIOC says you INSURE, never fight (the parachute frame).
    "How long has this been hanging over you, and what have you already tried?",
    # 5 · CONSEQUENCE, personal. Ends on an assumed statement plus a tie-down, NOT a question that
    # offers them the option of not caring.
    "Let me ask you straight. If nothing changes and that date comes and goes, where does that leave "
    "you and your family? That is not something you are willing to just sit back and let happen. "
    "Right?",
    # 6 · SOLUTION + the advisor ask + fairness close, then the ONLY either/or in the whole call:
    # two ways to say yes. A time, never a whether.
    "Before that date hits, you would want to at least see your real options laid out. Right? Our "
    "senior advisor has over 30 years in mortgages and foreclosure workouts and he takes five minutes "
    "and lays them out. Worst case, you know more than you did this morning. That is fair, right? "
    "Let me get you on his calendar. Is later today better, or first thing tomorrow?",
]
NEPQ_Q_ES = [
    "Una sola pregunta primero. ¿Usted quiere quedarse con la casa, o preferiría venderla y empezar "
    "de nuevo?",
    "Cuando el banco o el abogado le habló de esa fecha de subasta, ¿alguien de verdad le explicó qué "
    "le pasa a su saldo cada vez que esa fecha se pospone?",
    "Eso es lo que escucho de casi todos. Cada vez que se mueve, los intereses y los gastos legales "
    "se siguen sumando a lo que ya debe. ¿Ha tenido chance de ver en cuánto está ese número hoy, o es "
    "un poco un blanco móvil?",
    "¿Cuánto tiempo lleva cargando con esto, y qué ha intentado ya?",
    "Le pregunto de frente. Si nada cambia y esa fecha llega y pasa, ¿dónde lo deja a usted y a su "
    "familia? Eso no es algo que usted esté dispuesto a dejar pasar así nomás. ¿Verdad?",
    "Antes de que llegue esa fecha, usted querría por lo menos ver sus opciones reales sobre la mesa. "
    "¿Verdad? Nuestro asesor principal tiene más de 30 años en hipotecas y en resolver casos de "
    "ejecución, y en cinco minutos se las explica. En el peor de los casos, usted sabe más de lo que "
    "sabía esta mañana. ¿Le parece justo? Déjeme ponerlo en su calendario. ¿Le queda mejor hoy más "
    "tarde, o mañana temprano?",
]

# zip() TRUNCATES TO THE SHORTER LIST, silently. Add a beat to EN, forget the ES, and that beat just
# vanishes from the page -- no error, no log line, the stack is simply one question shorter and looks
# entirely normal. That is the same "succeeds while doing nothing" shape as the empty SCRIPT.q slot
# this whole block exists to fill, so it fails LOUD at import instead of on a live call. CallModeError
# is not defined until further down this file, hence the plain raise.
if len(NEPQ_Q_EN) != len(NEPQ_Q_ES):
    raise RuntimeError('call_mode: NEPQ stack is %d EN vs %d ES. zip() would silently drop the '
                       'extras -- every beat needs both languages.'
                       % (len(NEPQ_Q_EN), len(NEPQ_Q_ES)))

# BEAT LABELS + PURPOSE, rendered above each question (2026-09-05). Mid-call he does not have time
# to remember WHY beat 4 exists — the page says it, one line, the way CIOC's `w` column does. The
# purpose lines are the NEPQ mechanics: tone, silence, who says the pain out loud.
NEPQ_K = [
    ('KEEP OR SELL',
     'Ask it, then say NOTHING, even through five seconds of quiet. What they say first tells you how deep '
     'their head is in the sand. Their answer picks the branch: keep or sell.'),
    ('PROBLEM AWARENESS',
     'Curious tone, slow down. When they say "no, nobody explained it" — let the silence sit.'),
    ('THE MONEY CONSEQUENCE',
     'Drop the fact, hand it straight back as a question, then STOP. Do NOT explain it — the moment you '
     'lecture the interest concept you sound robotic and they tune out. THEY say the number is a moving target.'),
    ('WHAT IT ALREADY COST',
     'Surfaces the plan they already have. CIOC rule: INSURE it, never fight it — you are the parachute.'),
    ('THE PERSONAL STAKES',
     'The beat Miner builds the whole call around. Assumed statement + tie-down. Do NOT fill the silence.'),
    ('THE COMMITMENT',
     'EARN IT FIRST — beats 1-5 must land and THEY must say the pain. Fire this into a cold "no" and it '
     'dies. Advisor ask + fairness close. The ONLY either/or allowed: two ways to say yes — a time, never a whether.'),
]
if len(NEPQ_K) != len(NEPQ_Q_EN):
    raise RuntimeError('call_mode: NEPQ_K has %d beat labels vs %d questions — zip() would silently '
                       'drop the unlabeled beats.' % (len(NEPQ_K), len(NEPQ_Q_EN)))

# ASSUME IT IS THEM (2026-10-26, Alejandro: "hi, is this Lewis? ... we don't know if that's Lewis. We
# want to be familiar ... always assume"). The greeting says their name, says ours, and asks how they
# are, like a call to someone we know. No "is this ...?": the question is what made it sound like a
# stranger reading a list. The wait after "how you doing?" is the identity check: someone who is not
# them says so there ("this isn't Lewis", "he's not here"), and the guided call has a branch for it,
# before anything about the property is said (NEVER_SAY: "foreclosure" only once it is the owner).
# Two variants, because greeting the wrong "name" is worse than not greeting one.
# Measured on the fixture before this existed: "Hi, is this ACME?" (a company), "Hi, is this
# UNKNOWN?" (a placeholder), and — worst — "Hi, is this OLD?" on the very lead whose card warns
# "do NOT open with this name" because the roll owner has changed. The script contradicted the card.
# 2026-10-26 evening, Alejandro's own words: "Hi, Karl? Can you hear me?" Their name and a line
# check, nothing else; who we are comes after they answer (INTRO_*).
GREET_EN = "Hi, {first}? Can you hear me?"
GREET_ES = "Hola, ¿{first}? ¿Me escucha?"
INTRO_EN = "It's {sender} with Biscayne Solutions Group."
INTRO_ES = "Le habla {sender}, de Biscayne Solutions Group."
# No usable name: still assume. Say who we are, then assume they own the place and let them correct it.
GREET_ANON_EN = "Hey, it's {sender} with Biscayne Solutions Group. You're the owner over on {st1}, right?"
GREET_ANON_ES = "Hola, le habla {sender}, de Biscayne Solutions Group. Usted es el dueño de {st1}, ¿verdad?"
# The cue is the identity check: only the person answering to the name goes on to the question.
WAIT_EN = "[Wait. If it's not them, they'll say so.]"
WAIT_ES = "[Espere. Si no es la persona, se lo va a decir.]"
PHONE_OPENER_EN = GREET_EN + " " + WAIT_EN + " " + INTRO_EN + " " + _OPEN_BODY_EN
PHONE_OPENER_ES = GREET_ES + " " + WAIT_ES + " " + INTRO_ES + " " + _OPEN_BODY_ES
# {st1} — the STREET LINE, not the full "…, WEST PALM BEACH, FL 33401". The full address got read
# aloud on a live call (2026-08-16, Evernia St) and sounds like a process server. Street only.
PHONE_OPENER_ANON_EN = GREET_ANON_EN + " " + WAIT_EN + " " + _OPEN_BODY_EN
PHONE_OPENER_ANON_ES = GREET_ANON_ES + " " + WAIT_ES + " " + _OPEN_BODY_ES

# WARM opener (2026-09-05, Alejandro's own field style): when he already KNOWS the person — a prior
# Talked / Appointment / Callback on this human — the cold disarm reads as amnesia. His open is just
# the name, energy up: "Hector!" The page auto-picks this variant off the lead's own touch history
# (isWarm() in the JS), so a familiar person is never greeted like a stranger.
PHONE_OPENER_WARM_EN = ("{first}! It is {sender}... from Biscayne Solutions Group. How have you "
                        "been? Listen, I was looking at your file on {st1} again and something "
                        "jumped out that I wanted to run by you. You got a quick second?")
PHONE_OPENER_WARM_ES = ("¡{first}! Le habla {sender}... de Biscayne Solutions Group. ¿Cómo ha "
                        "estado? Oiga, estaba revisando otra vez su expediente de {st1} y me saltó "
                        "algo que quería comentarle. ¿Tiene un segundito?")

CIOC = [
    # Round two (8/17 masterclass) folded into each beat. The structure never changes; the canon
    # under each beat grows.
    ('CUSHION', 'Agree, normalize, include them in the majority. Never argue — and never make them '
     'feel stupid for the plan they already have (the mod, the lawyer, the realtor, the check).',
     'I can understand that — the majority of people we speak to feel exactly the same way. '
     'Everybody hits that wall at some point, and that\'s fair.'),
    ('ISOLATE', 'Make the objection the ONLY thing in the way. Force open-or-closed. The 8/17 '
     'scalpel: ask what they TRULY want — the answer tells you which program to pitch.',
     'What is it that you truly want to do with this property?  ·  If talking to me couldn\'t '
     'interfere with your plan at all, is there any other reason not to spend five minutes?'),
    ('OVERCOME', 'One reframe + one analogy + one what-if. Not three. ONE. When they have a plan '
     'they believe in: INSURE the hope, never fight it — you are the parachute, not the enemy.',
     'I don\'t want to be your bank or your middleman — I want to be your parachute. You\'re '
     'betting your house on the timing; keep your plan, and let us work on postponing the sale in parallel. '
     'If it works, I did you a favor and you owe me one.'),
    ('CLOSE', 'Fairness micro-agreements, then MEASURE what they DID, not what they said: the '
     'paperwork trial close, the read-back test, the five-minute advisor handoff.',
     "That's fair, right?  ·  'Let me get the paperwork together — if we agree we shake hands, "
     "if not I wasted fifteen minutes and we part friends.'  ·  'Save my number right now… now "
     "read it all back to me.' Clean read-back = in; 'pen ran out of ink' = don't count the deal."),
]

# The default. The full skeleton is ONLY if they are still talking.
FIFTEEN_SEC = ("Totally understand. One thing and I am gone: our senior advisor — over 30 years in "
               "mortgages and foreclosure workouts — reviews your case free, five minutes, on the "
               "phone. If nothing fits, we part friends. Fair?")

# ONE SOURCE (2026-09-25). This block was a hand-typed copy that had already drifted from
# disclaimer.mars() -- it dropped "not a law firm", "not a lender or mortgage broker" and "not a
# foreclosure-rescue company" and added a fee sentence of its own. CLAUDE.md: never re-type this
# text. The federally-scripted sentences come from disclaimer.py; the one house sentence about fees
# is appended separately so it is visibly not part of the MARS text.
import disclaimer as _D
_MARS_HOUSE_EN = "This consultation is free, and you will never be asked to pay us a fee before you get results."
_MARS_HOUSE_ES = "Esta consulta es gratis, y nunca se le pedirá pagarnos una tarifa antes de obtener resultados."
MARS_BLOCK = ("Before we start, a few things I am required to tell you: "
              + _D.mars('Biscayne Solutions Group', as_html=False) + " " + _MARS_HOUSE_EN)
MARS_BLOCK_ES = ("Antes de empezar, unas cosas que estoy obligado a decirle: "
                 + _D.mars('Biscayne Solutions Group', lang='es', as_html=False) + " " + _MARS_HOUSE_ES)

NEVER_SAY = [
    'Any promised outcome or date. "Options," never "we will save your home."',
    'Anything about the attorney\'s case or its merits. Money side only.',
    '"We place loans" or any rate as ours. Licensed lenders lend; we INTRODUCE.',
    '"My supervisor" · "our attorneys" · "my clients" · company + "30 years."',
    'Money up front. No fees, ever (MARS + FS 501.1377).',
    '"Foreclosure" to someone who is not the owner.',
    'An argument. Calls end warm.',
]

# ── NEPQ BLACK BOOK ADDITIONS (2026-09-13, Alejandro) ──────────────────────────────────────────────
# Mined from Jeremy Miner's NEPQ Black Book of Questions (7th Level, 2024). The 2026-09-04 pass built
# the opener + 6-beat stack + CIOC from working knowledge of Miner; these four pieces are the ones the
# actual book has that the page was missing. Each is additive and lane-guarded in renderSheet (the
# balloon lane has none of these keys, so `if(SCRIPT.frame)` etc. leave the investor call untouched).
# COPY LAW still binds every line: "options" not outcomes, INTRODUCE the advisor, five-minute consult
# (no new time figure — cross_surface_check greps for conflicting ten/fifteen), no either/or exit.
# Verbal fill-ins use [square brackets] on purpose: fillScript only resolves {curly} tokens, so a
# {free text} would render literally on screen. [brackets] pass through as coaching cues he fills live.

# STATUS FRAME — Connection stage, read straight after the opener lands and BEFORE any question. The
# single highest-impact NEPQ move the page lacked: it lowers the "he's about to pitch me" pressure and
# their "yes, that'd help" is the first micro-commitment. Neutral, expert, unhurried tonality.
STATUS_FRAME_EN = ("Honestly, this is pretty basic — I'm really just trying to understand where things "
                   "stand on {st1} right now... compared to where you'd want them to land... so we can "
                   "see what that gap looks like. And toward the end, if you feel it might be worth it, "
                   "we can talk about a couple of possible next steps. Would that help you?")
STATUS_FRAME_ES = ("La verdad, esto es bien sencillo — solo quiero entender cómo está la situación con "
                   "{st1} ahora mismo... comparado con dónde a usted le gustaría que quedara... para ver "
                   "cómo se ve esa diferencia. Y al final, si usted siente que pudiera valer la pena, "
                   "hablamos de un par de posibles pasos a seguir. ¿Le parece que le ayudaría?")

# PROBING RAIL — Miner's actual engine. When the homeowner goes vague, echo their last words back as a
# question and get specific. Short one-liners he drops in anywhere, not a fixed sequence. EN/ES paired
# by index; the length check below fails loud (same reason as the NEPQ_Q zip guard).
PROBE_EN = [
    'Not 100%?...  (echo whatever they just said)',
    'What do you mean by that?',
    "How long's that been going on?",
    'Has that had an impact on you?...  In what way, though?',
    "You don't sound so sure — what is it you don't like about how it's going?",
    'Can you give me a specific example of when that happened?',
]
PROBE_ES = [
    '¿No 100%?...  (repita lo que acaban de decir)',
    '¿Qué quiere decir con eso?',
    '¿Cuánto tiempo lleva pasando eso?',
    '¿Eso le ha afectado?...  ¿De qué manera?',
    'No lo escucho muy seguro — ¿qué es lo que no le gusta de cómo va la cosa?',
    '¿Me puede dar un ejemplo específico de cuándo pasó eso?',
]
if len(PROBE_EN) != len(PROBE_ES):
    raise RuntimeError('call_mode: PROBE has %d EN vs %d ES — zip/index pairing would drop the extras.'
                       % (len(PROBE_EN), len(PROBE_ES)))

# BRIDGE — the Transition Formula (their words + their emotion), read to tie the call together right
# before the advisor ask. [brackets] are live fill-ins he speaks, not tokens.
BRIDGE_EN = ("Okay... based on everything you just told me, this is exactly the kind of thing we can "
             "actually help with. Because you said you want [what they want]... and the way that date "
             "keeps moving has you feeling [stressed / worried / stuck] — I think you mentioned that a "
             "couple times. So here's the one thing I'd want for you before that date hits...")
BRIDGE_ES = ("Bueno... con todo lo que me acaba de decir, esto es justo lo que sí podemos ayudarle a "
             "resolver. Porque usted dijo que quiere [lo que quieren]... y la forma en que esa fecha se "
             "sigue moviendo lo tiene [estresado / preocupado / atascado] — creo que lo mencionó un par "
             "de veces. Así que esto es lo único que quisiera para usted antes de que llegue esa fecha...")

# BUSY / NEPQ CALENDAR COMMITMENT — the "I'm busy / call me back" objection, handled by flipping status:
# YOUR time is the scarce thing. Distinct from the CIOC/drill-pack cards on purpose so it is one glance
# away next to the objections without touching the vault parse. {phone} resolves to SENDER.phone.
BUSY_EN = ("No problem at all... here's what I'll do — I'll give you my number, and you'd have to call "
           "ME back later to catch me. What's your timeframe on getting back to me, just to see if I'd "
           "even be free?  ·  Or if you've got your calendar handy, I'll pull mine and we'll lock a "
           "specific time so neither of us is chasing the other. My number is {phone}.")
BUSY_ES = ("No hay problema... mire, esto es lo que hago — le doy mi número y usted tendría que "
           "llamarme A MÍ más tarde para alcanzarme. ¿Cuál es su horario para regresarme la llamada, "
           "nada más para ver si yo estaría libre?  ·  O si tiene su calendario a mano, saco el mío y "
           "fijamos una hora específica para que ninguno ande persiguiendo al otro. Mi número es {phone}.")

# Where the Core 10 lives. Read at BUILD time so the page stays in step with the canon instead of
# carrying a copy that silently rots.
#
# 2026-08-29: it HAD silently rotted. This path was renamed BSG/ with the 2026-08-23 company rename,
# but the vault folder and file were never renamed and are still MSG Sales/MSG Objection Drill Pack.
# So the canonical pack has been unreachable since that day, every local build has quietly fallen
# back to the vendored cache, and every edit made to the vault drill pack since the rename has had
# ZERO effect on the shipped page. It failed soft -- one printed line inside a long build log --
# which is exactly why it survived a week. Try both names rather than renaming the vault: the .md is
# the target of [[MSG Objection Drill Pack - Procrastinator Psychology]] wikilinks from the
# affirmation scripts and the playbook, and renaming the file breaks all of them.
_VAULT_5P = os.path.join(os.path.expanduser('~'), 'projects', 'obsidian-vault', '5-projects')
_DRILL_CANDIDATES = [
    os.path.join(_VAULT_5P, 'BSG Sales', 'BSG Objection Drill Pack - Procrastinator Psychology.md'),
    os.path.join(_VAULT_5P, 'MSG Sales', 'MSG Objection Drill Pack - Procrastinator Psychology.md'),
]
_DRILL = next((p for p in _DRILL_CANDIDATES if os.path.exists(p)), _DRILL_CANDIDATES[0])
# Vendored copy of the PARSED cards, committed to the repo. The vault only exists on this machine —
# CI has no drill pack, so before this cache a CI rebuild silently replaced Call Mode with a page
# that had zero objection cards, overwriting a full local build with a degraded one every night.
# The local build refreshes this file whenever the vault parses; CI just reads it. No new exposure:
# the same content already ships in PLAINTEXT inside docs/call/index.html's __SCRIPT__ payload.
_DRILL_CACHE = os.path.join(HERE, 'call_objections.json')

# ON-THE-SPOT BOOKING. Sourced from outreach_copy so the link on the phone page and the link in the
# email are one string. The whole point of booking DURING the call is that the moment they say yes
# is the only moment you have -- "I'll send you a link" loses the ones who meant it when they said
# it. Falls back to the bare page rather than raising: a broken import must cost the prefill, never
# the phone page.
try:
    from outreach_copy import BOOKING_URL as _BOOK
except Exception:
    _BOOK = 'cal.com/bsgflorida/free-records-review'
BOOKING_URL = 'https://' + _BOOK.replace('https://', '')


# The close script tells the homeowner the company name "is how it shows on your caller ID". That is
# a factual claim about the carrier's CNAM record, and it has been FALSE since the 2026-08-23 rename
# -- said out loud, to exactly the audience the MARS rules exist to protect. Stripped HERE rather
# than in call_objections.json because that file is only a CACHE of a pack authored in the Obsidian
# vault; editing the JSON would be undone by the next vault parse. Flip sender.json `cnam_verified`
# once the carrier record actually changes and the sentence comes back.
_CNAM_EN = re.compile(r"\s*[\u2014-]?\s*just put [A-Za-z]{2,4},?\s*that'?s how it shows on your caller ID\.?", re.I)
_CNAM_ES = re.compile(r"\s*[\u2014-]?\s*p[o\u00f3]ngale [A-Za-z]{2,4},?\s*as[i\u00ed] le sale en el identificador\.?", re.I)


_QREC_LINE = ('RECORDING IS ON. Before anything else: "Quick thing before we start, I record '
              'my calls so I have your file right. Is that okay with you?" A no means STOP '
              'RECORDING, not hang up.')


def _call_recording():
    """sender.json `record_calls` true -> the consent line renders. `quo_record` is the pre-2026-10-07
    name of the same flag (Quo is gone); it is still honored so a laptop that set it keeps the line."""
    try:
        import entity
        snd = entity.sender()
        return bool(snd.get('record_calls') or snd.get('quo_record'))
    except Exception:
        return False


def _sealed_identity():
    """The identity that rides INSIDE the encrypted payload (never the page's plaintext): the
    speaker's name and number, the balloon signer, and the advisor's address for Brief Jesse."""
    ident = _footprint.private_identity()
    out = {'name': ident.get('name', ''), 'phone': ident.get('phone', ''),
           'bsigner': _balloon_signer(), 'advisor': _footprint.advisor_email()}
    return {k: v for k, v in out.items() if v}


def _balloon_signer():
    """sender.json balloon_signer -> the call page (SENDER.bsigner), so the investor lane's opener and
    voicemail introduce the ADVISOR — the same name genBalloonEmail signed and send_server put on the
    From line. Empty when unset: fillScript then falls back to the caller's own name."""
    try:
        import entity
        return str(entity.sender().get('balloon_signer') or '').strip()
    except Exception:
        return ''


def _cnam_ok():
    try:
        import entity
        return bool(entity.sender().get('cnam_verified'))
    except Exception:
        return False


def _strip_cnam(cards):
    """Drop the caller-ID claim from every card until sender.json says CNAM is verified."""
    if _cnam_ok():
        return cards

    def fix(v):
        if isinstance(v, str):
            return _CNAM_ES.sub('.', _CNAM_EN.sub('.', v))
        if isinstance(v, list):
            return [fix(x) for x in v]
        if isinstance(v, dict):
            return {k: fix(x) for k, x in v.items()}
        return v
    return fix(cards)


def load_objections(path=None):
    """-> [{n, t, say, reb, one}] for the Core 10, or [] if neither vault nor cache is reachable.

    Returns [] rather than raising: a missing drill pack should cost the objection picker, not the
    whole calling page. The UI says so plainly when it is empty.
    ⚠️ Only the CORE 10. The Extended 20 contain ~7 real duplicates of these (bank-mod is #1, #11 and
    #25; the lawyer #2 and #16; "The Incoming Check" appears twice under that same title), so a flat
    30 reads as repetitive on a phone.
    """
    src = path or _DRILL
    try:
        s = open(src, encoding='utf-8').read()
    except Exception as e:
        # Broadened from OSError ON PURPOSE: a drill pack re-saved as UTF-16 or with an odd BOM
        # raises UnicodeDecodeError, which is a ValueError — it sailed past `except OSError` and out
        # of load_objections, and since make_callmode sits inside the caller's try/except that did
        # not just cost the objection picker, it silently cost the ENTIRE calling page.
        # Fall back to the vendored cache (the CI path) before giving up.
        try:
            cards = _strip_cnam(json.load(open(_DRILL_CACHE, encoding='utf-8')))
            if cards:
                print('call mode: vault drill pack unreachable — using vendored call_objections.json'
                      ' (%d cards). Fine on CI; on the LOCAL machine this means the vault moved.'
                      % len(cards))
                return cards
        except Exception:
            pass
        print('call mode: objection drill pack unreadable (%s: %s) AND no vendored cache — the page '
              'will ship with NO objection cards. Source: %s' % (type(e).__name__, str(e)[:80], src))
        return []
    core = s.split('# THE EXTENDED 20')[0]
    out = []
    for num, title, body in re.findall(r'^## (\d+)\.\s*(.+?)\n(.*?)(?=^## |\Z)', core, re.S | re.M):
        say = re.search(r'\*\*They say:\*\*\s*(.+?)\n', body)
        reb = re.search(r'\*\*The rebuttal.*?:\*\*\s*\n\n(.*?)(?=\n\*\*If you only)', body, re.S)
        one = re.search(r'\*\*If you only get one sentence:\*\*\s*\*?(.+?)\*?\s*$', body, re.M)
        if not (say and reb):
            continue
        card = {
            'n': int(num),
            't': title.strip(),
            # strip straight AND curly quotes: the vault authors “…”, and both renderers wrap the
            # value in &ldquo;&rdquo; again, which printed a doubled ““quote”” on every card.
            'say': say.group(1).strip().strip('"“”'),
            # the two paragraphs are CUSHION+ISOLATE then OVERCOME+CLOSE — keep the break
            'reb': [p.strip() for p in reb.group(1).strip().split('\n\n') if p.strip()],
            'one': (one.group(1).strip().strip('*') if one else ''),
        }
        # Spanish, if we have it. objections_es is NEW COPY, not canon — a faithful translation of
        # the English above, usted register, CIOC shape preserved. English stays source of truth;
        # a card with no Spanish says so on screen rather than rendering blank.
        try:
            import objections_es
            es = objections_es.ES.get(card['n'])
            if es:
                card['es'] = es
        except Exception:
            pass
        out.append(card)
    # Refresh the vendored cache so the next vault-less (CI) build ships these exact cards.
    # Best-effort: a read-only checkout must not fail the build over a cache write.
    if out:
        try:
            # The CACHE stays a FAITHFUL copy of the vault pack. Sanitising happens on both READ
            # paths instead, so flipping sender.json cnam_verified restores the caller-ID sentence
            # immediately rather than waiting for the next vault parse to rewrite this file.
            json.dump(out, open(_DRILL_CACHE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        except Exception:
            pass
    return _strip_cnam(out)


# "Not interested" — the reflex brush-off, and the single most common early hang-up. HARD-CODED here
# rather than parsed from the vault drill pack (2026-09-14) so it CANNOT be dropped by a build that
# reads a vault-less or stale vault: load_objections rewrites call_objections.json from whatever the
# local vault holds, so a runner whose vault lacks this card would silently strip it from the shipped
# cache. As a constant it is on every machine's build, vault or not. Same card shape load_objections
# emits (n, t, say, reb[], one, es{}), so renderSheet needs no change. No {tokens}: objection
# rebuttals render through esc() with no fillScript, so a token would print literally. Guardrails
# kept: "options" not outcomes, INTRODUCE the advisor, five-minute consult, not buying the house,
# no either/or exit, ends warm. ES is usted. NEPQ voice (disarm the reflex, curious reopen).
NOT_INTERESTED_CARD = {
    'n': 15,
    't': 'Not Interested (The Reflex Brush-Off)',
    'say': "I'm not interested.",
    'reb': [
        "That's not a problem at all — honestly, I wasn't expecting you to be. Almost everybody I "
        "reach about a place like yours says the exact same thing when I first call, so you're in "
        "good company. I'm not here to sign you up for anything, and I'm not calling to buy the "
        "house. Real quick though, just so I'm not the twelfth person wasting your afternoon — has "
        "anybody actually sat down and shown you what happens to your balance every time that sale "
        "date gets pushed... or is that still kind of a question mark for you?",
        "Because that's the only reason I called — not to pitch you a loan. Our senior advisor, "
        "30-plus years in mortgages and foreclosure workouts, just lays your real options out in "
        "about five minutes, free, and you decide what to do with them. Worst case, you know more "
        "than you did this morning, and we part friends. That's fair, right?",
    ],
    'one': "I'm not asking you to be interested — I'm asking if it's worth five free minutes to know "
           "your options before that date hits.",
    'es': {
        'say': 'No estoy interesado.',
        'reb': [
            'No hay ningún problema — la verdad, ni esperaba que lo estuviera. Casi todas las personas '
            'con las que hablo sobre una casa como la suya me dicen exactamente lo mismo cuando llamo la '
            'primera vez, así que está en buena compañía. No le vengo a inscribir en nada, y no le llamo '
            'para comprarle la casa. Rapidito, nada más para no ser la persona número doce que le quita '
            'la tarde: ¿alguien ya se sentó con usted y le mostró qué le pasa a su saldo cada vez que '
            'empujan esa fecha de la subasta... o eso todavía es una interrogante?',
            'Porque esa es la única razón por la que llamé — no para venderle un préstamo. Nuestro asesor '
            'principal, más de 30 años en hipotecas y en resolver casos de ejecución, le pone sus '
            'opciones reales sobre la mesa en unos cinco minutos, gratis, y usted decide qué hacer con '
            'ellas. En el peor de los casos, sabe más de lo que sabía esta mañana, y quedamos como '
            'amigos. ¿Verdad que sí?',
        ],
        'one': 'No le pido que esté interesado — le pregunto si vale cinco minutos gratis conocer sus '
               'opciones antes de que llegue esa fecha.',
    },
}


# "Wrong number" + instant hang-up (2026-09-14, field report). DISTINCT from card 8 "The Wrong House
# (Denial)": that one denies the FORECLOSURE and stays on the line to argue; this one denies the
# NUMBER and hangs up in ~2 seconds, and half the time it is a dodge by the actual owner. So the whole
# card is built for SPEED — a fast, apologetic, low-status catch delivered BEFORE the click, then one
# ownership question that reopens WITHOUT tripping the never-say rule ("foreclosure" to a non-owner):
# it says "county paperwork," never the word, and only after they engage as the owner. Honors a real
# wrong number — reb2 lets them go warm; a genuine no is logged 'wrong' and never argued (that is
# harassment and burns the number). Hard-coded for the same durability reason as NOT_INTERESTED_CARD.
WRONG_NUMBER_CARD = {
    'n': 16,
    't': 'Wrong Number (+ Instant Hang-Up)',
    'say': "You've got the wrong number.  [click]",
    'reb': [
        "Oh — my apologies, I may have dialed wrong. One quick second so I'm not bothering the wrong "
        "person: I'm just trying to reach the owner of the property on my paperwork here... that's "
        "not you, is it?",
        "If it's honestly not you — no problem at all, I'll let you go, sorry to have bothered you. "
        "But if it IS your place, this is worth thirty seconds: I've got county paperwork on it, and "
        "the people who look at it early are the ones who keep their choices. Five free minutes with "
        "an advisor who's done this thirty years — and if it turns out to be nothing, we part as "
        "friends. Fair enough?",
    ],
    'one': "Sorry — I think I may have dialed wrong. I'm just trying to reach the owner of the "
           "property on my paperwork... that's not you, is it?",
    'es': {
        'say': 'Tiene el número equivocado.  [cuelga]',
        'reb': [
            'Ay — disculpe, capaz marqué mal. Un segundito para no estar molestando a la persona '
            'equivocada: nada más estoy tratando de localizar al dueño de la propiedad que tengo aquí '
            'en mi papeleo... ¿ese no es usted, verdad?',
            'Si de verdad no es usted — no hay ningún problema, lo dejo ir, disculpe la molestia. Pero '
            'si SÍ es su propiedad, esto vale treinta segundos: tengo papeleo del condado sobre ella, y '
            'las personas que lo revisan temprano son las que se quedan con opciones. Cinco minutos '
            'gratis con un asesor que lleva treinta años en esto — y si resulta no ser nada, quedamos '
            'como amigos. ¿Le parece justo?',
        ],
        'one': 'Disculpe — creo que marqué mal. Nada más busco al dueño de la propiedad que tengo en mi '
               'papeleo... ¿ese no es usted, verdad?',
    },
}

# Someone who is NOT the owner denies the case and gets defensive (2026-10-16, field report: the
# caller told the owner's husband about the court case, he said "no there isn't, we'll figure it
# out" and hung up). Card 8 is the OWNER denying; this is a spouse or relative, and the word
# "foreclosure" has usually already slipped (NEVER_SAY). So the card does not argue or repeat it: it
# takes the heat out, leaves the number for the owner, and gets off the phone warm. Their denial is
# not the owner's answer and not an opt-out; the next touch goes to the owner on another number.
# Hard-coded for the same durability reason as NOT_INTERESTED_CARD. No {tokens} (esc(), not fillScript).
FAMILY_DENIAL_CARD = {
    'n': 17,
    't': 'Spouse or Family Says "There\'s No Case"',
    'say': "No, there isn't. We're not in anything. We'll figure it out.  [about to hang up]",
    'reb': [
        "Okay — then I'm glad I asked, and I'm sorry if that came out of nowhere. I'm not here to argue "
        "with you about it at all. I just go by the paperwork that gets filed on a property, and "
        "sometimes it's old, or it's already being handled. If that's the case here, that's great news.",
        "The only thing I'd ask: could you let the owner know I called about the property? I'll leave my "
        "number with you. If it's nothing, they can ignore it, no harm done. Thanks for picking up.",
    ],
    'one': "No problem, I'm not here to argue. Could you just let the owner know I called about the "
           "property? If it's nothing, they can ignore it.",
    'es': {
        'say': 'No, no hay nada de eso. Nosotros estamos bien. Lo vamos a resolver.  [a punto de colgar]',
        'reb': [
            'Está bien — entonces qué bueno que pregunté, y disculpe la sorpresa. No le llamo '
            'para discutir con usted para nada. Yo me guío por el papeleo que se registra sobre una '
            'propiedad, y a veces es viejo, o ya lo están resolviendo. Si es así, qué buena noticia.',
            'Lo único que le pido: ¿le puede avisar al dueño que llamé por la propiedad? Le dejo mi '
            'número. Si no es nada, lo puede ignorar, sin problema. Gracias por contestar.',
        ],
        'one': 'No hay problema, no le llamo para discutir. ¿Le puede avisar al dueño que llamé por la '
               'propiedad? Si no es nada, lo puede ignorar.',
    },
}

# Cards that must ship on EVERY build regardless of the vault. Appended by objection_cards() below.
_HARDCODED_CARDS = [NOT_INTERESTED_CARD, WRONG_NUMBER_CARD, FAMILY_DENIAL_CARD]


def objection_cards():
    """load_objections() + the hard-coded cards (_HARDCODED_CARDS), each appended at most once.

    Dedup by number AND title so a vault copy of the same card (this desktop had 'Not interested' in
    the vault before the 2026-09-14 revert; a future one could reappear) never double-renders — the
    vault version wins if present, the constant fills in when it is not. Exactly one of each ships.
    """
    cards = load_objections()
    nums = {c.get('n') for c in cards}
    titles = {(c.get('t') or '').strip().lower() for c in cards}
    for hc in _HARDCODED_CARDS:
        if hc['n'] not in nums and hc['t'].strip().lower() not in titles:
            cards.append(hc)
            nums.add(hc['n'])
            titles.add(hc['t'].strip().lower())
    return cards


# ── GUIDED CALL FLOW (2026-09-15, Alejandro) ─────────────────────────────────────────────────────
# "Every line, one at a time: the line -> the tonality -> WAIT -> what they might say -> go that route,
# all the way to the end." A second RENDERER over the SAME payload, never a second vocabulary: every
# spoken line below is the existing constant (openers, the six NEPQ beats, frame, bridge, busy, f15,
# voicemail, objection cards). The only NEW copy is the handful of short lines that the 09-14 drills
# proved were missing (the "what do you do?" answer, the "you buying my house?" defuse, "send me
# something", "let me think", the booking read-back, the gatekeeper, a tougher consequence rail) —
# all additive, all inside the copy law. Rendered by renderGuided() as an additive GUIDED/FULL toggle;
# the FULL sheet is untouched and the balloon lane (no `flow`) never sees it.
#
# Why this shape fixes the leaks the drills exposed: LISTEN is a rendered step, so the pause is the
# move instead of a gap to fill with "um / real quick"; the branches are pre-loaded so he is never
# scrambling for words; every line carries its tone; and the advisor ask is UNREACHABLE except through
# beats 1-5 — the flow itself will not let him run to the close.
#
# No {tokens} in the new lines except {phone}/{st1}, which fillScript resolves. Verbal fill-ins are
# [square brackets] (rendered literally as coaching cues — fillScript only touches {curly}).
INTRO_30_EN = ("Fair question. Honestly, all I do is — I get a copy of the court file on a place, and before "
               "that date hits I help the owner see what options they've actually got. That's it. Most "
               "people don't know they have any... does that make sense?")
INTRO_30_ES = ("Buena pregunta. La verdad, lo único que hago es esto: consigo una copia del expediente de la "
               "corte sobre una propiedad, y antes de que llegue esa fecha ayudo al dueño a ver qué opciones "
               "tiene de verdad. Eso es todo. La mayoría no sabe que tiene alguna... ¿tiene sentido?")
DEFUSE_BUY_EN = "No — I'm not buying anything, I promise. That's not what this is."
DEFUSE_BUY_ES = "No — no le vengo a comprar nada, se lo prometo. Esto no es eso."
CONSEQ_EN = [
    "Do you want to have to go through all that... if you... if you didn't have to?",
    "Why look at fixing this now? Why not just push it down the road like a lot of people do... who end "
    "up losing the house they could've kept?",
]
CONSEQ_ES = [
    "¿Usted quiere tener que pasar por todo eso... si... si no tuviera que hacerlo?",
    "¿Por qué ver cómo resolver esto ahora? ¿Por qué no dejarlo para después como hace mucha gente... que "
    "termina perdiendo la casa que pudo haber conservado?",
]
SENDINFO_EN = ("Yeah, I can do that for sure... now, just so I send you the right thing and not a stack of "
               "junk — what specifically would you want it to show you?")
SENDINFO_ES = ("Claro, con gusto... ahora, para mandarle lo correcto y no un montón de papeles: ¿qué "
               "específicamente quisiera que le mostrara?")
THINK_EN = ("That's fair — most people want to. Just so I make sure I actually answered it... what "
            "specifically do you want to think over?")
THINK_ES = ("Es justo — la mayoría quiere pensarlo. Nada más para asegurarme de haberle respondido bien... "
            "¿qué específicamente quiere pensar?")
BOOK_EN = ("Perfect — I've got you down for [the time they picked]. Do me one favor before we hang up: "
           "save my number right now... it's {phone}. ... Now read it back to me, so I know you've got it "
           "right.")
BOOK_ES = ("Perfecto — lo tengo anotado para [la hora que escogió]. Hágame un favor antes de colgar: "
           "guarde mi número ahora mismo... es el {phone}. ... Ahora léamelo de vuelta, para saber que lo "
           "tiene bien.")
# Gatekeeper / not the owner: "the property on {st1}", never the word foreclosure (NEVER_SAY).
WHO_EN = "It's {sender}, with Biscayne Solutions Group. I'm calling for the owner of {st1}. That's you, right?"
WHO_ES = "Le habla {sender}, de Biscayne Solutions Group. Llamo por el dueño de {st1}. Es usted, ¿verdad?"
# THE FALLBACK when the greeting named the wrong person ("this isn't Lewis" / "who?"). Light, no
# apology speech, no reason for the call. Find out if it is the right number, then route.
NOTME_EN = "Oh, my bad. I'm looking for {first}. Do I have the right number for them?"
NOTME_ES = "Ay, disculpe. Busco a {first}. ¿Tengo el número correcto?"
NOTME_AEN = "Oh, my bad. I'm looking for the owner of {st1}. Do I have the right number?"
NOTME_AES = "Ay, disculpe. Busco al dueño de {st1}. ¿Tengo el número correcto?"
GATE_EN = ("No problem at all — when's usually a good time to catch them? ... Or if it's easier, could I "
           "leave my number with you? It's {phone}, and it's about the property on {st1}.")
GATE_ES = ("No hay problema — ¿a qué hora suele estar? ... O si es más fácil, ¿le puedo dejar mi número? "
           "Es el {phone}, y es sobre la propiedad en {st1}.")


# THEIR PHONE'S AI ANSWERED (2026-10-22, Alejandro: "make it something unique hook as a pattern
# interrupt"). iPhone "Ask Reason for Calling" (iOS 26) and Pixel Call Screen answer an unknown number,
# ask the caller's name and reason, and show the owner a TRANSCRIPT. The owner never hears the voice,
# so the line is a one-line text read in a few seconds. Talking to the phone itself is the interrupt:
# no robocall does that, and "real person, not a robocall" is literally true because he reads it live.
# Never "foreclosure" here (NEVER_SAY): the transcript can sit on a lock screen anyone can read. Live
# voice only -- an AI or recorded voice answering their screener is an artificial-voice call (TCPA).
SCREEN_EN = "Hey phone, tell {first} it's {sender}. Real person, not a robocall. It's about the house on {st1}. I'll wait."
SCREEN_ES = "Oiga teléfono, dígale a {first} que es {sender}. Persona real, no es una grabación. Es sobre la casa en {st1}. Aquí espero."
SCREEN_AEN = "Hey phone, tell the owner of {st1} it's {sender}. Real person, not a robocall. I'll wait."
SCREEN_AES = "Oiga teléfono, dígale al dueño de {st1} que es {sender}. Persona real, no es una grabación. Aquí espero."
# Second or third try: same voice, now it admits it is back, and hands them an easy no.
SCREEN2_EN = "Hey phone, it's {sender} again for {first}. Still a real person. Ten seconds about {st1}, or {first} can tell me no and I'm gone."
SCREEN2_ES = "Oiga teléfono, otra vez {sender} para {first}. Sigo siendo persona real. Diez segunditos sobre {st1}, o me dice que no y no molesto más."
SCREEN2_AEN = "Hey phone, it's {sender} again for the owner of {st1}. Still a real person. Ten seconds, or tell me no and I'm gone."
SCREEN2_AES = "Oiga teléfono, otra vez {sender} para el dueño de {st1}. Sigo siendo persona real. Diez segunditos, o me dice que no y no molesto más."
SCREEN_TONE = ("Smile, a little amused -- you are talking to their phone. Slow and clear, it is being "
               "typed out. Then go quiet and stay on the line.")
SCREEN_LISTEN = ("They read your words as text, they do not hear you. Silence is fine; iPhone waits about "
                 "30 seconds before it offers a message.")

# "ARE YOU AN INVESTOR?" (2026-09-16 field debrief, 9107 NW 182 TER). Answered "we specialize in
# pre-foreclosures" -> a realtor-owner heard a wholesaler and hung up. The honest line is the script's
# own: "not calling to buy your house". NEVER claim BSG is not an investor (it does flip / cash-for-keys).
INVESTOR_EN = ("Fair question. No, I'm not calling to buy your house. What I do is help owners see every option "
               "they've got before that case moves, so whatever you decide, you decide it with all the facts. "
               "Can I ask you one thing?")
INVESTOR_ES = ("Buena pregunta. No, no le llamo para comprarle la casa. Lo que hago es ayudar a los dueños a ver "
               "todas las opciones que tienen antes de que ese caso avance, para que lo que decida, lo decida con "
               "toda la información. ¿Le puedo preguntar una cosa?")
# "I'M A REALTOR / SELLING IT MYSELF" — same call. Insure the plan (card 13, the Parachute), never
# compete with it, and never quote an agent their own home's value ("do your research"). The question
# lets THEM find the gap between "under contract" and "closed" while the case keeps moving.
REALTOR_EN = ("Honestly, selling it is a smart move, and you know that market, so I'm not going to throw a "
              "number at you. One question, though... when you say sell it soon, do you mean under contract, "
              "or closed?")
REALTOR_ES = ("La verdad, venderla es una buena jugada, y usted conoce ese mercado, así que no le voy a tirar un "
              "número. Una pregunta, eso sí... cuando dice venderla pronto, ¿quiere decir bajo contrato, o ya "
              "cerrada?")
# "I'M ALREADY SELLING IT" (2026-10-22 field call, Davie: the owner said she was already selling and it
# was finalized; the script only had "realtor / selling it myself", which asks under contract vs closed
# and then pushes on). Selling to a buyer is a different call. If it is signed, we do NOT try to pull
# them out of that contract: we become the backup and get the closing date. If it is not signed, three
# questions (who with, what they need to walk away with, what is owed), then a second number to compare.
# "Better" may only mean cash, as-is, no commissions, their timeline, before any sale. No number before
# equity is verified, no fee, never "stop the sale", no buy-back or rent-back.
SELLING_EN = ("Got it, good that you've got a plan. Can I ask... is it signed with a buyer already, or still "
              "being worked out?")
SELLING_ES = ("Entiendo, qué bueno que ya tiene un plan. ¿Le puedo preguntar... ya firmó con un comprador, o "
              "todavía lo están arreglando?")
SELLSIGNED_EN = ("Then finish it, I won't get in the way of that. Just so you have a backup... if anything falls "
                 "through before closing, would it be okay if I checked back? When is it set to close?")
SELLSIGNED_ES = ("Entonces termínelo, no me voy a meter en eso. Nada más para que tenga un respaldo... si algo se "
                 "cae antes del cierre, ¿le parece bien si lo vuelvo a llamar? ¿Para cuándo está el cierre?")
SELLOPEN_EN = [
    "Who are you working with on it, an agent, or a buyer who reached out to you?",
    "What do you need to walk away with for this to work for you?",
    "Do you know roughly what's left on the mortgage?",
    "Would a second number to compare hurt? Our senior advisor can lay it out in five minutes, free, no "
    "obligation.",
]
SELLOPEN_ES = [
    "¿Con quién lo está haciendo, un agente, o un comprador que lo contactó?",
    "¿Con cuánto necesita quedarse para que esto le funcione?",
    "¿Sabe más o menos cuánto queda de la hipoteca?",
    "¿Le haría daño tener otro número para comparar? Nuestro asesor principal se lo explica en cinco minutos, "
    "gratis, sin compromiso.",
]
# "WE ALREADY GOT IT REINSTATED" (2026-09-30 field call: the owner said the loan was reinstated, the
# script had no button for it, and the call went down a rabbit hole into "not interested"). Be glad
# with them, never probe the deal or doubt it, and ask the ONE question that is ours to ask: a
# reinstated loan can leave the court case open until the plaintiff dismisses it, which is why the
# case is still on our list. No sale number, no offer, no "we can stop it". Then let them go.
REINSTATED_EN = ("Oh good, honestly that's the best way this can end, and a lot of people never get there. "
                 "I won't keep you. Just so I don't bother you again for nothing... has the court case "
                 "actually been closed out, or is it still showing open?")
REINSTATED_ES = ("Ah, qué bueno. La verdad es la mejor forma en que esto puede terminar, y mucha gente nunca "
                 "lo logra. No le quito tiempo. Nada más para no molestarlo otra vez sin razón... ¿el caso en "
                 "la corte ya se cerró, o todavía aparece abierto?")


# ── CHAD'S FRAMEWORK (2026-10-13, Alejandro: "yes go on" on the draft in the thread) ──────────────
# Taken from a probate coaching call: his POSTURE, not his toolbox. Permission before personal
# questions, keep-or-sell then silence, separate keep and sell branches, the house only after a yes,
# everyone on the deed at the meeting. NOT taken, on purpose: a bankruptcy "emergency button", "we
# can stop it in hours", bridge loans, listing the house, sub-to / lease options, quoting equity.
# Those are legal advice, promised outcomes, lending or licensed work (#57, s. 501.1377, NEVER_SAY).
# "most of them opened with an offer. I'm not going to do that" is true by #57 (no number until
# equity is verified); never turn it into "I'm not a buyer" (see INVESTOR_EN).
PERMISSION_EN = ("Before I ask you anything... you've probably had a few people call about this house "
                 "already, and most of them opened with an offer. I'm not going to do that. To be any use "
                 "to you I'd have to ask a couple of personal questions. If one of them is none of my "
                 "business, just tell me and I'll skip it. Is that okay?")
PERMISSION_ES = ("Antes de preguntarle nada... seguramente ya lo han llamado varias personas por esta casa, "
                 "y la mayoría empezó con una oferta. Yo no voy a hacer eso. Para poder servirle de algo "
                 "tendría que hacerle un par de preguntas personales. Si alguna no es asunto mío, dígamelo "
                 "y la salto. ¿Le parece bien?")
# KEEP branch: can it actually be caught up? We refer and introduce; we never arrange or lend.
KEEP_EN = [
    "What happened, if you don't mind me asking?",
    "Is the income back, or coming back? Roughly when?",
    "If it came to it, is there anyone, family or friends, who could help you catch it up?",
    "Has the bank or their attorney given you the number to catch it up?",
]
KEEP_ES = [
    "¿Qué pasó, si no le molesta que le pregunte?",
    "¿Ya volvió el ingreso, o va a volver? ¿Más o menos cuándo?",
    "Si hiciera falta, ¿hay alguien, familia o amigos, que le pueda ayudar a ponerse al día?",
    "¿El banco o su abogado le ha dado la cantidad para ponerse al día?",
]
KEEP_TURN_EN = ("If keeping it doesn't work on these numbers, would it help to at least see what selling "
                "looks like, so it's your choice and not the court's?")
KEEP_TURN_ES = ("Si quedarse con ella no da con estos números, ¿le ayudaría por lo menos ver cómo sería "
                "venderla, para que la decisión sea suya y no de la corte?")
# SELL branch: ask only. Write their numbers down; never subtract out loud (#57: no number until
# equity is verified).
SELL_EN = [
    "Roughly what do you still owe on it, if you know?",
    "What do you think it would sell for today?",
    "If it sold, where would you go? Do you have something lined up?",
    "Who else is on the deed, or part of this decision?",
]
SELL_ES = [
    "¿Más o menos cuánto debe todavía, si lo sabe?",
    "¿En cuánto cree que se vendería hoy?",
    "Si se vende, ¿a dónde iría? ¿Tiene algo en mente?",
    "¿Quién más está en la escritura, o es parte de esta decisión?",
]
NONUMBER_EN = "I'll check the records before I say anything about numbers. I'd rather be right than fast."
NONUMBER_ES = "Voy a revisar los registros antes de decirle cualquier número. Prefiero estar en lo correcto que ser rápido."
EVERYONE_EN = ("When we sit down, I'd like everyone on the deed there, so nobody hears it secondhand. Can "
               "you get them there?")
EVERYONE_ES = ("Cuando nos sentemos, me gustaría que estén todos los que aparecen en la escritura, para que "
               "nadie se entere de segunda mano. ¿Los puede reunir?")
HOUSE_EN = ("Thanks. Now that we've talked about you, can I ask a few quick things about the house so I do "
            "my homework before we meet? Bedrooms and baths, anything that needs fixing, how old the roof "
            "is, and is anyone renting it?")
HOUSE_ES = ("Gracias. Ya que hablamos de usted, ¿le puedo hacer unas preguntas rápidas sobre la casa para "
            "preparar todo antes de vernos? Cuartos y baños, algo que necesite arreglo, la edad del techo, "
            "y si alguien la está rentando.")
# Bankruptcy only when THEY raise it. Never advise filing, never "file and don't finish it".
BKREF_EN = ("That's a question for a bankruptcy attorney, not me, and I can get you a free referral. I "
            "can't tell you whether to file.")
BKREF_ES = ("Esa es una pregunta para un abogado de bancarrota, no para mí, y le puedo conseguir una "
            "referencia gratis. Yo no le puedo decir si debe declararse o no.")
for _a, _b in ((KEEP_EN, KEEP_ES), (SELL_EN, SELL_ES)):
    if len(_a) != len(_b):
        raise RuntimeError('call_mode: keep/sell branch has %d EN vs %d ES lines' % (len(_a), len(_b)))


def _beat(i):
    """The i-th NEPQ beat (label, purpose, EN, ES) — the SAME strings the full sheet renders."""
    k, w = NEPQ_K[i]
    return k, w, NEPQ_Q_EN[i], NEPQ_Q_ES[i]


def _flow():
    """The guided call as a list of steps. Each: id, k (label), en/es (the line) OR rail (a list of
    short lines), tone, listen, br (branches: [what they said, target]), ret (where a detour to an
    objection card returns to). Targets: a step id · 'obj:N' (objection card) · 'end:<outcome k>'."""
    q1, q2, q3, q4, q5, q6 = (_beat(i) for i in range(6))
    return [
        {'id': 'greet', 'k': 'THE OPENER',
         'en': GREET_EN, 'es': GREET_ES, 'aen': GREET_ANON_EN, 'aes': GREET_ANON_ES,
         'tone': 'Familiar, like you already know them: their name, then "can you hear me?". Never '
                 '"is this...?". Then STOP.',
         'listen': 'Wait. If it is not them, they will tell you. Do not fill the gap.',
         'br': [['Good / hey / that\'s me', 'disarm'], ['Who\'s this? / who\'s asking?', 'who'],
                ['That\'s not me / who?', 'notme'],
                ['Wrong number', 'obj:16'], ['Not here / can I take a message?', 'gate'],
                ['Their phone\'s AI answered (asks name + reason)', 'screen'],
                ['Straight to voicemail', 'vm'], ['I have a lawyer', 'lawyer'], ['Hung up on me', 'end:notint']],
         'ret': 'disarm'},
        # Not them: the assumed name was wrong. Ask if it is the right number, then route.
        {'id': 'notme', 'k': 'NOT THEM — the fallback',
         'en': NOTME_EN, 'es': NOTME_ES, 'aen': NOTME_AEN, 'aes': NOTME_AES,
         'tone': 'Light and quick. No reason for the call, nothing about the house.',
         'listen': 'Right number but not here = take the message line. No one by that name = wrong number.',
         'br': [['Oh, that is me', 'disarm'], ['They\'re not here / I can take a message', 'gate'],
                ['Who\'s asking? / what\'s it about?', 'who'],
                ['No one by that name / wrong number', 'obj:16'], ['Hung up on me', 'end:notint']],
         'ret': 'disarm'},
        # "Who's asking?" is not a yes: a spouse or a tenant asks it too, and the next line says
        # foreclosure (NEVER_SAY). Name yourself, then confirm the owner before the question.
        {'id': 'who', 'k': '"WHO\'S ASKING?" — confirm the owner first',
         'en': WHO_EN, 'es': WHO_ES,
         'tone': 'Easy and friendly. Your name, the company, then confirm. No reason yet.',
         'listen': 'Only a clear yes gets the next line.',
         'br': [['Yes, that\'s me', 'disarm'], ['No / not here', 'gate'], ['What\'s it about?', 'gate'],
                ['Wrong number', 'obj:16'], ['Hung up on me', 'end:notint']],
         'ret': 'disarm'},
        {'id': 'disarm', 'k': 'YOUR OPENER — ask, don\'t tell',
         # Named: the greeting was only "Hi, {first}? Can you hear me?", so say who we are first.
         # No name: the greeting already did, so the question alone (aen/aes).
         'en': INTRO_EN + ' ' + _OPEN_ASK_EN, 'es': INTRO_ES + ' ' + _OPEN_ASK_ES,
         'aen': _OPEN_ASK_EN, 'aes': _OPEN_ASK_ES,
         'tone': 'Calm and plain. Your name, the company, then the question. Do NOT say their address, '
                 'their sale date or the word foreclosure here. Then STOP.',
         'listen': 'Wait for the answer. Do not explain anything yet. A lawyer = one line and you are done.',
         'br': [['Worth two minutes / what is it?', 'nots'], ['I have a lawyer handling it', 'lawyer'],
                ["What case? / I didn't know", 'news'], ['What? / who is this?', 'nots'],
                ['Already handled', 'obj:1'], ['Hung up on me', 'end:notint'],
                ['What do you do?', 'intro30'],
                ['You buying my house?', 'defusebuy'], ['Are you an investor?', 'investor'],
                ['Already selling it / finalized', 'selling'], ["I'm a realtor / selling it myself", 'realtor'], ['Not interested', 'obj:15'],
                ['I\'m busy, call me back', 'busy'], ['The bank / a mod is handling it', 'obj:1'],
                ['We already reinstated', 'reinstated'], ['Don\'t call me again', 'end:dnc']],
         'ret': 'nots'},
        {'id': 'lawyer', 'k': 'THEY HAVE A LAWYER — one line, done',
         'en': LAWYER_EN, 'es': LAWYER_ES,
         'tone': 'Calm, short, no argument. Do not ask who the lawyer is or what the plan is.',
         'listen': 'Hang up. Log it Do Not Contact and note "has a lawyer". No re-dial, no text.',
         'br': [['Done: Do Not Contact', 'end:dnc']],
         'ret': 'lawyer'},
        {'id': 'news', 'k': "THEY DIDN'T KNOW — be human first",
         'en': _OPEN_NEWS_EN, 'es': _OPEN_NEWS_ES,
         'tone': 'Soft and slow. This is news to them. No pitch, no hurry.',
         'listen': 'Give them a second. Let them react.',
         'br': [['Continue →', 'nots'], ['I have a lawyer handling it', 'lawyer'],
                ['We already reinstated', 'reinstated'], ['Not interested', 'obj:15'],
                ['Don\'t call me again', 'end:dnc']],
         'ret': 'nots'},
        {'id': 'nots', 'k': 'THE TWO NOTS + permission',
         'en': _OPEN_NOTS_EN, 'es': _OPEN_NOTS_ES,
         'tone': 'Slow on the two NOTS. Then ask permission and STOP.',
         'listen': 'They will test you here. Whatever they say, do not get defensive.',
         'br': [['Okay / sure', 'frame'], ['What\'s this about? / what do you do?', 'intro30'],
                ['You buying my house?', 'defusebuy'], ['Are you an investor?', 'investor'],
                ['Already selling it / finalized', 'selling'], ["I'm a realtor / selling it myself", 'realtor'], ['Not interested', 'obj:15'],
                ['I\'m busy, call me back', 'busy'], ['I have a lawyer handling it', 'lawyer'],
                ['The bank / a mod is handling it', 'obj:1'],
                ['We already reinstated', 'reinstated'], ['Don\'t call me again', 'end:dnc']],
         'ret': 'frame'},
        {'id': 'intro30', 'k': 'WHAT DO YOU DO? — one humble line',
         'en': INTRO_30_EN, 'es': INTRO_30_ES,
         'tone': 'Humble, one breath, zero pitch. Answer it and hand it back.',
         'listen': 'A skeptic asked. Answer, then stop.',
         'br': [['Okay, go ahead', 'frame'], ['Are you an investor?', 'investor'],
                ['Already selling it / finalized', 'selling'], ["I'm a realtor / selling it myself", 'realtor'], ['Not interested', 'obj:15'], ['I\'m good, it\'s handled', 'obj:1']],
         'ret': 'frame'},
        {'id': 'defusebuy', 'k': 'KILL THE BUYING FEAR',
         'en': DEFUSE_BUY_EN, 'es': DEFUSE_BUY_ES,
         'tone': 'Flat and fast, then a beat. Kill the fear — never argue it.',
         'listen': 'Let it land.',
         'br': [['Okay... so what is it?', 'frame'], ['Already selling it / finalized', 'selling'], ["I'm a realtor / selling it myself", 'realtor'],
                ['Still not interested', 'obj:15']],
         'ret': 'frame'},
        {'id': 'investor', 'k': '"ARE YOU AN INVESTOR?" — the honest answer',
         'en': INVESTOR_EN, 'es': INVESTOR_ES,
         'tone': "Calm and unbothered: it's a fair question, not an accusation. Say the true line, 'I'm not calling "
                 "to buy your house.' NEVER claim we're not investors, and never say 'we specialize in pre-foreclosures'.",
         'listen': 'If they relax, set the frame. If they keep probing, stay honest and short. Never dodge.',
         'br': [['Okay, what is it?', 'frame'], ['Already selling it / finalized', 'selling'], ["I'm a realtor / selling it myself", 'realtor'],
                ['Still not interested', 'obj:15'], ["Don't call me again", 'end:dnc']],
         'ret': 'frame'},
        {'id': 'realtor', 'k': "I'M A REALTOR / SELLING IT MYSELF — insure the plan",
         'en': REALTOR_EN, 'es': REALTOR_ES,
         'tone': "Back their plan: you're the parachute, not the competition. NEVER quote their home's value to an "
                 "agent; ask theirs. Curious on the question, then silence.",
         'listen': 'Let THEM notice the gap between under contract and closed. If they mention illness or family, '
                   'stop and be human first.',
         'br': [['"Closed" in a month (tight)', 'obj:13'], ['"Under contract", plenty of time', 'q2'],
                ["It's handled, don't worry", 'obj:13'], ['Not interested', 'obj:15']],
         'ret': 'q2'},
        {'id': 'selling', 'k': '"I\'M ALREADY SELLING IT" — signed or not?',
         'en': SELLING_EN, 'es': SELLING_ES,
         'tone': "Back their plan, no pushback. One question, then silence. You are the backup, not the competition.",
         'listen': "Signed with a buyer, or still being worked out? That answer decides everything after it.",
         'br': [['Signed / under contract / finalized', 'sellsigned'], ['Not signed yet / still working it out', 'sellopen'],
                ['Selling it myself / with a realtor', 'realtor'], ['Not interested', 'obj:15'],
                ["Don't call me again", 'end:dnc']],
         'ret': 'q2'},
        {'id': 'sellsigned', 'k': 'SIGNED — be the backup, get the closing date',
         'en': SELLSIGNED_EN, 'es': SELLSIGNED_ES,
         'tone': "Glad for them. Do NOT try to pull them out of a signed contract, do not doubt the buyer, no number. "
                 "Get the closing date, thank them, leave.",
         'listen': "Write the closing date in the note and set the follow-up a few days before it.",
         'br': [['Gave me the closing date / okay to check back', 'end:talked'], ['Not interested', 'end:notint'],
                ["Don't call me again", 'end:dnc']],
         'ret': 'sellsigned'},
        {'id': 'sellopen', 'k': 'NOT SIGNED — three questions, then a second number',
         'rail': {'en': SELLOPEN_EN, 'es': SELLOPEN_ES},
         'tone': "Curious, slow, one at a time, in order. 'Better' only means cash, as-is, no commissions, their "
                 "timeline, before any sale. NO number until equity is verified. Never 'stop the sale', no fee, no "
                 "bankruptcy talk, no buy-back or rent-back.",
         'listen': "Write down who they're selling with, what they need to net, and what's owed. Then ask for a time.",
         'br': [['Open to a second number', 'q6'], ['Just send me something', 'sendinfo'],
                ["No, I'm happy with it", 'f15'], ["Don't call me again", 'end:dnc']],
         'ret': 'q6'},
        {'id': 'reinstated', 'k': '"WE ALREADY REINSTATED" — be glad, one question',
         'en': REINSTATED_EN, 'es': REINSTATED_ES,
         'tone': "Genuinely glad for them. Don't ask how, what it cost, or who did it, and don't doubt it. "
                 "No pitch, no number. One question, then you're leaving.",
         'listen': "A reinstated loan can leave the case open on the docket until the bank dismisses it. That's "
                   "why they're on your list. If it's closed, thank them and log it. Do not go back into the script.",
         'br': [['Closed / dismissed, all done', 'end:notint'], ['Still open / not sure', 'frame'],
                ['Not interested', 'end:notint'], ["Don't call me again", 'end:dnc']],
         'ret': 'frame'},
        {'id': 'frame', 'k': 'THE FRAME — set it before any question',
         'en': STATUS_FRAME_EN, 'es': STATUS_FRAME_ES,
         'tone': 'Neutral, expert, unhurried. You are setting the table, not pitching.',
         'listen': 'Their "yeah, that\'d help" is the first micro-yes.',
         'br': [['Sure / that\'d help', 'permission'], ['What kind of options? (do NOT present — ask)', 'permission'],
                ['I\'ve got it handled', 'obj:1'], ['We already reinstated', 'reinstated'], ['Are you an investor?', 'investor'],
                ['Already selling it / finalized', 'selling'], ["I'm a realtor / selling it myself", 'realtor'], ['Not interested', 'obj:15']],
         'ret': 'permission'},
        {'id': 'permission', 'k': 'ASK PERMISSION — this call is different',
         'en': PERMISSION_EN, 'es': PERMISSION_ES,
         'tone': 'Slow, low, unhurried. You are asking, not telling. If they sound ashamed, add one line: '
                 '"This happens to a lot of good people. Nothing to be embarrassed about."',
         'listen': 'Wait for the yes. It is the first yes that is not about money.',
         'br': [['Okay / go ahead', 'q1'], ['Why do you care? / what do you do?', 'intro30'],
                ['Are you an investor?', 'investor'], ['Not interested', 'obj:15'], ["Don't call me again", 'end:dnc']],
         'ret': 'q1'},
        {'id': 'q1', 'k': '1 · ' + q1[0], 'en': q1[2], 'es': q1[3],
         'tone': 'Curious. ' + q1[1],
         'listen': 'Their answer picks the branch. Do not fill the silence.',
         'br': [['Keep the house', 'k1'], ['Sell / get out / start fresh', 's1'], ['Already selling it / finalized', 'selling'], ["Selling it myself / I'm a realtor", 'realtor'], ["I don't know", 'probe'],
                ['It\'s handled / bank / mod', 'obj:1'], ['My lawyer\'s on it', 'obj:2']],
         'ret': 'q2'},
        {'id': 'k1', 'k': 'KEEP · what happened',
         'en': KEEP_EN[0], 'es': KEEP_ES[0],
         'tone': 'Soft, curious. Never make them say they are behind. We already know.',
         'listen': 'Job, health, divorce, a death. Let them tell it.',
         'br': [['They told me', 'k2'], ["Rather not say", 'k2']],
         'ret': 'k2'},
        {'id': 'k2', 'k': 'KEEP · is the income back',
         'en': KEEP_EN[1], 'es': KEEP_ES[1],
         'tone': 'Matter of fact. You are checking whether keeping it is real, not judging.',
         'listen': 'Back now, coming back, or not in sight.',
         'br': [['Back / coming back soon', 'k3'], ['Not in sight', 'k3'], ['Money\'s coming (check / family)', 'obj:4']],
         'ret': 'k3'},
        {'id': 'k3', 'k': 'KEEP · anyone who could help',
         'en': KEEP_EN[2], 'es': KEEP_ES[2],
         'tone': 'Gentle. Asking for family money is hard to say out loud.',
         'listen': 'A name, or no one.',
         'br': [['Yes, someone', 'k4'], ['No one', 'k4']],
         'ret': 'k4'},
        {'id': 'k4', 'k': 'KEEP · the catch-up number',
         'en': KEEP_EN[3], 'es': KEEP_ES[3],
         'tone': 'Curious. If they have it, write it down. Never say whether it is affordable.',
         'listen': 'Income or help that could cover it means keeping is realistic. Neither means it is not.',
         'br': [['Realistic: income or help', 'q2'], ['Not realistic', 'kturn'], ['Bank mod / lawyer on it', 'obj:1']],
         'ret': 'q2'},
        {'id': 'kturn', 'k': 'KEEP NOT WORKING — offer the other path',
         'en': KEEP_TURN_EN, 'es': KEEP_TURN_ES,
         'tone': 'Kind and slow. Their choice, not ours. Never push the sale.',
         'listen': 'A yes moves to selling. A no is respected.',
         'br': [['Yes, show me', 's1'], ['No, I want to keep it', 'q2'], ['Not interested', 'f15']],
         'ret': 's1'},
        {'id': 's1', 'k': 'SELL · what they owe',
         'en': SELL_EN[0], 'es': SELL_ES[0],
         'tone': 'Easy. Write it down. Do not react to the number.',
         'listen': 'A number, a guess, or "no idea". All fine.',
         'br': [['Gave a number', 's2'], ["Doesn't know", 's2']],
         'ret': 's2'},
        {'id': 's2', 'k': 'SELL · what they think it\'s worth',
         'en': SELL_EN[1], 'es': SELL_ES[1],
         'tone': 'Curious. Write it down. NEVER subtract out loud and never say an equity or offer number.',
         'listen': 'Their number, not ours.',
         'br': [['Gave a number', 's3'], ["Doesn't know", 's3'], ['What would YOU pay? / what\'s it worth?', 'nonumber']],
         'ret': 's3'},
        {'id': 'nonumber', 'k': 'NO NUMBER YET',
         'en': NONUMBER_EN, 'es': NONUMBER_ES,
         'tone': 'Calm and sure. This is the honest answer, not a dodge.',
         'listen': 'Then carry on with where they would go.',
         'br': [['Okay', 's3']],
         'ret': 's3'},
        {'id': 's3', 'k': 'SELL · where would they go',
         'en': SELL_EN[2], 'es': SELL_ES[2],
         'tone': 'Concerned, slow. This is the real stakes question. Let the silence sit.',
         'listen': 'A plan, family, or nothing at all.',
         'br': [['Has somewhere', 's4'], ['Nowhere yet', 's4']],
         'ret': 's4'},
        {'id': 's4', 'k': 'SELL · who else decides',
         'en': SELL_EN[3], 'es': SELL_ES[3],
         'tone': 'Practical. Everyone on title has to sign anyway.',
         'listen': 'Names. Spouse, siblings, an heir.',
         'br': [['Others on the deed / in the decision', 'everyone'], ['Just me', 'bridge']],
         'ret': 'bridge'},
        {'id': 'everyone', 'k': 'EVERYONE ON THE DEED AT THE MEETING',
         'en': EVERYONE_EN, 'es': EVERYONE_ES,
         'tone': 'Warm. At their pace, never "tonight". Adults on title, not the kids.',
         'listen': 'Saves a dead second meeting.',
         'br': [['Yes', 'bridge'], ['Not sure / hard to get them', 'bridge']],
         'ret': 'bridge'},
        {'id': 'probe', 'k': 'THEY WENT VAGUE — echo it back',
         'rail': {'en': PROBE_EN, 'es': PROBE_ES},
         'tone': 'Mirror their last words as a question. Get specific. One at a time.',
         'listen': 'Pick ONE. Then wait.',
         'br': [['They opened up', 'q2'], ['Still won\'t engage', 'f15']],
         'ret': 'q2'},
        {'id': 'q2', 'k': '2 · ' + q2[0], 'en': q2[2], 'es': q2[3],
         'tone': 'Curious, slow. When they say "no, nobody explained it" — LET THE SILENCE SIT. Do NOT explain.',
         'listen': 'Wait for the "no". It is your opening — do not fill it.',
         'br': [['No, nobody explained it', 'q3'], ['Yeah, they told me (ask: what\'d they tell you?)', 'q3'],
                ['It\'ll just get pushed again', 'obj:3']],
         'ret': 'q3'},
        {'id': 'q3', 'k': '3 · ' + q3[0], 'en': q3[2], 'es': q3[3],
         'tone': 'Concerned — a doctor, not a closer. Drop the fact, hand it back, STOP. You are not allowed to lecture here.',
         'listen': 'THEY say the number is a moving target. Not you.',
         'br': [['Moving target / no idea', 'q4'], ['I know the number', 'q4'],
                ['I\'m fine, don\'t worry about it', 'obj:13']],
         'ret': 'q4'},
        {'id': 'q4', 'k': '4 · ' + q4[0], 'en': q4[2], 'es': q4[3],
         'tone': 'Curious. Whatever plan they name — INSURE it, never fight it. You are the parachute.',
         'listen': 'This surfaces the plan they already have. Cushion it before anything else.',
         'br': [['Bank mod', 'obj:1'], ['Lawyer', 'obj:2'], ['Money\'s coming (check / family)', 'obj:4'],
                ['Already filed bankruptcy', 'end:dnc'], ['Planning to file bankruptcy', 'bkref'], ['Already selling it / finalized', 'selling'], ["Listing it / I'm a realtor", 'realtor'], ['Reinstated it already', 'reinstated'],
                ['Nothing / haven\'t really tried', 'q5'], ['Tried a lot, nothing worked', 'q5']],
         'ret': 'q5'},
        {'id': 'q5', 'k': '5 · ' + q5[0], 'en': q5[2], 'es': q5[3],
         'tone': 'Concerned, low, slow. Assumed statement + ONE tie-down, voice DOWN. Then SILENCE — do not rescue it.',
         'listen': 'They must say the pain out loud. If they do, you have EARNED the close.',
         'br': [['They said the pain (kids / wreck me / no plan B)', 'bridge'],
                ['"I\'m fine, it\'ll work out" (flat)', 'conseq'], ['Too late, nothing I can do', 'obj:9']],
         'ret': 'bridge'},
        {'id': 'conseq', 'k': 'STILL FLAT — push, with care',
         'rail': {'en': CONSEQ_EN, 'es': CONSEQ_ES},
         'tone': 'Challenging but caring — lean in. Pick ONE, voice down, then silence.',
         'listen': 'You want them to defend why they need to act. Let them.',
         'br': [['They felt it', 'bridge'], ['Still flat / not moving', 'f15']],
         'ret': 'bridge'},
        {'id': 'bridge', 'k': 'THE BRIDGE — their words back to them',
         'en': BRIDGE_EN, 'es': BRIDGE_ES,
         'tone': 'Calm, voice DOWN. Repeat what THEY want and what THEY feel. Then straight into the ask.',
         'listen': 'No pause needed — flow into the commitment.',
         'br': [['Continue to the ask →', 'q6']],
         'ret': 'q6'},
        {'id': 'q6', 'k': '6 · ' + q6[0], 'en': q6[2], 'es': q6[3],
         'tone': 'EARNED IT? Then: calm, voice DOWN on "right". ONE tie-down, then the time. A when — never a whether. No promises.',
         'listen': 'Two ways to say yes. Wait for the time.',
         'br': [['Later today', 'book'], ['Tomorrow morning', 'book'], ['Just send me something', 'sendinfo'],
                ['Let me think about it', 'think'], ['I\'m busy right now', 'busy'], ['No thanks, I\'m good', 'f15']],
         'ret': 'q6'},
        {'id': 'sendinfo', 'k': '"JUST SEND ME SOMETHING"',
         'en': SENDINFO_EN, 'es': SENDINFO_ES,
         'tone': 'Agreeable, then ONE question. Whatever they say next is their real concern.',
         'listen': 'Never send blind — that is how you never hear back.',
         'br': [['They told me what they want to see → back to the questions', 'q1'],
                ['They named a concern → handle it, re-ask', 'q6'], ['Fine, just send it', 'end:talked']],
         'ret': 'q6'},
        {'id': 'think', 'k': '"LET ME THINK ABOUT IT"',
         'en': THINK_EN, 'es': THINK_ES,
         'tone': 'Unbothered, curious. Isolate the real concern — do not re-pitch.',
         'listen': 'They will name the thing. Then answer THAT and re-ask.',
         'br': [['They named the concern → answer it, re-ask', 'q6'], ['Still stalling', 'f15']],
         'ret': 'q6'},
        {'id': 'busy', 'k': '"I\'M BUSY / CALL ME BACK" — flip it',
         'en': BUSY_EN, 'es': BUSY_ES,
         'tone': 'Unbothered. YOUR time is the scarce one. Get a timeframe or a calendar slot — never "sure, whenever".',
         'listen': 'Wait for a time. If they give one, lock it.',
         'br': [['Gave me a time', 'end:callback'], ['Booked a slot', 'end:callback'], ['Brushed me off', 'end:notint']],
         'ret': 'q6'},
        {'id': 'bkref', 'k': 'THEY RAISED BANKRUPTCY — refer, never advise',
         'en': BKREF_EN, 'es': BKREF_ES,
         'tone': 'Calm. Never bring bankruptcy up yourself, never say whether to file, never "file and don\'t finish it".',
         'listen': 'Then back to what they want.',
         'br': [['Okay', 'q5'], ['My lawyer is already filing', 'obj:6']],
         'ret': 'q5'},
        {'id': 'f15', 'k': 'THE 15-SECOND OUT',
         'en': FIFTEEN_SEC, 'es': FIFTEEN_SEC,
         'tone': 'Totally relaxed. You are leaving, not chasing. One line, voice down, then let go.',
         'listen': 'Takeaway. Sometimes the door opens on the way out.',
         'br': [['Okay, fine — five minutes', 'book'], ['No', 'end:notint'], ['Stop calling me', 'end:dnc']],
         'ret': 'f15'},
        {'id': 'book', 'k': 'BOOK IT — read-back test',
         'en': BOOK_EN, 'es': BOOK_ES,
         'tone': 'Slow on the number. A clean read-back means it is real. "Pen ran out of ink" = do not count it. '
                 'Advisor consult: he reads the MARS block first.',
         'listen': 'Listen for the read-back.',
         'br': [['Read it back clean ✓', 'house'], ['Fumbled it / "pen ran out" (log it, count it soft)', 'house'],
                ['Backed out', 'f15']],
         'ret': 'book'},
        {'id': 'house', 'k': 'NOW THE HOUSE — only after the yes',
         'en': HOUSE_EN, 'es': HOUSE_ES,
         'tone': 'Relaxed. The people part is done. Write down what they say for the meeting.',
         'listen': 'If they are out of time, skip it and ask at the meeting.',
         'br': [['Answered', 'end:appt'], ['No time now', 'end:appt']],
         'ret': 'house'},
        {'id': 'gate', 'k': 'NOT THE OWNER — gatekeeper',
         'en': GATE_EN, 'es': GATE_ES,
         'tone': 'Easy, friendly. Never say "foreclosure" to anyone but the owner — "the property" only.',
         'listen': 'Get a time or leave the number. Nothing else.',
         'br': [['Got a callback time', 'end:callback'], ['Left my number', 'end:gate'], ['Hung up', 'end:gate']],
         'ret': 'gate'},
        {'id': 'screen', 'k': 'THEIR PHONE\'S AI ANSWERED — the pattern interrupt',
         'en': SCREEN_EN, 'es': SCREEN_ES, 'aen': SCREEN_AEN, 'aes': SCREEN_AES,
         'tone': SCREEN_TONE, 'listen': SCREEN_LISTEN,
         'br': [['They picked up', 'greet'], ['It asked me to leave a message', 'vm'],
                ['Declined / hung up', 'end:noanswer'], ['This is my 2nd or 3rd try', 'screen2']],
         'ret': 'screen'},
        {'id': 'screen2', 'k': 'THEIR PHONE\'S AI AGAIN — 2nd or 3rd try',
         'en': SCREEN2_EN, 'es': SCREEN2_ES, 'aen': SCREEN2_AEN, 'aes': SCREEN2_AES,
         'tone': SCREEN_TONE, 'listen': SCREEN_LISTEN,
         'br': [['They picked up', 'greet'], ['It asked me to leave a message', 'vm'],
                ['Declined / hung up', 'end:noanswer']],
         'ret': 'screen2'},
        {'id': 'vm', 'k': 'VOICEMAIL — read it live',
         'en': VOICEMAIL_EN, 'es': VOICEMAIL_ES,
         'tone': VM_TONE_EN,
         'listen': 'Hang up after "Thank you." Do not ramble.',
         'br': [['Left it', 'end:voicemail']],
         'ret': 'vm'},
    ]


FLOW = _flow()

# FAIL LOUD AT IMPORT, like the NEPQ zip guards: a branch that points at a step that does not exist,
# an unknown outcome, or a non-numeric objection card would ship as a dead button on a live call.
_FLOW_IDS = {s['id'] for s in FLOW}
_OUT_KEYS = {k for k, _t, _h, _s in CALL_OUTCOMES}
for _s in FLOW:
    if len(_FLOW_IDS) != len(FLOW):
        raise RuntimeError('call_mode: duplicate step id in FLOW')
    if not (('en' in _s and 'es' in _s) or 'rail' in _s):
        raise RuntimeError('call_mode: FLOW step %r has no en/es line and no rail' % _s['id'])
    for _lbl, _tgt in _s['br']:
        if _tgt.startswith('obj:'):
            int(_tgt[4:])                      # ValueError = fail loud
        elif _tgt.startswith('end:'):
            if _tgt[4:] not in _OUT_KEYS:
                raise RuntimeError('call_mode: FLOW step %r branches to unknown outcome %r' % (_s['id'], _tgt))
        elif _tgt not in _FLOW_IDS:
            raise RuntimeError('call_mode: FLOW step %r branches to missing step %r' % (_s['id'], _tgt))
    if _s.get('ret') and _s['ret'] not in _FLOW_IDS:
        raise RuntimeError('call_mode: FLOW step %r returns to missing step %r' % (_s['id'], _s['ret']))


def _digits(v):
    return re.sub(r'\D', '', str(v or ''))


def _ph10(v):
    """Digits of a US number in the 10-digit form leads carry. '+1 305 555 0100' and '13055550100'
    both become '3055550100'; anything else is returned as its plain digits. Used on BOTH sides of
    every opt-out and DNC comparison, so an 11-digit ledger key still matches a 10-digit lead."""
    d = _digits(v)
    return d[1:] if (len(d) == 11 and d[0] == '1') else d


def dnc_numbers(slim):
    """Every number DNC-flagged on ANY lead (10-digit form). `phdnc` is per record, so the same
    number could be flagged on one lead and clean on another and still reach a tel:/sms: link
    through the clean copy. A number flagged anywhere is treated as flagged everywhere."""
    out = set()
    for d in slim or ():
        dnc = d.get('phdnc') or []
        for i, p in enumerate(d.get('phones') or []):
            if i < len(dnc) and dnc[i]:
                k = _ph10(p)
                if k:
                    out.add(k)
    return out


def _opted_person_fn(slim, optouts):
    """lead -> True when ANOTHER case of the same person (real 'P' pkey) is in the ledger by case.

    A case-keyed opt-out used to suppress only that case: the same owner's second property stayed
    on the dial queue and on the lookup screen. The board's worker already treats a stop as
    person-wide (_boardNoState over _personCases); this applies the same grouping at build time.
    Singleton pkeys ('C'+case) group nothing, so they are skipped."""
    optouts = optouts or {}
    hit = set()
    for d in slim or ():
        k, c = d.get('pkey'), (d.get('case') or '').strip()
        if c and c in optouts and k and _PKEY_HASH_RE.match(str(k)):
            hit.add(k)
    if not hit:
        return lambda lead: False
    return lambda lead: bool(lead.get('pkey')) and lead.get('pkey') in hit


# Anchors for the sync/merge block lifted out of tracker_template.html. START is the first of the
# three merge helpers; END is the last line of the team-sync section. Everything between —
# _DNC/_DEAD/_lastTouchD, _mergeLead, mergeNotes, the Supabase push/pull — is contiguous.
class CallModeError(Exception):
    """A build-time defect in Call Mode.

    Deliberately a plain Exception, NOT SystemExit. make_callmode is called inside
    `except Exception` in foreclosure_leads.make_tracker, whose documented promise is that a failure
    building this page costs the phone page and never the board the business runs on. SystemExit
    derives from BaseException, so `except Exception` does not catch it — every guard in this file
    would have taken down the entire nightly refresh (board, publish, auction archive) instead of
    skipping one artifact. That risk grew with each guard added: the resolution checks fire whenever
    someone edits tracker_template.html and moves a line, which is a routine, innocuous change.
    """


_OUTCOMES_START = "var CALL_OUTCOMES=["
_SYNC_START = "const _DNC = s => s === 'DO NOT CONTACT';"
_SYNC_END = 'function startTeamSync()'

# The OPT-OUT ENFORCEMENT helpers, which live ~10,500 lines above the sync block and which the sync
# block depends on. Extracted for the same reason and by the same mechanism: `_effOptout` reads the
# audit LEDGER rather than the mutable n.optout scalar, precisely so an opt-out survives a status
# change — reimplementing that from memory on the phone is how enforcement quietly diverges.
_OPT_START = 'function _optLog(n, act, src)'
_OPT_END = 'function _dneg(iso)'

# ═══════════════ THE BOARD'S OWN FUNNEL CLASSIFIER (2026-09-17) ═══════════════
# Alejandro reads nine lane counts off the board — WARM / URGENT / CALL / WRITE / LETTER / DOOR /
# TRACE / WAITING / OUT — and could not find those lanes on the phone at all. Call Mode had nine
# lanes of its own (3-DAY, Emailed, Worker, Urgent 0-7, Sale soon, 46+ days, Lis pendens, Balloon,
# Buy-box) over a DIFFERENT, much smaller population, so no lead could be followed from one surface
# to the other and no two numbers agreed.
#
# EXTRACTED, NOT COPIED, for exactly the reason extract_sync_js gives: a second copy of
# _funnelStage would be a fourth lane vocabulary in a codebase whose own CLAUDE.md records what the
# third one cost. The classifier is one function on the board; it stays one function.
#
# Four regions, because the pieces _funnelStage calls are scattered across 8,000 lines of the
# template. Each is anchored on a line that already existed (no marker comments to be helpfully
# tidied away) and each is asserted by name after extraction, so a move fails the build loudly
# instead of shipping a page whose lanes silently read zero.
_CLOCK_START = 'const NO_SALE = 9999;'          # NO_SALE + _hasClock + _aucPassed
_CLOCK_END = 'function _clockTxt(r){'
_SALEDAYS_START = 'function _saleDays(r){'      # live days-to-auction, recomputed not baked
_SALEDAYS_END = 'var WORKER_LANES = {'
_WRONGOWNER_START = 'function _isWrongOwner(n){'  # reads the audit ledger, not the n.wrongown scalar
_WRONGOWNER_END = 'function _clearWrongOwner(c){'
_FUNNEL_START = 'var MAIL_FLOOR_DAYS  = 7;'     # the thresholds + FUNNEL + FUNNEL_ORDER + _funnelStage
# Stops BEFORE _funnelRows on purpose: that one sorts by _netEqOf, which pulls the whole
# _basisOf/_payoffOf/_slien/_jlien enrichment chain the phone does not carry. Call Mode needs the
# CLASSIFIER (which lane is this lead in), never the board's ordering inside a lane.
_FUNNEL_END = 'function _funnelRows(stage){'

# THE TEXT BODIES (2026-09-18, Alejandro: "the script on the text batch i need that text template
# for the call mode py aswell"). The board's text batch bakes smsMsg() into every TEXTQ row; this
# page had a THIRD set of bodies of its own (TEXT_T / TEXT_T_ES, the after-call ladder), so the
# script he approves on the laptop was not the script leaving the phone. Same rule as the two
# extractions above: one source, lifted at build time, never copied.
#
# The region is the two PURE functions only — _textTone (which rung) and _textBodies (the words).
# Everything row-shaped is resolved by the caller, because the board row (r.owners/r.addr) and the
# phone row (r.on/r.a) are different shapes and always will be.
_TEXTTPL_START = 'function _textTone(stage, days, isLP){'
_TEXTTPL_END = 'function _smsHref(ph, msg){'

# Names the BOARD ITSELF calls defensively, so an absent definition cannot throw. Allow-listed
# individually rather than by loosening the resolution guard — each entry states why it is safe, and
# anything not listed still fails the build.
_GUARDED_OPTIONAL = {
    # `if(changed){ save(); try{ recompute(); }catch(e){} render(); }` — already inside try/catch.
    'recompute',
    # `if(typeof refreshDealModal==='function') refreshDealModal();` — typeof on an undeclared name
    # does not throw; the call is skipped. Board-only deal UI that the phone has no equivalent of.
    'refreshDealModal',
}


_JS_BUILTINS = set("""
Object Array String Number Boolean Math JSON Date RegExp Promise Map Set WeakMap WeakSet Error
TypeError RangeError SyntaxError Symbol Proxy Reflect BigInt Function parseInt parseFloat isNaN
isFinite encodeURIComponent decodeURIComponent encodeURI decodeURI escape unescape setTimeout
clearTimeout setInterval clearInterval queueMicrotask requestAnimationFrame fetch atob btoa console
localStorage sessionStorage document window navigator location history crypto performance
TextEncoder TextDecoder Uint8Array Uint16Array Uint32Array Int8Array Float32Array Float64Array
ArrayBuffer DataView Blob File FormData Headers Request Response URL URLSearchParams AbortController
Intl alert confirm prompt structuredClone
if for while switch catch return typeof function new delete void await async yield of in do else
""".split())


def _strip_js(js):
    """Remove comments and string literals so identifier scanning sees CODE, not prose."""
    js = re.sub(r'/\*.*?\*/', ' ', js, flags=re.S)
    js = re.sub(r'(?m)//.*$', ' ', js)
    js = re.sub(r"'(?:\\.|[^'\\\n])*'", "''", js)
    js = re.sub(r'"(?:\\.|[^"\\\n])*"', '""', js)
    js = re.sub(r'`(?:\\.|[^`\\])*`', '``', js)
    return js


def free_identifiers(js, provided):
    """Names this block CALLS but never defines, minus `provided`.

    🔴 THE GUARD THAT WAS MISSING. The old check only asserted five names were PRESENT in the
    extracted block — it never asked whether the block's own dependencies could resolve. They could
    not: `mergeNotes` calls `_dialedAfter` (defined ~10,500 lines above the extraction window) and
    `syncFreshness` (defined one line past its end), so EVERY mergeNotes call threw ReferenceError.
    syncPull swallows it per-row and still stamps a fresh fcLastPull, so both devices reported a
    healthy sync while the phone merged nothing — no teammate opt-out, no Dead, no wrong-number ever
    landed on the one device that places the calls.

    `node --check` cannot see this: an unresolved identifier is valid syntax. Only a resolution check
    catches it, and it must run at BUILD time, because at run time the symptom is a lead that stays
    dialable — indistinguishable from a lead nobody has opted out.
    """
    code = _strip_js(js)
    defined = set(re.findall(r'\bfunction\s+([A-Za-z_$][\w$]*)', code))
    defined |= set(re.findall(r'\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)', code))
    called = set(re.findall(r'(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(', code))
    return sorted(called - defined - _JS_BUILTINS - set(provided))


# Everything the generated page defines itself, or bridges, for the extracted board code.
# Anything the block calls that is NOT here and NOT defined inside it fails the build.
# ⚠️ This list is an ASSERTION about the page, and an assertion nobody checks is just a comment —
# the first draft of it silently claimed six names the page does not define, which would have moved
# the ReferenceError rather than fixing it. _assert_page_provides() below now verifies every entry.
_PAGE_PROVIDES = ('save', '_nowTS', '_today', 'render', 'esc', 'toast', '$',
                  'syncFreshness', 'syncStatus', 'loadNotes', 'saveNotes')

# Names the FUNNEL block needs that the page supplies from its own state rather than from a
# `function`/`var X =` declaration _assert_page_provides can see. `notes` rides a multi-declarator
# `var LS=..., notes={};` line, so it is listed here instead of there — the assertion regex would
# report it missing and the build would fail on a name that demonstrably exists.
_FUNNEL_PROVIDES = ('notes',)


def _assert_no_dead_overrides(page, block):
    """Any function declared in BOTH the page and the extracted block must be declared AFTER the
    __SYNCJS__ injection point in the page — otherwise the block's copy is the later declaration,
    it silently wins, and the page's version is dead code.

    Found the hard way: the page's syncStatus bridge (writes #sync) sat above the injection point
    while the extracted block shipped its own syncStatus (targets a #syncstat that does not exist
    here). The block's no-op won; every sync status message was silently swallowed. Same override
    class as _dialedAfter — invisible to node --check, only a position check catches it.
    """
    inj = page.find('__SYNCJS__')
    if inj < 0:
        raise CallModeError('call_mode: __SYNCJS__ placeholder missing from _PAGE')
    block_fns = set(re.findall(r'\bfunction\s+([A-Za-z_$][\w$]*)', _strip_js(block)))
    dead = []
    for name in block_fns:
        m = re.search(r'\bfunction\s+%s\b' % re.escape(name), page)
        if m and m.start() < inj:
            dead.append(name)
    if dead:
        raise CallModeError(
            'call_mode: %s declared in the page ABOVE __SYNCJS__ but also declared inside the '
            'extracted block — the block\'s copy wins and the page\'s is dead. Move the page\'s '
            'declaration below the injection point.' % ', '.join(sorted(dead)))


def _assert_page_provides(page):
    """Every name in _PAGE_PROVIDES must genuinely be defined in the page template."""
    # NB: \b does not work around `$` — it is a non-word char to Python's re but a legal JS
    # identifier. Use an explicit "not followed by an identifier char" lookahead instead.
    def _defined(n):
        e = re.escape(n)
        return re.search(r'(?:function\s+%s|(?:const|let|var)\s+%s)(?![A-Za-z0-9_$])' % (e, e), page)
    missing = [n for n in _PAGE_PROVIDES if not _defined(n)]
    if missing:
        raise CallModeError(
            'call_mode: _PAGE_PROVIDES claims the page defines %s, but it does not. '
            'That claim is what silences the resolution guard, so a false entry re-opens the exact '
            'ReferenceError it exists to catch.' % ', '.join(missing))


def board_call_outcomes(tracker_src):
    """The board's CALL_OUTCOMES, parsed out of the worker document it builds as a JS string."""
    i = tracker_src.find(_OUTCOMES_START)
    if i < 0:
        raise CallModeError('call_mode: CALL_OUTCOMES anchor not found in tracker_template.html — '
                            'the board\'s outcome list moved; update _OUTCOMES_START')
    j = tracker_src.find("'];'", i)
    if j < 0:
        raise CallModeError('call_mode: CALL_OUTCOMES list in tracker_template.html is unterminated '
                            "— expected a \"'];'\" line after the entries")
    block = tracker_src[i:j]
    out = []
    for m in re.finditer(r'\{k:"([A-Za-z0-9_]+)"\s*,\s*t:"([^"]*)"\s*,\s*hrs:(\d+)([^}]*)\}', block):
        out.append((m.group(1), m.group(2), int(m.group(3)), 'sup:true' in m.group(4)))
    if not out:
        raise CallModeError('call_mode: found the CALL_OUTCOMES anchor but parsed ZERO entries — '
                            'the entry shape changed; the comparison below would pass vacuously.')
    return out


def _assert_outcomes_match_board(tracker_src):
    """The phone and the board must speak the SAME outcome vocabulary.

    This file's own docstring has said since day one that CALL_OUTCOMES is COPIED from
    tracker_template.html and must be kept byte-identical, and that a fourth copy would be a
    regression. A docstring is not a guard. Two hand-maintained copies of the same list drift the
    moment one is edited alone, and the failure is silent in the worst way: the phone logs
    `badnum`, the board has never heard of `badnum`, and the outcome simply does not reconcile —
    no error, no missing page, just a touch that quietly means nothing on the other side.

    Extracting the list the way extract_sync_js extracts the merge block would be better still, but
    the two live in different languages (a Python tuple list here, a JS string assembled inside the
    board template there) and the board reads its own copy at runtime. So: keep both, and make
    drift impossible to ship unnoticed.

    SEVERITY IS SPLIT ON PURPOSE, because the two kinds of drift are not the same failure:
      * keys, cooldowns or the suppress flag differ -> RAISE. An outcome that cannot round-trip is
        a data-integrity break, and this file's standing rule is that shipping no Call Mode beats
        shipping one that looks fine and logs nothing.
      * only the human LABEL differs -> WARN loudly and build. A wording change is cosmetic; killing
        the page he dials from over a renamed button would be the worse outage of the two.
    """
    board = board_call_outcomes(tracker_src)
    mine = [(k, t, h, s) for k, t, h, s in CALL_OUTCOMES]

    bkey = [(k, h, s) for k, _t, h, s in board]
    mkey = [(k, h, s) for k, _t, h, s in mine]
    if bkey != mkey:
        raise CallModeError(
            'call_mode: the outcome vocabulary has DIVERGED from the board.\n'
            '  phone (call_mode.CALL_OUTCOMES): %r\n'
            '  board (tracker_template.html)  : %r\n'
            'Keys, cooldowns and the suppress flag must match exactly or an outcome logged on the '
            'phone cannot reconcile on the board. Fix both lists, then rebuild.' % (mkey, bkey))

    drifted = [(k, bt, mt) for (k, bt, _h, _s), (_k, mt, _h2, _s2) in zip(board, mine) if bt != mt]
    if drifted:
        print('call mode: WARNING — outcome LABELS differ between the phone and the board (keys and '
              'cooldowns match, so outcomes still reconcile; only the wording on screen differs):')
        for k, bt, mt in drifted:
            print('   %-10s board=%r  phone=%r' % (k, bt, mt))


def extract_sync_js(tracker_src):
    """Pull the merge + team-sync code VERBATIM out of the board template.

    Copying it would guarantee drift: the phone would keep merging by last year's rules while the
    board moved on, and the divergence would show up as outcomes that quietly fail to reconcile —
    the exact class of silent failure this page exists to remove. So it is extracted at build time,
    and the build FAILS LOUD if the anchors ever move rather than shipping a page with no sync.
    """
    i = tracker_src.find(_SYNC_START)
    if i < 0:
        raise CallModeError('call_mode: sync anchor START not found in tracker_template.html — '
                         'the merge block moved; update _SYNC_START')
    j = tracker_src.find(_SYNC_END, i)
    if j < 0:
        raise CallModeError('call_mode: sync anchor END not found after START — update _SYNC_END')
    j = tracker_src.find('\n', j)
    block = tracker_src[i:j]

    a = tracker_src.find(_OPT_START)
    if a < 0:
        raise CallModeError('call_mode: opt-out anchor START not found — update _OPT_START')
    b = tracker_src.find(_OPT_END, a)
    if b < 0:
        raise CallModeError('call_mode: opt-out anchor END not found after START — update _OPT_END')
    opt_block = tracker_src[a:b]
    for need in ('function _effOptout', 'function _dialedAfter', 'function _isOptedOut',
                 'function _optLog'):
        if need not in opt_block:
            raise CallModeError('call_mode: extracted opt-out block is missing %r' % need)
    for need in ('function _mergeLead', 'function mergeNotes', 'async function syncPush',
                 'async function syncPull', 'SB_TBL'):
        if need not in block:
            raise CallModeError('call_mode: extracted sync block is missing %r' % need)
    # Presence is not enough — see free_identifiers(). Every name the block CALLS must resolve.
    unresolved = [n for n in free_identifiers(opt_block + '\n' + block, _PAGE_PROVIDES)
                  if n not in _GUARDED_OPTIONAL]
    if unresolved:
        raise CallModeError(
            'call_mode: the extracted sync block calls %d name(s) that nothing defines: %s\n'
            '  Every one of these throws ReferenceError at run time and is INVISIBLE to node --check.\n'
            '  Either add it to the NAME BRIDGE in the page, extract the region that defines it, or\n'
            '  add it to _PAGE_PROVIDES if the page genuinely defines it.'
            % (len(unresolved), ', '.join(unresolved)))
    return opt_block + '\n' + block


def _region(src, start, end, what):
    """One anchored slice of the board template, or a loud build failure. Shared by every funnel
    region below so a moved anchor always reports WHICH region moved and what to update."""
    i = src.find(start)
    if i < 0:
        raise CallModeError('call_mode: %s anchor START not found in tracker_template.html — '
                            'the block moved; update the anchor (%r)' % (what, start))
    j = src.find(end, i)
    if j < 0:
        raise CallModeError('call_mode: %s anchor END not found after START — update the anchor '
                            '(%r)' % (what, end))
    return src[i:j]


def extract_funnel_js(tracker_src):
    """Pull the board's nine-lane funnel CLASSIFIER verbatim out of the template.

    Returns the concatenated regions, ready to inject into the Call Mode page. See the anchor
    constants above for why this is extracted rather than reimplemented.

    What comes across, and why each piece is needed by _funnelStage:
      NO_SALE / _hasClock / _aucPassed  the 9999 sentinel rule and "the auction already happened"
      _saleDays                          LIVE days-to-auction (r.days is frozen at build; a page
                                         left open overnight would keep yesterday's lane)
      _isWrongOwner                      reads the audit LEDGER, so it survives a status change
      MAIL_*/URGENT_*/FUNNEL/_funnelStage  the thresholds, the lane table and the classifier

    Deliberately NOT extracted: _funnelRows (sorts by _netEqOf — see _FUNNEL_END) and
    _funnelCounts (a forEach over the board's DATA global; the phone counts its own array).
    """
    clock = _region(tracker_src, _CLOCK_START, _CLOCK_END, 'clock')
    saled = _region(tracker_src, _SALEDAYS_START, _SALEDAYS_END, 'saleDays')
    wrong = _region(tracker_src, _WRONGOWNER_START, _WRONGOWNER_END, 'wrongOwner')
    funl = _region(tracker_src, _FUNNEL_START, _FUNNEL_END, 'funnel')
    block = '\n'.join((clock, saled, wrong, funl))
    # PRESENCE IS NOT ENOUGH, same lesson as extract_sync_js: an anchor can still match while the
    # thing it was pointing at has moved out of the slice. Name every definition we are relying on.
    for need in ('const NO_SALE', 'function _hasClock', 'function _aucPassed', 'function _heldToday',
                 'function _saleDays', 'function _isWrongOwner',
                 'var FUNNEL ', 'var FUNNEL_ORDER', 'function _fDays', 'function _funnelStage'):
        if need not in block:
            raise CallModeError(
                'call_mode: the extracted funnel block is missing %r. The lane counts on the phone '
                'come from this block; shipping it incomplete would put a lead in the wrong lane '
                'or in none, which is the exact drift the extraction exists to prevent.' % need)
    # The nine lane keys are the contract with Alejandro's board. If the board ever renames one,
    # fail here rather than on a phone at a door with a lane button that counts nothing.
    # A BOUNDARY, not a substring: `'trace:' in funl` is also satisfied by `skiptrace:`, so renaming
    # a lane to a name that merely ENDS in the old one would have sailed past this check — which is
    # the likeliest way a rename actually happens.
    for key in ('warm', 'urgent', 'call', 'write', 'letter', 'door', 'trace', 'wait', 'out'):
        if not re.search(r'(?<![A-Za-z0-9_$])%s\s*:' % key, funl):
            raise CallModeError('call_mode: FUNNEL lane %r is gone from the board template. Call '
                                'Mode mirrors the board\'s nine lanes; reconcile them deliberately '
                                'rather than letting the phone drop a lane.' % key)
    unresolved = [n for n in free_identifiers(block, _PAGE_PROVIDES + _FUNNEL_PROVIDES)
                  if n not in _GUARDED_OPTIONAL]
    if unresolved:
        raise CallModeError(
            'call_mode: the extracted funnel block calls %d name(s) that nothing defines: %s\n'
            '  Every one throws ReferenceError at run time and is INVISIBLE to node --check.'
            % (len(unresolved), ', '.join(unresolved)))
    return block


def extract_text_js(tracker_src):
    """Pull the board's TEXT BODIES verbatim out of the template.

    Two functions, both pure:
      _textTone(stage, days, isLP)   which rung of the ladder this lead is on
      _textBodies({first, sender, stEN, stES, td, lp, tone})   -> {en, es}

    Why extracted and not copied is the whole point of the change: the phone already carried its own
    after-call ladder (TEXT_T / TEXT_T_ES), so the board batch said "A case was just filed at the
    courthouse on <street>" while the phone said something else entirely to the same homeowner on the
    same case. A copy would have made that two copies to keep in step; this makes it one.

    Assertions below are PRESENCE BY NAME, same lesson as the other two extractors: an anchor can
    still match after the thing it pointed at has moved out of the slice, and the symptom of a
    half-extracted block here is a text that goes out with a missing branch rather than a crash.
    """
    block = _region(tracker_src, _TEXTTPL_START, _TEXTTPL_END, 'textTemplates')
    # 2026-11-20 (later): the body returns {en: en, es: ''} -- English only, Spanish retired.
    # The check still proves the block came across COMPLETE, it just accepts either return shape.
    _ret = ('return {en: en, es: es};' if 'return {en: en, es: es};' in block
            else "return {en: en, es: ''};")
    for need in ('function _textTone', 'function _textBodies', _ret):
        if need not in block:
            raise CallModeError(
                'call_mode: the extracted text-body block is missing %r. The phone composes its '
                'batch text from this block; shipping it incomplete would put a different script '
                'in front of the homeowner than the one the board sends.' % need)
    # Every tone the board can select must have a body in the slice, in BOTH languages. A missing
    # branch is silent: _textBodies would return {en: undefined} and the composer would open with
    # the literal word "undefined" in a message to a homeowner.
    for tone in ("'urgent'", "'t3'", "'followup'"):
        if tone not in block:
            raise CallModeError('call_mode: tone %s has no body in the extracted text block' % tone)
    # 2026-11-20 (later): FINAL NOTICE, English only. The bilingual demand is retired with the
    # Spanish body. What still has to be true: the final-notice opener came across, and the
    # company name resolves proper-cased. Older fixtures carry the ladder or the bilingual
    # notice, so accept any of the three shapes -- the point is the block is the real body.
    _blk = block.lower()
    if 'final notice from' in _blk:
        _need = ('final notice from', 'biscayne solutions group')
    elif 'notice from' in _blk:
        _need = ('notice from', 'aviso de', 'biscayne solutions group')
    else:
        _need = ('hi', 'hola', 'biscayne solutions group')
    for need in _need:
        if need not in _blk:
            raise CallModeError('call_mode: the extracted text block has no %r — the Spanish and '
                                'English bodies must both come across (Alejandro texts both).'
                                % need)
    unresolved = [n for n in free_identifiers(block, _PAGE_PROVIDES)
                  if n not in _GUARDED_OPTIONAL]
    if unresolved:
        raise CallModeError(
            'call_mode: the extracted text block calls %d name(s) that nothing defines: %s\n'
            '  These functions are meant to be PURE — if one now reads a board row, the extraction '
            'cannot work and the region has to be re-cut.' % (len(unresolved), ', '.join(unresolved)))
    return block


_CO_SORT_RE = re.compile(r'\b(LLC|L\.L\.C|INC|CORP|CORPORATION|ASSOC|ASSOCIATION|ASSN|BANK|COMPANY|HOLDINGS|LTD|PROPERTIES|INVESTMENTS?|VENTURES|GROUP|ENTERPRISES?|CONDOMINIUM|HOA)\b', re.I)
_COMPANY_RE = re.compile(r'\b(LLC|INC|CORP|TRUST|ASSOC|ASSN|BANK|COMPANY|HOLDINGS|LP|LTD|EST)\b', re.I)


def _greet_name(d):
    """The name the page may greet with, in FIRST-name-first order — per COUNTY, measured not guessed.

    Three counties, three roll conventions (every count from real cached data):
      - Broward: "LAST,FIRST" with a comma (1,295/4,009) — owner_clean flips it. Fine.
      - Miami-Dade comma-less: already "FIRST LAST" ("PAUL GREEN", "EDDIE SQUIRE"). Fine.
      - Palm Beach: comma-less "LAST FIRST" — 340 of 340 sampled, zero commas. owner_clean has no
        comma to key on, so it ships unflipped and firstName() took token[0] — the SURNAME. The
        page asked "How did it go with White?" about SHUROD White, and would have texted "Hi White,".
        Caught from a live screenshot; only PB leads carry a (561) number.

    PB is identified by its case format (502025CA... — always '50', vs MD's '20XX-' and Broward's
    'CACE-'). Companies are left untouched: flipping "XPRESS ASSET MANAGEMENT LLC" helps nobody and
    firstName() ignores company rows anyway. Trailing '&' co-owner markers are already stripped by
    owner_clean upstream ("COTTO JOSE J &" -> "COTTO JOSE J" -> flips to "JOSE J COTTO").

    2026-08-27: THE CASE-NUMBER HEURISTIC WAS THE BUG. Keying the flip on "case starts with 50"
    assumed case FORMAT predicts roll CONVENTION. It does not, and two lanes proved it on the live
    payload: the Fresh-filings lane sets `oname` from _rec_name(), whose own docstring says it
    emits "Last, First" — the RECORDS-search order — so 353 of 400 shipped rows greeted people as
    "Hi, is this Hazan?" (Elizabeth Hazan) and "Hi, is this Amlong?" (an active deal file). PB tax
    deeds carry case '2026-2658TD', which also fails the '50' test, so "BROWN ROGER L" shipped
    unflipped too. Read the STRING, never the case number: a comma is an explicit LAST,FIRST
    marker in any county, and the PB comma-less shape stays county-gated as before.
    """
    on = (d.get('oname') or '').strip()
    case = str(d.get('case') or '')
    owners_first = (d.get('owners') or '').split(';')[0]
    if not on or _COMPANY_RE.search(on):
        return on[:40]
    # 1) EXPLICIT "LAST, FIRST" — self-identifying, no county guess required.
    if ',' in on:
        last, _, rest = on.partition(',')
        last, rest = last.strip(), rest.strip()
        if last and rest:
            return (rest + ' ' + last).strip()[:40]
    # 2) Palm Beach's comma-less "LAST FIRST" roll (340/340 sampled). Still county-gated, but now
    #    by the lead's own county field with the case prefix only as a fallback for older rows.
    _cty = str(d.get('county') or '').upper()
    if (('PALM' in _cty) or case.startswith('50')) and ',' not in owners_first:
        toks = on.split()
        if len(toks) >= 2:
            on = ' '.join(toks[1:] + [toks[0]])   # LAST FIRST [M] -> FIRST [M] LAST
    return on[:40]


def federal_hold_fn():
    """case -> held? for one dial-queue build, reading the CourtListener cache once.

    Fails CLOSED (2026-09-29). If bk_lookup will not import or its index will not load, every
    case is held; if federal_hold raises for one case, that case is held. It used to fall back
    to "hold only what has no Miami-Dade stem", which released every Miami lead the cache had
    flagged with an active stay the moment the index failed to load."""
    try:
        import bk_lookup as bk
        idx = bk.federal_hold_index()
    except Exception:
        return lambda case: True

    def held(case):
        try:
            return bool(bk.federal_hold(case, index=idx)[0])
        except Exception:
            return True
    return held


def lookup_hold_fn(slim, optouts=None, deads=None):
    """lead -> reason the lookup screen must NOT offer Call back / Text ('' = may).

    The same stay and suppression drops call_rows makes, read from the same sources, so the
    "Who texted me?" screen cannot hand out a tel:/sms: link that the dial queue withheld.
    Deliberately NOT the queue's other drops (sale-date window, cap, other seat, equity floor):
    those are "not due today", and calling back someone who texted in is fine for them."""
    optouts, deads = (optouts or {}), (deads or {})
    _id_opted = _identity_opted_fn(slim, optouts)
    _person_opted = _opted_person_fn(slim, optouts)
    _fed = federal_hold_fn()

    def _hold(d):
        case = (d.get('case') or '').strip()
        if case in optouts or _id_opted(d):
            return 'opted out'
        if _person_opted(d):
            return 'opted out on another case'
        if case in deads:
            return 'dead lead'
        if d.get('saleBkAct'):
            return 'bankruptcy stay on the docket'
        if _fed(case):
            return 'bankruptcy hold'
        if d.get('client'):
            return 'CLIENT'          # the page paints a CLIENT banner for this, not DO NOT CONTACT
        return ''
    return _hold


def _call_equity_parts(d):
    """-> (equity %, recorded-lien dollars subtracted). (None, 0) when the equity is not known.

    `eq` on the board twin is equity_pct from qualify(): (value - judgment AS ENTERED) / value,
    frozen at scrape time. The card beside it prints the payoff with interest, and the diligence
    gate holds a lead on known_debt_of() (payoff, else judgment, plus the recorded chain). So the
    sort, the -25 floor and the "Equity Y%" line use that same debt against the same basis:
      - judgment not posted (`ju`): qualify() writes 0 there, which read as a KNOWN 0% and sorted
        above genuinely unknown leads. The debt is unknown, so the equity is unknown: None.
      - otherwise (basis_of - debt) / basis_of, and never higher than the scraped figure.
    A chain read at orconf 'low' (a common-name match the lien engines themselves say to verify)
    is left out here unless equity_state priced it, by diligence_flags.chain_untrusted: the SAME
    test the UNDERWATER gate uses since 2026-12-06, so the gate can no longer hold a lead as
    underwater on a mortgage this figure leaves out (68 LP leads were dropped that way).
    known_debt_of takes the smallest defensible chain read (max, not sum), so this can still sit
    above the board's _netEqOf when a lead carries several liens; it is never above `eq`."""
    if d.get('ju') or d.get('judgment_unknown'):
        return None, 0
    eq = d.get('eq')
    try:
        eq = float(eq)
    except (TypeError, ValueError):
        return None, 0
    try:
        import diligence_flags as _DF
        basis = _DF.basis_of(d)
        parts = _DF.known_debt_of(d)['parts']
    except Exception:
        return eq, 0
    # NO VALUE IS NO EQUITY FIGURE (2026-11-29 audit): county_leads and qualify() write eq=0 when the row
    # has no market value, which read here as a KNOWN 0% -- 165 rows (28 inside the call window) ranked
    # as confirmed-zero instead of unknown. Same rule as the unposted judgment above: unknown, not zero.
    if not (basis and basis > 0):
        return None, 0
    low = _DF.chain_untrusted(d)         # the same test the UNDERWATER gate uses (2026-12-06)
    owed = sum(p['usd'] for p in parts if p.get('kind') == 'judgment')
    chain = 0 if low else sum(p['usd'] for p in parts if p.get('kind') != 'judgment')
    debt = owed + chain
    if basis > 0 and debt > 0:
        net = round((basis - debt) / basis * 100.0, 1)
        if net < eq:
            return net, (chain if chain and round((basis - owed) / basis * 100.0, 1) > net else 0)
    return eq, 0


def _mail_to(d):
    """WHERE A LETTER GOES (2026-11-11, Alex's decision 3: absentee owners are mailed at the owner's
    mailing address, not the property). The owner's mailing address, trimmed for the handset, only
    when it differs from the property's first line (an absentee owner) and the lead's equity card says
    a figure may be quoted (the only leads Call Mode ever routes to mail). None otherwise, so an
    owner-occupied row or a non-equity row ships nothing extra. Rides inside the encrypted payload."""
    if not isinstance(d, dict):
        return None
    m = re.sub(r'\s+', ' ', str(d.get('mail') or '')).strip()
    a1 = (d.get('addr') or '').split(',')[0].strip().upper()
    if not m or m.split(',')[0].strip().upper() == a1:
        return None
    c = d.get('eqc')
    if not (isinstance(c, dict) and c.get('may_quote')):
        return None
    return m[:90]


def _mail_trace(d):
    """THE OWNER'S MAILING ADDRESS AS A SECOND WHITEPAGES TARGET (2026-11-29). lp_leads sets
    `mailTrace` only on a one-parcel Broward / Palm Beach row (one parcel in the county carries every
    token of the defendant's name, no owner mismatch, not unanchored), so it is the mailing address of
    that parcel's owner. Shipped on Find a number rows when it is not the property's own street, for a
    Whitepages lookup only: never a letter target (that is `ma`). Rides inside the encrypted payload."""
    if not isinstance(d, dict) or d.get('ownerMismatch') or d.get('unanchored'):
        return None
    m = re.sub(r'\s+', ' ', str(d.get('mailTrace') or '')).strip()
    if not m:
        return None
    norm = lambda x: re.sub(r'[^A-Z0-9]', '', str(x).upper())
    a1 = norm((d.get('addr') or '').split(',')[0])
    # the roll writes some mailing addresses with no commas ("1 A ST CITY FL 33000"): a prefix match
    if a1 and norm(m).startswith(a1):
        return None
    return m[:90]


def _cmp_slim(d):
    """WHAT A FRESH FILING OWES (2026-11-16, Alex: "the judgment is not going to be posted ... it's
    all inside of the complaint document first"). A lis pendens row has no judgment by definition,
    so "judgment not posted" told the caller nothing. This ships what the complaint reader took off
    the complaint (complaint_reader.for_board, baked as d['cmp']) plus the recorded open mortgage
    face (loan_balance, d['orestface']) for a filing whose complaint has not been read.
    p principal claimed, dd default date, jr other lienholders named, pg/rd pages/pages read,
    fc recorded face of the foreclosed mortgage (Broward notice), rm recorded open mortgage(s).
    Figures and counts only. None when there is nothing to say."""
    c = d.get('cmp') if isinstance(d.get('cmp'), dict) else {}
    out = {}
    for src, dst in (('p', 'p'), ('o', 'o'), ('face', 'fc'), ('dd', 'dd'), ('jr', 'jr'), ('pg', 'pg'), ('rd', 'rd')):
        if c.get(src):
            out[dst] = c[src]
    try:
        rm = int(round(float(d.get('orestface') or 0)))
    except (TypeError, ValueError):
        rm = 0
    if rm > 0:
        out['rm'] = rm
    return out or None


def _eqc_slim(c):
    """The baked equity card, trimmed for the handset. None when the lead has none (the page then falls
    back to eqv, which is the same clear/priced test). Amounts are RECORDED amounts, never payoffs."""
    if not isinstance(c, dict) or not c.get('state'):
        return None

    def num(v):
        try:
            return float(v) if v is not None and not isinstance(v, bool) else None
        except (TypeError, ValueError):
            return None
    liens = []
    for x in (c.get('liens') or [])[:8]:
        if isinstance(x, dict):
            liens.append([str(x.get('type') or '')[:24], num(x.get('amount')), str(x.get('recorded') or '')[:10],
                          str(x.get('source') or '')[:24]])
    out = {'st': str(c.get('state'))[:12], 'lb': str(c.get('label') or '')[:90],
           'f': 1 if c.get('fact') else 0, 'q': 1 if c.get('may_quote') else 0,
           'j': num(c.get('judgment')), 'js': str(c.get('judgment_source') or '')[:16],
           'li': liens or None, 'b': num(c.get('basis')), 'bs': str(c.get('basis_source') or '')[:8] or None,
           'n': num(c.get('net')) if c.get('may_quote') else None,
           # RECORDED-DEBT TIER (equity_state.card `recorded`): a lender's filed case with a priced
           # chain and no judgment yet. r/rn decide only whether the lead is worth calling; may_quote
           # stays 0, so no figure is ever offered to say. rn is recorded debt against the value,
           # never a payoff, and is dropped whenever the card is quotable (n already says it).
           'r': 1 if (c.get('recorded') and not c.get('may_quote')) else None,
           'rn': num(c.get('recorded_net')) if (c.get('recorded') and not c.get('may_quote')) else None,
           # JUDGMENT-BASED ESTIMATE TAG (2026-12-15): value less the posted judgment, unverified chain. A label
           # only (je percent, jn dollars): isEquity / isEq30 / the Has-equity lane never read it, and may_quote
           # stays 0, so no figure is ever offered to say. Dropped whenever the card is quotable or fact.
           'je': c.get('judg_est_pct') if (not c.get('fact') and not c.get('may_quote')
                                           and isinstance(c.get('judg_est_pct'), int)
                                           and not isinstance(c.get('judg_est_pct'), bool)) else None,
           'jn': num(c.get('judg_est_net')) if (not c.get('fact') and not c.get('may_quote')
                                                and isinstance(c.get('judg_est_pct'), int)) else None}
    return {k: v for k, v in out.items() if v is not None}


def _call_equity(d):
    """Equity % for the dial queue, or None when it is not known. See _call_equity_parts."""
    return _call_equity_parts(d)[0]


def _floor_equity(d):
    """Equity % the -25 FLOOR reads (2026-12-06 audit), or None = the floor does not apply.

    The floor read _call_equity: debt against the raw county value. The UNDERWATER gate
    (diligence_flags) measures a county-roll basis against value / COUNTY_ROLL_LAG, because the roll
    lags the market and a first-mortgage judgment at the assessed value is normal. 35 of 55 floor
    drops were not underwater by the gate's own test. Same basis as the gate now: a confident ARV
    as it is, a county value divided by the lag.
    RECORDED DEBT ONLY. A lis pendens row whose debt is loan_balance's amortized ESTIMATE
    (debtEst / eqest, 43 of the LP floor drops) or BatchData's estimated balance carries no recorded
    figure the floor may act on: no floor. A judgment or a recorded chain amount always counts.
    An untrusted chain (diligence_flags.chain_untrusted) is left out, as in _call_equity_parts."""
    if not isinstance(d, dict) or d.get('ju') or d.get('judgment_unknown'):
        return None
    try:
        import diligence_flags as _DF
        basis = float(_DF.basis_of(d) or 0)
        src = _DF.basis_src_of(d)
        parts = _DF.known_debt_of(d)['parts']
        lag = float(_DF.COUNTY_ROLL_LAG)
    except Exception:
        return None
    if not basis > 0:
        return None
    low = _DF.chain_untrusted(d)         # the same test the UNDERWATER gate uses (2026-12-06)
    judg = [p for p in parts if p.get('kind') == 'judgment' and (p.get('usd') or 0) > 0]
    if not judg and (d.get('eqest') or d.get('debtEst')):
        return None                      # the only debt on this row is an amortization estimate
    rec = judg + [p for p in parts if p.get('kind') == 'principal' and not low and (p.get('usd') or 0) > 0]
    if not rec:
        return None
    debt = sum(float(p['usd']) for p in rec)
    bar = basis if src == 'arv' else basis / lag
    return round((bar - debt) / bar * 100.0, 1)


# HOW FAR OUT A DATED SALE MAY BE AND STILL REACH THE DIAL QUEUE (2026-10-15, Alejandro: "anything
# blocking leads coming in, unblock it", equity bar kept). Was 60. The auction calendars are scraped
# 120 days ahead (foreclosure_leads.AUCTION_HORIZON_DAYS), so a 60-day cut held every lead 61-120
# days out off the phone until it aged in, which cost the caller the longest runway on exactly the
# leads with the most time to work. LP rows and balloons never had this cut. CALLMODE_MAX_DAYS tunes it.
def _env_max_days(default=120):
    try:
        v = int(os.environ.get('CALLMODE_MAX_DAYS', '') or default)
    except ValueError:
        return default
    return v if v > 0 else default


MAX_DAYS = _env_max_days()


def _seat_bucket(case):
    """Stable 0-11 seat bucket of a case number (FNV-1a, 32-bit). See the SEAT BUCKET note in call_rows."""
    h = 2166136261
    for ch in str(case or ''):
        h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    return h % 12


_ORD_DIR = frozenset(('N', 'S', 'E', 'W', 'NE', 'NW', 'SE', 'SW'))
_ORD_TYPE = frozenset((
    'AVE', 'AV', 'AVENUE', 'ST', 'STREET', 'TER', 'TERR', 'TERRACE', 'CT', 'COURT', 'PL', 'PLACE',
    'DR', 'DRIVE', 'RD', 'ROAD', 'LN', 'LANE', 'BLVD', 'WAY', 'CIR', 'CIRCLE', 'PKWY', 'TRL',
    'PATH', 'LOOP', 'MNR', 'MANOR', 'PSGE', 'PASSAGE'))
_ORD_ROUTE = frozenset(('SR', 'US', 'HWY', 'HIGHWAY', 'RTE', 'ROUTE', 'CR', 'I', 'FM'))


def _ord_addr(addr):
    """'622 SE 5 AVE, Hialeah, FL' -> '622 SE 5th AVE, Hialeah, FL'. Inserts an ordinal suffix
    after a bare street number (directional or house number before it, street type after it).
    Only the part before the first comma is read; nothing else is changed."""
    if not addr or not isinstance(addr, str):
        return addr
    head, comma, rest = addr.partition(',')
    parts = re.split(r'(\s+)', head)
    idx = [i for i, t in enumerate(parts) if t and not t.isspace()]
    for k in range(1, len(idx) - 1):
        t = parts[idx[k]]
        if not (t.isascii() and t.isdigit()):
            continue
        prev = parts[idx[k - 1]].upper()
        nxt = parts[idx[k + 1]].upper()
        if prev in _ORD_ROUTE or nxt not in _ORD_TYPE:
            continue
        if not (prev in _ORD_DIR or k - 1 == 0):
            continue
        n = int(t)
        suf = 'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')
        parts[idx[k]] = t + suf
    return ''.join(parts) + comma + rest


# A '#' unit after one of these reads as an apartment: "1200 BRICKELL AVE #415" -> "... AVE APT 415".
_UNIT_AFTER = _ORD_TYPE | frozenset(('BLVD', 'BOULEVARD', 'PKWY', 'PARKWAY', 'HWY', 'CIR', 'TRL',
                                     'TRAIL', 'PT', 'POINT', 'ROW', 'ISLE', 'PLZ', 'PLAZA', 'CV', 'COVE'))
# ...and never after one of these: an existing designator ("APT #4") or a legal-description word.
_UNIT_NOT_AFTER = frozenset(('APT', 'UNIT', 'STE', 'SUITE', 'BLDG', 'BUILDING', 'FL', 'FLOOR', 'RM',
                             'ROOM', 'LOT', 'LOTS', 'BLK', 'BLOCK', 'TRACT', 'TR', 'PB', 'PG', 'OR',
                             'SEC', 'SECTION', 'PARCEL', 'NO', 'NUM', 'NUMBER', 'PH', 'PHASE', 'TWP', 'RGE'))
_UNIT_HASH = re.compile(r'(?P<word>[A-Za-z]+\.?)?(?P<gap>\s*)#\s*(?P<unit>[A-Za-z0-9][A-Za-z0-9-]*)(?P<end>\s*$)?')


def _unit_addr(addr):
    """'1200 BRICKELL AVE #415, Miami, FL 33131' -> '1200 BRICKELL AVE APT 415, Miami, FL 33131'.
    Display only (Alex, 2026-11-02): the stored county address keeps its '#'. Only the street line
    (before the first comma) of an address that starts with a house number is read. A '#' unit is
    spelled out when the word before it is a street type, or when it is the last thing on the street
    line and the word before it is not a designator or legal-description word. 'APT', 'UNIT', 'STE'
    and 'SUITE' already there are left alone. 'APT' follows the line's case ('Apt' in mixed case)."""
    if not addr or not isinstance(addr, str):
        return addr
    head, comma, rest = addr.partition(',')
    if not re.match(r'\s*\d', head) or '#' not in head:
        return addr
    apt = 'Apt' if re.search(r'[a-z]', re.sub(r'(?<=\d)(?:st|nd|rd|th)\b', '', head)) else 'APT'

    def sub(m):
        word = (m.group('word') or '').rstrip('.').upper()
        if m.start() == 0 or word in _UNIT_NOT_AFTER:
            return m.group(0)
        if word in _UNIT_AFTER or (m.group('end') is not None and (word or head[:m.start()].strip())):
            lead = (m.group('word') or '') + (' ' if m.group('word') else (m.group('gap') or ' '))
            return lead + apt + ' ' + m.group('unit') + (m.group('end') or '')
        return m.group(0)
    return _UNIT_HASH.sub(sub, head) + comma + rest


def _addr_show(addr):
    """The address Call Mode shows and scripts read: '#' units as 'APT', then ordinal street numbers
    (unit first, so '8 ST#12' still gets its 'th')."""
    return _ord_addr(_unit_addr(addr))


def _seat_links(r):
    """The keys that say two dial rows reach the same household: person key, street line, phone."""
    keys = []
    if r.get('pk'):
        keys.append('k:' + str(r['pk']))
    a1 = re.sub(r'[^A-Z0-9]', '', str(r.get('a') or '').split(',')[0].upper())
    if len(a1) > 5 and any(ch.isdigit() for ch in a1) and r.get('z'):
        keys.append('a:' + a1 + ':' + str(r['z']))
    for p in r.get('p') or []:
        d = re.sub(r'\D', '', str(p))[-10:]
        if len(d) == 10:
            keys.append('p:' + d)
    return keys


HL_MAX = 6


def _household_links(slim, rows):
    """HOUSEHOLD LINKS FOR THE QUEUE VIEW (2026-10-20). Stamps r['hl'] on each dial row: the OTHER
    board cases that share one of its phone numbers or its street line + ZIP. pcs only links cases of
    one PERSON KEY, so the same human under another key (a co-owner, a spouse on the other filing, the
    same phone on a fresh lis pendens after the old sale passed) opened as Untouched after he had
    already called them: "I am tired of getting repeats show up as new calling prospects". The page
    reads hl in _viewOf only, so a call on any linked case files this row under Reached out. Order
    and view only: no cooldown, no hold.

    Built from the WHOLE board (slim), not just the dial rows, so a case that has left the queue
    (sale passed, number dropped) still counts: its notes are still on the phone. Direct links only,
    never transitive. A street line on 3+ person keys is a building, and a number on more than HL_MAX
    cases is an office; neither links. DNC and not-the-owner numbers do not link."""
    idx, line_pks = {}, {}
    for d in slim:
        case = d.get('case')
        if not case:
            continue
        dnc, src = d.get('phdnc') or [], d.get('phsrc') or []
        ph = [p for i, p in enumerate(d.get('phones') or [])
              if not (dnc[i] if i < len(dnc) else False) and (src[i] if i < len(src) else '') not in ('ag', 'xl')]
        zm = re.search(r'(\d{5})\s*$', d.get('addr') or '')
        pk = d.get('pkey') or ('C' + case)
        for k in _seat_links({'a': d.get('addr'), 'z': zm.group(1) if zm else None, 'p': ph}):
            idx.setdefault(k, set()).add(case)
            if k.startswith('a:'):
                line_pks.setdefault(k, set()).add(pk)
    n = 0
    for r in rows:
        own = str(r.get('c') or '')
        if not own:
            continue
        hl = set()
        for k in _seat_links(r):
            if k.startswith('k:'):
                continue                                     # same person key: pcs already has it
            if k.startswith('a:') and len(line_pks.get(k, ())) > 2:
                continue
            cs = idx.get(k, set())
            if k.startswith('p:') and len(cs) > HL_MAX:
                continue
            hl |= cs
        hl.discard(own)
        hl -= set(r.get('pcs') or [])
        if hl and len(hl) <= HL_MAX:
            r['hl'] = sorted(hl)
            n += 1
        else:
            r.pop('hl', None)
    return n


def _seat_by_household(rows, pin=None):
    """ONE HOUSEHOLD, ONE SEAT (2026-10-15). The seat bucket is a hash of the CASE number, so a person
    with two cases (an HOA case and a bank case, an auction row and an LP row, two properties), two
    owners of one house under different person keys, or two rows carrying the same phone could land
    half on each seat: Alejandro and Carlos then both call the same human the same day, each seeing a
    fresh lead. Rows linked by person key, street line + ZIP, or a phone number form one group, and the
    whole group takes the bucket of its lowest case number. A row linked to nothing keeps its own
    bucket, so singletons do not move between callers. Seat assignment only: nothing is hidden, and
    the person-wide suppression list (pcs) is untouched. Returns the number of rows that moved."""
    parent = {}
    # A street line shared by 3+ person keys is a building (condo tower, HOA filing against several
    # units with no unit number), not a household: it does not link.
    _line_pks = {}
    for r in rows:
        for k in _seat_links(r):
            if k.startswith('a:'):
                _line_pks.setdefault(k, set()).add(r.get('pk') or r.get('c'))
    _building = {k for k, v in _line_pks.items() if len(v) > 2}

    def find(x):
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    for i, r in enumerate(rows):
        if not r.get('c'):
            continue
        node = 'r:%d' % i
        for k in _seat_links(r):
            if k in _building:
                continue
            a, b = find(node), find(k)
            if a != b:
                parent[a] = b
    groups = {}
    for i, r in enumerate(rows):
        if r.get('c'):
            groups.setdefault(find('r:%d' % i), []).append(r)
    moved = 0
    pin = pin or ()
    for g in groups.values():
        # A household holding a case in `pin` (an owner who wrote back, replied_cases) goes to
        # bucket 0, which is seat 0 (Alejandro) for every seat count, since 0 % n == 0. The whole
        # group moves together, so the household is still on one phone.
        if pin and any(str(r['c']) in pin for r in g):
            for r in g:
                if r.get('sb') != 0:
                    moved += 1
                r['sb'] = 0
            continue
        if len(g) < 2:
            continue
        sb = _seat_bucket(min(str(r['c']) for r in g))
        for r in g:
            if r.get('sb') != sb:
                moved += 1
            r['sb'] = sb
    return moved


def _wp_other_owners(d):
    """Names Whitepages labels OWNER on this parcel when NONE of them clears our owner bar
    (2026-10-22: Whitepages said Maylen owns it, the card greeted Orlando and showed her numbers as
    "household"). Our name comes from the county roll or the court file and stays the legal owner;
    this only makes the disagreement visible. A Whitepages owner list that includes ours (a co-owner
    alongside) is not a disagreement. The bake sets notOwner after the parcel gate, so a different
    parcel's owners never reach here."""
    owns = [o for o in (d.get('wpOwners') or []) if isinstance(o, dict) and str(o.get('name') or '').strip()]
    if not owns or not all(o.get('notOwner') for o in owns):
        return []
    # A listed owner who is LIKELY ours (first name + a 5+ letter surname piece) is not a
    # disagreement: the card labels that number "likely owner" instead (_wp_phone_kinds 'l').
    lown = d.get('owners') or d.get('oname') or ''
    try:
        import wp_contacts as _W
        if lown and any(_W.likely_owner(lown, o['name']) for o in owns):
            return []
    except Exception:
        pass
    return [str(o['name']).strip()[:34] for o in owns][:2]


def _wp_phone_kinds(d):
    """{10-digit number: 'o'|'h'|'n'} from the lead's baked Whitepages numbers, or None when the
    lead carries no Whitepages record at all (never looked up, or nothing survived the parcel gate).

    'o' the deed owner's own number (a Property owner who clears the owner bar, or a Person record
        that places the owner at this address); 'h' a resident or a non-owner on the parcel;
        'n' a Person record matched on the name only; 'w' a number of the person Whitepages labels the
        OWNER when that is not our owner (_wp_other_owners); 'l' LIKELY our owner
        (wp_contacts.likely_owner: same first name, a 5+ letter surname piece inside ours; 2026-10-22,
        Alejandro: "calls yes, but no texting them until a call confirms it's them"). A number
        listed more than one way keeps the strongest. Read-only: this labels and orders numbers already on the row, it adds none.

    A RESIDENT WITH THE OWNER'S NAME IS THE OWNER. The bake marks every Whitepages resident as
    household, but Whitepages often files the deed owner under "Resident" (CACE-25-019745, 10-22:
    the defendant was listed as a resident, a relative as "Owner"). A resident entry whose name
    clears the same owner bar the bake uses for parcel owners (wp_contacts.grade_property_owner)
    reads 'o' here. The bake's own tag (phsrc 'hh') is not changed: it still decides who may be
    texted. Call-only ranking may use the independently matched identity."""
    allp = d.get('wpAllPhones')
    if not isinstance(allp, list) or not allp:
        return None
    try:
        import wp_contacts as _W
    except Exception:
        _W = None
    lown = d.get('owners') or d.get('oname') or ''
    rank = {'o': 0, 'l': 1, 'w': 2, 'h': 3, 'n': 4}
    out = {}
    wnum = set()
    if _wp_other_owners(d):
        for o in d.get('wpOwners') or []:
            for p in (o.get('phones') or []) if isinstance(o, dict) else []:
                wnum.add(_ph10((p.get('n') if isinstance(p, dict) else p) or ''))
    for e in allp:
        if not isinstance(e, dict):
            continue
        n = _ph10(e.get('n') or '')
        if len(n) != 10:
            continue
        src = str(e.get('source') or 'property')
        if e.get('resident'):
            kind = 'o' if (_W and lown and e.get('owner')
                           and _W.grade_property_owner(lown, e.get('owner')) == 'wp') else 'h'
            if kind == 'h' and _W and lown and e.get('owner') and _W.likely_owner(lown, e.get('owner')):
                kind = 'l'
            elif kind == 'h' and src == 'property' and n in wnum:
                kind = 'w'
        else:
            kind = 'n' if src == 'person' else 'o'
        if n not in out or rank[kind] < rank[out[n]]:
            out[n] = kind
    return out


def _wp_resident_owner_numbers(d):
    """Accepted property residents whose full name clears the existing deed-owner bar.

    Call-only evidence. Never rewrites phsrc or grants messaging/contact eligibility.
    A bare property phone or a shared surname is not enough to override a household label.
    """
    import wp_contacts
    owner = d.get('owners') or d.get('oname') or ''
    return {_ph10(e.get('n') or '') for e in (d.get('wpAllPhones') or [])
            if isinstance(e, dict) and e.get('resident') and e.get('source', 'property') == 'property'
            and owner and e.get('owner')
            and wp_contacts.grade_property_owner(owner, e['owner']) == 'wp'}


def replied_cases(notes=None, replies=None):
    """Cases whose owner wrote back: the board's REPLIES table (replies.py, IMAP) minus STOP replies,
    a note flagged `replied` (Call Mode's "flag as replied" button), or an email touch logged as a
    reply (the same /replied/ test the page's mailHistCM uses). The Morning Worker sends exactly these
    owners to the Call list ("owner REPLIED"), and call_rows puts them on Alejandro's seat
    (2026-10-26, Alex: worker call-only leads split between him and Carlos, replies to him)."""
    out = set()
    for c, v in ((replies or {}).items() if isinstance(replies, dict) else ()):
        if isinstance(v, dict) and not v.get('stop') and c and not str(c).startswith('@'):
            out.add(str(c))
    for c, n in ((notes or {}).items() if isinstance(notes, dict) else ()):
        if not isinstance(n, dict) or not c or str(c)[:1] in ('#', '@'):
            continue
        if n.get('replied') or any(isinstance(t, dict) and t.get('ch') == 'email'
                                   and re.search(r'replied', str(t.get('out') or ''), re.I)
                                   for t in (n.get('touches') or [])):
            out.add(str(c))
    return out


# CASE AGE (Jesse, 2026-07-20, in the playbook notebook): "Late 2024 to late 2025 filings = FRESH. 9 out
# of 10 have never stopped a sale, no bankruptcy games, they will bow to a genuine rescue. 2019 to 2023
# filings = SERIAL STALLERS. Already 3 or 4 bankruptcies deep, know the delay game better than we do.
# Deprioritize hard." Until 2026-11-16 nothing in the dial queue read the filing year (only the
# "dodged 2+ sales" chip, which needs the history to have been scraped). The year is in the case
# number in all three counties, so this costs no lookup. An old case still ships; it waits behind
# every fresh one in its band. CALLMODE_CASE_AGE=0 turns the demotion off.
OLD_CASE_YEAR = 2023


def case_year(case):
    """Filing year from a case number: Miami '2026-018040-CA-01', Broward 'CACE-26-018544' or
    'CACE26018544', Palm Beach '502026CA012740XXXAMB' or '50-2026-CA-012740-XXXA-MB'. None when
    the shape is not one of those (a tax deed '2026-3206TD' is a certificate year, not a filing)."""
    c = re.sub(r'[\s]', '', str(case or '').upper())
    m = re.match(r'(20\d\d)-\d{6}-[A-Z]{2}-\d{2}$', c)                     # Miami-Dade
    if m:
        return int(m.group(1))
    m = re.match(r'[A-Z]{4}-?(\d{2})-?\d{4,7}$', c)                         # Broward
    if m:
        return 2000 + int(m.group(1))
    m = re.match(r'(?:50-?)(20\d\d)-?(?:CA|CC)-?\d{6}', c)                  # Palm Beach
    return int(m.group(1)) if m else None


def old_case_year(case, st=None):
    """The filing year when this is a foreclosure filed in OLD_CASE_YEAR or earlier, else None."""
    if st in ('TD', 'BAL'):
        return None
    y = case_year(case)
    return y if (y is not None and y <= OLD_CASE_YEAR) else None


def call_rows(slim, optouts=None, deads=None, max_days=None, cap=400, lookup=None, replied=None):
    """-> (rows, total_qualified). Selection mirrors call_list.collect + _workerEligible.

    replied : optional set of case numbers whose owner wrote back (replied_cases). Their household
             goes to seat 0 (Alejandro) and the row carries rp=1 so the page can put it first. Seat
             and order only: nothing is added to or removed from the list by this.

    lookup : optional list. When given, every lead that passes EVERY gate below except having a
             dialable number is appended to it as {'c', 'sb', 'pk', 'bq', 'bu'} (2026-10-22,
             Alejandro: "all leads even ones with no phone numbers ... so I can use Whitepages to
             verify the number"). A lead whose numbers were dropped for a do-not-call flag is NOT
             one of them: the owner's own number is on the list, and finding another number for
             the same person is not a way around that. make_callmode marks these on the coverage
             rows (lk) so the page can offer a Whitepages lookup and a typed number.

    Everything is decided HERE, at build time, so the phone does no filtering — it only renders.
    """
    optouts, deads = (optouts or {}), (deads or {})
    # THE PERSON'S FULL CASE LIST, from the build's own grouping — including cases that will NOT ship
    # (auction too far out, no phone, over the cap). The page's personCases() used to try to recover
    # these from notes[c].pkey, but NOTHING EVER WRITES pkey INTO A NOTE — the board keeps it on the
    # DATA rows only — so that branch could never fire and the 3-text cap saw only the cases on the
    # phone. (The test that "proved" it passed on a hand-fabricated note. Test the data the app
    # actually produces, not the mechanism you imagined.) Groups only, so the common singleton adds
    # zero bytes; ships INSIDE the encrypted payload because case lists are outreach intelligence.
    _lk_addr = {}                  # case -> street of each Find a number row made here (household seating)
    _groups = {}
    for d in slim:
        k = d.get('pkey')
        if k and d.get('case'):
            _groups.setdefault(k, []).append(d['case'])
    # IDENTITY-LEVEL OPT-OUTS — the ones with no case attached.
    # `optouts` is keyed by CASE, and ALSO by '@'+hash(email) / '#'+hash(digits) for a stop that
    # arrived without one (an email reply: they wrote "stop", they never quoted a case number).
    # `case in optouts` can never match those keys, so a person who said stop by email stayed
    # dialable HERE — on the one surface whose entire purpose is dialing them. The board has had
    # this via _isOptedOutPerson() for months; Call Mode never got it, and neither did the Morning
    # Worker until today. Same fix, third surface. One reader (_identity_opted_fn), shared with
    # coverage_rows and the lookup, so the three cannot disagree about who opted out.
    _identity_opted = _identity_opted_fn(slim, optouts)
    # SAME PERSON, OTHER CASE (2026-10-08): a case-keyed opt-out closes every case on that pkey.
    _person_opted = _opted_person_fn(slim, optouts)
    # A number DNC-flagged on ANY lead is DNC here too (phdnc is per record).
    _dnc_any = dnc_numbers(slim)

    out = []
    _ident_dropped = 0
    _notowner_dropped = 0        # numbers kept off the dial queue as not-the-owner (see below)
    import diligence_gate as _DG
    _dg = _DG.Tally()
    # CourtListener cache once for this build. A Miami lead with no docket clear stays callable
    # unless the cache flags it (federal_hold's own rule). Fails closed: see federal_hold_fn.
    _federal_held = federal_hold_fn()
    # LINE STATUS (phone_validate.py, Twilio Lookup). A number the network says is not assigned to
    # anyone is a guaranteed ring-out; one whose handset is off right now is dialled last. No cache,
    # an unreadable cache or a never-checked number changes nothing.
    try:
        import phone_validate as _PV
        _lsv = _PV.verdicts()
    except Exception:
        _PV, _lsv = None, {}
    _dead_dropped = 0

    for d in slim:
        case = d.get('case') or ''
        if not case or case in optouts or case in deads:
            continue
        # BALLOON rows (balloon_leads.py, st:'BAL'): an LLC investor with a maturing hard-money
        # note. Three homeowner gates below do not apply and would silently drop the whole lane:
        # the diligence gate (asks about a foreclosure that does not exist), the auction-window
        # gate (no auction — the clock is the note's est. maturity) and the sale-passed gate.
        is_bal = (d.get('st') == 'BAL')
        if _identity_opted(d) or _person_opted(d):
            _ident_dropped += 1
            continue
        if d.get('sibclaimed') or d.get('saleBkAct') or d.get('lpDismissed'):
            continue
        # EXISTING CLIENT (clients.py, stamped by make_tracker). Not a lead on either seat: no dial
        # lane, no Find a number, and so no mail/knock route either (routes only take dial rows).
        # Not a do-not-contact; the lookup screen and the board-lane list say CLIENT instead.
        if d.get('client'):
            continue
        if d.get('rfHold'):                                  # RealForeclose: sale cancelled per bankruptcy, redeemed or dismissed (rf_status.py)
            continue
        if _federal_held(case):
            continue
        if d.get('title_status') == 'transferred':          # ownership gate — they no longer own it
            continue
        # DILIGENCE GATE — same class of drop as the ownership gate directly above, and placed with
        # it on purpose: both are "this lead is not what the card says it is", both are decided at
        # build time, and neither is a preference. Sits BEFORE the equity floor and the phone-pair
        # work below so a held lead never pays for a rank translation it will not use.
        _dgv = _dg.check(d) if not is_bal else {'hold': False}
        if _dgv['hold']:
            continue
        # EQUITY FLOOR. A KNOWN, deeply underwater lead is a call with no possible win: no equity to
        # protect, no surplus at sale (hammer < judgment), no service to offer anyone. The sort puts
        # imminent auctions FIRST, so the 08-16 live session opened on a -71% corporate condo
        # ($698k judgment / $409k value, sale next day) — a lead no outcome could have salvaged.
        # KNOWN is the load-bearing word: eq=None means NOT CHECKED and always ships (the not-
        # checked-is-not-zero rule). -25 keeps thin-but-arguable deals; override via env.
        _eqf = _floor_equity(d)          # gate's basis, recorded debt only (see _floor_equity)
        if _eqf is not None and _eqf <= float(os.environ.get('CALLMODE_EQ_FLOOR', '-25')):
            continue
        phones, phdnc = (d.get('phones') or []), (d.get('phdnc') or [])
        # DROP DNC NUMBERS FROM THE RECORD, do not flag them. `phbest is None` means every number
        # this lead has carries a DNC flag, and the correct number of dials on those is zero.
        # KEEP THE ORIGINAL INDEX WITH EACH NUMBER. `phrank` and `phbest` are positions in `phones`,
        # and every filter below shifts positions — so indexing rank by a position in the FILTERED
        # list mislabels numbers. Drop one DNC number and every rank label after it slides up one:
        # the page would print "CALL FIRST" over a number the ranker had put last, which is worse
        # than no label at all because he trusts it.
        # NOT-THE-OWNER NUMBERS DO NOT ENTER THE DIAL QUEUE. This page is one screen, one script,
        # one person: it opens "Hi <first name>" and talks about their foreclosure. A listing agent
        # or an office number that sits on three other owners' leads is worth a call, but not this
        # call, and there is nowhere on this page to say so. The board still shows them on the row,
        # tagged and dialable, which is where a call to the agent belongs.
        # `hh`/`nm` (household member, namesake) stay — reaching the owner through the household is
        # the reason those numbers were kept — and phone_rank has already scored them below the
        # owner's own, so they never lead the queue.
        phsrc = (d.get('phsrc') or [])
        phtype = (d.get('phtype') or [])
        pairs = []
        n_dnc = 0
        dnc_show = []                  # DNC numbers surfaced on the card, DISPLAY ONLY, never dialable
        for oi, p in enumerate(phones):
            _psrc = phsrc[oi] if oi < len(phsrc) else ''
            if (phdnc[oi] if oi < len(phdnc) else False) or _ph10(p) in _dnc_any:
                n_dnc += 1
                # 2026-10-22, Alejandro: show these on the card so he sees every number a lead
                # carries. They are NOT dialable — not in `keep`, so they never reach the dial
                # button, the next-number walk, a text, or any send path; lifting the DNC block
                # is a legal decision, not a display one. Agent / shared-office numbers stay fully
                # off this page (they belong on the board). Read-only: this reads the DNC verdict
                # produced elsewhere, it does not produce one.
                _dn10 = _ph10(p)
                if len(_dn10) == 10 and _psrc not in ('ag', 'xl'):
                    dnc_show.append({'n': _dn10, 's': _psrc,
                                     't': (phtype[oi] if oi < len(phtype) else '')})
                continue                                   # DNC numbers are never dialed
            if _psrc in ('ag', 'xl'):
                _notowner_dropped += 1
                continue
            if _lsv and _PV.line_status(p, _lsv) == _PV.DEAD:
                _dead_dropped += 1
                continue
            # _ph10, not _digits: a stored "13055550101" is a dialable number. Testing the raw digits
            # dropped it, and a lead whose only number had that shape landed under Find a number.
            dg = _ph10(p)
            if len(dg) == 10:
                pairs.append((oi, dg))
        need_lookup = (not pairs) and n_dnc == 0 and lookup is not None
        if not pairs and not need_lookup:
            continue
        keep = [p for _, p in pairs]
        keep_oi = [oi for oi, _ in pairs]                  # keep[k] came from phones[keep_oi[k]]
        # COUNT ONLY THE DNC ONES. `len(phones) - len(keep)` also swept up numbers dropped for being
        # malformed, while the chip says "do-not-call flag on file" — so a lead carrying one junk
        # number told him a human had asked not to be called. That is the difference between a person
        # he may not contact and a person he simply has no good number for, and the label was picking
        # the wrong one. Same class as "0% equity" and "$0 owed": a number that is not its label.
        withheld = n_dnc
        days = d.get('days')
        try:
            days = int(days)
        except (TypeError, ValueError):
            days = 9999
        is_lp = (d.get('st') == 'LP')
        # FAMILY COURT IS NOT A FORECLOSURE (2026-12-08): a Miami-Dade -FC- lis pendens is a divorce filing on the
        # home. lp_leads.py leaves them off now; this covers an lp_leads.json built before that.
        if re.search(r'^\d{4}-\d{6}-FC-\d{2}$', case.upper()):
            continue
        if is_bal:
            # the clock is the note's est. maturity (balloon_leads.py). Negative = past the 24-month
            # wall = HOTTEST, so it must not read as "auction already passed" below.
            _bd = (d.get('bal') or {}).get('days')
            days = int(_bd) if isinstance(_bd, (int, float)) else 9999
        if not is_lp and not is_bal and (days < 0 or days > (MAX_DAYS if max_days is None else max_days)):     # auction already passed, or too far out
            continue
        # An LP row that GAINED a sale date which then passed is a sold property, not a fresh
        # filing — the board's EARLY lane closed this exact hole; mirror it here (audit 2026-08-18).
        if is_lp and d.get('auction') and days < 0:
            continue
        # A one-parcel Broward filing whose phones came from the owner's tax-roll MAILING address
        # (lp_leads mailTrace) has no confirmed property and no value, so no equity. It waits on
        # the board until the address is confirmed (2026-10-15, Alejandro: equity-qualified only).
        if is_lp and d.get('mailTrace') and not (d.get('addr') or '').strip():
            continue
        # Non-business classes never reach the dialer: vacant land and timeshares/unlinked parcels
        # are not rescuable homes, and neither warn nor vac used to ship to this page.
        if d.get('vac'):
            continue
        if re.search(r'timeshare', str(d.get('warn') or ''), re.I):
            continue
        # "PARCEL NOT LINKED" IS A HOME WE HAVE NOT TIED TO ITS PARCEL, NOT A NON-HOME (2026-11-29,
        # Alejandro: no lead left behind). 154 rows (Miami-Dade 71, Broward 83) were dropped from the
        # phone entirely, not even Find a number. They now go to Find a number, where he looks the
        # owner up on Whitepages; never a dial row, because value and equity are unverifiable until
        # the parcel is linked (the number he finds is typed in, and the card says what is unverified).
        # 2026-12-06 audit: a parcel-not-linked row carrying ANY do-not-call number was dropped from both
        # lists, even with 1-9 clean numbers beside it (21 auction leads), and one with clean numbers
        # and no DNC went to Find a number without them (8 rows, the numbers retyped by hand). Now it is
        # treated like any row: the clean numbers dial (value and equity stay unverified on the card,
        # eq None = not checked), no clean number and no DNC -> Find a number (need_lookup above),
        # DNC numbers only -> dropped by the line above. A DNC number is never dialable either way.
        if need_lookup:
            # Every gate above passed; only the number is missing. Not a dial row (no `p`).
            _lk_addr[case] = _addr_show((d.get('addr') or '').strip())
            _lk_rp = bool(replied) and (case in replied or any(
                c in replied for c in (_groups.get(d.get('pkey') or '') or ())))
            lookup.append({'c': case, 'sb': 0 if _lk_rp else _seat_bucket(case), 'rp': 1 if _lk_rp else None, 'pk': d.get('pkey') or ('C' + case),
                           'bq': 1 if d.get('bkAsk') else None, 'bu': d.get('bkUntil') or None,
                           'x': d.get('auction') or d.get('filedDate') or d.get('filed') or '',
                           'xf': 1 if (not is_lp and not d.get('auction')
                                       and (d.get('filedDate') or d.get('filed'))) else None,
                           'd': days, 'lp': 1 if is_lp else None, 'z': (re.search(r'(\d{5})\s*$', (d.get('addr') or '')).group(1)
                                  if re.search(r'(\d{5})\s*$', (d.get('addr') or '')) else None),
                           'pl': (str(d.get('plaintiff') or '').strip()[:46] or None),
                           'pcs': (_groups.get(d.get('pkey') or '') if len(_groups.get(d.get('pkey') or '') or []) > 1 else None),
                           # NO-ANSWER TO MAIL (2026-11-11): a Whitepages-pasted lead becomes a dial row
                           # through lkAsDial, and without its equity card isEquity() was false, so a
                           # No answer on a pasted number could never route it to mail.
                           'eqc': _eqc_slim(d.get('eqc')),
                           'cm': _cmp_slim(d),
                           'v': d.get('value') or None,
                           'ab': 1 if ((d.get('mail') or '').split(',')[0].strip().upper()
                                       and (d.get('addr') or '').split(',')[0].strip().upper()
                                       and (d.get('mail') or '').split(',')[0].strip().upper()
                                       != (d.get('addr') or '').split(',')[0].strip().upper()) else None,
                           'ma': _mail_to(d), 'mw': _mail_trace(d)})
            continue
        rank = d.get('phrank') or []
        best = d.get('phbest')
        # Put the ranked-best number first; the phone never re-ranks. `best` is a position in
        # `phones`, so translate it through keep_oi rather than using it as a keep index.
        order = list(range(len(keep)))
        # THEN THE REST BY RANK, not by merge order. `p` is also the order "Call their next number"
        # walks. Merge order puts every skip-trace number first, then Whitepages' owners, then the
        # household, then name-only matches, so after the first dial a household member could come
        # up ahead of a Whitepages owner mobile and a trace landline ahead of both. phrank already
        # says which is which (phone_rank scores hh/nm below the owner's own numbers); this only
        # reads it. WHOSE NUMBER comes before the label: a household mobile can score 'ok' while
        # the owner's own VOIP landline scores 'last resort', and the owner still comes first
        # (same rule as phone_rank.rank's role order). Stable, so equal numbers keep their order.
        _tier = {'C': 0, 'O': 1, 'L': 2, 'N': 3}
        _role = {'hh': 1, 'nm': 2}
        # WHAT WHITEPAGES SAYS ABOUT EACH NUMBER (2026-10-22, Alejandro: "the one that aligns with
        # Whitepages shows up on the front"). The skip trace and Whitepages often return the SAME
        # number; the merge keeps the trace's copy and its 'st' tag, so phsrc alone cannot say the
        # deed owner's Whitepages record lists it too. wpAllPhones (baked after the parcel gate and
        # the owner-name bar) can. 'o' = Whitepages lists it as the owner's, 'h' = as someone else
        # at the address, 'n' = on a name-only match, '-' = not on the Whitepages record.
        _wpk = _wp_phone_kinds(d)
        _resident_owner = _wp_resident_owner_numbers(d) if _wpk is not None else set()
        _pw = [_wpk.get(keep[k], '-') if _wpk is not None else '' for k in range(len(keep))]
        for k in range(len(keep)):
            # A household tag cannot erase an independently matched deed-owner identity. Keep
            # the source tag itself intact: it remains conservative for messaging permissions.
            _sk = phsrc[keep_oi[k]] if keep_oi[k] < len(phsrc) else ''
            if _pw[k] == 'o' and (_sk == 'nm' or (_sk == 'hh' and keep[k] not in _resident_owner)):
                _pw[k] = 'h' if _sk == 'hh' else 'n'

        _pht = d.get('phtype') or []

        def _wp_first(k):
            # An owner-role number Whitepages confirms is the owner's, unless it is a landline or
            # phone_rank already called it a last resort. A confirmed landline does not jump an
            # unconfirmed mobile: landlines connected 0 of 26 when measured (#207), and phone_rank
            # rates a landline with a carrier on file 'ok', so the rank alone does not catch it.
            return (_pw[k] == 'o'
                    and 'land' not in str((_pht[keep_oi[k]] if keep_oi[k] < len(_pht) else '') or '').lower()
                    and ((phsrc[keep_oi[k]] if keep_oi[k] < len(phsrc) else '') not in ('hh', 'nm')
                         or keep[k] in _resident_owner)
                    and ((rank[keep_oi[k]][:1].upper() if keep_oi[k] < len(rank) and rank[keep_oi[k]] else '')
                         not in ('L', 'N')
                         # The bake ranks household phones without carrier data: its -30 household
                         # penalty alone labels an otherwise usable mobile "last resort". An
                         # independent owner-name match supersedes that role inference for calls.
                         # Unknown types/landlines do not get this exception; eligibility still
                         # removed DNC, agent, shared-office and dead lines before this point.
                         or (keep[k] in _resident_owner and _pw[k] == 'o'
                             and 'mob' in str(_pht[keep_oi[k]] if keep_oi[k] < len(_pht) else '').lower()
                             and (phsrc[keep_oi[k]] if keep_oi[k] < len(phsrc) else '') == 'hh'
                             and (rank[keep_oi[k]][:1].upper() if keep_oi[k] < len(rank) and rank[keep_oi[k]] else '') == 'L')))
        order.sort(key=lambda k: (
            0 if (keep[k] in _resident_owner or _pw[k] == 'l') else _role.get(
                phsrc[keep_oi[k]] if keep_oi[k] < len(phsrc) else '', 0),
            0 if _wp_first(k) else 1,
            _tier.get((rank[keep_oi[k]][:1].upper() if keep_oi[k] < len(rank) and rank[keep_oi[k]] else ''), 1)))
        if isinstance(best, int) and best in keep_oi:
            bk = keep_oi.index(best)
            lead_wp = [k for k in order if _wp_first(k)]
            if not lead_wp or bk in lead_wp:
                order = [bk] + [k for k in order if k != bk]
            else:
                # the ranked-best number goes first after the Whitepages-confirmed owner numbers
                rest = [k for k in order if k != bk and k not in lead_wp]
                order = lead_wp + [bk] + rest
        if _lsv:
            # stable: the ranked order stands among the reachable numbers; unreachable go last
            order.sort(key=lambda k: 1 if _PV.line_status(keep[k], _lsv) == _PV.UNREACHABLE else 0)
        eq, _eq_lien = _call_equity_parts(d)

        def _n(key):
            """Numeric or None. None means NOT CHECKED and must render as such — never as 0.
            Coverage is genuinely sparse (payoff on 183 of 400, orsurvsen on 13), and a $0 where the
            truth is 'nobody looked' is the same lie as the '0% equity' bug already fixed in
            call_list.py. The renderer keys off null, so the distinction has to survive here."""
            v = d.get(key)
            try:
                v = float(v)
            except (TypeError, ValueError):
                return None
            return v if v else None

        def _s(key, cap=44):
            v = str(d.get(key) or '').strip()
            return v[:cap] if v else None

        # ABSENTEE as one byte, not the 23-byte mailing address. First line of mail vs addr is the
        # same test _callSheet uses; it decides "knock" vs "call, don't knock".
        _m1 = (d.get('mail') or '').split(',')[0].strip().upper()
        _a1 = (d.get('addr') or '').split(',')[0].strip().upper()
        row = {
            'c': case,
            # release expiry (bk_lookup.release_until): the page drops this row once it passes
            'bu': d.get('bkUntil') or None,
            # bankruptcy not checked (owner waiver, bk_lookup.UNCHECKED_WHY): the card asks first
            'bq': 1 if d.get('bkAsk') else None,
            'o': (d.get('owners') or d.get('oname') or '').strip(),
            # GREETING NAME, separate from the display string above.
            # `owners` comes off the county roll as "LAST,FIRST" on 32% of leads (measured across
            # 4,009 real rows; Broward is almost entirely this shape). Deriving a first name from it
            # takes the token before the comma — the SURNAME — so the page opened with "Hi Gordon"
            # to Steve Gordon and "Hi Joseph" to Milouse Joseph, on the call AND in every text.
            # The pipeline already fixes this: owner_clean flips "Last, First" to "First Last"
            # (foreclosure_leads.py:536-539) and ships as `oname`. Ship it and use it. ~14 B/lead.
            'on': _greet_name(d),
            'a': _addr_show((d.get('addr') or '').strip()),
            # Advisory candidates stay separate from the address used by scripts and links.
            'ag': (d.get('addrGuess') or '').strip() or None,
            'aw': (d.get('addrWhy') or '').strip() or None,
            'x': d.get('auction') or d.get('filedDate') or d.get('filed') or '',
            # x is a FILING date, not a sale (no auction on record). Without this the page cannot
            # tell the two apart, and a case filed today counts as "the sale is today" (2026-10-15).
            'xf': 1 if (not is_lp and not d.get('auction') and (d.get('filedDate') or d.get('filed'))) else None,
            'd': days,
            'lp': 1 if is_lp else 0,
            # Tax deed. The board knows it as st=='TD'; the phone row never carried st (only 'BAL'),
            # so the text button needs it shipped to pick the tax-deed text the worker sends.
            'td': 1 if (d.get('st') or d.get('sale_type')) == 'TD' else 0,
            'p': [keep[k] for k in order],
            # build-time only, popped after the sort: is the number dialed first explicitly a landline?
            '_ll': 1 if (lambda _t: keep_oi[order[0]] < len(_t) and _t[keep_oi[order[0]]] == 'landline')(
                d.get('phtype') or []) else 0,
            # rank is indexed by the ORIGINAL phones position, recovered via keep_oi.
            'r': [(rank[keep_oi[k]][:1].upper()
                   if keep_oi[k] < len(rank) and rank[keep_oi[k]] else '') for k in order],
            # WHOSE NUMBER (foreclosure_leads.PHSRC_*), same index as `p`. Only the two that change
            # what the caller SAYS ship: 'hh' (a household member at the address) and 'nm' (matched
            # on the owner's name only, so possibly a namesake). An owner number ships '' and costs
            # one byte. 'ag'/'xl' never appear — those numbers are filtered out of `keep` above.
            # Without this the page opens "Hi <first name>" on the owner's spouse or on a stranger
            # with the same name, and the caller has no way to know from the screen.
            'ps': ([(phsrc[keep_oi[k]] if keep_oi[k] < len(phsrc)
                     and phsrc[keep_oi[k]] in ('hh', 'nm') else '') for k in order]
                   if any(x in ('hh', 'nm') for x in phsrc) else None),
            # WHITEPAGES PER NUMBER, same index as `p`, one character each ('o','l','w','h','n','-'; see
            # _wp_phone_kinds). Absent when the lead has no Whitepages record, so the card can say
            # "not checked" instead of implying Whitepages looked and found nothing.
            'pw': ''.join(_pw[k] for k in order) if _wpk is not None else None,
            # Cached evidence state is separate from accepted per-number evidence. A parcel
            # rejection or checked miss must not be described as a lookup never performed.
            'ws': d.get('wpKey') if d.get('wpKey') in ('ok', 'none', 'mismatch', 'unverified') else None,
            # WHERE EACH NUMBER CAME FROM, same index as `p`, one character each (2026-10-22, Alejandro:
            # "no source at all on the 10 numbers"): 't' skip trace (phsrc 'st', or untagged, which
            # phone_src treats as the trace), 'w' Whitepages owner record, 'h' Whitepages household,
            # 'n' Whitepages name-only match. Display only: `ps` above still drives the script.
            'sx': ''.join({'wp': 'w', 'hh': 'h', 'nm': 'n'}.get(
                phsrc[keep_oi[k]] if keep_oi[k] < len(phsrc) else '', 't') for k in order),
            # TWILIO LINE CHECK per number, same index as `p`: 'a' active when last checked,
            # 'u' unreachable when last checked (handset off; sorted last above), 'k' checked but Twilio
            # answered unknown, '-' never checked.
            # Disconnected numbers never get here (dropped above). None when nothing on the lead
            # was checked, so the card can say "line not checked" instead of a row of dashes.
            'lv': (lambda s: s if s.strip('-') else None)(''.join(
                ((lambda v: '-' if not v else {'active': 'a', 'reachable': 'a', _PV.UNREACHABLE: 'u'}.get(v, 'k'))(
                    _PV.line_status(keep[k], _lsv)) if _lsv else '-') for k in order)),
            # LINE TYPE per number, one character each: 'm' mobile, 'l' landline, '-' unknown.
            'pt': (lambda _t: (lambda s: s if s.strip('-') else None)(''.join(
                ('m' if 'mob' in str(_t[keep_oi[k]] or '').lower() else
                 'l' if 'land' in str(_t[keep_oi[k]] or '').lower() else '-')
                if keep_oi[k] < len(_t) else '-' for k in order)))(d.get('phtype') or []),
            # DO-NOT-CALL numbers, shown on the card and nowhere else (2026-10-22, Alejandro: "I need
            # to see all the numbers"). [digits, whose, line] — whose is 'o' owner/'h' household/
            # 'n' name-only, line is 'm'/'l'/'-'. Never in `p`, so no dial button, next-number walk,
            # text, redial or send path can reach one; the card renders them struck through and
            # inert. Lifting the DNC block is the attorney's call, not this field's.
            'dn': ([[x['n'], 'h' if x['s'] == 'hh' else ('n' if x['s'] == 'nm' else 'o'),
                     'm' if 'mob' in str(x['t']).lower() else ('l' if 'land' in str(x['t']).lower() else '-')]
                    for x in dnc_show] or None),
            'k': withheld,
            # EMAIL COUNT, never the addresses. The board's funnel splits WRITE from TRACE on
            # whether a lead is reachable by email at all, so the phone needs the fact and not the
            # data. Shipping the addresses would put 1,400 homeowner emails on a handset to answer
            # a yes/no question (and this page's whole DNC discipline is that what is not in the
            # payload cannot leak). None on the common no-email row; the null-strip drops the key.
            'ne': (len([e for e in (d.get('emails') or []) if str(e or '').strip()]) or None),
            'pk': d.get('pkey') or ('C' + case),
            # every case this person owns, when there is more than one — see _groups above.
            # None for singletons, and the null-strip below removes it: the common case costs 0 bytes.
            'pcs': (_groups.get(d.get('pkey') or '') if len(_groups.get(d.get('pkey') or '') or []) > 1 else None),
            # ---- money (null = not checked) ----
            'v': _n('value'), 'py': _n('payoff'), 'ja': _n('jaccr'), 'jg': _n('judg'),
            'jd': _s('jdate', 10), 'jf': _s('jfloordate', 10), 'arv': _n('arv'), 'an': _n('arvn'),
            'e': eq if (eq is not None and (d.get('value') or 0)) else None,
            # recorded-lien dollars already taken off `e`, so the card can say so (2026-09-30)
            'el': (round(_eq_lien) if (_eq_lien and eq is not None and (d.get('value') or 0)) else None),
            # EQUITY VERIFIED (2026-08-27). `e` alone cannot tell a caller whether the number is a
            # FACT or a GUESS, and the sort below ranked a guessed 90% above a traced-and-proven
            # 45% — so sessions opened on the least certain leads on the board. 1 = the recorded
            # chain was actually traced (equity_state clear/priced).
            # ⚠️ NAMED 'eqv', NOT 'v'. This shipped as 'v' for one build and Python kept the LAST
            # duplicate key — silently deleting `'v': _n('value')` six lines up, so all 400 rows
            # carried a 0/1 flag where six renderers read DOLLARS: the card printed "Property
            # value $0", and the outcome screen computed `r.v - owed` and told the caller
            # "UNDERWATER $480k" about a lead whose own card said "Equity 4% VERIFIED". A dict
            # literal will not warn you; only the payload does.
            'eqv': 1 if str(d.get('eqstate') or '') in ('clear', 'priced') else 0,
            # EQUITY CARD (equity_state.card, baked as d['eqc']). Short keys. st state, lb label, f fact,
            # q may_quote, j judgment, js its source, li recorded liens [type, amount, recorded, source],
            # b basis, bs basis source, n net. Call Mode reads this and never recomputes value - judgment.
            'eqc': _eqc_slim(d.get('eqc')),
            'cm': _cmp_slim(d),
            'ss': (d.get('orsurvsen') if isinstance(d.get('orsurvsen'), (int, float)) else None),
            # Back-taxes DOLLARS. NAMED 'txd', NOT 'td': 'td' is the tax-deed flag above, and as a second
            # 'td' in this literal the dollars replaced the flag, so a foreclosure with back taxes was
            # written to as a tax deed sale (F-data-06, 2026-11-13).
            'oc': _s('orconf', 6), 'txd': _n('taxDue'), 'et': _n('etax'),
            # ---- clock ----
            'sv': d.get('saleSurv'), 'sc': _n('saleSched'), 'sw': _s('saleWho', 6),
            'cy': old_case_year(case, d.get('st')),
            # lis pendens case CLOSED with no dismissal docket (lp_leads lpClosed): likely judgment,
            # not proof it is over, so it stays dialable but parks last (band 3), like the board.
            'lc': 1 if d.get('lpClosed') else None,
            # STUCK LISTING (Jesse: listed over 90 days = a bigger dip forming): days on Zillow today
            # from a recent reading, and the percent the ask has come down when we saw a cut
            'zk': (d.get('zstuck') if isinstance(d.get('zstuck'), (int, float)) else None),
            'zc': (d.get('zcut') if isinstance(d.get('zcut'), (int, float)) else None),
            'bk': _n('saleBK'), 'sl': _s('saleLift', 10), 'cs': _s('cstatus', 22),
            # docket sale result (sale_results.py -> row.sr): held / cancelled / moved / at risk /
            # amended judgment. None on almost every row; the null-strip drops it.
            'sr': (lambda v: ({k: v[k] for k in ('st', 'd', 'nd', 'was', 'why', 'amj', 'ama', 'bkb', 'obj', 'ev', 'stale', 'sale')
                               if v.get(k) not in (None, '')} if isinstance(v, dict) and v.get('st') else None))(d.get('sr')),
            # ---- who is foreclosing ----
            'pl': _s('plaintiff', 46), 'ft': _s('ftype', 10),
            # ---- live docket (gen_dockets.py -> slim row.dk). TRIMMED HARD for the handset: the
            # STATUS and the newest filings answer "what actually happened on this case?" on the
            # phone; shipping 199 entries per lead to a pocket device is payload for no decision.
            # Status is the one that ends arguments — a CLOSED/RECLOSED case means the owner really
            # did resolve it, which is the "ya no tiene problema" answer, verified instead of guessed.
            # None when not pulled; the null-strip drops the key entirely.
            'dk': (lambda k: ({'s': (k.get('status') or '')[:14], 't': (k.get('type') or '')[:28],
                               'f': k.get('filed') or '', 'n': k.get('n') or 0,
                               # attorney(s) of record for the DEFENDANT side — '' when none
                               'a': ', '.join(sorted({(p.get('a') or '').strip() for p in (k.get('parties') or [])
                                                      if str(p.get('t') or '').upper().startswith('DEFEND')
                                                      and (p.get('a') or '').strip()}))[:60],
                               'e': [{'d': e.get('d', ''), 'x': (e.get('x') or '')[:60]}
                                     for e in (k.get('ents') or [])[-12:]]} if k else None))(d.get('dk')),
            # ---- the person / property ----
            # booleans only when TRUE — an absent key reads as false in the renderer, so shipping
            # `"hs":0` on 1,300 rows is pure payload for no information
            'hs': 1 if d.get('hs') else None,
            'ab': 1 if (_m1 and _a1 and _m1 != _a1) else None,
            # the owner's mailing address, absentee equity rows only (_mail_to): where the letter goes
            'ma': _mail_to(d),
            'dd': _s('dor_desc', 30), 'bd': _n('beds'), 'ba': _n('baths'), 'sf': _n('sqft'),
            'zs': _s('zstatus', 12),
            # BUY-BOX. A standing acquisition criterion (buybox.py) that make_tracker stamps onto
            # the row. Shipped as two short keys so the phone can lane on it without re-deriving
            # anything: 'bb' = which box, 'bbs' = CONFIRMED | UNKNOWN | UNDERWATER.
            # IT IS AN INTERNAL SORT, NOT A DIFFERENT PITCH. These are the same distressed owners
            # and they get the same advisor script — "I am not trying to buy your house" stays
            # true, because it is. Leading a preforeclosure homeowner with "I want to buy it" is
            # the exact predatory framing the language law exists to prevent. The box decides
            # WHICH doors get knocked first, never what is said at them.
            # 'bbtd' = this match is a TAX DEED sale. It stays in the buy-box JSON and the morning
            # digest, because it is a real way to acquire a house, but it is NOT a callable lead:
            # the record owner is usually an LLC, the money figure is an opening bid rather than a
            # payoff, and the advisor script below is written for a distressed homeowner. Dialing
            # one means reading foreclosure-rescue language to a holding company.
            'bb': _s('bb', 12), 'bbs': _s('bbstate', 12),
            'bbtd': 1 if d.get('bbtd') else None,
            # HIS FILE — the research links. Ship the two SEEDS (folio + county), not five long
            # URLs: 400 rows x ~450 chars of URL is ~180 KB on a page that has to open on a phone
            # at a door. The page rebuilds appraiser/tax/docket/people from these (see fileLinks).
            # ALPHANUMERIC, not digits-only: Broward folios carry letters (494213BA0140) and
            # stripping them produced a wrong parcel on 261 Broward leads (caught by diffing every
            # derived URL against the board's real ones before shipping).
            'fo': re.sub(r'[^0-9A-Za-z]', '', str(d.get('folio') or '')).upper()[:26] or None,
            'ct': (str(d.get('county') or 'MIAMI-DADE').strip().upper()[:2] or None),
            'z': (re.search(r'(\d{5})\s*$', (d.get('addr') or '')).group(1)
                  if re.search(r'(\d{5})\s*$', (d.get('addr') or '')) else None),
            'po': _s('paOwner', 34) if d.get('ownerMismatch') else None,
            # WHITEPAGES NAMES A DIFFERENT OWNER (_wp_other_owners). Same treatment as `po`: the card
            # says so, shows whose numbers are whose, and the opener asks for the owner of the street
            # instead of greeting either name. Nothing about who may be texted changes.
            'wo': _wp_other_owners(d) or None,
            # MISCALCULATED DEAL (8/17 masterclass): actively listed/pending with the sale ≤21 days
            # out — the realtor-flip lane. Ship the agent's contact so the CALL can go to the
            # gatekeeper (drill card 12) instead of dying at a shielded owner.
            'ml': (1 if (str(d.get('zstatus') or '').upper() in ('LISTED', 'PENDING')
                         and isinstance(d.get('days'), (int, float)) and 0 <= d['days'] <= 21) else None),
        }
        if row.get('ml'):
            row['zag'] = _s('zagent', 30) or None
            row['zap'] = _digits(d.get('zagentphone'))[:11] or None
        # `lp` and `k` follow the same rule; `d` (days) must NOT — 0 means the auction is TODAY.
        if not row['lp']:
            row.pop('lp')
        if not row['td']:
            row.pop('td')
        if not row['k']:
            row.pop('k')
        # ---- flags: one packed string instead of a dozen booleans ----
        if is_bal:
            # Ship the note on the row so the phone can lane on it and render THE NOTE band. `d` is
            # already the maturity countdown (above); `x` is the est. date the card prints.
            _b = d.get('bal') or {}
            row['st'] = 'BAL'
            row['lp'] = 0
            row['x'] = _b.get('maturity') or ''
            row['bal'] = {k: _b.get(k) for k in ('lender', 'amt', 'origin', 'age_mo', 'maturity', 'days',
                                                 'ltv', 'verdict', 'why', 'fits') if _b.get(k) is not None}
        fl = ''
        if d.get('eqfake'): fl += 'E'          # equity is a gross upper bound
        if d.get('ju'): fl += 'J'              # judgment not posted
        if d.get('mr'): fl += 'M'              # a first mortgage survives this sale
        if d.get('co'): fl += 'C'              # company / trust owner
        if d.get('condo'): fl += 'D'           # condo -> estoppel
        if d.get('wid'): fl += 'W'             # widow/widower exemption (elder proxy)
        if d.get('ip'): fl += 'I'              # individual plaintiff
        if d.get('taxCert'): fl += 'T'         # tax certificate sold -> second clock
        if d.get('etaxest'): fl += 'e'         # the tax figure is modeled, not billed
        if d.get('sib') or d.get('orsecond'): fl += 'S'   # SECOND CASE — Jesse's tell
        if d.get('orhoa'): fl += 'H'
        if d.get('codeConcern'): fl += 'X'
        if fl:
            row['f'] = fl
        # ---- SEAT BUCKET: how two phones stop dialing the same person ----------------------
        # A stable 0-11 bucket derived from the case number ALONE. Twelve because it divides
        # evenly by 2, 3, 4 and 6, so any realistic crew splits the list without remainder.
        #
        # This is the layer that actually prevents the collision, and it does it by making
        # coordination unnecessary rather than by coordinating: with two seats, Alejandro's queue
        # contains only even buckets and Carlos's only odd, so the same lead is never in both
        # queues at the same moment. No server call, no lock to acquire, no latency window, and it
        # works with the phone in airplane mode at a door with no signal.
        #
        # The live claim (see _clmOwner on the page) is the SECOND layer and covers only the
        # exception — someone deliberately working out of lane. It rides the 45s sync, so it can
        # never be the primary defence: two people opening the same lead inside the same 45
        # seconds would both see it unclaimed. The partition has no such window.
        #
        # Deterministic across builds: same case -> same bucket, every night, so a lead does not
        # hop between callers when the board refreshes mid-session. Changing the SEAT COUNT does
        # reshuffle assignments, which is correct and is why the page warns before doing it.
        # EXCEPTION (2026-10-15): rows of one household are regrouped onto ONE bucket after this
        # loop (_seat_by_household). A grouped row can move seats at a rebuild when its group gains
        # or loses a member; a row linked to nothing keeps this case-only bucket.
        _cs = str(d.get('case') or '')
        if _cs:
            _h = 2166136261
            for _ch in _cs:                       # FNV-1a, 32-bit
                _h = ((_h ^ ord(_ch)) * 16777619) & 0xFFFFFFFF
            row['sb'] = _h % 12
        out.append({k: v for k, v in row.items() if v is not None and v != '' and v != []})
    # PER PERSON, not per case: a reply logged on a sibling case (r.pcs, same person key) pins this
    # row too, which is also what the page's _isReplied reads, so the chip and the seat agree.
    _replied = {str(c) for c in (replied or ())}
    _pin = set()
    for r in out:
        if _replied and any(str(c) in _replied for c in [r.get('c')] + list(r.get('pcs') or [])):
            r['rp'] = 1
            _pin.add(str(r.get('c')))
    # FIND A NUMBER ROWS JOIN THE HOUSEHOLD SEATING (2026-12-06 audit: 26 households split across the
    # two phones). A lookup row took the bucket of its own case number; dial rows were regrouped by
    # person key, street line + ZIP and phone. The lookup rows made here now enter the same grouping
    # (person key and street line; they have no phone), and take the group's bucket.
    _lk_new = [x for x in (lookup if lookup is not None else ()) if x.get('c') in _lk_addr]
    if _lk_new:
        _prox = [{'c': x['c'], 'pk': x.get('pk'), 'a': _lk_addr[x['c']], 'z': x.get('z'), 'sb': x.get('sb')}
                 for x in _lk_new]
        _seat_by_household(out + _prox, pin=_pin | {str(x['c']) for x in _lk_new if x.get('rp')})
        for x, _px in zip(_lk_new, _prox):
            x['sb'] = _px['sb']
    else:
        _seat_by_household(out, pin=_pin)
    _household_links(slim, out)
    # HIGHEST-CONVERTING FIRST (2026-08-19, his words: "I don't want clients whose auction date is
    # today or two-three days out. I need the highest converting leads.") The old key was
    # soonest-sale-first, which opened every session on the exact leads nothing can save — a sale
    # tomorrow leaves no time to reinstate, list, or petition anything. Convertibility is equity
    # to protect TIMES runway to act:
    #   band 0: sale 7-45 days out — a real clock AND real time to work it (the prime window)
    #   band 1: 46 days out up to max_days (MAX_DAYS, 120 by default; later sales never reach this
    #           queue), or an LP row with no date or any later date — pure runway, first-mover ground
    #   band 2: 5-6 days — very tight; worth a dial only when the equity is real
    #   band 3: 0-4 days (or already passed) — too late to convert; surplus-only talk, parked LAST
    # Within a band: KNOWN equity high-to-low first, then sooner sale. .get() not [] — null/empty
    # fields are stripped above, so `e` is often absent; unknown equity sorts after known and must
    # never masquerade as 0 (the not-checked-is-not-zero rule).
    def _band(r):
        # BALLOON rows: the clock is a note maturity, not an auction, and "0-4 days" is the HOTTEST
        # state (the borrower must refinance or extend THIS week) — the opposite of a foreclosure at
        # 0-4 days. Prime band, soonest first via `d`. They never mix with homeowner rows on the
        # phone (own lane) and the sheet drops them; this only keeps the shared sort honest.
        if r.get('st') == 'BAL':
            return 0
        d = r.get('d', 9999)
        if d <= 4 or r.get('lc'):     # lc: LP case closed, no dismissal (tracker sorts it -Infinity too)
            return 3
        if d <= 6:
            return 2
        if d <= 45:
            return 0
        return 1
    # VERIFIED EQUITY OUTRANKS A BIGGER GUESS. Within a band the old key sorted purely on the
    # equity NUMBER, so a lead whose 90% was never traced opened the session ahead of one proven
    # at 45% by the recorded chain — the caller spent the freshest hour of the day on the leads
    # most likely to evaporate (the Acosta pattern, at the top of the queue). Traced first, then
    # the number. Untraced leads still ship; they just stop cutting the line.
    # MOBILE BEFORE LANDLINE (2026-10-12, outcome_learn.py on 293 logged dials): numbers typed
    # mobile reached a person 25 of 134 times, landlines 0 of 26. County, equity, homestead and tier
    # made no difference to pickup. So within a band, a lead whose first number is a landline waits
    # behind the mobile leads. CALLMODE_MOBILE_FIRST=0 turns it off.
    # 'landline' here means NOT TYPED MOBILE: both skiptrace merges bake every non-'mob*' type
    # (VoIP, blank, unknown) as 'landline' (foreclosure_leads.py:2149, :2384), and that is the same
    # bucket the 0-of-26 was measured on. Only a lead with no phtype at all, or a Whitepages '' type,
    # is left in place. Nobody leaves the qualified pool, but because this key outranks verified
    # equity it decides who lands in the protected head: a landline lead pushed past CALLMODE_HEAD
    # ships on its rotation day instead of every day.
    _mf = os.environ.get('CALLMODE_MOBILE_FIRST', '1') != '0'
    _ca = os.environ.get('CALLMODE_CASE_AGE', '1') != '0'
    out.sort(key=lambda r: (_band(r), (1 if (_ca and r.get('cy')) else 0),
                            (r.get('_ll', 0) if _mf else 0), 0 if r.get('eqv') else 1,
                            0 if r.get('e') is not None else 1, -(r.get('e') or 0),
                            r.get('d', 9999)))
    for _r in out:
        _r.pop('_ll', None)
    # ---- ONE ROW PER CASE (2026-09-10) --------------------------------------------------------
    # A case listed on two auction dates is two rows, which put the same HUMAN on the phone twice
    # with two different sale dates. Rationale, evidence and the sooner-date rule live on
    # dedupe_calendar_rows. The merge in foreclosure_leads runs the same pass, so this is normally
    # a no-op — kept because call_rows is called directly (call_sheet, the tests, any future
    # caller) and the dial list is the surface where a double-serve is a double-dial.
    out, _collapsed, _sooner = dedupe_calendar_rows(out, key='c', days='d', date='x')
    if _collapsed:
        # Say it out loud, same rule as every other suppression here: a list that quietly shrank
        # looks exactly like a list that was always that size.
        print('call mode: %d duplicate calendar row(s) collapsed — same case listed on more than '
              'one auction date; kept the fullest row%s'
              % (_collapsed, (', %d of which now carry an EARLIER sale date to verify' % _sooner)
                 if _sooner else ''))
    if _notowner_dropped:
        # Out loud, like every other suppression on this page. These numbers look perfectly
        # dialable on the board and vanish here, so a silent drop is indistinguishable from a
        # skip trace that simply returned less.
        print('call mode: %d number(s) kept out of the dial queue — the lead\'s own listing agent, '
              'or a number sitting on three or more different owners' % _notowner_dropped)
    if _dead_dropped:
        print('call mode: %d number(s) kept out of the dial queue — the phone network says they are '
              'not connected (phone_validate.py)' % _dead_dropped)
    if _ident_dropped:
        # Say it out loud. A suppression that removes people silently is indistinguishable from a
        # queue that was always this size, and this one drops leads that LOOK perfectly callable.
        print('call mode: %d lead(s) dropped — the person opted out by email/phone with no case '
              'attached (identity ledger), or on another case of theirs' % _ident_dropped)
    # Same rule, same reason — and the diligence holds are the ones that look MOST callable of all,
    # because a held lead's card still shows equity, a phone and an auction date.
    _dg.report('call mode', indent='')
    # ---- THE CAP IS A WINDOW, NOT A CEILING (2026-09-19) --------------------------------------
    # `out[:cap]` shipped the top `cap` rows of a FULLY DETERMINISTIC sort (band, equity verified,
    # equity, days). Nothing in that key moves day to day except `days`, which only ever counts
    # down — so the same ~400 rows shipped every night and every lead ranked past the cap was
    # unreachable from the phone for as long as it stayed there. Alejandro, 2026-09-19: "why is it
    # the same people over and over again never new people to text?" The board's own worker queue
    # had already learned this lesson twice (the EARLY-lane _filedMs tie, the phone-only bucket
    # rotation); this is the same defect on the dial list.
    #
    # The head is PROTECTED because the head is the point: a sale 7-45 days out with proven equity
    # is what the session should open on, and rotating that away would trade one complaint for a
    # worse one. Only the REMAINDER of the cap rotates, by day of month, so the whole qualified
    # pool reaches the phone over a month instead of never. Deterministic within a day (same build,
    # same list) and needs no stored cursor.
    # Head defaults to HALF the cap (200 of the historical 400), so a caller that scales the cap
    # with the number of seats scales the protected head with it.
    head_n = max(0, min(cap, int(os.environ.get('CALLMODE_HEAD', str(cap // 2)))))
    total = len(out)
    if total > cap:
        head, tail = out[:head_n], out[head_n:]
        slots = cap - head_n
        n_fresh = 0
        if slots > 0 and tail:
            # ---- FRESH FILINGS ARE PINNED, NOT ROTATED (2026-09-21) ------------------------------
            # A brand-new LP has no sale date and no priced equity, so the rank puts it just PAST
            # the head (ranks 222-251 on the 09-21 book) — which is exactly the front of the tail.
            # The rotation then skipped that front two days in three: on 09-21, 30 of the 32 leads
            # filed in the last 7 days were on NEITHER phone. The first call on a fresh filing is
            # the whole first-mover edge; a lead that waits for its rotation day has lost it.
            # So tail leads filed within CALLMODE_FRESH_DAYS ride right behind the head, in rank
            # order, capped at half the slots so the rotation still walks the rest of the book.
            fresh_days = max(0, int(os.environ.get('CALLMODE_FRESH_DAYS', '14')))
            _age = {}
            if fresh_days:
                _today = _dt.date.today()
                for d in slim:
                    c = (d.get('case') or '').strip()
                    v = str(d.get('filedDate') or '').strip()
                    try:
                        _age[c] = (_today - _dt.datetime.strptime(v, '%m/%d/%Y').date()).days
                    except ValueError:
                        pass
            fresh = [r for r in tail if 0 <= _age.get(r.get('c'), -1) <= fresh_days][:slots // 2]
            _pinned = {id(r) for r in fresh}
            rest = [r for r in tail if id(r) not in _pinned]
            n_fresh = len(fresh)
            left = slots - n_fresh
            if rest and left > 0:
                # Stride by the window, not by a small constant: a stride smaller than the window
                # overlaps consecutive days almost completely, which is the bug it is meant to fix.
                rot = (_dt.date.today().day * left) % len(rest)
                rest = rest[rot:] + rest[:rot]
            out = head + fresh + rest[:max(0, left)]
        else:
            out = head[:cap]
        # NO SILENT CAPS. A list that quietly shrank looks exactly like a list that was always
        # this size — the same rule the dedupe and identity-drop notices above follow.
        print('call mode: %d qualified, %d shipped — top %d by rank always, %d fresh filing(s) '
              'pinned, the remaining %d slots rotate daily through the other %d so the tail '
              'reaches the phone'
              % (total, len(out), len(head), n_fresh, len(out) - len(head) - n_fresh,
                 max(0, total - len(head) - n_fresh)))
    out = out[:cap]
    _stamp_send_holds(out, lookup)
    return out, total


def _stamp_send_holds(rows, lookup=None):
    """`tx0` = why the send bridge WILL refuse a text or email to this lead (2026-12-08, Alejandro: the
    page offered "Send 1st text" and the bridge refused it with "case ... has no entry in
    sale_history_cache.json"). Same predicate the bridge runs, stay_gate.check() on the local caches.
    Only a refusal no send-time lookup can change is stamped: a verdict carrying bk_need / pacer_need
    can still clear at send time (the bridge runs those searches), so it is left alone. Read-only, it
    changes nothing about who is dialed; any failure stamps nothing and the bridge still decides."""
    try:
        import stay_gate
        cache = os.path.join(HERE, 'sale_history_cache.json')
    except Exception:
        return 0
    memo, n = {}, 0
    for r in list(rows or ()) + list(lookup or ()):
        c = (r.get('c') or '').strip()
        if not c:
            continue
        if c not in memo:
            try:
                v = stay_gate.check(c, cache)
            except Exception:
                v = {'ok': True}
            why = ''
            if not v.get('ok') and not v.get('bk_need') and not v.get('pacer_need'):
                if v.get('code') == stay_gate.UNVERIFIED and 'no entry' in str(v.get('why') or ''):
                    why = 'the bankruptcy check has not read this case yet, so the send system refuses it.'
                else:
                    why = str(v.get('why') or v.get('code') or 'the bankruptcy check refuses it.')[:140]
            memo[c] = why
        if memo[c]:
            r['tx0'] = memo[c]
            n += 1
    if n:
        print('call mode: %d lead(s) marked call-only on the page: the send bridge stay check would refuse '
              'a text or email to them' % n)
    return n


def stamp_ledger(rows, mail_log=None, text_log=None):
    """Stamp each dial row with the newest CONFIRMED server-side email (`le`) and text (`lt`), epoch ms.

    Alejandro, 2026-09-30: "every lead i see there ive contacted already". The page only knew what
    was in the synced notes store. Emails cadence.py and the send bridge deliver land in
    mail_sent.json, texts in text_sent.json, and neither writes a touch into notes, so a lead mailed
    three times by cadence looked never-contacted on the phone and sorted to the TOP as fresh. The
    board has read these ledgers since 08-08 (MAILLOG / TEXTLOG); the phone never got them.

    ORDER AND DISPLAY ONLY. The page reads `le`/`lt` in _contactTier() and priorBar(), never in
    supReason(), so nothing is hidden that was not hidden before. Walks r.pcs so the same human on a
    sibling case counts. Inside the encrypted payload, like every other row field. Returns how many
    rows got a stamp."""
    mail_log, text_log = (mail_log or {}), (text_log or {})
    n = 0
    for r in rows:
        cs = [r.get('c')] + list(r.get('pcs') or [])
        le = max([int((mail_log.get(c) or {}).get('last') or 0) for c in cs if c] or [0])
        # `last` in the text ledger also moves on an unconfirmed composer open; only a case with
        # confirmed sends (`n`) counts as texted.
        lt = max([int((text_log.get(c) or {}).get('last') or 0) for c in cs
                  if c and (text_log.get(c) or {}).get('n')] or [0])
        if le:
            r['le'] = le
            # confirmed server sends, summed over the person's cases: the card's email stage starts
            # from this count, so a lead cadence already emailed does not get a second first touch
            ln = sum(int((mail_log.get(c) or {}).get('n') or 0) for c in cs if c)
            if ln:
                r['ln'] = ln
        if lt:
            r['lt'] = lt
        if le or lt:
            n += 1
    return n


def _recipient_index(slim):
    """lead email (lowercased) -> cases, and 10-digit phone -> cases, from the leads being built.

    Used only to TIE a confirmed send that carries no case to the lead it reached. A match can only
    mark a lead contacted; it never hides one and never makes one callable."""
    by_email, by_phone = {}, {}
    for d in (slim or []):
        case = str(d.get('case') or '').strip()
        if not case:
            continue
        for e in (d.get('emails') or []):
            e = str(e or '').strip().lower()
            if e:
                by_email.setdefault(e, set()).add(case)
        _src = d.get('phsrc') or []
        for oi, ph in enumerate(d.get('phones') or []):
            if (_src[oi] if oi < len(_src) else '') in ('ag', 'xl'):
                continue                    # listing agent / shared office: not the owner's number
            p10 = _ph10(ph)
            if len(p10) == 10:
                by_phone.setdefault(p10, set()).add(case)
    return by_email, by_phone


# A property address shared by more cases than this is a building or a placeholder, not one owner's
# property: it ties nothing (the send stays unattributed, which is the cautious reading).
_ADDR_TIE_MAX_CASES = 2


def _ledger_addr_key(addr):
    """A property address reduced to upper-case words, '' when it cannot identify one property.

    Whole string (street, city, state, ZIP), so a street shared across cities or ZIPs does not tie.
    Words keep a single space between them: dropping the spaces would let '1 21st St' and
    '12 1st St' collide. An address that does not start with a house number followed by a street
    ('HOMESTEAD, FL 33034', '1ST ST, MIAMI BEACH', '0', a bare ZIP) names no one property and keys
    to nothing."""
    a = re.sub(r'[^A-Z0-9]+', ' ', str(addr or '').upper()).strip()
    if not re.match(r'\d+\s+\S', a):
        return ''
    # Call Mode shows '5 AVE #4' as '5th AVE APT 4' (_addr_show) and logs that string with an email;
    # the board row keeps the county spelling. Fold both so the two still key to one property.
    a = re.sub(r'(?<=\d)(?:ST|ND|RD|TH)\b', '', a)
    a = re.sub(r'\b(?:APT|UNIT|STE|SUITE)\b', ' ', a)
    return re.sub(r'\s+', ' ', a).strip()


def _address_index(slim):
    """normalised property address -> cases, from the leads being built. Same rule as
    _recipient_index: a match can only mark a lead contacted. An address held by more than
    _ADDR_TIE_MAX_CASES cases (a condo with no unit, a county placeholder) is left out."""
    by_addr = {}
    for d in (slim or []):
        case = str(d.get('case') or '').strip()
        k = _ledger_addr_key(d.get('addr'))
        if case and k:
            by_addr.setdefault(k, set()).add(case)
    return {k: v for k, v in by_addr.items() if len(v) <= _ADDR_TIE_MAX_CASES}


# Our own recipients for meta.test sends (Brief Jesse: tracker_template.html _JESSE).
# Keep equal to send_server.ADVISOR_EMAILS, which gates who a test send may reach.
ADVISOR_EMAILS = set(_footprint.advisor_emails())   # local config only; empty = nobody (fail closed)


def _is_operator(e):
    """True when an email row went only to the advisor or to the sending account itself."""
    own = set(ADVISOR_EMAILS) | _footprint.advisor_emails()
    for k in ('login', 'from'):
        v = str(e.get(k) or '').strip().lower()
        if v:
            own.add(v)
    rcpts = [str(a).strip().lower() for a in [e.get('to') or ''] + str(e.get('bcc') or '').split(',')]
    rcpts = [a for a in rcpts if a]
    return bool(rcpts) and all(a in own for a in rcpts)


def _is_offboard(e):
    """A case-less email the sender recorded as going to someone who is not a board lead.

    Only when the row says so itself (`note` containing "not on board") and names no property: a
    row that carries an `addr` was about a lead's house and is never excused this way. A text row
    is never off-board: the /text bridge refuses a send with no case."""
    if str(e.get('ch') or '') != 'email' or str(e.get('addr') or '').strip():
        return False
    return 'not on board' in str(e.get('note') or '').lower()


_WEBMAIL = {'gmail.com', 'yahoo.com', 'hotmail.com', 'outlook.com', 'aol.com', 'icloud.com',
            'live.com', 'msn.com', 'comcast.net', 'att.net', 'bellsouth.net', 'me.com'}


def ledger_audit(mail_path=None, text_path=None, slim=None):
    """Confirmed server sends the case-keyed stamps (`le`/`lt`) CANNOT express.

    stamp_ledger() reads a case's newest timestamp. A confirmed send whose `ts_utc` does not parse
    (the readers silently drop or zero it) or that names no case at all leaves the owner looking
    untouched. This scan finds those rows: `cases`/`pkeys` are the owners we KNOW were sent to but
    cannot date (stamp_unknown marks them `lu:1`, which the page counts as contacted), and
    `unattributed` counts confirmed sends tied to no case and no person key (history_coverage turns
    ledgers_ok off for those). Counts and keys only; reads the same files history_coverage does.
    A file that cannot be read adds nothing here: history_coverage already fails on it.

    A CASE-LESS SEND IS TIED BY ITS RECIPIENT FIRST (2026-10-10). From the 10-09 build, 11 such
    rows turned ledgers_ok off, so every row on both phones filed under History unknown and the
    default Untouched list opened empty. Before counting a row unattributed:
      * `to`/`bcc` (email) or `to` (text) matching an address or number on a lead being built puts
        that lead in `cases`: it WAS contacted, so it is stamped lu:1 and leaves Untouched.
        Counted in `matched`.
      * an email row whose recipient is on no lead is tried by PROPERTY ADDRESS next (2026-10-12):
        the row carries the `addr` the send was about, the same board string the lead carries. A
        recipient that is no longer on any lead (the bounce guard strips dead addresses from the
        cards) therefore still ties to its property. Whole-string match only, on an address that
        starts with a house number and street and is held by at most _ADDR_TIE_MAX_CASES cases; a
        text row has no address and keeps the recipient-only rule. A row that went only to us
        (advisor or sending login) is never tied this way. A test-flagged row to anyone else can be:
        that recipient may be an owner, and marking the lead contacted is the safe reading. Counted in
        `matched` too.
      * an email row with `test_mode` true whose recipient is one of OUR OWN addresses (the
        advisor, ADVISOR_EMAILS, or the sending account itself, `login`/`from`) reached no lead.
        Counted in `test`. The flag alone is not trusted: until 2026-10-12 send_server took
        meta.test from the request body without checking who it went to (it now refuses a test
        send to anyone but these addresses), so an older test row to any other address stays
        unattributed unless the property address it carries ties it to a lead.
      * an email row the sender marked as not a board lead (`note` says "not on board") and that
        names no property (`addr` empty), when neither the recipient nor anything else ties it to a
        lead. Counted in `offboard` (2026-10-13). Three manual 09-07 intros carry exactly that note;
        one ties by recipient, the other two went to people who were never leads, and from the 10-09
        build they kept ledgers_ok off, so both seats opened on an empty Untouched list and every
        never-contacted lead sat under History unknown. The recipient tie runs first, so if that
        person later becomes a lead at that address the send still marks the lead contacted.
    Anything left (a delivered, non-test send to an address or number on no lead) still counts as
    unattributed and still turns ledgers_ok off: that recipient may be a lead whose address this
    build no longer carries. `rows` describes those leftovers with no address, name or subject:
    date, channel, recipient domain (webmail names only, else 'other'), lane. `python call_mode.py --ledger-audit` prints them."""
    out = {'cases': set(), 'pkeys': set(), 'unattributed': 0, 'matched': 0, 'test': 0, 'offboard': 0, 'rows': []}
    by_email, by_phone = _recipient_index(slim) if slim is not None else ({}, {})
    by_addr = _address_index(slim) if slim is not None else {}
    for name, path, is_text in (('mail_sent.json', mail_path, False), ('text_sent.json', text_path, True)):
        pth = path or os.path.join(HERE, name)
        try:
            with open(pth, encoding='utf-8') as fh:
                rows = json.load(fh) or []
        except Exception:
            continue
        if not isinstance(rows, list):
            continue
        for e in rows:
            if not isinstance(e, dict):
                continue
            if is_text:
                if e.get('ch') != 'text' or not e.get('confirmed'):
                    continue
            elif e.get('ch') != 'email' or not e.get('message_id'):
                continue
            case = str(e.get('case') or '').strip()
            pkey = str(e.get('pkey') or '').strip() if is_text else ''
            try:
                _dt.datetime.fromisoformat(e['ts_utc'])
                dated = True
            except Exception:
                dated = False
            if not case and not pkey:
                hit = set()
                if is_text:
                    p10 = _ph10(e.get('to'))
                    if len(p10) == 10:
                        hit |= by_phone.get(p10, set())
                else:
                    for a in [e.get('to') or ''] + str(e.get('bcc') or '').split(','):
                        a = str(a).strip().lower()
                        if a:
                            hit |= by_email.get(a, set())
                    if not hit and not _is_operator(e):
                        # An address that is on no lead any more (stripped by the bounce guard, or a
                        # contact that was replaced) still leaves the property the email was about.
                        # Never for a row that went only to us (advisor or sending login): that one
                        # reached no owner, whatever its test flag says.
                        hit |= by_addr.get(_ledger_addr_key(e.get('addr')), set())
                if hit:
                    out['cases'] |= hit
                    out['matched'] += 1
                elif not is_text and e.get('test_mode') is True and _is_operator(e):
                    out['test'] += 1
                elif _is_offboard(e):
                    out['offboard'] += 1
                else:
                    out['unattributed'] += 1
                    _to = str(e.get('to') or '')
                    out['rows'].append({
                        'd': str(e.get('d') or e.get('ts_utc') or '')[:10],
                        'ch': 'text' if is_text else 'email',
                        'dom': ((lambda dm: dm if dm in _WEBMAIL else 'other')(_to.rsplit('@', 1)[-1].lower())
                                if '@' in _to else ('number' if _to else 'none')),
                        'lane': str(e.get('lane') or e.get('wl') or '')[:20],
                        'test': e.get('test_mode') is True,
                        'owner': bool(str(e.get('owner') or '').strip()),
                        'addr': bool(str(e.get('addr') or '').strip()),
                    })
            elif not dated:
                if case:
                    out['cases'].add(case)
                if pkey:
                    out['pkeys'].add(pkey)
    return out


def stamp_unknown(rows, audit):
    """Mark rows whose owner has a confirmed send we could not date: `lu:1`. Returns the count."""
    cases, pkeys = (audit or {}).get('cases') or set(), (audit or {}).get('pkeys') or set()
    n = 0
    for r in rows:
        cs = [r.get('c')] + list(r.get('pcs') or [])
        if any(c in cases for c in cs if c) or (r.get('pk') and r.get('pk') in pkeys):
            r['lu'] = 1
            n += 1
    return n


def coverage_rows(slim, dial_cases, optouts=None, deads=None):
    """-> (rows, n_suppressed) : one SLIM row for every lead the dial queue does not carry.

    WHY (2026-09-17, Alejandro): the board's nine funnel lanes cover all 2,297 leads; Call Mode
    carried ~400. TRACE alone is 1,068 leads — 46% of the book — and none of it was reachable from
    the phone, so "what still needs skip-tracing" was a question only the laptop could answer. Same
    for the LETTER and DOOR backlogs past the dial queue's sale-date window.

    These rows exist to be COUNTED, SORTED and HANDED OFF — never dialled. That is enforced by what
    is in them rather than by a flag the renderer has to remember to check:

      * NO PHONE NUMBERS. Not masked, not DNC-filtered — absent. `np` is a COUNT of usable numbers
        so the funnel can tell TRACE (nothing to call) from LETTER (a number exists, the auction is
        just too far out to make the dial queue). A count cannot be tel:-linked.
      * NO EMAIL ADDRESSES, same rule, same reason — `ne` is a count.
      * `oo:1` where the BUILD already holds a suppression verdict (the case is in optouts.json /
        bounced, or the person matched the identity ledger). The page routes those straight to OUT
        without asking the classifier, because a ledger opt-out outranks anything notes can say.

    Everything else is the shape the board's own _funnelStage reads, under the board's own key
    names, so the extracted classifier runs on these rows unmodified. See extract_funnel_js.
    """
    optouts, deads = (optouts or {}), (deads or {})
    dial = set(dial_cases or ())
    out, seen, suppressed = [], set(), 0
    # The identity-ledger check is call_rows' own, reused rather than re-derived: CLAUDE.md reserves
    # everything that PRODUCES a suppression verdict for the desktop session. This reads one.
    _id_opted = _identity_opted_fn(slim, optouts)
    _person_opted = _opted_person_fn(slim, optouts)
    for d in slim:
        case = (d.get('case') or '').strip()
        if not case or case in dial or case in seen:
            continue
        seen.add(case)
        oo = 1 if (case in optouts or case in deads or _id_opted(d) or _person_opted(d)) else 0
        if oo:
            suppressed += 1
        # `np` COUNTS DNC-FLAGGED NUMBERS, deliberately, and this is the one place these rows do
        # not take the safer reading.
        #
        # The board's _funnelStage asks `(r.phones||[]).length > 0` and never looks at phdnc, so a
        # lead whose every number carries a do-not-call flag sits in the board's CALL lane as
        # reachable. Excluding them here read better and made the phone disagree with the board —
        # which is the one thing these rows exist to stop. The nine counts are Alejandro's, read off
        # the board; a lane that says 610 there has to say 610 here or the parity is decorative.
        #
        # ⚠️ THE BOARD-SIDE GAP IS REAL AND IS DELIBERATELY NOT FIXED HERE. CLAUDE.md reserves the
        # suppression surface for the DESKTOP-35NNMFL session and is explicit that a suppression bug
        # found from another session gets REPORTED, not repaired: two uncoordinated fixes on this
        # surface is the documented failure mode and the blast radius is dialing someone who said do
        # not call. Reported to Alejandro 2026-09-17.
        #
        # Nothing becomes dialable because of this. Coverage rows ship no numbers at all, and
        # call_rows still drops every DNC number from the dial queue. This count feeds a LANE LABEL.
        phdnc = d.get('phdnc') or []
        _valid = [i for i, ph in enumerate(d.get('phones') or []) if len(_digits(ph)) == 10]
        np = len(_valid)
        # ...and carry how many of those are do-not-call, so the card can say WHY a lead that has a
        # number on file is not in the dial queue. A count, never the numbers.
        kd = sum(1 for i in _valid if (phdnc[i] if i < len(phdnc) else False))
        days = d.get('days')
        try:
            days = int(days)
        except (TypeError, ValueError):
            days = None
        # BUDGETED TO ~150 BYTES A ROW. This page's founding rule is that it opens on cell data at a
        # door — ~490 rows in ~100 KB against the board's 6.4 MB — and coverage adds ~1,900 rows to
        # it. Every field here is one a caller reads off the list or a skip-tracer needs to work the
        # lead. Keep the full owner/co-owner string when it differs from the greeting name;
        # drop only an exact duplicate. Greeting-name truncation must not erase identity context.
        _on = _greet_name(d)
        _o = (d.get('owners') or d.get('oname') or '').strip()
        _ne = len([e for e in (d.get('emails') or []) if str(e or '').strip()])
        row = {
            'c': case,
            'o': (_o if _o != _on else None),
            'on': _on,
            'a': _addr_show((d.get('addr') or '').strip()),
            'ag': (d.get('addrGuess') or '').strip() or None,
            'aw': (d.get('addrWhy') or '').strip() or None,
            # BOARD KEY NAMES from here down — _funnelStage reads these verbatim.
            'auction': (d.get('auction') or ''),
            'days': days,
            # 0 ships as None so the null-strip drops the key: "no phones" is the common case and
            # `"np":0` on a thousand rows is payload carrying no information.
            'np': np or None,
            'kd': kd or None,
            'ne': _ne or None,
            'st': d.get('st') or '',
            'e': _call_equity(d),   # the same figure the dial queue ranks on (2026-09-30)
            'ct': (str(d.get('county') or 'MIAMI-DADE').strip().upper()[:2] or None),
            'fo': re.sub(r'[^0-9A-Za-z]', '', str(d.get('folio') or '')).upper()[:26] or None,
        }
        if oo:
            row['oo'] = 1
        # Company owner (2026-11-30 audit: 1,151 of 3,674 Find a number rows): a Whitepages person
        # search cannot resolve an LLC, so Find a number sorts these after the people in each group.
        # TRUST / EST stay people (a trustee or an heir is findable). Order only, nothing hidden.
        if _CO_SORT_RE.search(_on or _o or ''):
            row['co'] = 1
        for k in ('sibclaimed', 'saleBkAct', 'lpDismissed', 'client'):
            if d.get(k):
                row[k] = 1
        out.append({k: v for k, v in row.items() if v is not None and v != '' and v != []})
    return out, suppressed


def mark_lookup(cov, lookup, crew_sb=None):
    """Stamp the coverage rows of call_rows' `lookup` leads (every gate passed, no number) with
    lk=1 plus what a dial row needs once a number is typed in on the page: seat bucket, person key,
    bankruptcy ask-first, release expiry, sale clock. The seat bucket follows the household: a lead
    whose person key already has a dial row takes that row's bucket, so one person stays on one
    phone. A row the build marked opted out (`oo`) is never marked. Returns the number marked."""
    by = {x['c']: x for x in (lookup or ()) if x.get('c')}
    crew_sb = crew_sb or {}
    n = 0
    for r in cov or ():
        x = by.get(r.get('c'))
        if not x or r.get('oo') or r.get('sibclaimed') or r.get('saleBkAct') or r.get('lpDismissed') \
                or r.get('client'):
            continue
        r['lk'] = 1
        # a replied lookup lead stays on seat 0; its person's dial rows were pinned there too
        r['sb'] = 0 if x.get('rp') else crew_sb.get(x.get('pk'), x['sb'])
        for k in ('pk', 'bq', 'bu', 'x', 'xf', 'd', 'lp', 'z', 'pl', 'pcs', 'rp', 'eqc', 'cm', 'v', 'ab', 'ma', 'mw'):
            if x.get(k) not in (None, '', []):
                r[k] = x[k]
        n += 1
    return n


def bk_review_rows(slim, cov=None):
    """Leads held as a POSSIBLE bankruptcy (open plausible CourtListener match, stay gate code
    stay_unverified) for the "Bankruptcy check" list, one row per lead:
        {c, on, o, a, ct, k: [{n: case number, ct: court, f: filed, u: CourtListener link, w: why held}]}

    These ride INSIDE the encrypted payload only (key `bk`) and never become dial rows or Find a number
    rows: call_rows already drops every federally held lead, and nothing here touches `rows`/`lookup`.
    The list is bk_review.open_plausible's (the same test bk_review.csv and --from-notes use), so the
    page can only offer pairs the engine will accept. Opted-out, dead and CLIENT leads are left off.
    Any failure reading the cache ships no list (the holds themselves are unaffected)."""
    try:
        import bk_lookup as bk
        import bk_review as br
        import stay_gate
        data, exists = bk._load(bk.cache_path())
        if not (exists and isinstance(data, dict)):
            return []
        overrides = bk.load_overrides()
        why = br.held_reasons()
    except Exception:
        return []
    skip = {r.get('c') for r in (cov or ()) if r.get('oo') or r.get('client')}
    out, seen = [], set()
    for d in slim:
        case = (d.get('case') or '').strip()
        if not case or case in seen or case in skip or d.get('client'):
            continue
        seen.add(case)
        try:
            key = stay_gate.pacer_key(case)
            cases = br.open_plausible(key, data.get(key), overrides) if key else []
        except Exception:
            cases = []
        if not cases:
            continue
        ks = []
        for c in cases[:6]:
            no = str(c.get('no') or '')[:40]
            ks.append({k: v for k, v in {
                'n': no, 'ct': str(c.get('court') or '')[:12], 'f': str(c.get('filed') or '')[:10],
                'u': br.search_link(no), 'w': why.get((key, bk.case_no_key(no))) or None,
            }.items() if v})
        _on = _greet_name(d)
        _o = (d.get('owners') or d.get('oname') or '').strip()
        row = {'c': case, 'on': _on, 'o': (_o if _o != _on else None),
               'a': _addr_show((d.get('addr') or '').strip()) or None,
               'ct': (str(d.get('county') or 'MIAMI-DADE').strip().upper()[:2] or None), 'k': ks}
        out.append({k: v for k, v in row.items() if v not in (None, '', [])})
    return out


def _identity_opted_fn(slim, optouts):
    """call_rows' identity-ledger test, lifted to a standalone closure so coverage_rows can reuse
    the SAME reader instead of growing a second one. Returns a predicate; a no-op when the ledger
    carries no identity keys."""
    _oo_ident = {str(k) for k in (optouts or {}) if str(k)[:1] in ('@', '#')}
    # A raw '#1XXXXXXXXXX' key (a number saved with its country code) also matches the lead's
    # 10-digit copy. Hashed keys are normalized where they are made (the bake), not here.
    _oo_ident |= {'#' + _ph10(k[1:]) for k in _oo_ident if k[:1] == '#' and _ph10(k[1:])}
    if not _oo_ident:
        return lambda lead: False
    try:
        from foreclosure_leads import _addr_key as _ak    # circular at module scope; see call_rows
    except Exception:
        # Without the hash only the hashed keys go unread; RAW keys still match (this used to
        # return a no-op here, which read no identity opt-out at all).
        _ak = None

    def _in(prefix, v):
        return bool(v) and ((prefix + v) in _oo_ident or (_ak is not None and (prefix + _ak(v)) in _oo_ident))

    def _test(lead):
        for _e in (lead.get('emails') or []):
            if _in('@', str(_e or '').strip().lower()):
                return True
        for _p in (lead.get('phones') or []):
            for _q in {re.sub(r'\D', '', str(_p or '')), _ph10(_p)}:
                if _in('#', _q):
                    return True
        return False
    return _test


def history_coverage(total, shipped, audit=None):
    """What the phone may claim about "no recorded contact" (call workflow spec section 3).

    ledgers_ok is true only when BOTH server send ledgers were read at build time: mail_sent.json
    and text_sent.json, present and parseable. A missing or torn ledger means a row with no stamp
    proves nothing, so the page files every uncontacted row under History unknown instead of
    Untouched. capped is true when the qualifying pool is larger than what shipped, so the page
    says its counts are partial and never claims the whole backlog is exhausted. Counts only."""
    ok, why = True, ''
    for name in ('mail_sent.json', 'text_sent.json'):
        pth = os.path.join(HERE, name)
        try:
            with open(pth, encoding='utf-8') as fh:
                data = json.load(fh)
            if not isinstance(data, (list, dict)):
                raise ValueError('not a list')
        except FileNotFoundError:
            ok, why = False, why or ('%s not found on the build machine' % name)
        except Exception as e:
            ok, why = False, why or ('%s unreadable (%s)' % (name, str(e)[:40]))
    un = int((audit or {}).get('unattributed') or 0)
    if un:
        ok, why = False, why or ('%d confirmed send(s) in the ledgers name no case or person' % un)
    return json.dumps({'ledgers_ok': ok, 'why': why, 'capped': int(total) > int(shipped),
                       'total': int(total), 'shipped': int(shipped)})


def _relative_dial_on():
    """The relatives switch (2026-11-03). Calling a relative of the owner is NOT cleared by the attorney
    (s.501.1377 and privacy: a relative learns about the filing). Off unless DEALFLOW_RELATIVE_DIAL=1
    at build time. Off, Call Mode never opens the dialer on a number tagged relative; it only records
    a call the operator already placed on his own phone, so the dial still counts and has an outcome.
    Turning it on is the attorney's or Alejandro's call: set the variable, do not edit the gate."""
    return os.environ.get('DEALFLOW_RELATIVE_DIAL', '').strip() == '1'


def _text_hold_json():
    """What Call Mode shows before it can ask the bridge (text_hold.status() at build time).

    held/why is the verdict at build. ok/ts/maxAgeH let the phone re-check it: ts is the
    do-not-contact list's modified time, so a fresh bake goes stale on the phone once maxAgeH
    passes, the same age the bridge would refuse at. A missing or unreadable list bakes held.

    Today's 07:15 opt-out sync is baked too, the same gate the bridge holds /text on: a fresh local
    list can still miss stops recorded on the other machine. syncDay is the day that sync ran, and
    the phone treats a bake from any other day as held, so yesterday's page cannot text today
    before today's sync has been seen."""
    try:
        import text_hold as _TH
        st = _TH.status()
    except Exception as e:
        st = {'held': True, 'why': 'HOLD texting — the do-not-contact check could not be read (%s)'
              % str(e)[:80], 'ok': False, 'ts': '', 'maxAgeH': 48}
    sync_day = ''
    if not st.get('held'):
        try:
            import sync_gate as _SGT
            sv = _SGT.verdict(path=os.path.join(HERE, 'sync_status.json'))
        except Exception as e:
            sv = {'ok': False, 'reason': 'the opt-out sync gate could not be evaluated (%s)' % str(e)[:80]}
        if sv.get('ok'):
            sync_day = str((sv.get('status') or {}).get('date') or '')
        if not sync_day:
            st = dict(st, held=True, ok=False,
                      why="HOLD texting: today's 07:15 opt-out sync is not confirmed (%s). Run "
                          "run-optout-sync.bat (or python morning_sync.py), then rebuild Call Mode." % str(sv.get('reason') or 'no verdict')[:160])
    try:
        max_h = float(st.get('maxAgeH'))
    except (TypeError, ValueError):
        max_h = 0.0
    return json.dumps({
        'held': bool(st.get('held')),
        'why': (st.get('why') or '') if st.get('held') else '',
        'ok': (not st.get('held')) and bool(st.get('ok')),
        'ts': str(st.get('ts') or ''),
        'maxAgeH': max_h,
        'syncDay': sync_day,
    })


_MODDIR = os.path.dirname(os.path.abspath(__file__))


def _refresh_status_html():
    """How the last refresh ended, one line above the gate (refresh_status.py). Counts and times
    only, so it is safe outside the encrypted payload. Never raises: '' if anything goes wrong."""
    try:
        import refresh_status
        return refresh_status.page_html()
    except Exception:
        return ''


def _read_module(name):
    # beside this file, not HERE: tests re-point HERE at a scratch dir
    with open(os.path.join(_MODDIR, name), encoding='utf-8') as fh:
        src = fh.read()
    if '</script' in src.lower():
        raise CallModeError('call_mode: %s contains a closing script tag and cannot be inlined' % name)
    return src


_MAIL_START = 'function _safeAddr(raw, fallback){'
_MAIL_END = 'function genEmail(r, quiet){'


def extract_mail_js(tracker_src):
    """Pull the board's EMAIL COMPOSE block verbatim out of the template (2026-10-24).

    What comes across, all pure: _safeAddr / _safeStreet (never-empty address, mirrors
    mail_guard.safe_addr), _subjLine (+ SUBJECT_STYLE), _alexFill, _mailSig, _mailPick and
    _mailBodies, plus the three build-time slots the board fills: "__ALEXMAIL_EN__" (Alejandro's
    cold body from outreach_copy.email_body_template), "__OPTOUT_EN__"/"__OPTOUT_ES__"
    (outreach_copy._unsub) and `__IDENT_EN__`/__IDENT_ES__ (disclaimer.identity). bake_mail_js()
    fills them with the same calls foreclosure_leads.py makes for the board.

    Why extracted and not copied: this is the email a homeowner gets from the Morning Worker and
    from the nightly sender. Call Mode lets an operator paste an address off whitepages.com and
    send that same first touch from the card; a copy here would be the fourth copy of these words
    to drift (08-22, 08-28, 08-29). Presence is asserted by name, same lesson as the other three
    extractors, and every name the block calls must resolve.
    """
    m = re.search(r"^var SUBJECT_STYLE = '[a-z]+';", tracker_src, re.M)
    if not m:
        raise CallModeError('call_mode: `var SUBJECT_STYLE = ...;` not found in tracker_template.html; '
                            '_subjLine reads it, so the email block cannot ship without it')
    block = _region(tracker_src, _MAIL_START, _MAIL_END, 'mailBodies')
    for need in ('function _safeAddr', 'function _safeStreet', 'function _subjLine', 'function _alexFill',
                 'function _mailSig', 'function _mailPick', 'function _mailBodies',
                 'var _ALEXMAIL_EN = "__ALEXMAIL_EN__";',
                 'var _OPTOUT_EN = "__OPTOUT_EN__", _OPTOUT_ES = "__OPTOUT_ES__";',
                 '`__IDENT_EN__`', '__IDENT_ES__',
                 'bodyEarlyEN', 'bodyEarlyES', 'bodyColdEN', 'bodyES', 'bodyFollowEN', 'bodyFollowES',
                 'bodyFinalEN', 'bodyFinalES', 'return {introEN:introEN'):
        if need not in block:
            raise CallModeError(
                'call_mode: the extracted email block is missing %r. The phone composes a homeowner '
                'email from this block; shipping it incomplete would put a different email in front '
                'of the homeowner than the one the board sends.' % need)
    out = m.group(0) + '\n' + block
    unresolved = [n for n in free_identifiers(out, _PAGE_PROVIDES)]
    if unresolved:
        raise CallModeError(
            'call_mode: the extracted email block calls %d name(s) the phone page does not define: %s'
            % (len(unresolved), ', '.join(unresolved)))
    return out


def bake_mail_js(block, where='call mode'):
    """Fill the block's build-time slots with the SAME calls the board bake makes
    (foreclosure_leads._bake_alex_email, disclaimer.identity through _esc_js).

    Returns '' when the identity sentence cannot be baked: the page then hides the paste-an-email
    box (MAIL_OK false) rather than ship a body with a literal placeholder where the disclosure
    goes. A failed cold-body bake is not fatal: _bake_alex_email already degrades to the
    2026-08-29 body, which is itself compliant, and says so on the console."""
    if not block:
        return ''
    try:
        import foreclosure_leads as _FL
        out = _FL._bake_alex_email(block, where)
        out = out.replace('__IDENT_EN__', _FL._esc_js(_D.identity('en', as_html=False)))
        out = out.replace('__IDENT_ES__', _FL._esc_js(_D.identity('es', as_html=False)))
    except Exception as _e:
        print('!! %s: email block bake FAILED (%s) -- the page ships without the paste-an-email box.'
              % (where, _e))
        return ''
    if '__IDENT_EN__' in out or '__IDENT_ES__' in out:
        print('!! %s: identity sentence did not bake -- the page ships without the paste-an-email box.' % where)
        return ''
    return out


def _mail_llc_json():
    """entity.display_llc(): the company name AS IT MAY LEGALLY BE SHOWN, or '' (the board's
    SENDER_DEFAULTS.llc is baked the same way). Never a raw entity claim."""
    try:
        import entity as _entity
        return json.dumps(str(_entity.display_llc()[0] or ''))
    except Exception:
        return json.dumps('')


def build_html(rows, total, enc_payload, built, sig, board_sig, sync_js='', textperson=None,
               seat=None, funnel_js='', text_js='', histcov='null', mail_js='', lookupn=0, subdir=''):
    """The page. Deliberately one file, no framework, no external fetch."""
    # Every placeholder must occur EXACTLY once. str.replace substitutes ALL occurrences — a
    # placeholder token mentioned in a comment gets the full replacement value injected into the
    # middle of that comment (this happened: an 18KB sync block landed inside a /* */ about itself,
    # and the comment's closing */ turned the block's tail into live, unbalanced code).
    # __SIG__ is 2 BY DESIGN: the byte-42 head marker freshCheck range-reads, plus the JS var.
    # Both must receive the same value, so replace-all is correct there — the guard just pins the
    # exact expected count so a third copy (e.g. in a comment) still fails the build.
    for _ph, _want in (('__SYNCJS__', 1), ('__FUNNELJS__', 1), ('__TEXTTPLJS__', 1),
                       ('__SCRIPT__', 1), ('__OUTCOMES__', 1), ('__PAYLOAD__', 1),
                       ('__BUILT__', 1), ('__SIG__', 2), ('__BSIG__', 1), ('__SHOWN__', 1), ('__LOOKUPN__', 1),
                       ('__BOOKURL__', 1), ('__DFNAV__', 1), ('__DFNAVCSS__', 1),
                       ('__TOTAL__', 1), ('__VMEN__', 1), ('__VMES__', 1), ('__TEXTPERSON__', 1),
                       ('__TEXTHOLD__', 1), ('__HISTCOV__', 1), ('__CWJS__', 1), ('__CWTIMERJS__', 1),
                       ('__BSIGNER__', 1), ('__SEAT__', 1), ('__REFRESHSTATUS__', 1),
                       ('__MAILJS__', 1), ('__MAILLLC__', 1), ('__RELDIAL__', 1)):
        _n_ph = _PAGE.count(_ph)
        if _n_ph != _want:
            raise CallModeError('call_mode: placeholder %s occurs %d times in _PAGE (expected %d — '
                                'str.replace hits every copy, including ones in comments)'
                                % (_ph, _n_ph, _want))
    oc = json.dumps([{'k': k, 't': t, 'h': h, 's': s} for k, t, h, s in CALL_OUTCOMES])
    script = {
        'op': {'en': PHONE_OPENER_EN, 'es': PHONE_OPENER_ES,
               'aen': PHONE_OPENER_ANON_EN, 'aes': PHONE_OPENER_ANON_ES,
               'wen': PHONE_OPENER_WARM_EN, 'wes': PHONE_OPENER_WARM_ES},
        'q': [{'k': _k, 'w': _w, 'en': _q_en, 'es': _q_es}
              for (_k, _w), _q_en, _q_es in zip(NEPQ_K, NEPQ_Q_EN, NEPQ_Q_ES)],
        'cioc': [{'k': k, 'w': w, 's': sx} for k, w, sx in CIOC],
        'f15': FIFTEEN_SEC,
        'mars': MARS_BLOCK,
        'mars_es': MARS_BLOCK_ES,
        'never': NEVER_SAY,
        # NEPQ Black Book additions (2026-09-13). Homeowner lane only — the balloon dict has none of
        # these, so renderSheet's `if(SCRIPT.frame)` guards leave the investor call exactly as it was.
        'frame': {'en': STATUS_FRAME_EN, 'es': STATUS_FRAME_ES},
        'probe': {'en': PROBE_EN, 'es': PROBE_ES},
        'bridge': {'en': BRIDGE_EN, 'es': BRIDGE_ES},
        'busy': {'en': BUSY_EN, 'es': BUSY_ES},
        'vmtone': {'en': VM_TONE_EN, 'es': VM_TONE_ES},   # delivery cue under the voicemail
        'vmsale': VM_SALE,                                 # {vmsale}/{vmsale_es} in VMEN/VMES (fillScript)
        'tone': [{'k': k, 'v': v} for k, v in TONALITY],  # collapsed tonality reference at top of sheet
        'flow': FLOW,                                      # guided call flow (renderGuided) — homeowner only
        # load_objections() + the hard-coded 'Not interested' card, so a vault-less/stale-vault runner
        # can never drop it (see objection_cards / NOT_INTERESTED_CARD).
        'obj': objection_cards(),
        # BALLOON / REFI LANE — the investor script (vault: Refi Lane note, 2026-08-30). Read by
        # renderSheet for st:'BAL' rows only; same keys as the homeowner script so the page has ONE
        # renderer. `rec` copied from the main script: all-party consent applies to an investor too.
        'bal': dict(BALLOON_SCRIPT, rec=(_QREC_LINE if _call_recording() else None)),
        # Rendered in red under the opener ONLY when sender.json carries "record_calls": true.
        # Florida is ALL-PARTY consent (FS 934.03, a felony statute) -- if calls are recorded, the
        # consent ask is not optional and it has to be ON the screen he reads from, not in a doc.
        'rec': (_QREC_LINE if _call_recording() else None),
    }
    import dealflow_nav as _nav
    _depth = 2 if subdir else 1
    _nav_html = _nav.strip('carlos' if subdir else 'call', _depth)
    return _PAGE.replace('__SYNCJS__', sync_js) \
                .replace('__DFNAV__', json.dumps(_nav_html)) \
                .replace('__DFNAVCSS__', _nav.CSS_DARK) \
                .replace('__FUNNELJS__', funnel_js) \
                .replace('__TEXTTPLJS__', text_js) \
                .replace('__MAILJS__', mail_js) \
                .replace('__MAILLLC__', _mail_llc_json()) \
                .replace('__SCRIPT__', json.dumps(script, ensure_ascii=False)) \
                .replace('__OUTCOMES__', oc)                 .replace('__BOOKURL__', BOOKING_URL) \
                .replace('__PAYLOAD__', json.dumps(enc_payload)) \
                .replace('__BUILT__', built) \
                .replace('__SIG__', sig) \
                .replace('__BSIG__', str(board_sig or '').translate(_SIG_LETTERS)) \
                .replace('__SHOWN__', str(len(rows))) \
                .replace('__LOOKUPN__', str(int(lookupn or 0))) \
                .replace('__TOTAL__', str(total)) \
                .replace('__VMEN__', json.dumps(VOICEMAIL_EN)) \
                .replace('__VMES__', json.dumps(VOICEMAIL_ES)) \
                .replace('__BSIGNER__', '""') \
                .replace('__SEAT__', json.dumps({'n': seat[0], 'i': seat[1], 'w': str(seat[2] or '')[:18]}
                                                if seat else None)) \
                .replace('__TEXTPERSON__', _tp_json(textperson)) \
                .replace('__TEXTHOLD__', _text_hold_json()) \
                .replace('__RELDIAL__', 'true' if _relative_dial_on() else 'false') \
                .replace('__HISTCOV__', histcov) \
                .replace('__CWJS__', _read_module('call_workflow.js')) \
                .replace('__CWTIMERJS__', _read_module('call_workflow_timer.js')) \
                .replace('__REFRESHSTATUS__', _refresh_status_html())


# A REAL person hash: 'P' + 10 hex chars (foreclosure_leads._person_keys). Everything else that can
# appear as a pkey is the singleton fallback 'C' + <case number>.
_PKEY_HASH_RE = re.compile(r'^P[0-9a-f]{10}$')


def _tp_json(tp):
    """_tp_slim as a JS literal, every digit in a 'P'+10-hex key written as a \\u escape (the same
    string once parsed). A key whose 10 hex chars are all digits (about 1 in 110) is otherwise a
    10-digit run outside the payload: the scan refuses it on EVERY build, not 1 in 120, so one texted
    person would keep both Call Mode pages down until the ledger changed."""
    return re.sub(r'"P[0-9a-f]{10}"',
                  lambda m: re.sub(r'\d', lambda d: '\\u%04x' % ord(d.group()), m.group()),
                  json.dumps(_tp_slim(tp)))


def _tp_slim(tp):
    """PERSON-key -> send count, and nothing else.

    The board's ledger row carries {n, opens, last}; the phone only ever asks one question — has this
    human already had their three messages? Shipping `opens` and `last` would add bytes and answer
    nothing.

    🔒 HASHED KEYS ONLY. This table is baked as a PLAIN JS var, OUTSIDE the encrypted payload, and
    the repo is public. The docstring here used to claim "keys are already hashed pkeys" — untrue:
    singletons fall back to 'C' + <case number>, so the first ledger row for one of them would have
    published a real foreclosure case number bound to "texted N times" in cleartext. Outreach
    intelligence, on a public page. (No live leak occurred — the ledger is empty today — this closes
    the hole before the first row exists.)

    What the filter costs, stated honestly: a SINGLETON's ledger count no longer reaches a fresh
    device through this table. Bounded loss — any person spanning >1 case always carries a P-hash
    (that is what _person_keys assigns hashes FOR), so the dangerous case — six texts to one human
    across two properties — is fully covered. Singleton counts still travel in the touches that ride
    the encrypted team sync, which actually merges now.

    Ships ONLY people who have actually been texted. An absent key means zero, which is the same
    answer a zero would give at a fraction of the size.
    """
    out = {}
    for k, v in (tp or {}).items():
        n = (v or {}).get('n') or 0
        if n and _PKEY_HASH_RE.match(str(k)):
            out[k] = n
    return out


def phone_index(slim, hold=None):
    """EVERY lead that has a phone -> the minimum needed to answer "who just texted me?".

    WHY THIS IS NOT JUST THE DIALABLE 400 (2026-08-19): a lead texted 305-555-0100 and there was no
    way to identify her. Measured on the live payload, only 1,202 of the 3,638 numbers we hold sit on
    the call page — so 67% of possible texters were unresolvable no matter how long he scrolled. The
    morning worker emails and texts far more people than the 400 it will dial, and any of them can
    reply. She turned out to be a lead we had emailed three times.

    Shape is deliberately two tables, not a fat map: several numbers share one lead, so
      t: [[owner, street, case, days, equity, folio, countyCode, holdReason, otherCases], ...]
         (each lead once; otherCases = the same person's other cases, or None)
      d: {"3055550100": <index into t>, ...}
      h: {"3055550100": <reason>, ...}   (only numbers held while their `t` row is not; see below)
    Naive one-record-per-number was 253KB; this is materially smaller and the page has to open on a
    phone at a door. Rides INSIDE the encrypted payload — these are phone numbers and the repo is
    public.

    HOLD VERDICT RIDES WITH THE ROW (2026-10-03). The index is FULL on purpose (identification),
    but it used to carry no hold verdict, so a case call_rows dropped for a bankruptcy stay, a
    federal hold, never-contact or a ledger opt-out still got Call back / Text links on the lookup
    screen: the lead is not in ROWS, so hardSuppressed() saw only the notes store. `hold(d)` ->
    reason string ('' = none); a hold that raises is treated as held (fail closed). The lookup
    still IDENTIFIES the caller; it just renders DO NOT CONTACT instead of tel:/sms: links.
    A NUMBER IS HELD IF ANY LEAD CARRYING IT IS HELD. `d` is first-lead-wins, so a number shared by
    a callable case and a stayed one, or a case listed twice with different flags, could resolve to
    the callable row. Every record is checked; a held case's row takes the hold, and a held number
    whose row is not held is listed in `h` (normally a handful, so the payload stays small).
    """
    def _num(v):                       # _n() is a closure inside call_rows, not module scope
        try:
            return float(str(v).replace(',', '').replace('$', ''))
        except Exception:
            return 0.0
    seen, table, digits, num_hold, case_hold = {}, [], {}, {}, {}
    # A number DNC-flagged on ANY lead never enters `d` (2026-10-08): phdnc is per record, so the
    # clean copy of a number another lead flags used to be indexed and linked.
    _dnc_any = dnc_numbers(slim)
    # The same person's OTHER cases ride with the row, so the lookup's hardSuppressed() walks them
    # the way it does for a queue row (r.pcs): a hard no or opt-out logged on the phone against a
    # sibling case after the build closes this one too. Real 'P' person keys only.
    _groups = {}
    for d in slim:
        k, c = d.get('pkey'), (d.get('case') or '').strip()
        if c and k and _PKEY_HASH_RE.match(str(k)) and c not in _groups.setdefault(k, []):
            _groups[k].append(c)
    for d in slim:
        case = (d.get('case') or '').strip()
        # 🔴 DNC NUMBERS MUST NOT BE SERIALIZED. This module's own docstring states the invariant:
        # "DNC numbers are never serialized... A number that is not in the payload cannot be
        # rendered, cannot be tel:-linked." call_rows() honours it; this index did not — it walked
        # `phones` with no `phdnc` read at all, so all 1,142 DNC-flagged numbers shipped, and
        # screenLookup paints "Call back" and "Text" anchors on whatever it resolves. Withholding
        # on the dial list while tel:-linking the same number on the lookup screen is not a
        # partial control, it is no control. Same zip-and-filter discipline as call_rows: pair
        # each number with its flag BEFORE filtering, so a short/missing phdnc can never shift the
        # flags onto the wrong numbers. Identification still works — a DNC lead keeps its row in
        # `t` via any non-DNC number; only the DNC digits are absent from `d`.
        _ph_raw = list(d.get('phones') or [])
        _dnc_raw = list(d.get('phdnc') or [])
        phones, _all = [], []
        for _i, _p in enumerate(_ph_raw):
            _pd = re.sub(r'\D', '', str(_p))[-10:]
            if len(_pd) != 10:
                continue
            _all.append(_pd)
            if not (_i < len(_dnc_raw) and _dnc_raw[_i]) and _pd not in _dnc_any:
                phones.append(_pd)
        if not case:
            continue
        # The hold is read BEFORE the no-usable-phone skip, and from every number the record
        # carries (DNC ones included): a held copy of a case whose own numbers are all DNC, or a
        # held lead whose copy of a shared number is DNC-flagged, still holds that case and that
        # number. Only numbers already in `d` can reach `h`, so no DNC number is serialized here.
        try:
            _hold = (hold(d) or '') if hold else ''
        except Exception:
            _hold = 'hold could not be checked'
        _hold = str(_hold)[:60]
        if _hold:
            case_hold.setdefault(case, _hold)
            for p in _all:
                num_hold.setdefault(p, _hold)
        if not phones:
            continue
        if case not in seen:
            val = _num(d.get('value'))
            judg = _num(d.get('judg'))
            seen[case] = len(table)
            table.append([
                (d.get('oname') or d.get('owners') or '')[:30],
                (d.get('addr') or '').split(',')[0][:32],
                case,
                d.get('days') if isinstance(d.get('days'), (int, float)) else None,
                int(val - judg) if (val and judg) else None,
                re.sub(r'[^0-9A-Za-z]', '', str(d.get('folio') or '')).upper()[:26] or None,
                (str(d.get('county') or 'MIAMI-DADE').strip().upper()[:2]),
                None,                                    # hold reason: set after the loop
                ([x for x in _groups.get(d.get('pkey'), []) if x != case] or None),
            ])
        for p in phones:
            digits.setdefault(p, seen[case])       # first lead wins; a number is one person
    for _c, _row in seen.items():                  # any held copy of a case holds its row
        if _c in case_hold:
            table[_row][7] = case_hold[_c]
    held_nums = {p: why for p, why in num_hold.items()
                 if p in digits and not table[digits[p]][7]}
    out = {'t': table, 'd': digits}
    if held_nums:
        out['h'] = held_nums
    return out


# ---- BALLOON / REFI LANE SCRIPT ------------------------------------------------------------------
# Source: vault "Refi Lane — investor email + text (hard money to DSCR)", 2026-08-30, Jesse's 8/29
# structure. B2B, unregulated pitch: an investor paying 12% is making a business decision about a
# rate. Fifteen minutes on purpose, not five — "an investor discussing a $400k refinance expects a
# real conversation; five minutes reads as unserious." Tokens: {first} {sender} {st1} {phone} and
# {gap} (fillScript — THEIR monthly 12%-vs-7% gap off the recorded note, never the example figure).
BALLOON_SCRIPT = {
    'op': {
        'en': "Hi{first}, this is {sender} with Biscayne Solutions Group. I'm calling about the hard-money note on {st1}. Quick question: are you planning to extend it with the same lender, or refinance it?",
        'es': "Hola{first}, le habla {sender} de Biscayne Solutions Group. Le llamo por el préstamo privado sobre {st1}. Pregunta rápida: ¿piensa extenderlo con el mismo prestamista, o refinanciarlo?",
        'aen': "Hi, this is {sender} with Biscayne Solutions Group. I'm trying to reach whoever handles the financing on {st1}. Who would that be?",
        'aes': "Hola, le habla {sender} de Biscayne Solutions Group. Busco a la persona que maneja el financiamiento de {st1}. ¿Quién sería?",
        'wen': "Hi{first}, {sender} again from Biscayne Solutions Group. Did you get a minute to look at the note on {st1}?",
        'wes': "Hola{first}, {sender} otra vez de Biscayne Solutions Group. ¿Tuvo un momento para ver lo del préstamo sobre {st1}?",
    },
    'q': [
        {'k': 'THE RATE', 'w': 'Get the number out of their mouth. Twelve is the usual answer.',
         'en': "What are you paying on it right now, roughly?", 'es': "¿Más o menos qué tasa está pagando ahora?"},
        {'k': 'THE WALL', 'w': 'The maturity is the clock. Our 24-month date is a proxy; theirs is real.',
         'en': "And when does it come due?", 'es': "¿Y cuándo vence?"},
        {'k': 'THE PLAN', 'w': 'Extension at the same rate is the default. Name it so they hear it.',
         'en': "Were you just going to extend with them at the same rate?", 'es': "¿Iba a extenderlo con ellos a la misma tasa?"},
        {'k': 'THE MATH', 'w': 'Say THEIR number, from the card. Not the $400k example.',
         'en': "On that balance the gap between twelve and seven is about {gap} a month. That's what the extension costs you.",
         'es': "Con ese saldo, la diferencia entre doce y siete es como {gap} al mes. Eso es lo que le cuesta la extensión."},
        {'k': 'THE ASK', 'w': 'Fifteen minutes. Not five. An investor at $400k expects a real conversation.',
         'en': "Give me fifteen minutes to price it. If I can't beat what you've got, I'll tell you in the first five and you've lost nothing.",
         'es': "Deme quince minutos para cotizarlo. Si no puedo mejorar lo que tiene, se lo digo en los primeros cinco y no perdió nada."},
    ],
    'cioc': [
        ('DSCR', 'The product. Rent qualifies the loan, not their W-2.',
         "DSCR loans, six to eight percent, seventy to eighty LTV. No tax returns, no personal income docs. The property's rent qualifies it. About two weeks to close."),
        ('HARD EQUITY', 'When speed beats price.',
         "If you need it faster than that, hard equity at sixty to seventy LTV funds in five to ten business days. Three to five points, ten to twelve percent, but it closes."),
        ('WORST CASE', 'The close. Take the risk off the table.',
         "Worst case I confirm you already have the best deal available, and you extend with confidence. That's fair, right?"),
    ],
    'f15': "{sender}, Biscayne Solutions Group. You're paying twelve on {st1}; I can likely get you seven. Fifteen minutes to price it, no commitment. {phone}.",
    'mars': "B2B, unregulated pitch: a business talking to a business about a rate. No rescue framing, no homeowner disclaimers — but every number you quote is a program RANGE from the sheet, never a promise on THEIR file until it is priced.",
    'never': [
        'Never quote a rate as a promise. "Six to eight" is a program range; their number comes after pricing.',
        'Never state the maturity date as fact. Ours is origin + 24 months. Ask theirs.',
        'Never pitch the LLC. Pitch the human on the card; if that is not the decision-maker, get the name.',
        'Never run the foreclosure script. There is no sale, no plaintiff, no equity rescue here.',
    ],
    'obj': [
        {'t': "I'll just extend", 'w': 'The default. Price the cost of the default.',
         's': "Sure, and most people do. It costs about {gap} a month more than it has to. Let me at least put a number next to it before you sign the extension."},
        {'t': 'Rate is fine', 'w': 'Nobody thinks 12 is fine. They think the hassle is not worth it.',
         's': "Fair. Then this is a fifteen-minute call that ends with you knowing you have the best deal. That's worth fifteen minutes."},
        {'t': 'Send me something', 'w': 'Brush-off. Trade it for a time.',
         's': "Happy to. It'll be more useful once I know your balance and maturity. What's a good time tomorrow for ten minutes?"},
        {'t': 'Who are you', 'w': 'Identity, straight.',
         's': "{sender}, Biscayne Solutions Group, Miami. We place DSCR and hard-equity loans on investment property. Your note on {st1} is public record; that's how I found you."},
    ],
    # Voicemail for the investor lane. The homeowner one (VOICEMAIL_EN, a court-sale message)
    # is a homeowner message and reads absurd left for an LLC manager about a rate.
    'vm': {
        'en': "Hi{first}, this is {sender} with Biscayne Solutions Group, about the hard-money note on {st1}. If you're paying twelve on it, I can likely get you seven. Fifteen minutes to price it, no commitment, and if I can't beat it I'll say so. {phone}. Thanks.",
        'es': "Hola{first}, le habla {sender} de Biscayne Solutions Group, por el préstamo privado sobre {st1}. Si está pagando doce, probablemente le consigo siete. Quince minutos para cotizarlo, sin compromiso, y si no lo mejoro se lo digo. {phone}. Gracias.",
    },
    'rec': None,
}


# WHO IS ON THE PHONES, and therefore how the list is cut. (n, i, label) per seat; the label is
# also the URL segment, so seat 0 = docs/call/ and 'Carlos' = docs/call/carlos/.
# SEAT 0 MUST STAY FIRST AND MUST STAY subdir '' — that is the URL already bookmarked on
# Alejandro's phone and linked from the board's Call Mode button.
# To go back to one undivided list, set this to [None] — seat=None builds the whole list.
# Every n here must match, and every i must be distinct, or leads land on two phones or on none.
CALL_SEATS = [(2, 0, 'Alejandro'), (2, 1, 'Carlos')]


def dedupe_calendar_rows(rows, key='c', days='d', date='x'):
    """One row per case. Returns (rows, collapsed, sooner).

    THE DATA: the county calendars list a single case on MORE THAN ONE auction date, each as its
    own calendar line with its own AITEM/AID. Measured on the 2026-09-06 twin: 5 such cases. Where
    both copies are enriched enough to compare, the FOLIO matches — so this is one parcel
    calendared twice (a reset/rescheduled sale), not a case foreclosing on two properties. It is
    visible in the raw Miami-Dade scrape too: 2024-017395-CA-01 as AID 1512352 (09/08) and AID
    1512353 (09/28).

    WHY IT MATTERS ON EVERY SURFACE, not just the phone:
      * Call Mode served the same human twice, on two cards showing two different sale dates.
      * The board's worker lanes put ONE case in TWO lanes at once — _lanetest's mutual-exclusivity
        check fails on CACE-25-012839 (urgent via 09/17, active via 10/06) — so the Morning Worker
        can email the same owner from two lanes, and the FTSA/TCPA touch ladder counts per HUMAN.

    KEEP THE FULLEST ROW. The second posting is usually the county's newer one and is not enriched
    yet: no address, no folio. Keeping it would put a card with no property on the phone and a
    blank row on the board. Completeness is the count of populated fields.

    NEVER SILENTLY DROP A SOONER SALE. Completeness and earliest-date agree on all five real cases,
    but they need not in general, and telling a homeowner the sale is 39 days out when it is 17 is
    the one error on these calls that cannot be walked back. When a dropped copy is calendared
    EARLIER than the one kept, the kept row carries that date in `dupd` (and `dupn` counts what was
    collapsed) so the surface can say the sale may be sooner and to verify it with the clerk.
    """
    def _full(r):
        return sum(1 for v in r.values() if v not in (None, '', [], {}))

    def _unconfirmed(r):
        return bool(r.get('mailTrace')) and (not str(r.get('addr') or '').strip()
                                             or r.get('addrConf') == 'medium')

    def _d(r):
        v = r.get(days)
        return v if isinstance(v, (int, float)) else 9999

    groups, order = {}, []
    for r in rows:
        k = r.get(key)
        if not k:
            order.append([r])                      # caseless: never merged into anything
            continue
        if k not in groups:
            groups[k] = []
            order.append(groups[k])
        groups[k].append(r)
    out, collapsed, sooner = [], 0, 0
    for grp in order:
        if len(grp) == 1:
            out.append(grp[0])
            continue
        # An LP row whose phones came from the owner's MAILING address (lp_leads mailTrace, no
        # confirmed property) is held on every path. Its extra phone fields must not let it beat
        # the auction row for the same case, which has a real address and sale date.
        # A CALENDARED row beats an undated one (a lis pendens copy of the same case): the sale date
        # is the one fact that must survive, and LP rows now carry the lien-chain fields too, so
        # completeness alone could pick the copy with no date (2026-10-17, loan_balance merge).
        best = max(grp, key=lambda r: (not _unconfirmed(r), _d(r) < 9999, _full(r), -_d(r)))
        others = [r for r in grp if r is not best]
        collapsed += len(others)
        best['dupn'] = len(others)
        early = [r for r in others if _d(r) < _d(best)]
        if early:
            best['dupd'] = min(early, key=_d).get(date) or ''
            sooner += 1
        out.append(best)
    return out, collapsed, sooner


def seat_rows(rows, n, i):
    """BUILD-TIME seat partition (2026-09-09). Rows whose stable bucket lands on seat i of n.

    Before this the split lived on the phone (fcSeat, three prompt() boxes) and depended on both
    callers typing matching numbers — nothing stopped two phones both choosing seat 1, and "show
    all" silently reverted on reload. Splitting HERE means each page's encrypted payload holds only
    its half: there is no setting to get wrong and no escape hatch to leak the other half.
    An unstamped row (no 'sb') goes to seat 0 so a lead is never absent from EVERY page — the same
    rule the page's _seatMine keeps. call_rows skips caseless rows, so in practice this is a guard.
    """
    return [r for r in rows if (r.get('sb', 0) % n) == i]


_SIG_LETTERS = str.maketrans('0123456789', 'ghijklmnop')


def _page_sig(payload):
    """Build signature: 12 hex chars of the payload hash with the digits mapped to g-p.

    It is baked twice outside the ciphertext (__SIG__), and the plaintext scan below refuses any
    10-digit run. Plain hex is all digits in that window about 1 build in 120 (encryption is random),
    which skipped Carlos's page on 11-20 and twice on 11-29 with "2 plaintext 10-digit number(s)".
    Letters only can never trip the scan; freshCheck reads it with /SIG="([A-Za-z0-9]+)"/.
    __BSIG__ (the board's _cov['sig'], same 12-hex shape, baked once) gets the same digit mapping in
    build_html; nothing reads BSIG back, so no comparison has to map the other side."""
    import hashlib
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode('utf-8')).hexdigest()[:12] \
        .translate(_SIG_LETTERS)


def make_callmode(slim, codes, encrypt, built, board_sig, optouts=None, deads=None, guard=None,
                  textperson=None, seat=None, subdir='', rows=None, audit=None, lookup=None,
                  ledger=None):
    """Write docs/call/<subdir>/index.html. `encrypt` is foreclosure_leads._encrypt_multi and
    `guard` is its _js_guard — both INJECTED rather than re-implemented, so the crypto and the
    parse check can never drift from the board's.

    seat   : None (whole list, legacy) or (n, i, label) — e.g. (2, 1, 'Carlos') bakes seat 2 of 2.
    subdir : '' -> docs/call/, 'carlos' -> docs/call/carlos/.
    rows   : optional (rows, total) from ONE shared call_rows() call, so two seat pages and the
             call sheet are cut from the identical list and can never disagree on a gate.
    lookup : the `lookup` list that same call_rows() call filled. Absent with `rows`, nothing is
             marked for lookup; absent with rows=None, it is computed here.

    The guard runs BEFORE the write. A page whose script fails to parse still loads — it just loads
    with every button dead, which is the precise fail-silent shape this whole effort exists to
    remove. Better to ship no Call Mode than a Call Mode that looks fine and logs nothing.
    """
    subdir = re.sub(r'[^a-z0-9-]', '', str(subdir or '').lower())
    outdir = os.path.join(HERE, 'docs', 'call', subdir) if subdir else os.path.join(HERE, 'docs', 'call')
    os.makedirs(outdir, exist_ok=True)
    dest = os.path.join(outdir, 'index.html')
    _where = 'docs/call/' + (subdir + '/' if subdir else '')
    if not codes:
        # No codes means no encryption. Call Mode has no meaningful degraded form: it exists to put
        # dialable numbers on a phone. Ship a stub rather than plaintext PII, and do NOT leave last
        # week's encrypted copy live against a codeless build.
        open(dest, 'w', encoding='utf-8').write(
            '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,'
            'initial-scale=1"><title>Call Mode</title><body style="font:16px system-ui;padding:24px">'
            '<h2>Call Mode needs site.codes</h2><p>The build ran without access codes, so this page '
            'cannot be encrypted and will not ship phone numbers. Rebuild with site.codes present.</p>')
        # SAY IT OUT LOUD. Replacing a working encrypted page with a stub is deliberate (see above),
        # but returning 0 made the caller's `if _cm_rows:` false, so the build log printed NOTHING —
        # the phone page silently became a dead-end and the only signal was discovering it mid-call.
        print('call mode: NO site.codes — %s replaced with a stub. The phone page is DOWN '
              'until a build runs with access codes present.' % _where)
        return 0, 0
    if rows is None:
        lookup = [] if lookup is None else lookup
        rows, total = call_rows(slim, optouts, deads, lookup=lookup)
        # Rows built here were never stamped, so the audit used for HISTCOV must stamp them too.
        if audit is None:
            audit = ledger_audit(slim=slim)
        stamp_unknown(rows, audit)
    else:
        rows, total = rows
        # Rows handed in were stamped by the caller with ITS audit. Without that audit, do not
        # credit recipient matches this page cannot see on its rows: stay strict (old behaviour).
        if audit is None:
            audit = ledger_audit()
    _shipped_all = len(rows)         # crew-wide shipped count, BEFORE the seat split
    _crew_sb = {r.get('pk'): r.get('sb') for r in rows if r.get('pk') and isinstance(r.get('sb'), int)}
    if seat:
        _sn, _si, _sw = seat
        if not (_sn > 1 and 0 <= _si < _sn):
            raise CallModeError('call_mode: bad seat %r (want n>1, 0<=i<n)' % (seat,))
        rows = seat_rows(rows, _sn, _si)
    # ---- COVERAGE IS CUT AGAINST *THIS PAGE'S* DIAL LIST (2026-09-21) -------------------------
    # This was cut against the CREW-WIDE list, one line ABOVE the seat split, on the argument that
    # the nine board lane counts describe the business and halving them per phone would make two
    # callers read two different books. The argument is right; the code did the opposite of it.
    #
    # A seat page shipped `rows` (its own half) plus coverage for everything outside the CREW dial
    # list — so the OTHER seat's rows were in NEITHER list and were absent from the page entirely.
    # Every board lane on Alejandro's handset read short by the size of Carlos's queue, and the
    # leads that went missing were the most callable in the book: they had passed every gate and
    # made the cap, which is exactly why coverage skipped them. The guard below did not catch it
    # because it checked the CREW union rather than what this page actually ships.
    #
    # Scaling the cap with the crew (1863e22) doubled the hole rather than closing it: the crew
    # window went 400 -> 800, so ~400 leads now fall off each page instead of ~200.
    #
    # Cut against this page's own list and each page carries the WHOLE book: its own rows dialable,
    # every other lead as a countable, un-dialable coverage row. Both phones then total the same
    # 2,394 — which is what the crew-wide cut was trying to achieve and did not.
    _dial_all = list(rows)
    # total stays the CREW-WIDE qualifying count on purpose: "N qualifying" describes the funnel,
    # not this phone. SHOWN (len(rows)) is what this seat actually carries.
    # phone_index stays FULL on both seats: "Who texted me?" must resolve a number from either half.
    #
    # COVERAGE ROWS ride the SAME payload. They are the rest of the book — every lead THIS page's
    # dial queue does not carry (no traced number, auction past the sale-date window, over the cap, or
    # on the other caller's phone) as a countable, sortable, un-dialable row, so the nine board lane
    # counts on a handset describe the whole business. See coverage_rows for what is deliberately
    # absent from them, and the cut note above for why it is this page's list and not the crew's.
    _cov, _cov_sup = coverage_rows(slim, [r.get('c') for r in _dial_all], optouts, deads)
    _n_lk = mark_lookup(_cov, lookup, _crew_sb)
    # The lookup list can open the email composer, whose stage reads `ln` (confirmed server sends).
    # Without it a lead cadence already mailed three times would offer a fresh first touch.
    _lk_rows = [r for r in _cov if r.get('lk')]
    if ledger:
        stamp_ledger(_lk_rows, *ledger)
    if audit:
        stamp_unknown(_lk_rows, audit)
    # this page's own "Find a number" count, plaintext on the page (a count, no lead), so how many
    # no-phone leads each phone carries is readable without the access code
    _lk_mine = sum(1 for r in _cov if r.get('lk') and (not seat or (r.get('sb', 0) % seat[0]) == seat[1]))
    # EVERY LEAD, OR SAY WHICH ONES ARE MISSING. The whole promise of the board lanes on the phone
    # is that they count the same book the board counts; a lead that falls out of BOTH the dial
    # queue and the coverage set makes a lane read low, and a lane reading low is indistinguishable
    # from a lane that is genuinely short. That is the silent-cap failure this file already carries
    # three comments about, so it is a build failure here rather than a surprise on a handset.
    _all_cases = {(d.get('case') or '').strip() for d in slim if (d.get('case') or '').strip()}
    _shipped = {r.get('c') for r in _dial_all} | {r.get('c') for r in _cov}
    _lost = sorted(_all_cases - _shipped)
    if _lost:
        raise CallModeError(
            'call_mode: %d lead(s) are in neither the dial queue nor the coverage set, so the board '
            'lanes on the phone would under-count the book: %s%s\n'
            '  A new gate in call_rows drops leads; coverage_rows has to pick them up.'
            % (len(_lost), ', '.join(_lost[:8]), ' ...' if len(_lost) > 8 else ''))
    # "Bankruptcy check" list RETIRED 2026-12-06 (Alejandro: "bankruptcy list should be removed, I mark
    # bankruptcy manually"). The page ships no `bk` rows, so the button never shows. Manual marking stays
    # the call log's "Already filed bankruptcy" outcome. bk_review_rows() and the nightly
    # bk_review --from-notes merge stay so taps already made still apply.
    _bk = []
    _plain = json.dumps({'r': rows, 'b': _cov, 'x': phone_index(slim, lookup_hold_fn(slim, optouts, deads)),
                         's': _sealed_identity(), 'n': sorted(dnc_numbers(slim)), 'bk': _bk})
    # SAY THE PAYLOAD SIZE OUT LOUD, every build. This page exists to open on cell data at a door
    # (~100 KB was the founding budget) and coverage roughly doubles it. A number in the log is what
    # makes the next person's addition to these rows a decision rather than an accident.
    if _n_lk:
        print('call mode: %d lead(s) pass every gate but have no number yet: on the page under '
              '"Find a number" (Whitepages lookup, type the number to call)' % _n_lk)
    print('call mode: %d dialable row(s) + %d coverage row(s) = %d leads on the phone, %.0f KB '
          'before encryption (board lanes now count the whole book, not just the dial queue)%s'
          % (len(rows), len(_cov), len(rows) + len(_cov), len(_plain) / 1024.0,
             ('; %d coverage row(s) carry a ledger opt-out and ship with no number at all'
              % _cov_sup) if _cov_sup else ''))
    payload = encrypt(_plain, codes)
    sig = _page_sig(payload)
    _assert_page_provides(_PAGE)
    # Read the board template ONCE and hand the same text to both consumers. The outcome-vocabulary
    # guard runs BEFORE the extraction so a divergence is reported as a divergence, rather than
    # surfacing later as a confusing failure somewhere downstream of it.
    _tracker_src = open(os.path.join(HERE, 'tracker_template.html'), encoding='utf-8').read()
    _assert_outcomes_match_board(_tracker_src)
    sync_js = extract_sync_js(_tracker_src)
    funnel_js = extract_funnel_js(_tracker_src)
    text_js = extract_text_js(_tracker_src)
    mail_js = bake_mail_js(extract_mail_js(_tracker_src), 'call mode ' + _where)
    _assert_no_dead_overrides(_PAGE, sync_js)
    _assert_no_dead_overrides(_PAGE, funnel_js)
    _assert_no_dead_overrides(_PAGE, text_js)
    _assert_no_dead_overrides(_PAGE, mail_js)
    html = build_html(rows, total, payload, built, sig, board_sig, sync_js, textperson,
                      seat=seat, funnel_js=funnel_js, text_js=text_js, mail_js=mail_js, subdir=subdir,
                      lookupn=_lk_mine, histcov=history_coverage(total, _shipped_all, audit))
    if guard:
        guard(html)          # raises on a parse error; the caller's try/except keeps the board safe
    # Assert the promise the page makes about itself: no dialable number outside the ciphertext.
    #
    # 🪤 The strip used to be re.sub(r'"(?:ct|k)":"[^"]+"', ...) — which matched NOTHING, because
    # json.dumps writes `"ct": "..."` WITH A SPACE after the colon. So the check scanned ~250 KB of
    # base64 ciphertext looking for phone numbers. It never produced a false alarm (10 consecutive
    # digits are rare in base64) and so nobody noticed it was not doing its job — and a run that did
    # hit 10 digits would have failed the build with a "plaintext leak" that was nothing of the kind.
    # Excise the payload EXACTLY instead of pattern-matching it: we know the precise string that was
    # inserted, so remove that, and verify the removal actually happened.
    _pay = json.dumps(payload)
    _body = html.replace(_pay, '')
    if len(_body) == len(html):
        raise CallModeError('call_mode: could not excise the encrypted payload before the PII scan — '
                            'the serialization changed, so this check would be scanning ciphertext '
                            'instead of the page. Fix the excision before trusting the result.')
    _leak = re.findall(r'(?<!\d)\d{10}(?!\d)', _body)
    if _leak:
        raise CallModeError('call_mode: %d plaintext 10-digit number(s) outside the encrypted payload'
                         % len(_leak))
    # No personal mailbox, advisor address or retired value anywhere in what is published (footprint.py).
    _footprint.assert_clean(_body, 'docs/call/' + (subdir + '/' if subdir else ''), exc=CallModeError)
    open(dest, 'w', encoding='utf-8').write(html)
    return len(rows), total


_PAGE = r"""<!doctype html><html lang="en"><head>
<!--SIG="__SIG__" — build signature, FIRST so the stale-cache check can find it in one small range
    request. It also lives in the script below; this copy exists because that one sits at byte
    ~252,000, after the encrypted payload on the same line, while freshCheck asks for bytes 0-1200.
    The check therefore matched nothing and silently never fired: a phone serving last week's list
    looked identical to one serving today's. Keep this marker above the payload, always. -->
<meta charset="utf-8">
<!-- THE viewport meta. Its absence is the single reason the morning worker is unusable on a phone. -->
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex">
<title>Call Mode</title>
<style>
:root{--bg:#0b1730;--card:#132244;--ink:#f4f7ff;--mut:#94a7c8;--gold:#c6a14b;--ok:#2e7d32;--bad:#b3261e}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 -apple-system,system-ui,sans-serif;
     padding:0 0 env(safe-area-inset-bottom)}
.wrap{max-width:560px;margin:0 auto;padding:14px 14px 40px}
/* DESKTOP WIDTH (2026-10-26). 560px is a phone column; on a 1920 monitor it left two thirds of
   the window empty. From 1024px the column grows to 880px. Every row inside already wraps
   (lane buttons are flex 1 1 82px, cards are fluid), so nothing new can overflow sideways. */
@media (min-width:640px){.wrap{max-width:min(720px,100%)}}
@media (min-width:1024px){.wrap{max-width:880px}}
/* FITS THE WINDOW (2026-10-30). Between 640 and 1023px the column was a fixed 560px (73% of a 768
   window, wide empty margins). It now grows with the window to 720px, then 880px from 1024px; a
   phone (under 640px) is unchanged. A long unbroken string (an e-mail, a URL, a run-together name)
   used to push the page sideways, because a flex/grid child will not shrink below it: it now
   breaks inside the column instead. */
.wrap{min-width:0;overflow-wrap:anywhere}
.wrap .lane,.wrap .dfnav,.wrap .card{min-width:0;max-width:100%}
/* COLUMN, not a row (2026-09-09). .top holds the lane buttons AND the status lines under them
   (hidden count, seat chip, build stamp, session strip) — every one of which is written as a
   full-width centered .supn line. As a flex ROW with space-between that only looked right while
   there were two or three lane buttons: at eight the buttons ate the width and squeezed "Carlos —
   seat 2 of 2" into a 60px column of single words. */
/* The page strip shared with the board and the Morning Worker (dealflow_nav.py). */
__DFNAVCSS__
.top{display:flex;flex-direction:column;align-items:stretch;gap:8px;margin-bottom:10px}
.lane{display:flex;flex-wrap:wrap;gap:6px}
/* flex-basis 0 + wrap = equal-width buttons that reflow onto as many rows as the labels need,
   never a horizontal scroll and never a 3-line-tall button. */
.lane button{flex:1 1 82px;min-width:82px;min-height:44px;border-radius:10px;border:1px solid #2a3f6b;
     background:#0f1d3a;padding:4px 6px;line-height:1.2;
     color:var(--mut);font-size:14px;font-weight:600}
.lane button.on{background:var(--gold);color:#0b1730;border-color:var(--gold)}
/* A lane with rows but nothing callable right now — every one suppressed. Shown, not hidden:
   hiding it would be the silent cap this page refuses to ship. Dimmed so it never competes with
   a lane that has work in it. */
.lane button.dim{opacity:.45}
.card{background:var(--card);border:1px solid #2a3f6b;border-radius:14px;padding:16px;margin-top:12px}
.addr{font-size:22px;font-weight:700;line-height:1.2}
.own{font-size:15px;color:var(--mut);margin-top:2px}
.when{margin-top:8px;font-size:15px;color:var(--gold);font-weight:600}
.facts{margin-top:10px;font-size:13px;color:var(--mut)}
a.dial,button.big{display:block;width:100%;min-height:58px;margin-top:12px;border-radius:12px;
     border:0;font-size:19px;font-weight:700;text-align:center;line-height:58px;text-decoration:none;
     touch-action:manipulation}
a.dial{background:var(--ok);color:#fff}
/* Paste & call could not dial for him (no tap of his was still active when the clipboard answered,
   so a popup blocker may stop the dialer): the button says so, big. */
a.dial.tapdial{font-size:24px;line-height:1.25;padding:18px 10px;box-shadow:0 0 0 4px var(--gold);animation:tdpulse 1.1s ease-in-out infinite}
@keyframes tdpulse{50%{box-shadow:0 0 0 9px rgba(244,229,167,.35)}}
/* One-tap No answer / Voicemail under the number on the outcome screen */
.ocfast button.big{margin-top:8px;font-size:17px;line-height:1.2;padding:10px 8px}
.ocfast button.ghost{display:block;width:100%;min-height:44px;margin-top:8px;border-radius:12px;border:0;
     background:#2a3f6b;color:#fff;font-size:15px;font-weight:700;touch-action:manipulation}
/* Redial: same tel: mechanics as the main dial button, styled as the secondary action it is —
   outlined, not filled, so the outcome buttons stay the visual priority on the screen. */
/* VOICEMAIL BUTTON + full-screen script (2026-10-12, Alejandro: "a button i press and the voice
   message script shows up on the screen"). z-65: above the sheet (40), the pill (50) and the toast
   (60), so nothing covers the words while he reads them into the machine. */
.vmbtn{display:block;width:100%;min-height:54px;margin-top:10px;border-radius:12px;border:0;background:var(--gold);
     color:#0b1730;font-size:17px;font-weight:800;touch-action:manipulation}
.vmfull{position:fixed;top:0;left:0;right:0;bottom:0;z-index:65;background:var(--bg);overflow-y:auto;
     -webkit-overflow-scrolling:touch;padding:16px 16px calc(28px + env(safe-area-inset-bottom))}
.vmfull .vmin{max-width:640px;margin:0 auto}
.vmfull .vmtop{display:flex;align-items:center;justify-content:space-between;gap:8px;color:var(--gold);
     font-weight:800;letter-spacing:.04em;font-size:14px}
.vmfull .vmsay{font-size:23px;line-height:1.5;margin:14px 0 22px;color:var(--ink)}
.vmfull button.vmlog{display:block;width:100%;min-height:56px;border:0;border-radius:12px;background:var(--ok);
     color:#fff;font-size:17px;font-weight:800;touch-action:manipulation}
.vmfull button.vmx{display:block;width:100%;min-height:48px;margin-top:10px;border-radius:12px;background:transparent;
     border:1px solid var(--mut);color:var(--ink);font-size:16px;touch-action:manipulation}
a.redial{display:block;width:100%;min-height:50px;line-height:50px;margin-top:10px;border-radius:12px;
     border:1px solid var(--ok);color:var(--ok);background:transparent;font-size:16px;font-weight:700;
     text-align:center;text-decoration:none;touch-action:manipulation}
/* THEY PICKED UP (2026-11-05): the one tap that starts the talk timer, and the readout that replaces it. */
button.pubtn{display:block;width:100%;min-height:54px;margin-top:10px;border-radius:12px;border:0;background:var(--ok);
     color:#fff;font-size:17px;font-weight:800;touch-action:manipulation}
.puon{margin-top:10px;padding:13px 12px;border-radius:12px;border:1px solid var(--ok);color:var(--ok);font-size:17px;
     font-weight:800;text-align:center;font-variant-numeric:tabular-nums}
button.big{background:#1d4ed8;color:#fff}
.oc button{display:block;width:100%;min-height:56px;margin-top:9px;border-radius:12px;border:1px solid #2a3f6b;
     background:#0f1d3a;color:var(--ink);font-size:17px;font-weight:600;touch-action:manipulation}
.oc button.warn{border-color:#7a4a12;color:#f0b357}
.oc button.dnc{border-color:var(--bad);color:#ff8a80}
/* After-call panel. Every control here is >=48px because it is tapped one-handed, often walking. */
.afterlab{font-size:11px;font-weight:800;letter-spacing:.08em;color:var(--gold);margin:16px 0 7px}
#tx,#txy,#txn,#nx,a#bk{display:block;width:100%;min-height:52px;border-radius:12px;border:1px solid #2a3f6b;
     background:#1d4ed8;color:#fff;font-size:17px;font-weight:700;margin-top:8px;touch-action:manipulation}
/* The book-it link is an <a>, not a <button>, because it opens Cal.com in a new tab while the call
   page keeps its state -- he is mid-call and losing the screen would lose the lead. Anchors do not
   inherit the button rules above, so it is named here and given the line-height/centering a button
   gets for free. GOLD, not blue: on APPOINTMENT SET this is the only thing on screen that matters. */
a#bk{background:#A8720C;border-color:#c69a3a;text-decoration:none;text-align:center;
     line-height:52px;padding:0 10px}
#tx.ghost,#txn.ghost{background:#0f1d3a;color:var(--ink)}
#nx{background:#0f1d3a;color:var(--ink)}
.cbrow{display:flex;gap:8px}
.cb{flex:1;min-height:50px;border-radius:12px;border:1px solid #2a3f6b;background:#0f1d3a;
     color:var(--ink);font-size:14px;font-weight:600;touch-action:manipulation}
.cb.on{border-color:var(--ok);color:var(--ok)}
.cb:disabled{opacity:.45}
/* equity re-route (screenRoutes / routePanelHtml) */
.rtatty{display:block;width:100%;min-height:44px;margin-top:8px;border-radius:12px;border:1px dashed #5a2a2a;
     background:transparent;color:var(--mut);font:inherit;font-size:13px}
a.rtmap{display:block;text-align:center;min-height:44px;line-height:44px;margin:4px 0 6px;border-radius:12px;
     border:1px solid #2a3f6b;background:#132244;color:var(--ink);text-decoration:none;font-weight:700;font-size:13.5px}
/* WHO TEXTED ME — always reachable, thumb-sized, out of the way of the call buttons */
/* bottom tracks the MEASURED collapsed sheet (--sheeth, set by _sheetPad). At a fixed 12px the
   button sat on top of the sheet's peek line and the team-sync warning, covering the opener he
   reads from. Hidden while the sheet is open, so it never sits on the script text. */
.lkfab{position:fixed;right:10px;bottom:calc(var(--sheeth,0px) + 10px);z-index:52;min-height:44px;padding:11px 15px;
  border-radius:999px;border:1px solid #2a3f6b;background:#12213f;color:var(--ink);
  font:700 13px "Segoe UI",Arial,sans-serif;box-shadow:0 4px 14px rgba(0,0,0,.45);
  touch-action:manipulation;-webkit-tap-highlight-color:rgba(198,161,75,.25)}
.lkfab:active{background:#1b2c50}
.vmquick{left:10px;right:auto;background:var(--gold);color:#14203a;border-color:var(--gold)}
body.shopen .lkfab{display:none !important}
body.shopen .vmquick{display:block !important}
/* THE FILE — the reference block on the outcome screen, up for the whole call */
.refbox{margin-top:12px;padding:11px 13px;border-radius:11px;background:#0f1d3a;border:1px solid #2a3f6b}
.reft{width:100%;border-collapse:collapse;font-size:13px;line-height:1.5}
.reft td{padding:2.5px 0;vertical-align:top;-webkit-user-select:text;user-select:text}
.reft td.rk{color:var(--mut);font:700 10.5px "Segoe UI",Arial,sans-serif;letter-spacing:.06em;
  text-transform:uppercase;white-space:nowrap;padding-right:10px;width:96px}
/* HIS FILE — research links, thumb-sized so they are usable one-handed on a call */
.flinks{display:flex;flex-wrap:wrap;gap:8px;margin-top:2px}
.flinks a{display:inline-flex;align-items:center;min-height:44px;padding:10px 14px;border-radius:10px;
  background:#12213f;border:1px solid #2a3f6b;color:var(--ink);font-size:13.5px;font-weight:600;
  text-decoration:none;touch-action:manipulation;-webkit-tap-highlight-color:rgba(198,161,75,.25)}
.flinks a:active{background:#1b2c50}
.fcase{margin-top:8px;color:var(--mut);font-size:11.5px;-webkit-user-select:text;user-select:text}
/* THE CALL LOG (registry) */
.regsum{font-size:15px;color:var(--ink)}
.regsum b{color:var(--gold);font-size:19px}
.reglist{margin-top:12px;max-height:62vh;overflow:auto}
/* Complete sheet: 2 columns, every target >=48px, fits 360px */
.cmpgrid{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
.cmpchip,.cmpwho{flex:1 1 calc(50% - 8px);min-width:0;min-height:48px;padding:8px 10px;border-radius:12px;border:1px solid #2a3f6b;
  background:#0f1d3a;color:var(--ink);font-size:15px;font-weight:600;touch-action:manipulation}
.cmpwho{flex:1 1 calc(33% - 8px)}
.cmpchip.on,.cmpwho.on{background:#1d4ed8;border-color:#5b8cff;color:#fff}
.cmpchip.lock{opacity:.75;border-style:dashed}
.cmplk{display:block;font-size:11px;font-weight:600;color:var(--mut)}
.regrow{padding:11px 2px;border-bottom:1px solid #1c2b4d}
.regtop{display:flex;justify-content:space-between;gap:10px;align-items:baseline;font-size:15px}
.regago{color:var(--mut);font-size:12.5px;white-space:nowrap}
.regsub{color:var(--mut);font-size:12.5px;line-height:1.5;margin-top:2px}
.regby{display:inline-block;margin-left:8px;padding:1px 8px;border-radius:999px;
  background:#1c2b4d;color:var(--ink);font:700 10.5px "Segoe UI",Arial,sans-serif}
.txconf{font-size:14px;color:var(--gold);font-weight:600;margin-top:10px}
/* THE OUTPUT — the exact text that went to the composer, shown back so he can see what was sent
   (and read it aloud on the follow-up call). Selectable so he can copy it into another app. */
.txbody{margin-top:8px;padding:11px 13px;border-radius:10px;background:#0f1d3a;border:1px solid #2a3f6b;
  color:var(--ink);font-size:13.5px;line-height:1.55;white-space:pre-wrap;word-break:break-word;
  -webkit-user-select:text;user-select:text;max-height:220px;overflow:auto}
.txbody .lbl{display:block;font:800 10px "Segoe UI",Arial,sans-serif;letter-spacing:.1em;
  text-transform:uppercase;color:var(--mut);margin-bottom:5px}
#txr{background:#3d2c08;border-color:#A8720C;color:#F6E9C8}
.supn{font-size:11px;color:var(--mut);text-align:center;padding:5px 8px 0}
/* SESSION STRIP — today's work, on every screen. The counter moving on each logged outcome is the
   visible proof the logging is happening ("I want to see if it's logging what I am doing"). */
.sess{font-size:12.5px;color:var(--mut);background:#131f38;border:1px solid #2a3f6b;border-radius:9px;
  padding:7px 10px;margin:8px 0;text-align:center}
.sess b{color:#F4E5A7}
.sess{position:relative;overflow:hidden;cursor:pointer}
.sess .sessbar{position:absolute;left:0;top:0;height:3px;width:100%;background:#1a2a4a}
.sess .sessbar i{display:block;height:100%;background:var(--gold);transition:width .5s}
.sess .goal{color:var(--mut)}
/* Situational-text chips on the after-call panel */
.txch{display:inline-block;margin:3px 5px 3px 0;padding:8px 12px;border:1px solid #2a3f6b;
  border-radius:16px;background:#0e1626;color:var(--ink);font-size:12.5px;min-height:34px}
.txch.on{border-color:var(--gold);color:var(--gold);font-weight:700}
/* language chips: small but still thumb-safe; .on = the active language */
.lchips{display:inline-flex;gap:4px;margin-left:8px;vertical-align:middle}
.lchip{min-width:44px;min-height:30px;padding:2px 8px;border-radius:8px;border:1px solid #2a3f6b;
     background:#0f1d3a;color:var(--mut);font-size:12px;font-weight:800;touch-action:manipulation}
.lchip.on{border-color:var(--gold);color:var(--gold)}
.errchip{color:#ff8a80;font-weight:700;cursor:pointer;text-decoration:underline}
.errold{color:var(--mut,#9aa);cursor:pointer;text-decoration:underline}
.sub{font-size:12px;color:var(--mut);margin-top:6px;text-align:center}
.wfbar{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:6px 0;font-size:12px;color:var(--mut)}
.wfb{min-height:36px;padding:4px 12px;border-radius:8px;border:1px solid #2a3f6b;background:#0f1d3a;color:var(--fg,#fff);font-weight:800;touch-action:manipulation}
.wfb.go{border-color:var(--gold);color:var(--gold)}
.vm{background:#0f1d3a;border:1px solid #2a3f6b;border-radius:10px;padding:12px;margin-top:10px;font-size:17px;line-height:1.5}
.vmlang{font-size:11px;font-weight:800;letter-spacing:.08em;color:var(--gold);margin:12px 0 3px}
/* z-60 — above the sheet (40), the #sync chip (45) and the pill (50). With no z-index the sheet
   painted over every toast: the one piece of feedback confirming an outcome was logged was
   invisible on exactly the screens where he needed it.
   pointer-events:none — a bottom-fixed z-60 overlay that CATCHES taps steals the bottom strip of
   the next screen for 1.4s after every logged outcome. Feedback must never eat input. */
.toast{position:fixed;left:0;right:0;bottom:0;z-index:60;pointer-events:none;background:var(--ok);color:#fff;padding:16px;
     font-weight:700;text-align:center;transform:translateY(100%);transition:transform .18s}
.toast.on{transform:none}
/* worker hand-off banner (workerWatch): slides down from the top, tap opens the Worker lane */
.wkban{position:fixed;left:10px;right:10px;top:10px;z-index:61;display:none;align-items:center;gap:10px;
     background:#0B2A17;color:#CFF3DC;border-radius:12px;padding:12px 14px;font-weight:700;
     box-shadow:0 6px 24px rgba(0,0,0,.35);animation:wkin .45s cubic-bezier(.2,.9,.3,1.2)}
.wkban.on{display:flex}
.wkban .wkn{font-size:22px;animation:wkbob 1.2s ease-in-out infinite}
.wkban button{margin-left:auto;background:#1f7a44;color:#fff;border:0;border-radius:8px;padding:9px 12px;font-weight:800}
@keyframes wkin{0%{opacity:0;transform:translateY(-120%)}100%{opacity:1;transform:none}}
@keyframes wkbob{0%,100%{transform:translateY(0)}50%{transform:translateY(-3px)}}
.toast.bad{background:var(--bad)}
.gate{padding:28px 18px;max-width:420px;margin:0 auto}
.gate input{width:100%;min-height:52px;font-size:17px;padding:0 12px;border-radius:10px;border:1px solid #2a3f6b;
     background:#0f1d3a;color:var(--ink)}
/* z-index 50 — ABOVE the sheet's 40. Both are position:fixed at the bottom, and with no z-index at
   all the pill sat below the sheet in paint order, so the sheet covered it and swallowed the tap.
   The sheet is always in the DOM, so "a newer list is ready" was permanently unreachable: the one
   control whose entire job is to rescue him from a stale list could never be pressed.
   It sits above the safe-area inset too, so it clears the sheet's grip rather than hiding behind it. */
/* Above the collapsed sheet AND the Who-texted-me button (2026-10-26): at 12px it sat on the
   sheet's peek, so the opener line was unreadable while the pill was up. */
.pill{position:fixed;left:12px;right:12px;bottom:calc(var(--sheeth,0px) + 64px);z-index:50;
     background:var(--gold);color:#0b1730;border-radius:12px;box-shadow:0 4px 18px rgba(0,0,0,.5);
     min-height:52px;padding:14px;font-weight:700;text-align:center;display:none}
/* With the script sheet OPEN the pill moves to the top of the screen: --sheeth is the collapsed
   height, so at the bottom it would sit on the open script's text and controls. */
body.shopen .pill{bottom:auto;top:calc(12px + env(safe-area-inset-top))}
.mut{color:var(--mut)}
/* ---- the four bands. "Everything on the card" is a hierarchy problem, not an omission problem:
   at 390px the essentials must read without a scroll, so type size carries the ranking. ---- */
.band{border-top:1px solid #22355e;margin-top:12px;padding-top:10px}
.band:first-of-type{border-top:0;margin-top:0;padding-top:0}
.blab{font-size:10px;font-weight:800;letter-spacing:.09em;color:var(--mut);margin-bottom:5px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:8px 12px}
.kv .k{font-size:11px;color:var(--mut);line-height:1.2}
.kv .v{font-size:17px;font-weight:700;line-height:1.25}
.kv .v.sm{font-size:14px;font-weight:600}
/* NOT CHECKED is a first-class state, never a blank and never a $0 — payoff is missing on 54% of
   leads and a zero there reads as "they owe nothing", which is the opposite of the truth. */
.nc{color:#6b7fa8;font-style:italic;font-weight:600;font-size:13px}
.chips{display:flex;flex-wrap:wrap;gap:5px;margin-top:8px}
.chip{font-size:11px;font-weight:700;padding:4px 8px;border-radius:999px;border:1px solid #2a3f6b;color:var(--mut)}
.chip.hot{border-color:var(--gold);color:var(--gold)}
.wplk{margin-top:8px;width:100%;min-height:44px}
.wplk[disabled]{opacity:.6}
.wpspin{display:inline-block;width:12px;height:12px;margin-right:6px;border:2px solid #2a3f6b;border-top-color:var(--gold);border-radius:50%;animation:wpspin .8s linear infinite;vertical-align:-2px}
@keyframes wpspin{to{transform:rotate(360deg)}}
.wpnum{display:flex;gap:6px;align-items:center;margin-top:6px}
.wpnum button{flex:1;min-height:44px;text-align:left}
.lkf{background:transparent;border:1px solid #2a3f6b;color:var(--mut);border-radius:999px;padding:6px 12px;font-weight:700}
.lkf.on{border-color:var(--gold);color:var(--gold)}
.chip.bad{border-color:var(--bad);color:#ff8a80}
.chip.ok{border-color:#2e7d32;color:#7fd18a}
.warnbar{background:#3a2a12;border:1px solid #7a4a12;color:#f0b357;border-radius:9px;padding:9px 11px;
  font-size:13px;font-weight:600;margin-top:10px;line-height:1.35}
.hist{font-size:12px;color:var(--mut);margin-top:8px;line-height:1.5}
/* ---- script bottom sheet ---- */
.sheet{position:fixed;left:0;right:0;bottom:0;background:#0f1d3a;border-top:1px solid var(--gold);
  border-radius:14px 14px 0 0;box-shadow:0 -6px 24px rgba(0,0,0,.45);z-index:40;
  transition:transform .2s ease;padding-bottom:env(safe-area-inset-bottom)}
.sheet .grip{height:46px;display:flex;align-items:center;justify-content:center;cursor:pointer;touch-action:manipulation}
.sheet .grip i{display:block;width:42px;height:4px;border-radius:99px;background:#3a5286}
.sheet .peek{padding:0 16px 12px;font-size:14px;line-height:1.4}
/* Three lines, never more: a long opener or a long step name ends in an ellipsis instead of wrapping
   the bar taller over the card (2026-11-19). */
.sheet .peek .pk1{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sheet .peek .pk1+.pk1{margin-top:2px}
.sheet .body{display:none;padding:0 16px 18px;max-height:58vh;overflow-y:auto;-webkit-overflow-scrolling:touch}
.sheet.open .body{display:block}
/* SHORT VIEWPORTS — phone held sideways, or portrait with the keyboard up. At 375px tall a 58vh body
   plus grip plus peek measured 319 of 375px: the sheet stops being an overlay and becomes the whole
   screen, and the promise that the lead's numbers stay visible behind it quietly stops being true.
   Only 30px of card survived. Shrinking the body costs nothing — it already scrolls (997px of content
   in a 218px window), so this changes how much you see at once, never how much you can reach. */
@media (max-height:560px){
  .sheet .body{max-height:42vh}
  .sheet .peek{font-size:13px;padding-bottom:9px}
}
.say{background:#132244;border-left:3px solid var(--gold);border-radius:0 8px 8px 0;padding:11px 12px;
  margin:8px 0;font-size:16px;line-height:1.5}
.say.es{border-left-color:#3a5286;color:#cddcf5}
.ltag{font-size:10px;font-weight:800;letter-spacing:.08em;color:var(--gold);margin-top:10px}
/* paste-a-number-and-call block on every lead card (pasteBlock / pasteCall) */
.pastecall{margin:12px 0 4px;padding:10px 11px;border-radius:12px;border:1px dashed #2a3f6b;background:#0f1d3a}
.pastecall .pcrow{display:flex;gap:6px}
.pastecall input{flex:1;min-width:0;min-height:46px;border-radius:10px;border:1px solid #2a3f6b;background:#132244;
  color:var(--ink);font:600 17px/1.2 ui-monospace,SFMono-Regular,Menlo,monospace;padding:0 12px;letter-spacing:.04em}
.pastecall input:focus{outline:none;border-color:var(--gold)}
.pastecall .pcclip{min-height:46px;padding:0 14px;border-radius:10px;border:1px solid #2a3f6b;background:#132244;
  color:var(--ink);font:700 13px system-ui,sans-serif}
.pastecall .pcgo{display:block;width:100%;min-height:50px;margin-top:8px;border-radius:12px;border:0;
  background:var(--ok);color:#fff;font:800 16px system-ui,sans-serif}
.pastecall .pcgo:disabled{opacity:.4}
.pastecall .pcnote{font-size:11.5px;line-height:1.4;color:var(--mut);margin-top:6px}
.pastecall .pcnote.bad{color:#ff9d94}
.pckind{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:0 0 8px}
.pckind .pcklab{font-size:12px;color:var(--mut);margin-right:2px}
.pckind button{min-height:38px;padding:0 12px;border-radius:999px;border:1px solid #2a3f6b;background:#132244;color:inherit;font:inherit;font-size:13px}
.pckind button.on{background:#2a3f6b;border-color:var(--gold);font-weight:700}
.pastecall .pcgo.mail{background:#1F6FEB}
.pastecall .pcbtns{display:flex;gap:6px;margin-top:8px}
.pastecall .pcbtns .pcgo{margin-top:0;flex:1}
.pastecall .pcgo.keep{background:#132244;border:1px solid var(--gold);color:var(--ink)}
.pastecall .pcwp{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px}
.pastecall .pcwp a{font:700 12.5px system-ui,sans-serif;color:var(--gold);text-decoration:none;border:1px solid #2a3f6b;
  border-radius:8px;padding:6px 9px}
.stepl{font-size:11px;font-weight:800;letter-spacing:.08em;color:var(--gold);margin:14px 0 5px}
.numchk{display:flex;flex-wrap:wrap;gap:4px 6px;margin:6px 0 2px}
.nxq{margin:14px 0 4px;padding:12px;border-radius:12px;border:1px solid var(--gold);background:#132244}
.nxq .nxbtns{display:flex;gap:8px;margin-top:10px}
.nxq .nxbtns button{flex:1}
.pastecall .pcsaved{margin-top:8px;display:flex;flex-direction:column;gap:6px}
.pastecall .pcem{min-height:46px;border-radius:10px;border:1px solid #2a3f6b;background:#132244;color:var(--ink);
  font:700 14px system-ui,sans-serif;text-align:left;padding:0 12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mailcard .mailk{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--mut);font-weight:700;margin:12px 0 4px}
.mailcard .mailv{font-size:15px;word-break:break-all}
.mailcard .mailbody{white-space:pre-wrap;word-break:break-word;font:14px/1.5 system-ui,sans-serif;background:#0f1d3a;
  border:1px solid #2a3f6b;border-radius:12px;padding:12px 13px;margin:0;max-height:48vh;overflow:auto;color:var(--ink)}
.mailcard .pcgo{display:flex;align-items:center;justify-content:center;width:100%;min-height:50px;margin-top:10px;border-radius:12px;
  border:0;background:#1F6FEB;color:#fff;font:800 16px system-ui,sans-serif;text-decoration:none}
.mailcard .pcgo.alt{background:#132244;border:1px solid #2a3f6b;color:var(--ink)}
.mailcard .pcnote{font-size:11.5px;line-height:1.4;color:var(--mut);margin-top:6px}
.mailcard .pcnote.bad{color:#ff9d94}
.ltag.es{color:#8fa9d8}
.cioc{display:grid;grid-template-columns:repeat(4,1fr);gap:5px;margin:10px 0}
.cioc button{min-height:44px;border-radius:8px;border:1px solid #2a3f6b;background:#132244;color:var(--mut);
  font-size:11px;font-weight:800;letter-spacing:.04em}
.cioc button.on{background:var(--gold);color:#0b1730;border-color:var(--gold)}
.objs{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
.objs button{min-height:44px;padding:0 11px;border-radius:999px;border:1px solid #2a3f6b;background:#132244;
  color:var(--ink);font-size:13px;font-weight:600}
.objs button.on{background:var(--gold);color:#0b1730;border-color:var(--gold)}
.never{background:#3a1512;border:1px solid var(--bad);color:#ff9d94;border-radius:9px;padding:9px 11px;
  font-size:12px;line-height:1.45;margin-top:12px}
.noes{font-size:12px;color:#8fa9d8;font-style:italic;margin-top:6px}
/* Clearance for the fixed bottom sheet, sized to the MEASURED collapsed height, not the guessed
   one: 1px border + 46px grip + ~75px of wrapped peek + safe-area inset ≈ 122-156px. It was 76px —
   and only on the lead screen — so the last button of every other screen sat under the sheet and a
   tap opened the script instead. Every #app paint appends this now.
   2026-10-26: the clearance moved to BODY, sized by _sheetPad from the real grip + peek height.
   As a fixed 130px inside #app it sat ABOVE the #sync line, so scrolled to the bottom the "team sync
   is off" warning and the Who-texted-me button landed on the sheet's peek and covered the opener;
   and at 150-200% zoom the peek wraps taller than 130px. Body padding clears all three: the
   collapsed sheet, the sync line and the button (+64px). .sheetpad stays as a zero-height marker. */
.sheetpad{height:0}
body{padding-bottom:calc(var(--sheeth,130px) + 64px + env(safe-area-inset-bottom))}
/* Logging screens hide the sheet entirely (screenOutcome / afterCall add .hid; screenLead removes
   it). The script belongs to the CALL; while logging, the sheet was only a tap-thief. */
.sheet.hid{display:none}
</style></head><body>
__REFRESHSTATUS__
<div id="app" class="wrap"><div class="gate"><h2>Call Mode</h2>
<p class="mut" id="gmsg">Enter your access code.</p>
<input id="code" type="password" inputmode="text" autocomplete="one-time-code" placeholder="DEALFLOW-XXXXXXXX">
<button class="big" id="go">Unlock</button></div></div>
<!-- WHO TEXTED ME. Lives OUTSIDE #app for the same reason the sheet does: every screen replaces
     #app wholesale, and a lookup you can only reach from one screen is a lookup you will not reach
     when a text lands mid-call. Hidden until the payload is unlocked. -->
<button id="lkbtn" class="lkfab" style="display:none" title="Identify an inbound number">&#128269; Who texted me?</button>
<div class="toast" id="toast"></div>
<div class="wkban" id="wkban"></div>
<!-- z-index 45: above the sheet (40), below the pill (50). This line carries "logged to this phone
     only — team sync is off", which matters exactly when he is working the queue with the sheet up;
     in normal flow the open sheet covered it and the warning was unreadable at the moment it applied. -->
<div class="sub" id="sync" style="position:relative;z-index:45;padding:6px 14px;margin:0 10px 10px;
     background:var(--bg);border-radius:8px"></div>
<div class="pill" id="pill">A newer list is ready. Tap to load.</div>
<!-- Script sheet. Lives OUTSIDE #app so re-rendering a lead never tears it down mid-sentence —
     the operator can be reading the opener while the card behind it advances. -->
<div class="sheet" id="sheet"><div class="grip" id="grip"><i></i></div>
<div class="peek" id="peek"></div><div class="body" id="sbody"></div></div>
<script>
var ENC=__PAYLOAD__, OUTCOMES=__OUTCOMES__, BUILT="__BUILT__", SIG="__SIG__", BSIG="__BSIG__";
var BOOKURL="__BOOKURL__";
/* The page strip: Board / Call Mode / Carlos / Worker / Balloon Book / Playbook, this page marked.
   Baked by dealflow_nav.strip() with RELATIVE links, so it resolves on the mirror, on the Desktop
   twin and from a local file alike, and no absolute board address lives in this page. */
var DFNAV=__DFNAV__;
/* Person-keyed send counts from the server ledger. Authoritative across DEVICES and across cases
   that never shipped to this phone — without it a fresh phone reads every owner as never-texted and
   restarts the 3-touch ladder at touch 1, which is exactly the shape of the August email incident. */
var TEXTPERSON=__TEXTPERSON__;
/* Baked at build from text_hold.status() (the do-not-contact list's age). A live /health poll below
   can freshen it. A failed poll keeps the bake: the phone often cannot see the laptop. */
var TEXTHOLD=__TEXTHOLD__;
/* Relatives switch, baked from DEALFLOW_RELATIVE_DIAL (see _relative_dial_on). false = a number tagged
   relative's initial call is log-only. The outcome screen offers an explicit redial of the current number. */
var RELDIAL=__RELDIAL__;
var TEXTHOLDBAKE=TEXTHOLD;
var TEXTHOLDLIVE=false;
/* Baked history coverage (call_mode.history_coverage): ledgers_ok, capped, counts only. */
var HISTCOV=__HISTCOV__;
/* BAKED SEAT (2026-09-09). null on a whole-list build; {n,i,w} on a seat page whose payload
   already holds ONLY that seat's rows (call_mode.seat_rows). When set, fcSeat is ignored, the
   seat prompts are inert and "show all" does not exist — the other half is not on this phone. */
var SEAT=__SEAT__;
var SHOWN=__SHOWN__, TOTAL=__TOTAL__, LOOKUPN=__LOOKUPN__, VMEN=__VMEN__, VMES=__VMES__;
var LS='fcLeadNotes', ROWS=[], PHIDX=null, DNCALL=[], lane='soon', i=0, cur=null, phIdx=0, notes={};
function $(id){return document.getElementById(id);}
function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function fmt(d){d=String(d||'');return d.length===10?'('+d.slice(0,3)+') '+d.slice(3,6)+'-'+d.slice(6):d;}
/* WHOSE NUMBER r.p[i] IS, in the caller's words. r.ps is the parallel source array built in
   call_rows and only ever carries 'hh' or 'nm' — the listing-agent and shared-office numbers are
   filtered out of the queue upstream, so they can never reach this page. '' for an owner number,
   which is the overwhelming majority and the case that needs no words at all. */
function _phSrcNote(r, i){
  var s = (r.ps||[])[i] || '';
  /* A number he tagged Relative or Not sure on a paste box (notes.wpr) wins over its source tag. */
  var _rk = (typeof relKind === 'function') ? relKind(r, i) : '';   /* node tests extract this function alone */
  if(_rk === 'r') return 'RELATIVE of the owner (you tagged it). Ask only for ' + esc(r.on||'the owner') + ' to call you back: do not mention the foreclosure, the sale, the case or any amount. Calling relatives is NOT cleared by the attorney yet'
    + (RELDIAL ? '.' : ': Call Mode does not dial it. Dial it on your phone, then tap the log button so the call counts.') + '';
  if(_rk === 'u') return 'You were not sure whose number this is. Ask for ' + esc(r.on||'the owner') + ' by name and confirm who you are speaking with before you mention the filing.';
  if(s==='wpm') return '';   /* notice removed 2026-11-17 (Alejandro) */
  if(s==='hh' && String(r.pw||'').charAt(i)==='o') return '';
  if(String(r.pw||'').charAt(i)==='l') return 'LIKELY the owner: Whitepages has the same first name and part of the surname. Confirm you are speaking with ' + esc(r.on||'the owner') + ' before you mention the filing.';
  if(String(r.pw||'').charAt(i)==='w') return 'Whitepages lists this number\u2019s person (' + esc((r.wo||[]).join(' / ')) + ') as the OWNER; our record says ' + esc(r.on||'someone else') + '. Ask who you are speaking with and whether they own the house before you mention the filing.';
  /* SKIP TRACE AND WHITEPAGES DISAGREE (2026-11-01): the trace tagged this number to the owner (no ps
     tag) and Whitepages lists it under someone else at the address. The card said nothing; the
     conflict was only a chip in the number list, hidden on a one-number lead. States the evidence
     only. Label only: no change to order, dialing or texting. */
  if(!s && String(r.pw||'').charAt(i)==='h') return 'Skip trace lists this number for the owner; Whitepages lists it for someone else at the address. The evidence conflicts: ask who you are speaking with before you mention the filing.';
  if(s==='hh') return 'Not the owner — Whitepages places this person at the address (spouse, adult child, tenant). Ask if ' + (r.on||'the owner') + ' is home. Do not discuss the case with them.';
  if(s==='nm') return 'Matched on the NAME only, not the address — this may be a different ' + (r.on||'person') + '. Confirm the address before you mention the filing.';
  return '';
}
/* EVERY NUMBER ON ONE CARD (2026-10-22, Alejandro: "it just shows me one number"). The big button
   dials ONE number; this list shows all of them before he dials, each with what Whitepages says
   about it, its line type and how often it has been rung. Tapping a row does NOT dial: it makes
   that number the big button's number, so every dial still goes through the one handler that logs
   the attempt and opens the outcome screen. A number marked bad cannot be picked.
   r.pw: per number 'o' Whitepages lists it as the owner's, 'h' as someone else at the address,
   'n' on a name-only match, '-' not on the Whitepages record; absent = Whitepages not checked. */
function _wpChip(r, k){
  if(r.pw == null) return '';
  var w = String(r.pw).charAt(k);
  if(w==='o') return '<span class="chip ok">&#10003; Whitepages: owner</span>';
  if(w==='l') return '<span class="chip ok">Whitepages: likely owner &middot; confirm on the call</span>';
  if(w==='w') return '<span class="chip bad">Whitepages: listed OWNER ' + esc((r.wo||[]).join(' / ')) + ' &middot; not our owner, verify</span>';
  if(w==='h') return '<span class="chip">Whitepages: someone else at the address</span>';
  if(w==='n') return '<span class="chip">Whitepages: name match only</span>';
  if(k >= String(r.pw).length) return '';     // a number added after the bake (pasted): no verdict
  return '<span class="chip" style="opacity:.7">not on Whitepages</span>';
}
/* WHERE THE NUMBER CAME FROM and WHETHER THE LINE WAS CHECKED (2026-10-22). r.sx / r.lv are built in
   call_rows. Absent on a page baked before this shipped, so both chips render nothing there. */
/* CLOSED IS NOT DEAD ON AN AUCTION LEAD (2026-10-22). Florida closes a foreclosure at FINAL
   JUDGMENT and the sale comes after it, so most leads with a sale date read CLOSED at the clerk (180
   of 220 when the board measured it). Only a lis pendens or a lead with no sale date can mean the
   case actually ended. True only for a calendared, not-yet-passed sale. */
function _closedWithSale(r, st){
  if(!/closed/i.test(String(st||'')) || r.lp || r.xf || !r.x) return false;
  // The docket's own sale result outranks the calendar: a cancelled, held or set-aside sale is not "still set".
  if(r.sr && r.sr.st && r.sr.st !== 'reset' && r.sr.st !== 'at_risk' && r.sr.st !== 'unknown') return false;
  // Live day count (r.d is frozen at build), so a tab left open past the sale stops saying it.
  var d = liveDays(r);
  return typeof d==='number' && d>=0 && d<9999;
}
function _srcChip(r, k){
  var c = String(r.sx||'').charAt(k);
  if(c==='t') return '<span class="chip">skip trace</span>';
  if(c==='w') return '<span class="chip">from Whitepages</span>';
  if(c==='h') return '<span class="chip">from Whitepages &middot; household</span>';
  if(c==='n') return '<span class="chip">from Whitepages &middot; name match</span>';
  return '';
}
function _lineChip(r, k){
  if(r.lv == null) return r.sx ? '<span class="chip" style="opacity:.7">line not checked</span>' : '';
  var c = String(r.lv).charAt(k);
  if(c==='a') return '<span class="chip ok">line active (Twilio)</span>';
  if(c==='u') return '<span class="chip">unreachable at last check</span>';
  if(c==='k') return '<span class="chip" style="opacity:.7">line checked, status unknown</span>';
  return '<span class="chip" style="opacity:.7">line not checked</span>';
}
/* THE DO-NOT-CALL COUNT, ONE MEANING (2026-11-02). The line under the dial button said "7 withheld,
   do-not-call flag on file" and the list header said "ALL 10 NUMBERS (7 do-not-call)": the same seven
   numbers, counted once each (3 dialable + 7 DNC = 10), but worded so they read as two different
   facts. Both now say "do-not-call, not dialable". r.k counts every DNC number the build dropped;
   r.dn lists the ones the card can show (an agent / office number or a malformed one is counted in
   r.k and not listed), so when the two differ the card says how many are not shown and why.
   Display only: this reads the DNC verdict, it does not produce one. */
function _dncNote(r){
  var k = +r.k || 0, nd = (r.dn||[]).length;
  if(!k && !nd) return '';
  var n = Math.max(k, nd);
  return ' &middot; plus ' + n + ' do-not-call, not dialable'
    + (nd && nd < n ? ' (' + nd + ' listed below, ' + (n - nd) + ' agent, office or malformed not shown)'
                    : (nd ? ' (listed below)' : ''));
}
/* WHAT HAS BEEN CHECKED ON THE NUMBER ON THE BUTTON, in the order the checks happen: where it came
   from (skip trace / Whitepages / pasted), whether Twilio has line-checked it, and what Whitepages
   says about whose it is. The same chips the list shows per row, pulled up next to the dial button so
   he does not have to find the highlighted row to know what he is about to dial. Labels only. */
function _numChecks(r, k){
  var p = r.p||[]; if(k < 0 || k >= p.length) return '';
  var src = _srcChip(r, k), line = _lineChip(r, k), wp = _wpChip(r, k), pasted = ['wpm','wpr'].indexOf(String((r.ps||[])[k]||'')) > -1;
  if(pasted){
    src = '<span class="chip">pasted from Whitepages</span>';
    line = '<span class="chip" style="opacity:.7">line not checked (pasted)</span>';
    wp = '<span class="chip" style="opacity:.7">not registry-checked for do-not-call</span>';
  }
  if(!src) src = '<span class="chip" style="opacity:.7">source not recorded</span>';
  if(!line) line = '<span class="chip" style="opacity:.7">line not checked</span>';
  if(!wp) wp = (r.pw == null) ? '<span class="chip" style="opacity:.7">Whitepages not checked</span>' : '';
  var _rkk = (typeof relKind === 'function') ? relKind(r, k) : '';
  var rel = _rkk === 'r' ? '<span class="chip bad">relative &middot; legal review</span>' : (_rkk === 'u' ? '<span class="chip">not sure whose</span>' : '');
  return '<div class="numchk"><span class="chip hot">on the button</span>' + rel + src + line + wp + '</div>';
}
/* Whitepages numbers the capture refused (do-not-call / bad), kept so the card shows they were seen. */
function _wpdnList(r){
  var have = {}; (r.dn||[]).forEach(function(x){ have[String((x||[])[0]||'').replace(/\D/g,'').slice(-10)] = 1; });
  (r.p||[]).forEach(function(x){ have[String(x).replace(/\D/g,'').slice(-10)] = 1; });
  return (((typeof notes !== 'undefined' && notes[r.c]) || {}).wpdn || []).filter(function(e){ return e && e.n && !have[e.n]; });
}
function _dncRows(r){
  var h = '', dn = r.dn||[];
  ((typeof _wpdnList === 'function') ? _wpdnList(r) : []).forEach(function(e){
    h += '<div class="numrow dncrow wpdnrow" style="display:flex;flex-wrap:wrap;gap:4px 6px;align-items:center;margin:3px 0;padding:7px 9px;border-radius:8px;border:1px dashed #5a2a2a;opacity:.8">'
      + '<b style="text-decoration:line-through">'+fmt(String(e.n))+'</b>'
      + '<span class="chip bad">' + esc(e.why || 'refused') + ' &middot; not dialable</span>'
      + '<span class="chip">from Whitepages' + (e.nm ? ': ' + esc(e.nm) : '') + '</span>'
      + '</div>';
  });
  for(var q=0;q<dn.length;q++){
    var x = dn[q];
    h += '<div class="numrow dncrow" style="display:flex;flex-wrap:wrap;gap:4px 6px;align-items:center;margin:3px 0;padding:7px 9px;border-radius:8px;border:1px dashed #5a2a2a;opacity:.75">'
      + '<b style="text-decoration:line-through">'+fmt(String(x[0]))+'</b>'
      + '<span class="chip bad">do-not-call flag &middot; not dialable</span>'
      + (x[1]==='h' ? '<span class="chip">household</span>' : (x[1]==='n' ? '<span class="chip">name only</span>' : ''))
      + (x[2]==='m' ? '<span class="chip">mobile</span>' : (x[2]==='l' ? '<span class="chip">landline</span>' : ''))
      + '</div>';
  }
  return h;
}
function _ringRows(dl){
  var mk = {};
  (dl||[]).forEach(function(x){ if(x && (x.oc==='pending' || x.oc==='redial') && +x.tsu) mk[+x.tsu] = 1; });
  return (dl||[]).filter(function(x){
    return x && (x.oc==='pending' || x.oc==='redial' || !(+x.tsd && mk[+x.tsd])); });
}
function _numList(r){
  var _wd = (typeof _wpdnList === 'function') ? _wpdnList(r) : [];
  var p = r.p||[]; if(p.length < 2 && !(r.dn||[]).length && !_wd.length && !r.ws) return '';
  var bad = badSet(r), cnt = {};
  /* ONE CALL, ONE RING (2026-12-08, Alejandro: "I ring these prospects once, and it shows up as I rang
     them twice"). The dial tap writes a 'pending' marker and the outcome row carries its tap time (tsd);
     logOutcome pops the marker, but a teammate's or the board's older copy merges it back (_mergeLead
     unions dials), so one call counted twice here. Same rule as _dialTaps: an outcome row whose tsd is
     a marker still in the list is that marker's outcome, not a second ring. */
  _ringRows((notes[r.c]||{}).dials).forEach(function(x){
    if(x.ph4) cnt[String(x.ph4)] = (cnt[String(x.ph4)]||0) + 1; });
  var nwp = 0; for(var j=0;j<p.length;j++){ if(r.pw!=null && String(r.pw).charAt(j)==='o') nwp++; }
  var reason = '', wpStatus;
  if(r.ws==='mismatch') reason = 'Whitepages cache: property evidence rejected — parcel mismatch';
  else if(r.ws==='unverified') reason = 'Whitepages cache: property evidence rejected — parcel not verified';
  if(r.pw!=null) wpStatus = nwp + ' confirmed the owner’s by Whitepages' + (reason ? ' &middot; ' + reason : '');
  else if(reason) wpStatus = '<span class="nc">'+reason+'</span>';
  else if(r.ws==='none') wpStatus = '<span class="nc">Whitepages cache checked: no accepted contacts</span>';
  else if(r.ws==='ok') wpStatus = '<span class="nc">Whitepages cache checked: no accepted phone evidence</span>';
  else wpStatus = '<span class="nc">Whitepages not checked for this lead</span>';
  var h = '<div class="numlist" style="margin:8px 0 4px">'
    + '<div class="ltag" style="margin:0 0 4px">ALL ' + (p.length + (r.dn||[]).length + _wd.length) + ' NUMBERS'
    + (((r.dn||[]).length + _wd.length) ? ' &middot; ' + p.length + ' you can dial &middot; ' + ((r.dn||[]).length + _wd.length) + (_wd.length ? ' do-not-call or refused, listed last' : ' do-not-call, listed last') : '')
    + ' &middot; ' + wpStatus + '</div>'
    + '<div class="nc" style="margin:0 0 4px;font-size:12px">Tap a number to switch the dial button to it. Tapping does not dial and does not leave this lead.</div>';
  var nst = String(r.sx||'').split('').filter(function(c){ return c==='t'; }).length;
  var nla = String(r.lv||'').split('').filter(function(c){ return c==='a'; }).length;
  if(r.sx) h += '<div class="nc" style="margin:0 0 4px;font-size:12px">' + nst + ' of ' + p.length + ' from the skip trace &middot; '
    + (r.lv==null ? 'no line on this lead checked with Twilio yet' : nla + ' line-checked active by Twilio') + '</div>';
  for(var k=0;k<p.length;k++){
    var dg = String(p[k]).replace(/\D/g,''), isBad = !!bad[dg], on = (k===phIdx);
    var t = (r.pt||'').charAt(k), s = (r.ps||[])[k]||'', n = cnt[dg.slice(-4)]||0;
    h += '<button class="numrow" data-k="'+k+'"'+(isBad?' disabled':'')
      + ' style="display:flex;flex-wrap:wrap;gap:4px 6px;align-items:center;width:100%;text-align:left;margin:3px 0;padding:7px 9px;border-radius:8px;'
      + 'background:'+(on?'#1d3a2a':'transparent')+';border:1px solid '+(on?'#2e7d32':'#2a3f6b')+';color:inherit;font:inherit'+(isBad?';opacity:.5':'')+'">'
      + '<b style="'+(isBad?'text-decoration:line-through':'')+'">'+(k+1)+'. '+fmt(dg)+'</b>'
      + (on ? '<span class="chip hot">on the button</span>' : '')
      + _srcChip(r, k)
      + _wpChip(r, k)
      + (wpContactName(r, k) ? '<span class="chip" title="Whitepages name associated with this number">Whitepages: '+esc(wpContactName(r, k))+'</span>' : '')
      + _lineChip(r, k)
      + (s==='hh' && 'owl'.indexOf(String(r.pw||'').charAt(k)||'x')<0 ? '<span class="chip bad">not the owner &middot; household</span>' : '')
      + (s==='nm' ? '<span class="chip bad">name only &middot; maybe a namesake</span>' : '')
      + ((s==='wpm' || s==='wpr') ? '<span class="chip">pasted from Whitepages</span>' : '')
      + (typeof relKind !== 'function' ? '' : relKind(r, k)==='r' ? '<span class="chip bad">relative</span>' : (relKind(r, k)==='u' ? '<span class="chip">not sure whose</span>' : ''))
      + (t==='m' ? '<span class="chip">mobile</span>' : (t==='l' ? '<span class="chip">landline</span>' : ''))
      + (isBad ? '<span class="chip bad">marked bad</span>' : (n ? '<span class="chip">rung '+n+'&times;</span>' : ''))
      + '</button>';
  }
  return h + _dncRows(r) + '</div>';
}
/* MARK TEXTED (2026-12-08, Alejandro: "sometimes the text goes over the systems pipeline and we can't mark
   text"). A text sent from the phone's own messages app, Quo, or a composer that never came back to this
   page left no record, so the lead read as never-texted and the cadence and FTSA count missed it. One tap
   records it for the number on the dial button: a text touch (src manual, mk text, ph4) plus the bridge's
   text ledger as confirmed. It sends nothing. Once per number per day; the button then reads as done. */
function _txMarkedToday(r, d){
  var p4 = String(d||'').replace(/\D/g,'').slice(-4), td = today();
  return ((notes[r.c]||{}).touches||[]).some(function(t){
    return t.d === td && t.ch === 'text' && !_inbound(t) && (!t.ph4 || String(t.ph4) === p4); });
}
function _txMarkBtn(r, d){
  if(!d) return '';
  if(_txMarkedToday(r, d)) return '<div class="nc" id="txmark" style="margin:6px 0">&#10003; Text logged today for '+fmt(d)+'</div>';
  return '<button type="button" class="ghost" id="txmark" style="display:block;width:100%;min-height:44px;margin:8px 0 4px;border-radius:12px;'
    + 'border:1px solid #4aa3ff;background:#12284d;color:#bcdcff;font-size:15px;font-weight:700;touch-action:manipulation">'
    + '&#128172; I texted '+fmt(d)+' &mdash; mark texted</button>';
}
function _wireTxMark(r, d){
  var b = $('txmark'); if(!b || b.tagName !== 'BUTTON') return;
  b.onclick = function(){
    if(_txMarkedToday(r, d)){ toast('Already logged today'); return; }
    var nn = notes[r.c] = notes[r.c] || {status:'', note:''};
    nn.touches = nn.touches || [];
    nn.touches.push({d:today(), ts:nowTS(), tsu:Date.now(), ch:'text', src:'manual', mk:'text',
      ph4:String(d).replace(/\D/g,'').slice(-4), out:'Texted '+fmt(d)+' outside Call Mode (logged by hand)', by:caller()});
    touched = true;
    try{ _FCGEN++; }catch(e){}
    saveNotes(); try{ queueSync(); }catch(e){}
    callTextLedger(r, d, true, 'manual', 'manual', '');
    if(!_ftsaCapToast(nn)) toast('✓ Marked texted — ' + fmt(d));
    b.outerHTML = _txMarkBtn(r, d);
  };
}
/* NEXT NUMBER WHEN THIS ONE IS DONE (2026-12-08, Alejandro: "as soon as you come back to that prospect's
   card I want you to move on to the next number ... and then on forward"). Back on the card after the
   call, text and email on number 1 (email Back, Back to the card, a sync repaint), the dial button stayed
   on number 1. Now, when the number on the button already has a LOGGED outcome today (a pending dial
   mid-call does not count), the card moves to the next live number not rung today (_fastNextPh). Nothing
   left to ring: it stays put. A number he tapped in the list himself is never moved off (_PHPICK). */
var _PHPICK = '';
function _autoNextPh(r){
  if(!r || !(r.p||[]).length || phIdx < 0 || phIdx >= r.p.length) return;
  if(_PHPICK === r.c + '|' + phIdx) return;
  var p4 = String(r.p[phIdx]).replace(/\D/g,'').slice(-4), td = today();
  var done = (((notes[r.c]||{}).dials)||[]).some(function(x){
    return x && x.d === td && String(x.ph4||'') === p4 && x.oc && x.oc !== 'pending' && x.oc !== 'redial'; });
  if(!done) return;
  var k = _fastNextPh(r, phIdx);
  if(k >= 0 && k !== phIdx) phIdx = k;
}
function _wireNumList(){
  var b = document.querySelectorAll('#app button.numrow');
  for(var j=0;j<b.length;j++){ b[j].onclick = function(){
    if(this.disabled) return;
    var k = +this.getAttribute('data-k');
    if(cur && k>=0 && k<(cur.p||[]).length && k!==phIdx){ phIdx = k; _PHPICK = cur.c + '|' + k; screenLead(); }
  }; }
}
/* WHICH LINE THE CALL GOES OUT ON. 'tel' hands the number to the phone's own calling app, so the
   call leaves from whatever line that app is set to. 'gv' deep-links the Google Voice app instead,
   so a cold-dial campaign (25-50 a day is exactly the pattern carriers tag "Spam Likely") burns a
   disposable Voice number and never the published one printed on the site, the cards and every
   letter. The history of which lines were tried when -- and the numbers -- is in MACHINE-HANDOFF.md,
   not here: this comment ships in the published page.
   Current choice is 'tel' (the operator's call, 2026-09-07): on the desktop it routes to Phone Link,
   which dials from the cell, i.e. the published line. The spam-split trade-off was stated and
   accepted until a separate business phone exists; do not flip this without him. When that phone
   arrives, keep 'tel' and pair the NEW phone with Phone Link (or set 'gv'), so the printed number
   never carries the cold-dial volume. */
var DIALER='tel';
function phoneDigits(d){ d=String(d==null?'':d).replace(/\D/g,''); if(d.length===11 && d.charAt(0)==='1') d=d.slice(1); return d; }
function dialHref(d){ d=phoneDigits(d); if(d.length!==10) return ''; return DIALER==='gv' ? 'https://voice.google.com/u/0/calls?a=nc,%2B1'+d : 'tel:+1'+d; }
/* tel: opens the dialer OVER the page; an https link would navigate AWAY from it — and the whole
   outcome-logging flow (screenOutcome, the after-call bar) lives on this page. So GV dials open in
   a separate tab/app and this page stays put, same as tel: always behaved. */
function dialTarget(){return DIALER==='gv' ? ' target="_blank" rel="noopener"' : '';}
function today(){var d=new Date();return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');}
function nowTS(){return new Date().toLocaleString();}
/* WHO IS SPEAKING. The board keeps identity in SENDER_DEFAULTS + localStorage.fcSender; this page is
   the SAME ORIGIN so it reads the same store rather than baking a second copy that could drift.
   Two heals copied from the board because both were real: a company name saved into `name` renders
   "this is Biscayne Solutions Group with Biscayne Solutions Group", and the legacy auto-injected "Jose"
   must not win over the real identity. Empty saved values must never clobber the default. */
/* The operator's name and number are NOT literals on this page (2026-10-25): it is published, and they
   were readable in its source. They ride inside the encrypted payload (p.s) from the untracked
   sender.json and land here on unlock via _applySealedSender(). bsigner is sender.json
   balloon_signer, investor lane only -- sealed the same way. Blank until then, which fillScript and
   every {sender}/{phone} token already treat as "not set". */
var SENDER = {name:'', phone:'', bsigner:__BSIGNER__};
var _SENDER_DEF = {name: SENDER.name, phone: SENDER.phone};   /* before any saved override (_vmVoiceWrong) */
var _SENDER_SAVED = {};
try{
  var _sv = JSON.parse(localStorage.getItem('fcSender')||'{}');
  if(_sv.name === 'Jose') delete _sv.name;
  if(typeof _sv.name === 'string' && /^\s*miami\s+solutions\s+group\b/i.test(_sv.name)) delete _sv.name;
  ['name','phone'].forEach(function(k){ if(_sv[k]){ _SENDER_SAVED[k] = _sv[k]; SENDER[k] = _sv[k]; } });
}catch(e){}
/* Sealed defaults arrive AFTER the saved override was read, so the order is replayed: defaults first,
   then whatever this phone saved on top, exactly as it was when the literals were here. */
function _applySealedSender(sl){
  if(!sl || typeof sl !== 'object') return;
  if(sl.name) SENDER.name = sl.name;
  if(sl.phone) SENDER.phone = sl.phone;
  if(sl.bsigner) SENDER.bsigner = sl.bsigner;
  _SENDER_DEF = {name: sl.name || '', phone: sl.phone || ''};
  ['name','phone'].forEach(function(k){ if(_SENDER_SAVED[k]) SENDER[k] = _SENDER_SAVED[k]; });
  if(sl.advisor) JESSE = sl.advisor;
}

/* True when this is a named seat page whose caller is not the name the scripts will speak, OR whose
   callback number is still the default owner's while the seat is someone else. The board's
   saveSender() saves the whole object seeded from SENDER_DEFAULTS, so a phone that typed only a
   name still carries Alejandro's number. */
function _vmVoiceWrong(){
  if(typeof SEAT === 'undefined' || !SEAT || !SEAT.w) return false;
  var w = String(SEAT.w).toLowerCase();
  if(String(SENDER.name||'').toLowerCase().indexOf(w) < 0) return true;
  var dig = function(x){ return String(x||'').replace(/\D/g,''); };
  var defIsSeat = String(_SENDER_DEF.name||'').toLowerCase().indexOf(w) >= 0;
  return !defIsSeat && (!dig(SENDER.phone) || dig(SENDER.phone) === dig(_SENDER_DEF.phone));
}
/* The warning line itself, shown above the voicemail on BOTH the full sheet and the guided vm step. */
function _vmWarnHtml(){
  if(!_vmVoiceWrong()) return '';
  return '<div class="mut" style="font-size:12px;margin:2px 0 7px;color:#ff8a80">'
       + '&#9888; This voicemail says ' + esc(SENDER.name) + ' / ' + esc(SENDER.phone || 'no number')
       + ' but this page is ' + esc(SEAT.w) + '&rsquo;s. Set your own name and callback'
       + ' number on the board (Sender) on this phone first.</div>';
}

/* Fill a script template. Global replace — String.replace with a string argument only swaps the
   FIRST match, which is how {sender} survived into a live read-aloud script. */
/* A USABLE HUMAN FIRST NAME, or ''. Mirrors the board's _smsFirst.
   Returns '' when the "owner" is a company, a placeholder, or a name we have already been told not
   to use — greeting someone by the wrong name is worse than not greeting them at all, and on a
   mismatch lead the card explicitly says do not open with it. */
var _NOTNAME = ['UNKNOWN','OWNER','TENANT','OCCUPANT','ESTATE','TRUST','TRUSTEE','HEIRS','TITLE',
                'SEARCH','VIA','THE','LLC','INC','CORP','COMPANY','PROPERTIES','HOLDINGS'];
function firstName(r){
  if(!r) return '';
  /* ENTITY, PRONOUN, FRAGMENT (2026-11-19). "WE BUY HOMES LLC" was greeted "Hi, We?". The company
     flag (C) comes from the pipeline's `co` and is on no dial row and no Find a number row that day
     (0 of 4,590), so the owner string itself has to be read: an LLC, trust, estate, bank,
     association, church, government body or anything carrying a digit has no first name, and the
     anonymous opener asks for the owner instead. The second list is words that are never a first
     name: pronouns, articles, joining words, titles and surname particles ("Hi, De?").
     Both live INSIDE this function on purpose: a dozen test harnesses lift firstName out on its own
     (with _NOTNAME), and a helper beside it would be missing in every one of them. */
  var _ent = function(v, digits){
    var s = String(v || '').toUpperCase().replace(/[.,]/g, ' ').replace(/[^A-Z0-9&' -]/g, ' ').replace(/\s+/g, ' ').trim();
    if(!s) return false;
    if(digits && /\d/.test(s)) return true;
    return /\b(LLC|L L C|INC|INCORPORATED|CORP|CORPORATION|COMPANY|LTD|LIMITED|LLP|LLLP|PLLC|TRUST|TRUSTEE|TRUSTEES|REVOCABLE|IRREVOCABLE|ESTATE|EST|HEIRS|DEVISEES|BENEFICIARIES|BANK|BANCORP|ASSOCIATION|ASSOC|ASSN|CONDOMINIUM|CONDO|HOMEOWNERS|HOA|PROPERTIES|PROPERTY|HOLDINGS|INVESTMENTS|INVESTMENT|INVESTORS|GROUP|PARTNERS|PARTNERSHIP|FUND|FUNDING|CAPITAL|REALTY|ENTERPRISES|VENTURES|MORTGAGE|SERVICING|LENDING|FINANCIAL|FINANCE|CREDIT UNION|FEDERAL|NATIONAL|FOUNDATION|MINISTRIES|MINISTRY|SERVICES|SOLUTIONS|MANAGEMENT|DEVELOPMENT|DEVELOPERS|CONSTRUCTION|BUILDERS|HOMES|HOUSES|APARTMENTS|VILLAS|TOWNHOMES|COMMUNITY|CLUB|SOCIETY|AUTHORITY|COUNTY|UNITED STATES|SECRETARY|DEPARTMENT|FSB|(?:CITY|STATE|TOWN|VILLAGE|CHURCH) OF)\b/.test(s)
        || /\b(CO|LP|NA|PA|PC|TR|TRS)$/.test(s) || /[A-Z]BANK\b/.test(s);
  };
  var _frag = ' A AN THE WE US OUR OURS I ME MY MINE YOU YOUR YOURS HE HIM HIS SHE HER HERS IT ITS THEY THEM THEIR THEIRS '
            + 'THIS THAT THESE THOSE WHO ALL ANY NONE NO NOT AND OR OF FOR TO AT IN ON BY AS IS FROM WITH '
            + 'MR MRS MS MISS DR SR JR II III IV AKA FKA NKA DBA ETAL ET AL ETUX ETVIR UNK NA '
            + 'DE DEL DELA LA LAS LOS EL LE DA DI DOS DU VAN VON DER DEN ST SAN SANTA MC MAC NW NE SW SE ';
  /* BALLOON rows: the owner IS a company (flag C) but `on` carries the Sunbiz officer / decision-
     maker, and that human is who answers. Greet them; the company rule below is for owners we
     could not put a person behind. */
  if(r.st==='BAL' && r.on){
    var _t = String(r.on).replace(/[^A-Za-z '-]/g,' ').trim().split(/\s+/)[0]||'';
    return _t ? _t.charAt(0).toUpperCase()+_t.slice(1).toLowerCase() : '';
  }
  if(has(r,'C')) return '';                 // company / trust owner
  if(r.po) return '';                       // roll owner changed — the card says do not use this name
  if(r.wo && r.wo.length) return '';        // Whitepages names a different owner: verify before naming anyone
  if(_ent(String(r.o || '').split(';')[0], false) || _ent(r.on, true)) return '';   // an entity has no first name
  /* Prefer `on` (owner_clean), which the pipeline has ALREADY flipped from the county roll's
     "LAST,FIRST" to "First Last". Reading r.o directly took the token before the comma — the
     surname — on 32% of leads. Fall back to r.o only when `on` is absent, and strip anything before
     a comma first so the fallback cannot reintroduce the same bug. */
  var src = String(r.on || '').trim();
  if(!src){
    src = String(r.o||'').split(';')[0];
    if(src.indexOf(',') >= 0) src = src.split(',').slice(1).join(' ');   // "LAST,FIRST" -> "FIRST"
  }
  var raw = src.replace(/[^A-Za-z '-]/g,' ').trim();
  if(!raw) return '';
  var tok = raw.split(/\s+/)[0].toUpperCase();
  if(tok.length < 2 || _NOTNAME.indexOf(tok) >= 0 || _frag.indexOf(' ' + tok + ' ') >= 0) return '';
  if(!/[AEIOUY]/.test(tok)) return '';      // "Hi, Llc?" / "Hi, Mtg?": no vowel, not a name
  return tok.charAt(0) + tok.slice(1).toLowerCase();
}

/* {vmsale} / {vmsale_es} — the voicemail's sale-timing sentence (VM_SALE in call_mode.py, shipped
   as SCRIPT_ALL.vmsale). liveDays, not r.d: r.d is frozen at build and a page left open overnight
   would say "in about 3 days" the morning it is 2. Expanded BEFORE {st1} so the sentence's own
   {st1} is filled by the same pass. */
function _vmSale(r, lg){
  var V = (typeof SCRIPT_ALL !== 'undefined' && SCRIPT_ALL && SCRIPT_ALL.vmsale) ? SCRIPT_ALL.vmsale[lg] : null;
  if(!V) return '';
  /* Count only a SALE date. A row with no auction is baked d=0 and liveDays falls back to r.d when
     r.x is absent, so a dateless lead read "a court sale ... for today" (2026-10-15). r.xf marks an
     r.x that is the filing date. Same guard as boardTextBody. */
  var d = (r && !r.xf && String(r.x || '').trim() && typeof liveDays === 'function') ? liveDays(r) : null;
  var t = (typeof d !== 'number' || d < 0) ? V.none : (d === 0 ? V.today : (d === 1 ? V.tomorrow : V.days));
  /* No street on the row: drop the clause, or it reads "on your property at your property". */
  if(!(((r && r.a) || '').split(',')[0].trim())) t = t.split(' at {st1}').join('').split(' en {st1}').join('');
  return t.split('{n}').join(String(d));
}
function fillScript(t, r, firstOverride){
  /* "11/05/2026" reads as 11 May to a Spanish speaker. Spell the month out: "5 de noviembre". */
  function _esDate(x){
    var m = String(x||'').match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})/);
    if(!m) return String(x||'');
    var M = ['enero','febrero','marzo','abril','mayo','junio','julio','agosto','septiembre','octubre','noviembre','diciembre'];
    return (+m[2]) + ' de ' + (M[+m[1]-1] || m[1]);
  }
  var first = firstOverride || firstName(r);
  t = String(t||'');
  if(t.indexOf('{vmsale') >= 0)
    t = t.split('{vmsale_es}').join(_vmSale(r, 'es')).split('{vmsale}').join(_vmSale(r, 'en'));
  return t
    .split('{first}').join(first ? (' ' + first).trimEnd() : '')
    /* {sender} — balloon rows introduce the ADVISOR (sender.json balloon_signer, injected as
       SENDER.bsigner): the refi pitch's asset is his name, and the email the same row received was
       signed by him. Every other row introduces the caller. */
    .split('{sender}').join((r && r.st==='BAL' && SENDER.bsigner) ? SENDER.bsigner : (SENDER.name || ''))
    .split('{street}').join((r && r.a) || 'your property')
    /* Street line only. A text is 160-char segments and reads aloud in the recipient's head — the
       full "1240 NW 54 ST, MIAMI, FL 33142" costs a segment and sounds like a mail merge. Falls back
       to the whole string when there is no comma, and to 'your property' when there is nothing. */
    .split('{st1}').join(((r && r.a) || '').split(',')[0].trim() || 'your property')
    /* {date} — the email's strongest line is the owner's own sale date, so the call says it too.
       Renders the whole clause (with its leading space) or NOTHING: an LP lead has no auction date
       and 9999 is the no-date sentinel, so a bare "{date}" would read as "sale date of ." aloud.
       r.xf: no auction, r.x is the filing year/date and r.d is a baked 0 — "a sale date of 2025"
       was said aloud for a case with no sale (2026-10-15). */
    .split('{date_es}').join(
      (r && r.x && !r.xf && r.d != null && r.d < 9000) ? (' con fecha de subasta el ' + _esDate(r.x)) : '')
    .split('{date}').join(
      (r && r.x && !r.xf && r.d != null && r.d < 9000) ? (' with a sale date of ' + r.x) : '')
    .split('{phone}').join(SENDER.phone || '')
    /* {county} — the opener's "homeowners in Broward" (2026-11-05). r.ct is the county's first two
       letters; anything unknown says South Florida rather than a wrong county. */
    .split('{county}').join(({MI:'Miami-Dade', BR:'Broward', PA:'Palm Beach'})[String((r && r.ct) || '').toUpperCase()] || 'South Florida')
    /* {gap} — balloon lane only: THEIR monthly 12%-vs-7% gap off the recorded amount, or the $400k
       example when the amount is unknown. Rounded to $50 because their rate is an assumption. */
    .split('{gap}').join((r && r.bal && +r.bal.amt) ? ('$'+(Math.round((+r.bal.amt)*0.05/12/50)*50).toLocaleString()) : '$1,700')
    .replace(/\s{2,}/g, ' ').replace(/\s+,/g, ',').trim();
}

var _NOTESBAD=false;   // true when this phone's saved notes could not be parsed (history is then unknown)
/* _LSLAST: the exact fcLeadNotes string this page last read or wrote. Anything else in storage was
   written by another page on this origin (a second Call Mode tab, the other seat's page, the board).
   _SAVEFAIL: when the last save was refused (0 = the last save landed). */
var _LSLAST = null, _SAVEFAIL = 0;
/* Once this page holds notes, a reload from storage MERGES rather than replaces: storage can be an
   older page's snapshot (a tab still on a pre-fix build), and replacing would throw away calls this
   page already absorbed. Empty memory (boot) or unreadable notes still read storage as is. */
function loadNotes(){try{var _raw=localStorage.getItem(LS);
  if(!_NOTESBAD && notes && Object.keys(notes).length && _raw){ JSON.parse(_raw); _absorbStored(_raw); _LSLAST=_raw; }
  else { notes=JSON.parse(_raw||'{}'); _LSLAST=_raw; } _NOTESBAD=false;}catch(e){notes={}; _NOTESBAD=true;}
  /* A teammate's merge lands here, not through save() — see _FCGEN. Without this bump the lane
     counts would keep reporting the state from before the pull. */
  if(typeof _FCGEN === 'number') _FCGEN++;}
/* TWO-TAB CLOBBER, PHONE SIDE (2026-10-17, "I refreshed Call Mode and got back all the leads I
   called"). `notes` is an in-memory snapshot and saveNotes() writes the WHOLE object. The board got
   a storage listener for this on 2026-08-10; this page never did. So a second Call Mode tab (or the
   other seat's page) opened earlier in the same browser kept its old snapshot, and its next save —
   any logged outcome, or a team-sync pull that merged one teammate change — wrote that old snapshot
   over every call logged since in the tab actually in use. Nothing showed until a reload read the
   store back. Fix: before writing, fold in whatever another page put in storage, through the same
   _mergeLead the team sync uses (unions; DO NOT CONTACT one-way; the no marks by its own rule). */
function _absorbStored(raw){
  if(!raw || raw === _LSLAST) return 0;
  var other; try{ other = JSON.parse(raw) || {}; }catch(e){ return 0; }
  var n = 0;
  Object.keys(other).forEach(function(c){
    if(!other[c] || typeof other[c] !== 'object') return;
    if(!notes[c]){ notes[c] = other[c]; n++; return; }
    /* _mergeLead carries the no-policy fields itself (2026-10-18), by the same rule a team pull uses. */
    var res = _mergeLead(notes[c], other[c]), o = res && res[0];
    if(!o) return;
    notes[c] = o; n++;
  });
  _LSLAST = raw;
  if(n && typeof _FCGEN === 'number') _FCGEN++;
  return n;
}
function saveNotes(){
  try{ _absorbStored(localStorage.getItem(LS)); }catch(e){ logErr(e,'saveNotes absorb'); }
  try{ var _s=JSON.stringify(notes); localStorage.setItem(LS,_s); _LSLAST=_s; _SAVEFAIL=0; try{ callNotesPushSoon(); }catch(_p){} }catch(e){
  /* A swallowed setItem failure (private mode, quota) lost every log while the UI kept stamping
     green checks. Say it, loudly, and put it in the error chip. The toast is gone in seconds, so
     _SAVEFAIL also puts a line on the session strip until a save lands: what is logged now lives
     only in this open page and a reload loses it. */
  _SAVEFAIL = Date.now();
  logErr(e,'saveNotes');
  try{ toast('⚠ NOT SAVED — phone storage is full or blocked'); }catch(_e){}
}}
/* Another tab wrote: fold it in now, so this page never shows (or dials) a lead as untouched that
   was just called next door. No save here — the merge is already in storage. */
window.addEventListener('storage', function(ev){
  if(!ev || ev.key !== LS || !ev.newValue) return;
  try{ if(_absorbStored(ev.newValue)){ try{ teamRecheck(); }catch(_e){} } }catch(e){}
});
/* NAME BRIDGE for the extracted board code. The block below is lifted verbatim from
   tracker_template.html and calls the board's helper names — `save()`, `_nowTS()`, `_today()`. This
   page had its own `nowTS`/`today`, so without these aliases `_mergeLead` throws ReferenceError the
   first time a teammate's DO-NOT-CONTACT merges in: the merge dies, the opt-out never lands, and the
   only symptom is a lead that stays dialable. Caught by exercising _mergeLead in a browser — it is
   invisible to `node --check`, which is why the parse guard alone is not enough here. */
/* _FCGEN (declared with the cache it invalidates, down in the board-lane block) is bumped here
   because save() is the one place this page's own note writes land. loadNotes() bumps it too, for
   the writes that arrive as a teammate's merge. */
function save(){ _FCGEN++; saveNotes(); }
function _nowTS(){ return nowTS(); }
function _today(){ return today(); }
/* syncFreshness paints a staleness class onto the board's #syncbtn. The phone has no such button,
   and the board's own implementation returns early when it is absent — so a no-op here is not a stub
   that loses behaviour, it IS the behaviour. It must still EXIST: mergeNotes calls it unconditionally
   as its last statement, so an undefined name threw even when there was nothing to merge. */
function syncFreshness(){}
/* ══════ MERGE + TEAM SYNC — extracted VERBATIM from tracker_template.html at build time ══════
   Not copied. Copying would drift: the phone would merge by last year's rules while the board moved
   on, and the divergence would surface as outcomes that quietly fail to reconcile — precisely the
   silent failure this page exists to delete. The build fails loud if the anchors move.
   Storage key is the board's own `fcLeadNotes` on the same origin, so there is one store, not two. */
__SYNCJS__
/* NO-POLICY FIELDS ACROSS DEVICES. n.no / noAt / noWasLp / resurf are merged by the board's own
   _mergeLead above (2026-10-18). The 09-25 wrapper that used to sit here wrote them onto the
   [out, ch] array _mergeLead returns, never onto the note, so a teammate's soft no never reached this
   phone. One rule, in the extracted bytes, for the board and both seats. */
/* ══════════════════════════════════════════════════════════════════════════════════════════ */
/* ══════ THE BOARD'S NINE FUNNEL LANES — also extracted VERBATIM, same rule ══════
   WARM / URGENT / CALL / WRITE / LETTER / DOOR / TRACE / WAITING / OUT. These are the counts
   Alejandro reads off the board, and until 2026-09-17 they did not exist on the phone at all:
   Call Mode had nine lanes of its OWN, over a different and much smaller population, so the two
   surfaces never agreed on a single number and no lead could be followed from one to the other.
   _funnelStage now runs HERE as the same bytes it runs as on the board. See extract_funnel_js. */
__FUNNELJS__
/* ══════════════════════════════════════════════════════════════════════════════════════════ */

/* COVERAGE ROWS — the rest of the book (coverage_rows in call_mode.py). Every lead the dial queue
   drops: no traced number, auction past the sale-date window, or over the cap. They carry NO phone
   numbers and NO email addresses, only counts, so nothing here can be dialled or written to by
   accident — see the docstring on the Python side for why that is structural and not a flag. */
var COV = [], BLANE = null;      /* BLANE: null = the dial queue; a FUNNEL key = the board-lane view */
var BKR = [], BKSKIP = {};       /* Bankruptcy check rows (payload `bk`) and this session's skips */

/* THE ADAPTER, and the ONLY thing standing between the two row shapes. It maps FIELDS. It decides
   nothing: which lane a lead is in is _funnelStage's answer, on the board and here, from the same
   extracted bytes. Keep it that way — the moment a rule lives in this function the two surfaces
   have begun to drift again, which is the entire failure this file already carries three scars from. */
function _bView(r){
  if(r._bv) return r._bv;
  var isCov = (r.np !== undefined || r.days !== undefined);
  /* AUCTION IS BLANK FOR LP AND BALLOON ROWS, deliberately. On a dial row `x` is
     `auction or filedDate or filed` — so a fresh lis pendens carries its FILING date there and a
     balloon row carries the note's estimated maturity. Handing either to _saleDays as an auction
     date would invent a countdown the property does not have and drop the lead into URGENT.
     A coverage row already ships `auction` as the auction and nothing else. */
  var auc = isCov ? (r.auction || '') : ((r.lp || r.st === 'BAL') ? '' : (r.x || ''));
  var dys = isCov ? (typeof r.days === 'number' ? r.days : NO_SALE)
                  : (typeof r.d === 'number' ? r.d : NO_SALE);
  /* Arrays of the right LENGTH and nothing else: _funnelStage asks these two questions and only
     these two — "is there a number to dial" and "is there anywhere to write". Length answers both.
     Filling them with the actual numbers would put 1,148 dialable numbers on every coverage row. */
  var nph = isCov ? (r.np || 0) : ((r.p && r.p.length) || 0);
  var v = {
    case: r.c, auction: auc, days: dys,
    phones: new Array(nph), emails: new Array(r.ne || 0),
    sibclaimed: r.sibclaimed || 0, saleBkAct: r.saleBkAct || 0, lpDismissed: r.lpDismissed || 0,
    client: r.client || 0
  };
  try { Object.defineProperty(r, '_bv', {value:v, enumerable:false}); } catch(e){ r._bv = v; }
  return v;
}

/* WHICH BOARD LANE IS THIS LEAD IN. One wrapper, one authority underneath it.
   `oo` short-circuits to OUT: it means the BUILD already held a suppression verdict for this
   person — the case is in optouts.json, it is on the bounced list, or the identity ledger matched
   an email/phone that said stop with no case attached. The board reaches the same verdict through
   its own baked notes; the phone cannot, because a ledger keyed by a hashed address is not
   something notes carry. Answering OUT without asking is therefore not a second classifier, it is
   the same verdict arriving by the only route this surface has — and it errs toward suppression,
   never away from it. */
function funnelOf(r){
  if(!r) return null;
  if(r.oo) return 'out';
  try { return _funnelStage(_bView(r)); } catch(e){ return null; }
}

/* THE WHOLE BOOK, dial queue first. Not de-duplicated here: coverage_rows is handed the crew-wide
   dial list and excludes every case already in it, so the two sets are disjoint by construction. */
/* ONE ROW PER CASE (2026-11-19). "Disjoint by construction" holds at build time only. A Find a number
   lead that gets a number (typed here, pasted, saved on the board, or a teammate's sync) is pushed
   into ROWS by promoteLookups / lkSave / the paste save, and its coverage row stays in COV. Both
   copies were counted, so "Board lanes" read one lead high per saved number (the board said 4,198,
   this page 4,220: 22 saved numbers) and the lead sat in a board-lane list twice, once as TRACE and
   once as dialable. The dial row is the live one; its coverage twin is dropped from the book here. */
function allLeads(){
  if(!COV || !COV.length) return ROWS.slice();
  var inq = {}, k;
  for(k = 0; k < ROWS.length; k++) inq[ROWS[k].c] = 1;
  return ROWS.concat(COV.filter(function(r){ return !(r && inq[r.c]); }));
}

/* MEMOISED, because head() runs it on EVERY paint and the whole book is now 2,297 leads, not the
   dial queue's 400. Measured at 6.6 ms a call on desktop node over a realistic 2,297-lead mix —
   several times that on the handset this page is written for, on every outcome tap. The board
   carries its own comment about a 36.8 ms-per-paint pass being worth deleting; this one is cheaper
   to keep correct than to re-earn.
   INVALIDATED ON TWO THINGS, and it has to be both:
     _FCGEN  — any note write, ours (save) or a teammate's (loadNotes). Lanes turn on touches.
     the DAY  — _saleDays recomputes days-to-auction live, so a tab left open past midnight must
                not keep yesterday's URGENT. Re-keying on the date costs one Date() per paint. */
/* DECLARED HERE, with the cache it guards, rather than beside save(). `var` hoists across the
   whole script so the bump in save() resolves either way — but keeping the counter next to the
   thing it invalidates is what makes the pair reviewable, and it keeps this block testable on
   its own (_funnelparitytest.py evaluates exactly this region). */
var _FCGEN = 0, _FCC = null, _FCCK = '';
function funnelCounts(){
  /* the sale hour is a second edge inside the day: at 9am every sale-day lead leaves its lane */
  var _nw = new Date();
  var key = _FCGEN + '|' + _nw.toDateString() + '|' + (typeof SALE_HOUR === 'number' && _nw.getHours() >= SALE_HOUR) + '|' + ROWS.length + '|' + COV.length;
  if(_FCC && _FCCK === key) return _FCC;
  var c = {}; FUNNEL_ORDER.forEach(function(k){ c[k] = 0; });
  allLeads().forEach(function(r){ var s = funnelOf(r); if(s && c[s] != null) c[s]++; });
  _FCC = c; _FCCK = key;
  return c;
}
function funnelRows(k){
  return allLeads().filter(function(r){ return funnelOf(r) === k; }).sort(function(a, b){
    var ea = (typeof a.e === 'number') ? a.e : -1e9, eb = (typeof b.e === 'number') ? b.e : -1e9;
    if(eb !== ea) return eb - ea;                        /* money first, same rule as the board */
    var da = _bView(a).days, db = _bView(b).days;
    return (da == null ? 99999 : da) - (db == null ? 99999 : db);
  });
}
/* Is this row actually dialable from this page? A coverage row is not, and that is the honest
   answer to give at the top of its card rather than a dead Call button. */
function _dialable(r){ return !!(r && r.p && r.p.length); }
/* syncStatus writes a one-line status into the page. The board targets its own element; here it goes
   to the same #sync line the gate and queueSync already use, so a sync failure is VISIBLE rather than
   swallowed. Guarded because syncPull calls it before #sync exists on the very first paint.
   🔴 DECLARED AFTER the extracted block ON PURPOSE. The block ships its OWN syncStatus (targeting a
   #syncstat element this page does not have), and with two same-name function declarations in one
   script the LATER one wins — this bridge sat above the injection point and was silently dead, the
   same override class as _dialedAfter. Moving it back above the injection point kills it again
   (and _assert_no_dead_overrides now fails the build if anyone tries).
   NB: never write the literal injection placeholder token inside a comment here — Python's
   str.replace substitutes EVERY occurrence, so the whole 18KB block got injected into the middle
   of this very comment once, shredding the page's syntax. */
function syncStatus(msg){ var el=$('sync'); if(el && msg) el.textContent=msg; }

/* ---- gate: same code, same envelope as the board. fcPw is SHARED (same origin) so a phone that
   already unlocked the board never sees this screen. ---- */
/* Envelope must match foreclosure_leads._encrypt_multi EXACTLY:
     {enc:2, it, iv, ct, keys:[{salt, iv, ct}]}
   One random master key encrypts the payload once; that master key is then wrapped under each
   person's code. The wrapped blob is NOT raw key bytes — it is JSON {mk:<base64>, name:<label>},
   so it must be parsed and the mk base64-decoded before it can be imported.
   ⚠️ Codes written in site.codes as `Label = CODE | PHRASE` wrap under CODE + \x1f + PHRASE. This
   single-field gate therefore opens individual codes only; a phrase-protected team code has to be
   entered on the board first (which shares fcPw with this page anyway). */
async function unwrap(code){
  var te=new TextEncoder();
  var km=await crypto.subtle.importKey('raw',te.encode(code),'PBKDF2',false,['deriveKey']);
  var keys=ENC.keys||[];
  for(var n=0;n<keys.length;n++){
    var w=keys[n];
    try{
      var wk=await crypto.subtle.deriveKey(
        {name:'PBKDF2',salt:b2u(w.salt),iterations:ENC.it||200000,hash:'SHA-256'},
        km,{name:'AES-GCM',length:256},false,['decrypt']);
      var blob=await crypto.subtle.decrypt({name:'AES-GCM',iv:b2u(w.iv)},wk,b2u(w.ct));
      var meta=JSON.parse(new TextDecoder().decode(blob));      // {mk, name}
      /* WHO IS CALLING. Each teammate has their OWN access code, and the code's blob carries their
         name — so the page already knows whether this is Alejandro, Jose or Carlos without asking.
         Stamped onto every call/text this device logs, which is what makes the shared registry
         able to say "Carlos called this one 2h ago" instead of an anonymous timestamp. */
      try{ if(meta.name) localStorage.setItem('fcCaller', meta.name); }catch(e){}
      var mk=await crypto.subtle.importKey('raw',b2u(meta.mk),{name:'AES-GCM'},false,['decrypt']);
      var pt=await crypto.subtle.decrypt({name:'AES-GCM',iv:b2u(ENC.iv)},mk,b2u(ENC.ct));
      return JSON.parse(new TextDecoder().decode(pt));
    }catch(e){}
  }
  return null;
}
/* RELEASE EXPIRY (2026-10-12). A Broward / Palm Beach row is in this queue only because its
   bankruptcy check released it, and that release has an end (`bu`, epoch seconds: the PACER clear's
   expiry, at most 48h after the build). A page left open or a decrypted copy cached on this phone
   must not keep dialing it after that, so expired rows leave the queue until the next build. */
function _dropExpired(rows){
  try{ var now=Date.now()/1000;
    return (rows||[]).filter(function(r){ return !(r && r.bu && now > r.bu); });
  }catch(e){ return rows||[]; }
}
/* ...and again while the page stays open: a `bu` that passes mid-session takes the row out of the
   queue now. A lead screen repaints at once; an interactive screen (outcome form) is left alone and
   the next advance() paints from the trimmed ROWS. */
function _expireTick(){
  try{ var n=ROWS.length; ROWS=_dropExpired(ROWS);
    if(ROWS.length!==n && typeof render==='function') render();
  }catch(e){}
}
function b2u(b64){var s=atob(b64),a=new Uint8Array(s.length);for(var i=0;i<s.length;i++)a[i]=s.charCodeAt(i);return a;}

async function boot(){
  loadNotes();
  setInterval(_expireTick, 60*1000);       // release expiry while the page stays open
  document.addEventListener('visibilitychange', function(){ if(document.visibilityState==='visible') _expireTick(); });
  /* A phone freezes a background tab, and the storage events it missed are not replayed. Coming
     back is the moment to read what other tabs wrote before anything here can save over it. */
  document.addEventListener('visibilitychange', function(){
    if(document.visibilityState !== 'visible') return;
    try{ _absorbStored(localStorage.getItem(LS)); }catch(e){}
  });
  /* Say whose page this is BEFORE the code prompt. Two seat pages look identical otherwise, and the
     one thing a caller must never be unsure about is which list is in front of him. */
  if(SEAT && SEAT.w){ try{ document.title='Call Mode · '+SEAT.w;
    var _gh=document.querySelector('.gate h2'); if(_gh) _gh.textContent='Call Mode · '+SEAT.w; }catch(e){} }
  /* PAYLOAD SHAPE. It used to be a bare rows array; it is now {r:rows, x:phoneIndex} so the lookup
     can resolve numbers that are NOT among the dialable rows (67% of them). Accept BOTH shapes —
     an older decrypted copy can still be sitting in this device's cache. */
  var take=function(p){ if(!p) return null;
    if(Array.isArray(p)){ ROWS=_dropExpired(p); PHIDX=null; COV=[]; BKR=[]; return ROWS; }
    /* `b` is the coverage set (2026-09-17). Absent on an older decrypted copy sitting in this
       device's cache, in which case the board lanes count only the dial queue and say so, rather
       than quietly reporting a book two thirds the size of the one on the laptop. */
    ROWS=p.r||[]; PHIDX=p.x||null; COV=p.b||[]; ROWS=_dropExpired(ROWS);
    BKR=Array.isArray(p.bk)?p.bk:[];   /* possible-bankruptcy holds for the Bankruptcy check list */
    DNCALL=Array.isArray(p.n)?p.n:[];   /* every number do-not-call on ANY lead, dial row or not */
    try{ _applySealedSender(p.s); }catch(e){}   /* identity is sealed in the payload, never in the page */
    return ROWS; };
  var saved=null; try{saved=localStorage.getItem('fcPw');}catch(e){}
  if(saved){ var r=await unwrap(saved); if(take(r)){ return start(); } }
  $('go').onclick=async function(){
    var c=$('code').value.trim(); if(!c) return;
    $('gmsg').textContent='Checking…';
    var r=await unwrap(c);
    if(!r){ $('gmsg').textContent='That code did not open this page. If it is new, the page may be cached — close the tab fully and reopen.'; return; }
    try{localStorage.setItem('fcPw',c);}catch(e){}   // unlocking either page unlocks both
    take(r); start();
  };
}
/* THE MORNING WORKER'S QUEUE. `fcCallQueue` is a durable localStorage ledger the worker fills when a
   lead is phone-only — same origin, so this page reads it directly with no new transport. Its own
   comment in the board records why it is durable: "before this, 192 queued calls evaporated with the
   tab and the week produced exactly one dial."
   Entries retire only on a logged call outcome, which is exactly what this page does.

   THIS WAS STILL DEVICE-LOCAL (found 2026-08-23). fcCallQueue lives in the browser that built it —
   the unattended Morning Worker tab on the laptop — and team sync only ever carried `notes`, never
   this array. 333 leads queued in 7 days, 1 dialled: the queue this function reads was empty on
   every phone, every time, because nothing had ever written to ITS localStorage. `.wq` on a case's
   own (synced) note is the fix — see _mergeLead in the extracted sync block below — so union both
   sources here: fcCallQueue for same-device continuity, `.wq` for whatever arrived from a teammate
   or the laptop. */
function workerQ(){
  var s = {};
  try{ (JSON.parse(localStorage.getItem('fcCallQueue')||'[]')||[]).forEach(function(x){ s[x.c]=1; }); }catch(e){}
  /* wqx = wq's retire TOMBSTONE (2026-08-26). The first fix DELETED .wq on retire, but _mergeLead
     is add-only for wq — the other device's surviving copy re-infected this lane on the next pull,
     so a lead someone had already worked came back as "queued" after its cooldown. A deletion
     cannot win an add-only merge; a newer tombstone can. Show a case only when its wq is strictly
     newer than any wqx: re-queueing later still works (new wq > old wqx), and a same-day tie goes
     to the retire — worked today is not offered again today. */
  for(var k in notes){
    var n = notes[k];
    if(k.charAt(0)!=='#' && n && n.wq && !(n.wqx && n.wqx >= n.wq)) s[k]=1;
  }
  return Object.keys(s);
}
function retireFromWorkerQ(caseId){
  try{
    var q = JSON.parse(localStorage.getItem('fcCallQueue')||'[]')||[];
    var n = q.filter(function(x){ return x.c !== caseId; });
    if(n.length !== q.length) localStorage.setItem('fcCallQueue', JSON.stringify(n));
  }catch(e){}
  var nn = notes[caseId];
  if(nn && nn.wq) nn.wqx = today();
}
/* CLIENT-SIDE SUPPRESSION — the read-back the first version was missing.
   Build-time filtering catches opt-outs and stays that existed when the page was BUILT. Everything
   decided since then lives only in notes: a wrong-number logged this morning, a DNC a teammate
   synced an hour ago, a person-level opt-out keyed to an email or phone. Without reading these back,
   the page happily re-serves a lead somebody already disproved — which is how a stranger gets called
   twice and how an opt-out gets violated by the device that recorded it. */
/* Digits of every phone recorded as opted out under a '#number' note key rather than a case.
   The board writes these (optout_sync.py, the STOP-reply loop) and they match no case on their own,
   so without this lookup they suppress nothing at all.

   Deliberately NOT memoized on the notes object's identity, the way the board memoizes
   _optedOutIdentities: mergeNotes assigns `notes[caseId] = merged` IN PLACE, so the object is
   identical after a teammate syncs an opt-out and an identity memo would never invalidate. A stale
   index here means the phone keeps dialing someone who just opted out — precisely what it exists to
   prevent. pool() rebuilds it on every call instead; that is O(notes) once, not per row. */
var _OPTPH = null;
function optPhones(force){
  if(_OPTPH && !force) return _OPTPH;
  var s = {};
  for(var k in notes){
    if(k.charAt(0) !== '#') continue;
    var nn = notes[k] || {};
    if(nn.optout || nn.status === 'DO NOT CONTACT'){
      var dg = k.slice(1).replace(/\D/g,'');
      s[dg] = 1;
      /* a number saved with its country code also matches the lead's 10-digit copy */
      if(dg.length === 11 && dg.charAt(0) === '1') s[dg.slice(1)] = 1;
    }
  }
  _OPTPH = s;
  return s;
}
/* Who is on this phone — set from the access-code blob at unlock (each teammate has their own
   code). Falls back to a neutral label so a touch is never stamped with the wrong person. */
function caller(){
  try{ return localStorage.getItem('fcCaller') || ''; }catch(e){ return ''; }
}
/* Names of teammates whose dials or texts have merged into this phone's notes store.
   PROOF the team key is right and someone else is actively working the same list. Empty means
   either we are truly solo, or the team key does not match — we cannot tell those two apart from
   this side (server holds ciphertext), but seeing NAMES here is the one signal that flips the
   silent-fail into a visible one.

   Bounded to 24h so a phone that once synced with someone months ago does not permanently claim
   "team of 2". */
function _teammatesSeen(){
  var me = caller(), out = {}, cutoff = Date.now() - 86400000;
  try{
    Object.keys(notes || {}).forEach(function(c){
      var n = notes[c] || {};
      (n.touches || []).forEach(function(t){
        var ts = +t.tsu || 0;
        if(ts >= cutoff && t.by && t.by !== me) out[t.by] = 1;
      });
      (n.dials || []).forEach(function(d){
        var ts = +d.tsu || 0;
        if(ts >= cutoff && d.by && d.by !== me) out[d.by] = 1;
      });
    });
  }catch(e){}
  return Object.keys(out);
}
/* THE SHARED REGISTRY, read side. Newest CALL touch on this lead from ANY device, with who made
   it. Team sync merges teammates' notes into the same store, so this sees Carlos's dials too. */
function lastCall(n){
  var best = null;
  ((n && n.touches) || []).forEach(function(t){
    if((t.ch||'') !== 'call') return;
    var ts = +t.tsu || +new Date(t.ts || t.d || 0) || 0;
    if(!ts) return;
    if(!best || ts > best.ts) best = {ts: ts, out: t.out || '', by: t.by || ''};
  });
  ((n && n.dials) || []).forEach(function(d){
    var ts = +d.tsu || 0;
    if(ts && (!best || ts > best.ts)) best = {ts: ts, out: d.oc || '', by: d.by || ''};
  });
  return best;
}
function agoTxt(ms){
  var m = Math.max(0, Math.round((Date.now() - ms) / 60000));
  if(m < 60) return m + 'm ago';
  var h = Math.round(m / 60);
  if(h < 36) return h + 'h ago';
  return Math.round(h / 24) + 'd ago';
}
/* HARD suppression — relationship-ending reasons ONLY (opt-out, DNC, wrong number, dead lead,
   opted-out phone). These block EVERYTHING, including the after-call text. Kept separate from
   the queue cooldown below because the two answer different questions: "may we contact this
   person at all?" versus "is this lead due to be dialled again?". */
function hardSuppressed(r){
  /* HARD NO / opt-out is PERSON-WIDE: walk every case this person owns (r.pcs), not just the row.
     Checked here, which is the predicate screenLead(), afterCall() and the lookup screen all go
     through -- so it is the dial-time gate the 2026-09-02 policy asks for, not only a queue gate. */
  var cs = [r.c].concat(r.pcs || []);
  for(var k = 0; k < cs.length; k++){
    var m = notes[cs[k]] || {};
    if(m.no === 'hard') return 'hard no — do not call';
    if(m.optout || m.status === 'DO NOT CONTACT') return 'opted out';
  }
  var n = notes[r.c] || {};
  if(n.wrongown) return 'wrong number reported';
  if(n.status === 'Dead') return 'dead';
  var ph = optPhones(), p = r.p || [];
  for(var j=0;j<p.length;j++) if(ph[p[j]]) return 'this number opted out';
  return '';
}
/* ═══════════════════ WHY A LEAD IS NOT ON THE LIST — three tiers, 2026-09-10 ═══════════════════
   Returns {k:'hard'|'cool'|'soft'|'', t:<the sentence shown to the caller>}.

   THE TIERS ARE NOT ONE RULE, and collapsing them is what produced "why am I still getting leads
   I already contacted":
     hard — may we contact this person AT ALL? Opt-out, DNC, wrong number, dead, every number bad.
     cool — did we CALL them recently? Full outcome cooldown, in EVERY lane, email included. Once
            you have actually spoken to someone, no lane may re-serve them.
     soft — did we reach them on ANOTHER channel recently? Until today this tier did not exist:
            lastCall() drops every touch whose ch is not 'call', so an emailed lead was, to this
            page, a lead nobody had ever contacted. 684 of 1069 leads had outreach and no call.
            The board has always suppressed on any channel (_lastTouchMs); the phone did not, so
            two surfaces read one notes store and gave opposite answers.

   THE ONE EXEMPTION: soft does not apply in the lane whose own predicate IS that channel. The
   "Emailed / replied" lane exists precisely to CALL the people we emailed; a blanket "any touch
   hides it" would empty the one lane built for the job. A TEXT still hides a lead in the email
   lane — only a lane's own channel is exempt.

   laneK is a PARAMETER, never the module global: head() evaluates eight lanes in a single paint,
   which a global cannot express, and that is exactly how a button came to read 40 while the lane
   behind it held 3. */
function supReason(r, laneK){
  var h = hardSuppressed(r);
  if(h) return {k:'hard', t:h};
  if((r.p||[]).length && nextLivePh(r, 0) < 0) return {k:'hard', t:'every number marked bad'};
  var _n = notes[r.c] || {};
  var _open = _replyOpen(r);
  if(!_open){
    /* A RETIRED SOFT NO is its own tier: not "we called them recently" (cool) and not "we reached
       them on another channel" (soft-by-touch), but "they said no and the one resurface has not
       come" -- it holds EVERY lane, whichever channel the no arrived on. Reported as 'soft' because
       that is what the lane counters and _contactsuptest read it as; the text says why. */
    var _ns = noState(r);
    if(_ns.soft && !_ns.open) return {k:'soft', t:_ns.why};
    var _c = suppressed(r);
    if(_c) return {k:'cool', t:_c};
    /* TIER 3 — reached on another channel. A soft no is handled above (event-driven, no calendar);
       everything else holds for the ordinary contact cooldown. */
    var laneCh = (laneDef(laneK || lane) || {}).ch || '';
    var lo = lastOutreach(r), soft = null;
    var softH = COOL_DEFAULT_H;
    for(var chK in lo){
      if(chK === 'call' || chK === laneCh) continue;   // tier 2 owns 'call'; a lane owns its own
      if((Date.now() - lo[chK].ts) >= softH * 3600000) continue;
      if(!soft || lo[chK].ts > soft.ts) soft = {ch:chK, ts:lo[chK].ts, by:lo[chK].by};
    }
    if(soft) return {k:'soft', t:'we already sent a ' + soft.ch + ' ' + agoTxt(soft.ts)
                                 + (soft.by ? ' — ' + soft.by : '')};
  }
  return {k:'', t:''};
}
/* TIER 2 only — a call or a dial. Kept as its own function because afterCall(), _teammateCall()
   and the registry all ask specifically "have we CALLED this person", which is a different
   question from "have we contacted them". */
/* ═══════════════ THE NO POLICY (decided 2026-09-02, built 2026-09-25) ═══════════════
   HARD NO ("stop calling me") -> n.no='hard': permanent, person-keyed, hardSuppressed() above.
   SOFT NO ("we're set, thanks") -> n.no='soft': RETIRED from rotation. Not a cooldown -- the
   30-day calendar window is dead. Exactly ONE deliberate, event-driven resurface:
     - the lead HAD a sale date when the no was logged (noWasLp=false) -> dialable at T-14;
     - the lead was LP / no date (noWasLp=true) -> dialable the day a sale date APPEARS
       (this branch is why the feature is not dead for the 1,100+ LP rows).
   Any outcome logged on the resurfaced serve spends it (n.resurf=1); after that, retired for good.
   A legacy note (status 'Not interested', no `no` field) is read as a soft no whose noWasLp is
   "has no date now" -- so an old no on a dateless lead stays retired instead of returning on
   day 31, which is the exact thing _cm_notint_spec.js's last case asserts. */
function _wasLp(r){ return !(typeof r.d === 'number' && r.d < 9999) || !!r.lp; }
function noState(r){
  var cs = [r.c].concat(r.pcs || []), soft = null;
  for(var k = 0; k < cs.length; k++){
    var n = notes[cs[k]] || {};
    if(n.no === 'hard') return {hard:true, soft:false, open:false, why:'hard no — do not call'};
    if(n.no === 'soft' || (!n.no && n.status === 'Not interested')){ if(!soft) soft = n; }
  }
  if(!soft) return {hard:false, soft:false, open:false, why:''};
  var wasLp = (soft.no === 'soft') ? !!soft.noWasLp : _wasLp(r);
  var d = (typeof r.d === 'number') ? r.d : 9999;
  var open = false;
  if(!(soft.resurf > 0)){
    open = wasLp ? (d < 9999 && !r.lp) : (d >= 0 && d <= 14);
  }
  var why = (soft.resurf > 0) ? 'soft no — resurfaced once already, retired'
          : wasLp ? 'soft no — retired until a sale date appears'
          : 'soft no — retired until 14 days before the sale';
  return {hard:false, soft:true, open:open, why:why};
}
function suppressed(r){
  var h = hardSuppressed(r);
  if(h) return h;
  var ns = noState(r);
  if(ns.soft){
    if(!ns.open) return ns.why;
    return '';          // the ONE resurface: served now, whatever the cooldown clock says
  }
  /* Every number this lead has is marked dead — there is nothing left to dial, so it must leave the
     queue rather than serve a card whose only buttons are dead numbers. Counted in the visible
     hidden tally like every other suppression (NO SILENT CAPS), and reversible: badnum_audit.py
     restores the mark and the lead comes straight back. */
  if((r.p||[]).length && typeof nextLivePh === 'function' && nextLivePh(r, 0) < 0) return 'every number marked bad';
  var n = notes[r.c] || {};
  /* ALREADY WORKED — by me OR by a teammate. Without this, Carlos logs a call, the note syncs to
     this phone, and the lead still sits in the queue waiting to be dialled a second time by the
     other guy. The cooldown is the SAME outcome-aware one the board honours (logOutcome writes
     n.cooldownH: no-answer comes back tomorrow, a real conversation waits longer), so the two
     surfaces can never disagree about whether a lead is due.
     QUEUE-ONLY. This branch must never gate the after-call text: the call HE JUST LOGGED is
     inside its own cooldown by definition, so using suppressed() there read back "called 0m ago
     by Alejandro · Do not text" — his own dial blocking the missed-call text, the single best
     moment to send one (2026-08-19 field report). afterCall gates on hardSuppressed(). */
  var lc = lastCall(n);
  if(lc){
    /* A 'pending' dial is one we started and never tagged. Short hold, read from here rather than
       from n.cooldownH, so an abandoned dial is retryable today and nothing syncs. */
    var coolH = (lc.out === 'pending') ? PENDING_HOLD_H
              : ((typeof n.cooldownH === 'number' && n.cooldownH >= 0) ? n.cooldownH : COOL_DEFAULT_H);
    /* NO MEANS NO, retroactively. Every notint logged BEFORE 2026-09-02 carries the old 72h in
       its stored cooldownH, so raising the outcome table alone would have left every already-
       collected "no" cycling back every three days until someone re-logged it. The STATUS is the
       durable fact; read it directly and hold the same 30 days the new logs get. */
    if(n.status === 'Not interested' && coolH < 720) coolH = 720;
    if((Date.now() - lc.ts) < coolH * 3600000){
      return 'called ' + agoTxt(lc.ts) + (lc.by ? ' by ' + lc.by : '')
           + (lc.out ? ' · ' + lc.out : '');
    }
  }
  /* ONE HUMAN, MANY CASE ROWS. Suppression was case-keyed, and the feeds routinely carry the
     same person twice -- an HOA case and a bank case on one condo, or two properties in the LP
     lane. Calling row A logged the outcome on A while row B kept serving the identical human as
     a fresh lead ("why am I still getting the same people"). r.pcs is the person's OTHER case
     list, stamped at build for exactly this; read it. Sibling notes arrive over the same sync,
     so this also covers Carlos having called the person on the sibling case. */
  if(r.pcs && r.pcs.length){
    for(var si=0; si<r.pcs.length; si++){
      var sc = r.pcs[si];
      if(!sc || sc === r.c) continue;
      var sn = notes[sc] || {};
      var slc = lastCall(sn);
      if(!slc) continue;
      var sCool = (typeof sn.cooldownH === 'number' && sn.cooldownH >= 0) ? sn.cooldownH : COOL_DEFAULT_H;
      if(sn.status === 'Not interested' && sCool < 720) sCool = 720;
      if((Date.now() - slc.ts) < sCool * 3600000){
        return 'same person called ' + agoTxt(slc.ts) + (slc.by ? ' by ' + slc.by : '')
             + (slc.out ? ' · ' + slc.out : '') + ' (their case ' + sc + ')';
      }
    }
  }
  return '';
}
/* Do-Not-Text is text-only and must NOT hide a lead from CALLING — but a number on it should not be
   the one we put first. Kept separate from suppressed() on purpose. */
function dntSet(){
  try{ return new Set(JSON.parse(localStorage.getItem('fcDNT')||'[]')); }catch(e){ return new Set(); }
}
/* ── DEAD NUMBERS — `badph`, the field the MORNING WORKER already writes ─────────────────────────
   The worker's "bad number" control appends the digits to notes[case].badph and its card filter
   drops them (_workerCard). Call Mode never read it, so a number retired on the laptop was still
   dialled from the phone — and now that this page has its own "Bad number" outcome, both surfaces
   must mean the same thing. Same field, one vocabulary.

   WHY NOT FILTER r.p INTO A NEW ARRAY: phIdx indexes r.p AND the parallel rank array r.r, and
   render() re-reads cur from pool() on every paint. Handing back a filtered CLONE would give `cur`
   a new identity each render and silently drop cur._rcStay — the "Stay on this lead" override —
   putting the already-called takeover into a loop. So the arrays stay intact and we simply never
   LAND on a dead index. Same result, none of the index drift.

   ⚠️ This mark is destructive and effectively permanent (badnum_audit.py exists because the worker's
   version fired 61 times in one day, 20 inside a single minute, and killed a live number belonging
   to an owner who texted in that evening asking to sell). Hence the confirm in screenOutcome and the
   fact that nothing here ever DELETES a number — it is skipped, and badnum_audit.py can restore it. */
function badSet(r){
  var out = {};
  try{
    ((notes[r.c]||{}).badph||[]).forEach(function(b){
      var d = String(b).replace(/\D/g,''); if(d) out[d] = 1;
    });
  }catch(e){}
  return out;
}
function isBadPh(r, ix){
  var p = (r.p||[])[ix]; if(!p) return false;
  return !!badSet(r)[String(p).replace(/\D/g,'')];
}
/* First dialable index at or after `from`, or -1 when every remaining number is dead. */
function nextLivePh(r, from){
  var p = r.p||[], bad = badSet(r);
  for(var k = Math.max(0, from|0); k < p.length; k++){
    if(!bad[String(p[k]).replace(/\D/g,'')]) return k;
  }
  return -1;
}

/* pool() is the ONE place suppression is evaluated. Everything else reads what it left behind.

   Two reasons this is not just tidiness. First, `suppressed()` depends on the opt-out phone index,
   which must be rebuilt from live notes — a caller that skipped the rebuild would silently judge a
   lead against a stale index and keep dialing someone who just opted out. Second, head() used to run
   its own full pass over ROWS to count hidden leads, doubling the per-paint cost for a number pool()
   already knew. Both problems disappear if there is exactly one evaluator. */
var _SUPN = 0;
/* TIER 3 gets its OWN counter. "Suppressed for a compliance reason or already called" and "we
   emailed them on Tuesday" are different facts and must never share a number — the same rule that
   already keeps _SEATN and _CLMN separate. */
var _SUPT = 0;
/* Per-lane {raw, net} counts, filled by pool() in one pass so head()'s buttons and the list behind
   them are the same number. */
var _LANEN = {};
/* ONE NUMBER, BOTH SURFACES. The board has defaulted to 72h since it shipped (_workerEligible,
   _laneStats); this page defaulted to 24 in three places. 433 of 1069 leads carry no stored
   cooldownH at all — every lead nobody has logged an outcome on — so they came back on the phone
   two days before the board agreed they were due. This is the FALLBACK only: the per-outcome table
   (CALL_OUTCOMES) is unchanged and a no-answer still returns tomorrow, which is deliberate. */
var COOL_DEFAULT_H = 72;
/* A dial with no logged outcome is an ATTEMPT, not a contact. It must hold the lead briefly (a
   double-tap, or the other caller dialing the same second) and it must be retryable the same day.
   It must NOT be written to n.cooldownH: that field is the CONTACT cooldown, it syncs to the board
   on a bare-date tie, and the board's clock never reads dials — so a 6 written there suppressed
   nothing there, it just sat on the note and rescaled the NEXT real outcome. Read-side only now. */
var PENDING_HOLD_H = 6;
/* Case ids that got at least one logged outcome this session. Deduped, because a lead dialled on
   three numbers is one lead worked, not three. */
var _WORKED = [];
/* THE buy-box predicate — one function, used by both the lane and the button count. Those were
   two identical inline copies with a comment promising they could never disagree; a promise kept
   by hand is a promise that breaks the first time only one copy is edited, and adding the
   tax-deed test was exactly that edit. */
function isBuyBox(r){ return !!r.bb && r.bbs !== 'UNDERWATER' && !r.bbtd; }
/* BALLOON LANE (2026-09-08) — hardmoney_balloon.py rows (st:'BAL'): an LLC investor whose hard-money
   note is at/near its est. 24-month wall. Different desk, different script (SCRIPT.bal), different
   card (_balCard). Never in soon/lp: those are homeowner lanes and would read them the rescue script. */
function isBalloon(r){ return r.st==='BAL'; }
/* ═══════════════ LANES (2026-09-09) — one table, one predicate per button ═══════════════
   r.d is FROZEN at build (the "9999 days out" bug the board already fixed with _saleDays); a page
   left open past midnight would keep a passed sale in Urgent. Recompute from the baked date string
   r.x with the board's own regex. LP rows have no sale date and BAL rows count down to maturity on
   r.d — neither goes through liveDays. */
/* The board's sale-hour rule, reached through a typeof guard: _heldToday arrives with the extracted
   funnel block, and a page built without it (the suites' stub pages) must still paint its lanes. */
function _heldNow(x){ return typeof _heldToday === 'function' && _heldToday(x); }
function liveDays(r){
  if(r.lp || isBalloon(r)) return null;
  var m = String(r.x||'').match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})/);
  if(!m) return (typeof r.d==='number' && r.d<9000) ? r.d : null;
  var t=new Date(+m[3],+m[1]-1,+m[2]), td=new Date(); td.setHours(0,0,0,0);
  var d=Math.round((t-td)/864e5);
  /* Sale morning past the sale hour reads as held (-1), the board's own rule: _heldToday is lifted
     from the template with the clock block, so the phone and the board flip at the same minute. */
  return (d===0 && _heldNow(r.x)) ? -1 : d;
}
/* ═════════════ WHAT COUNTS AS "WE ALREADY CONTACTED THIS PERSON" (2026-09-10) ═════════════
   Byte-for-byte the board's own vocabulary, tracker_template.html:3780. `worker` is deliberately
   ABSENT: a morning-batch worked/skipped breadcrumb is TRIAGE, not a message to a human — the
   board even gives a skip its own separate 24h. Counting it would suppress leads nobody wrote to. */
var OUTREACH_CH = {call:1, text:1, email:1, letter:1, door:1};
/* INBOUND is THEIR contact with US, not ours with them. _markReplied writes {ch:'email',
   out:'OWNER REPLIED'} and the phone's own reply button writes a 'text' touch reading
   "THEY REPLIED (inbound)". Treating either as outreach buries every lead who wrote back, for
   three days, on the strength of their own reply — the exact inversion the board's _replyWaiting
   exists to prevent. Same /replied|inbound/ convention isEmailFU already uses. */
function _inbound(t){ return /replied|inbound/i.test(String((t && t.out) || '')); }
/* Newest OUTBOUND touch per channel, across this case AND every sibling case of the same person
   (r.pcs — one human, many case rows, same reason the call cooldown already walks it).
   Returns {ch: {ts, by, out, c}}. One pass, because this now runs per row per lane per paint. */
function lastOutreach(r){
  var best = {}, cs = [r.c].concat(r.pcs || []);
  for(var k=0;k<cs.length;k++){
    var T = (notes[cs[k]] || {}).touches || [];
    for(var j=0;j<T.length;j++){
      var t = T[j];
      if(!OUTREACH_CH[t.ch] || _inbound(t)) continue;
      var ts = +t.tsu || +new Date(t.ts || t.d || 0) || 0;
      if(!ts) continue;
      var b = best[t.ch];
      if(!b || ts > b.ts) best[t.ch] = {ts:ts, by:t.by||'', out:t.out||'', c:cs[k]};
    }
  }
  return best;
}
/* THEY ANSWERED US. A reply inverts the whole rationale of a cooldown: it exists so we do not
   pester someone we just contacted, and a person who wrote back is asking to be called. Open until
   we send something outbound after their reply. Mirrors the board's _replyWaiting without its
   MAILLOG dependency, which this page does not have. Bypasses the cooldowns ONLY — an opt-out,
   a DNC or a wrong number still hides the lead, because those are not about timing. */
function _replyOpen(r){
  var cs = [r.c].concat(r.pcs || []);
  for(var k=0;k<cs.length;k++){
    var n = notes[cs[k]] || {};
    if(!n.replied) continue;
    var w = +new Date(n.replied) || 0;
    if(!w) return true;
    var answered = (n.touches||[]).some(function(t){
      if(!OUTREACH_CH[t.ch] || _inbound(t)) return false;
      return (+t.tsu || +new Date(t.ts || t.d || 0) || 0) > w;
    });
    if(!answered) return true;
  }
  return false;
}
/* Any touch on THIS case or a sibling case (r.pcs) inside `days`, matching pred(touch, note). */
function _touchesWithin(r, days, pred){
  var cut=Date.now()-days*86400000, cases=[r.c].concat(r.pcs||[]);
  for(var k=0;k<cases.length;k++){ var n=notes[cases[k]]||{}, T=n.touches||[];
    for(var j=0;j<T.length;j++){ var ts=+T[j].tsu||+new Date(T[j].ts||T[j].d||0)||0;
      if(ts>=cut && pred(T[j],n)) return true; } }
  return false;
}
/* WORKER lane: this morning's queue, plus anything the worker actually touched in the last 7 days.
   workerQ() is the ONE authority on "queued" — it already unions this device's fcCallQueue with the
   synced .wq flag and honours the .wqx retire tombstone, so re-deriving that here would be a second
   copy of a rule this codebase has already broken twice. Cached per pool() pass: it parses
   localStorage, and this predicate runs once per row per lane count. */
var _WQSET = null;
function wqSet(){ if(_WQSET) return _WQSET;
  var s={}; try{ workerQ().forEach(function(c){ s[c]=1; }); }catch(e){}
  _WQSET=s; return s; }
function isWorker(r){
  if(wqSet()[r.c]) return true;
  return _touchesWithin(r, 7, function(t){ return t.ch==='worker'; });
}
/* EMAIL lane: warm follow-up — the owner replied, or an outreach email went out in the last 30 days. */
function isEmailFU(r){
  var n=notes[r.c]||{};
  if(n.replied) return true;
  return _touchesWithin(r, 30, function(t){ return t.ch==='email' || /replied|inbound/i.test(t.out||''); });
}
function _dayLane(r, lo, hi){ if(r.lp || isBalloon(r)) return false;
  var d=liveDays(r); return d!==null && d>=lo && d<=hi; }
/* `ch` marks the two lanes whose predicate IS a channel. supReason exempts a lane from the soft
   (other-channel) tier for its OWN channel only — the Emailed lane exists to call the people we
   emailed, so suppressing them there would empty the one lane built for the job. A TEXT still
   hides a lead in the email lane. Every other lane has no `ch` and is exempt from nothing. */
/* 3-DAY (Jesse, 2026-09-16): sale within 3 BUSINESS days, equity at face value (county value above
   the debt as posted), case filed 2024+. Python twin: three_day.is_three_day() — keep in step. */
function _bizDays(r){
  var m = String(r.x||'').match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})/); if(!m) return null;
  var t=new Date(+m[3],+m[1]-1,+m[2]), cur=new Date(); cur.setHours(0,0,0,0);
  if(t<cur || _heldNow(r.x)) return -1;
  var n=0; while(cur<t){ cur.setDate(cur.getDate()+1); if(cur.getDay()>0 && cur.getDay()<6) n++; }
  return n;
}
function _caseYear(c){ c=String(c||'').toUpperCase(); var m;
  if((m=c.match(/^(\d{4})-\d/))) return +m[1];
  if((m=c.match(/^[A-Z]{4}-(\d{2})-/))) return 2000+(+m[1]);
  if((m=c.match(/^50(\d{4})[A-Z]{2}/))) return +m[1];
  return 0; }
function isThreeDay(r){
  if(r.lp || isBalloon(r)) return false;
  var b=_bizDays(r); if(b===null || b<0 || b>3) return false;
  var owed=(+r.py||0)||(+r.jg||0); if(!(+r.v>0) || !(owed>0) || +r.v<=owed) return false;
  return _caseYear(r.c) >= 2024;
}
/* EQUITY LANE (2026-11-04, Alex: "create a section on the call mode where its for leads that have
   equity"). The STRICT reading: the bake's equity card says a figure may be spoken (eqc.q =
   equity_state.card() may_quote: the recorded chain was traced clear/priced AND a real judgment is
   posted, never a tax-deed opening bid) and that figure is positive (eqc.n > 0), OR the recorded-debt
   tier below (isRecordedEquity, 2026-11-11). Any other traced chain with no judgment (eqc.f only), an
   unpriced ceiling and the scraped `e` percentage are NOT equity here:
   unknown equity is not equity. Homeowner lane, so balloon (investor) rows stay out. It is a lane
   predicate and nothing else: pool() still runs supReason() (opt-out, Dead, stay, DNC, diligence,
   already called), the seat split and the claim filter on it like every other lane, and the build's
   call_rows gates ran before any row reached this page. Sorted soonest sale first in _freshFirst. */
function isEquity(r){
  if(!r || isBalloon(r)) return false;
  var c = r.eqc;
  return !!(c && ((c.q && typeof c.n === 'number' && c.n > 0) || isRecordedEquity(r)));
}
/* RECORDED-DEBT TIER (2026-11-11, Alex: "absolutely go on"). A lender's filed case (no judgment yet)
   whose lien chain is verified and priced: value less the RECORDED debt is above zero. It joins the
   Has equity lane so it gets called. It is never a figure to say: eqc.q stays 0, the Money line and
   the equity card say "recorded debt only, do not quote a number", and nothing here reaches a script. */
function isRecordedEquity(r){
  var c = r && r.eqc;
  return !!(c && !c.q && c.r && typeof c.rn === 'number' && c.rn > 0);
}
/* VERIFIED 30%+ (2026-11-28, Alejandro: "the name of the owner and the address is the only thing i need
   and knowing if its a verified equity and has preferably more than 30% of equity completely deep dived
   into whats owed"). Same verified test as Has equity (isEquity: a priced chain, net above zero), plus
   net / value >= 30%. Net is the judgment-backed figure when quotable (eqc.n) or the recorded-debt net
   (eqc.rn) otherwise; value is the card's own basis (eqc.b). Unknown never counts as 30%. */
function _eqPct(r){
  var c = r && r.eqc;
  if(!c || !(c.b > 0)) return null;
  var n = c.q ? c.n : (c.r ? c.rn : null);
  return (typeof n === 'number') ? n / c.b : null;
}
function isEq30(r){ return isEquity(r) && (_eqPct(r) || 0) >= 0.30; }
var LANES = [
  {k:'d3',     lbl:'3-DAY',             pred:isThreeDay, hide0:true},
  {k:'email',  lbl:'Emailed / replied', pred:isEmailFU,  hide0:true, ch:'email'},
  {k:'worker', lbl:'Worker',            pred:isWorker,   hide0:true, ch:'worker'},
  {k:'urgent', lbl:'Urgent 0-7',        pred:function(r){ return _dayLane(r,0,7); },   hide0:true},
  {k:'soon',   lbl:'Sale soon 8-45',    pred:function(r){ return _dayLane(r,8,45); },  hide0:false},
  {k:'late',   lbl:'46+ days',          pred:function(r){ return _dayLane(r,46,9998); }, hide0:true},
  {k:'lp',     lbl:'Lis pendens',       pred:function(r){ return !!r.lp && !isBalloon(r); }, hide0:false},
  {k:'bal',    lbl:'Balloon',           pred:isBalloon,  hide0:true},
  {k:'bb',     lbl:'Buy-box',           pred:isBuyBox,   hide0:true},
  /* Before 'all' and after the date lanes on purpose: _openCase() takes the FIRST lane holding a
     lead, so a lead opened from the board still lands in its date lane. head() draws this button
     second, right after All lanes. */
  {k:'eq',     lbl:'Has equity',        pred:isEquity,   hide0:false},
  /* ALL LANES (call workflow spec section 3): the union of the lanes above, once per case. Appended
     LAST so the "open this lead from a board list" search finds a specific lane first. It carries
     no `ch`, so supReason() applies the ordinary neutral channel context: matching the email lane
     does NOT earn the email-lane exemption here. */
  {k:'all',    lbl:'All lanes',         pred:function(r){
      for(var q=0;q<LANES.length;q++){ if(LANES[q].k !== 'all' && LANES[q].pred(r)) return true; }
      return false; }, hide0:false}
];
function laneDef(k){ for(var q=0;q<LANES.length;q++) if(LANES[q].k===k) return LANES[q]; return laneDef('soon'); }
/* ══════════════════ TEAM SEATS — two phones, one list, nobody dialled twice ══════════════════
   fcSeat = {n: <how many callers>, i: <which one am I, 0-based>, w: <my name>}. Absent or n<=1
   means solo and every filter below is a no-op, so a lone caller sees exactly what he saw before.

   THE PARTITION IS THE DEFENCE. r.sb is a stable 0-11 bucket of the case number stamped at build
   (see call_rows); rows of one household (person key, street line + ZIP, phone) share their
   group's bucket (_seat_by_household). With n seats I take the buckets where sb % n === i, so with two phones the
   same lead is NEVER in both queues at once. Nothing is negotiated, so there is nothing to race
   and nothing to be offline for.

   THE CLAIM IS THE EXCEPTION HANDLER. It rides the existing encrypted note sync, which pulls
   every 45s, so it CANNOT be the primary defence — two people opening the same lead inside the
   same 45 seconds both see it unclaimed. It exists for deliberate out-of-lane work and for
   "he's already on the phone with this one", and it is advisory: it greys and warns, it does not
   lock anyone out.

   CLAIMS EXPIRE. A claim with no TTL turns one abandoned tap into a lead nobody may ever call
   again — the silent-suppression failure this codebase keeps re-learning. 90 minutes, and an
   outcome clears it outright. */
var SEAT_TTL_MS = 90*60*1000, SEAT_ALL = false;
/* A number you found and saved from Whitepages belongs to the device that did that work for one
   visit. Case-number seat buckets are for dividing the scraped queue; they must not stop the person
   who just found a real number from opening the prospect. Device-local (never team-synced), expires
   when the caller advances to another lead or after 90 minutes, and does not bypass a live teammate
   claim or any suppression. */
var _WPWORK_KEY = 'fcWpWork';
function _wpWorkRead(){
  try{ var x=JSON.parse(localStorage.getItem(_WPWORK_KEY)||'{}'); return x && typeof x==='object' && !Array.isArray(x) ? x : {}; }
  catch(e){ return {}; }
}
function _wpWorkMine(c){
  if(!c) return false;
  var w=_wpWorkRead()[c], d='';
  if(!w || !w.ts || Date.now()-w.ts<0 || Date.now()-w.ts>SEAT_TTL_MS) return false;
  try{ d=(typeof _deviceId==='function') ? _deviceId() : ''; }catch(e){ return false; }
  return !!d && w.d===d && w.by===caller();
}
function _wpWorkTake(c){
  if(!c) return;
  try{
    var d=(typeof _deviceId==='function') ? _deviceId() : '';
    if(!d) return;
    var x=_wpWorkRead(), now=Date.now();
    Object.keys(x).forEach(function(k){ if(!x[k] || !x[k].ts || now-x[k].ts>SEAT_TTL_MS) delete x[k]; });
    x[c]={d:d, by:caller(), ts:now};
    var ks=Object.keys(x); while(ks.length>30) delete x[ks.shift()];
    localStorage.setItem(_WPWORK_KEY, JSON.stringify(x));
  }catch(e){}
}
function _wpWorkRelease(c){
  try{ var x=_wpWorkRead(); if(x[c]){ delete x[c]; localStorage.setItem(_WPWORK_KEY, JSON.stringify(x)); } }catch(e){}
}
/* Baked seat wins outright. fcSeat is shared per-origin with the other seat's page, so a value
   left there by an old test could otherwise hide EVERYTHING on a page that already holds one half. */
function _seat(){ if(SEAT) return SEAT;
    try{ var s=JSON.parse(localStorage.getItem('fcSeat')||'{}');
    return (s && s.n>1 && s.i>=0 && s.i<s.n) ? s : null; }catch(e){ return null; } }
function _seatSet(n, i, w){
  if(SEAT) return;                                   // fixed at build; nothing on the phone may move it
  if(!n || n<=1){ localStorage.removeItem('fcSeat'); }
  else localStorage.setItem('fcSeat', JSON.stringify({n:n, i:i, w:(w||'').slice(0,18)}));
  i=0; try{ render(); }catch(e){}
}
function _seatMine(r){ if(r && _wpWorkMine(r.c)) return true;
  var s=_seat(); if(!s || SEAT_ALL) return true;
  if(typeof r.sb !== 'number') return true;    // unstamped row (older build) -> visible to all,
  return (r.sb % s.n) === s.i; }               // never silently dropped from every queue at once
/* Who holds a live claim on this case, or '' — MY OWN claim never counts against me. */
function _clmOwner(c){
  var nt = notes[c]; if(!nt || !nt.clm) return '';
  var k = nt.clm; if(!k.d || k.d === (typeof _deviceId==='function' ? _deviceId() : '')) return '';
  /* AN OUTCOME ENDS THE CLAIM. Checked against the fields this page actually writes — n.status
     and a logged call via lastCall() — not against invented ones. Written as nt.out/nt.outcome
     first, which no code path ever sets, so the branch could never fire and the claim would have
     hung on for the full TTL after the lead was already worked. suppressed() would have hidden
     the row anyway, so nothing would have LOOKED wrong; it would just have quietly held a lead
     out of the other caller's "show all" for 90 minutes. */
  if(nt.status) return '';
  try{ if(typeof lastCall==='function' && lastCall(nt)) return ''; }catch(e){}
  var age = Date.now() - (+k.t || 0);
  if(age < 0 || age > SEAT_TTL_MS) return '';               // stale, or a skewed clock
  return k.w || 'a teammate';
}
/* Stake a claim the moment a lead is opened, and let the normal debounced push carry it. */
function _clmTake(c){
  if(!c || !_seat()) return;
  var s=_seat(); notes[c] = notes[c] || {};
  var mine = notes[c].clm;
  if(mine && mine.d === _deviceId() && (Date.now()-(+mine.t||0)) < 60000) return;  // already fresh
  if(_clmOwner(c)) return;                                  // do not steal a live claim
  notes[c].clm = {d:_deviceId(), t:Date.now(), w:(s.w||'seat '+(s.i+1))};
  try{ saveNotes(); }catch(e){}
  try{ if(typeof syncPushSoon==='function') syncPushSoon(); }catch(e){}
}
/* ═══════════════ TEAM WATCH — say it out loud when a teammate works a lead ═══════════════
   Everything needed to KNOW a lead was already called was already here: every dial and text
   writes `by: caller()`, suppressed() computes "called 3m ago by Carlos · No answer", and
   screenRegistry() lists the whole log split mine-vs-team.

   All of it was PULL. Nothing ever told him. syncPull merges a teammate's calls every 45s and
   says nothing — only an opt-out violation toasts — so the only way to learn Carlos had worked
   twenty leads was to go looking for a screen that says so. A recognition system nobody is
   notified by is a filing cabinet.

   Two things get announced, and the second is the one that matters:
     1. A quiet running tally: "Carlos logged 3 calls".
     2. THE LEAD ON HIS SCREEN RIGHT NOW. If a merge lands an outcome on the exact card he is
        reading, he is about to dial someone his cousin just hung up with. That is the whole
        double-dial problem, in the one moment where a count in a header is useless.

   Dedup is by case+timestamp so a lead re-merged on every 45s tick announces ONCE. The very
   first load seeds the seen-set silently — otherwise opening the page after a day off would
   announce two hundred calls as if they had just happened. */
var _TW_SEEN = 'fcTeamSeen', _TW_INIT = 'fcTeamSeenInit';
function _twSeen(){ try{ return new Set(JSON.parse(localStorage.getItem(_TW_SEEN)||'[]')); }
  catch(e){ return new Set(); } }
function _twSave(s){ try{ var a=Array.from(s); localStorage.setItem(_TW_SEEN,
  JSON.stringify(a.slice(-800))); }catch(e){}   // bounded: this grows forever otherwise
}
function teamWatch(){
  var me = caller(), seen = _twSeen(), first = !localStorage.getItem(_TW_INIT), fresh = [];
  Object.keys(notes || {}).forEach(function(c){
    var lc = null; try{ lc = lastCall(notes[c]); }catch(e){}
    if(!lc || !lc.by) return;
    if(me && lc.by === me) return;                        // my own work is not news
    var k = c + '|' + lc.ts;
    if(seen.has(k)) return;
    seen.add(k);
    if(first) return;                                     // seed silently on the first load
    if(Date.now() - lc.ts > 6*3600000) return;            // absorb anything genuinely old
    fresh.push({c:c, by:lc.by, out:lc.out, ts:lc.ts});
  });
  _twSave(seen);
  if(first){ localStorage.setItem(_TW_INIT, '1'); return 0; }
  if(!fresh.length) return 0;

  /* THE ONCE-PER-SESSION SEAT NAG. If a teammate's dial just merged in and we have NO seat,
     both phones are reading the same queue — the exact bug the seat split exists to prevent.
     Fire ONCE per session (not per tick) so it prompts but does not become the nag-of-the-day.
     Guarded on presence of a team key so a lone-caller on an old note dump never sees this. */
  try{
    var _nag = 'fcSeatNagShown';
    if(!_seat() && !sessionStorage.getItem(_nag) && localStorage.getItem('fcTeamKey')){
      sessionStorage.setItem(_nag, '1');
      var _by = fresh[0].by || 'A teammate';
      /* PLAIN TEXT — toast() sets textContent, so this line used to render the literal characters
         "&#9888;" and "&mdash;" on the phone instead of the warning sign and the dash. */
      toast('⚠ ' + _by + ' is dialing this same list — set your SEAT so you '
          + 'never double-dial. Tap the top bar to split.', {bad:true, ms:12000});
    }
  }catch(e){}

  /* THE CARD HE IS LOOKING AT is teamRecheck()'s job, not this one's — it already owns that
     moment with a full takeover: "ALREADY CALLED", who, when, the outcome, a 3s countdown and a
     STAY button. Re-toasting over it would be two warnings for one event.
     What teamRecheck could not do is FIRE ON ITS OWN. It was wired only to visibilitychange, so
     it caught the return from the dialer and nothing else: sit reading a card for two minutes
     while Carlos works that same lead, and the 45s pull lands his outcome in notes with the
     screen unchanged. Handing it the background tick is the whole fix. */
  var here = cur && fresh.filter(function(f){ return f.c === cur.c; })[0];
  if(here){ try{ teamRecheck(); }catch(e){} }
  var others = fresh.filter(function(f){ return !here || f.c !== here.c; });
  if(others.length){
    var names = {}; others.forEach(function(f){ names[f.by] = (names[f.by]||0)+1; });
    var bits = Object.keys(names).map(function(w){
      return esc(w) + ' ' + names[w] + ' call' + (names[w]===1?'':'s'); });
    try{ toast('&#128100; ' + bits.join(' &middot; ') + ' &mdash; already handled, pulled from your queue',
        {ms:6000}); }catch(e){}
  }
  return fresh.length;
}
/* ════════ ALREADY-CALLED RECHECK — the one gap in the team defence (2026-09-02) ════════
   The seat partition stops the same lead being in two queues; the claim greys a lead a teammate
   just opened; suppressed() drops worked leads from the NEXT pool() pass. What nothing covered:
   the lead ALREADY PAINTED on this screen when the teammate's outcome arrives. visibilitychange
   ran syncPull -> loadNotes() and then went silent, so Alejandro comes back from one call, the
   merge quietly writes "Carlos called this lead 3 minutes ago" into notes, and the person still
   filling his screen gets dialled a second time. Field report 9/1: "we clash on repetitive
   clients... it should say this person has already been called today, and move on."

   teamRecheck() runs after every merge AND at screenLead paint. A teammate call inside the
   cooldown paints an amber takeover with WHO and WHEN and auto-advances after 3.5s — tap STAY to
   keep the lead (deliberate revisits are legitimate; silent auto-anything is how leads vanish).

   MY OWN dials never trigger it: logging outcome then "Try their next number" returns to
   screenLead on the SAME lead, now inside its own cooldown — auto-skipping there would rip a
   multi-number sequence away mid-lead. Skip only when the last call's `by` is a DIFFERENT name
   (or blank-but-not-me is impossible: `by` is stamped from caller() on every dial). */
var _rcTimer=null;
function _teammateCall(r){
  /* Checks the lead AND every sibling case of the same person -- the takeover exists to stop a
     human being double-dialled, and the human does not care which of their case numbers the
     first call was logged under. */
  var cases=[r.c].concat(r.pcs||[]);
  for(var ci=0; ci<cases.length; ci++){
    var n=notes[cases[ci]]||{}, lc=(typeof lastCall==='function')?lastCall(n):null;
    if(!lc || !lc.by || lc.by===caller()) continue;
    var coolH=(typeof n.cooldownH==='number' && n.cooldownH>=0)?n.cooldownH:COOL_DEFAULT_H;
    if(n.status==='Not interested' && coolH<720) coolH=720;
    if((Date.now()-lc.ts) < coolH*3600000) return lc;
  }
  return null;
}
function teamRecheck(){
  if(SCREEN!=='lead' || !cur) return;
  var lc=_teammateCall(cur);
  if(!lc) return;
  if(_rcTimer) return;                       // takeover already up
  var app=$('app');
  var msg='<div class="card" style="border:2px solid #c69a3a">'
    + '<div class="ltag" style="color:#c69a3a">ALREADY CALLED</div>'
    + '<div class="addr" style="font-size:17px">'+esc(cur.o||cur.a||'')+'</div>'
    + '<div style="font-size:16px;margin-top:6px"><b>'+esc(lc.by)+'</b> called '
    + esc(agoTxt(lc.ts)) + (lc.out?' &middot; '+esc(lc.out):'') + '</div>'
    + '<div class="mut" style="margin-top:6px">Moving to the next lead so you two never double-dial. '
    + 'Tap STAY if you are picking this one up on purpose.</div>'
    + '<button id="rcgo" style="margin-top:14px">Next lead &rarr; <span id="rcn">3</span></button>'
    + '<button id="rcstay" class="ghost" style="margin-top:8px">Stay on this lead</button>'
    + '</div><div class="sheetpad"></div>';
  app.innerHTML=msg;
  var left=3;
  var go=function(){ clearInterval(_rcTimer); _rcTimer=null;
    var P=pool(), k; for(k=0;k<P.length;k++) if(P[k].c===cur.c){ i=k; break; }
    /* pool() has already dropped this lead (it is suppressed now), so position i holds its
       successor — render() paints them. When it was the LAST lead, render()'s own bounds
       handling shows the done screen. */
    _MOVE = 1; render();
  };
  _rcTimer=setInterval(function(){ left--; var el=$('rcn');
    if(el) el.textContent=String(left);
    if(left<=0) go(); }, 1170);
  $('rcgo').onclick=function(){ go(); };
  $('rcstay').onclick=function(){ clearInterval(_rcTimer); _rcTimer=null;
    /* Staying is a deliberate override — remember it for THIS lead so the recheck does not
       re-takeover on the next repaint of the same screen. Cleared on advance. */
    cur._rcStay=1; screenLead(); };
}
/* ═════════ QUEUE VIEW (call workflow spec section 3, 2026-10-08) ═════════
   WHAT THIS ADDS: the dial list opens on UNTOUCHED leads across every lane, and the other kinds of
   work are explicit choices. It NEVER falls through: when Untouched empties, the page says so and
   shows what is waiting elsewhere; a retry opens only on a tap.
   WHAT IT DOES NOT TOUCH: it runs AFTER supReason(), the seat filter and the claim filter, so a view
   only ever narrows a list those gates already produced. Nothing here clears a hold.
   FRESHNESS IS THREE-STATE. "Untouched" means no recorded contact in CHECKED history -- and history
   counts as checked only when the server send ledgers were read at build, this phone's notes parsed,
   and (when team sync is on) at least one pull completed. Otherwise an uncontacted row is HISTORY
   UNKNOWN, never untouched. Missing history is not zero. */
var QVIEW = 'untouched';
var _QV = ['untouched', 'callbacks', 'replies', 'retries', 'history_unknown'];
var _QVL = {untouched:'Untouched', callbacks:'Callbacks', replies:'Replies', retries:'Reached out', history_unknown:'History unknown'};
/* THREE TABS (2026-10-13, Alejandro: "keep the categories simple like untouched leads and the ones
   you've reached out to already"). Untouched, Callbacks and Reached out always show. Replies and
   History unknown are still their own views, but their tab appears only while it holds a lead (or
   is the one open), so a normal day reads as three buttons. Nothing is regrouped or hidden: a lead
   in a tab that is not drawn is still counted on it the moment that tab has anything. */
var _QV_ALWAYS = {untouched:1, callbacks:1, retries:1};
function _qvShown(){
  return ['untouched', 'callbacks', 'retries', 'replies', 'history_unknown'].filter(function(k){
    return _QV_ALWAYS[k] || (_VIEWN[k]|0) > 0 || QVIEW === k; });
}
var _VIEWN = {untouched:0, callbacks:0, replies:0, retries:0, history_unknown:0};
/* A lead opened on purpose from a board list or the lookup may sit in another view. That is a
   ONE-OFF: the first move off it (advance, Back, Next) puts the view back, so a single deliberate
   retry never turns the session into a retry session. */
var _QVBACK = null;
/* Restores view, lane AND the card he was on, by identity in a fresh pool, so the first move off a
   one-off never lands past the end of a different list (a false "Queue clear"). */
function _qvRestore(){
  var b = _QVBACK; if(!b) return false; _QVBACK = null;
  QVIEW = b.v; lane = b.l;
  var P = pool(), k;
  for(k = 0; k < P.length; k++) if(P[k].c === b.c){ i = k; return true; }
  i = 0;
  return true;
}
function _histWhy(){
  if(typeof HISTCOV !== 'object' || !HISTCOV || HISTCOV.ledgers_ok !== true)
    return (HISTCOV && HISTCOV.why) || 'the server send history was not read when this page was built';
  if(_NOTESBAD) return 'the notes saved on this phone could not be read';
  try{
    var key = localStorage.getItem('fcTeamKey');
    if(key){
      /* Team sync is on: "a pull happened" is not enough. The last pull must have been clean (no
         teammate blob skipped), for THIS key, recent, and must have seen as many other devices as
         there are seats minus this one. */
      var ps = null;
      try{ ps = JSON.parse(localStorage.getItem('fcPullStat') || 'null'); }catch(e){ ps = null; }
      if(!ps || typeof ps !== 'object' || !localStorage.getItem('fcLastPull'))
        return 'team sync is on but has not completed a pull on this phone yet';
      if(ps.ok !== true) return 'the last team-sync pull did not complete';
      if(ps.failed > 0) return ps.failed + ' teammate device(s) could not be read in the last pull';
      if(ps.kf !== _keyFp(key)) return 'the last pull was for a different team key';
      var ts = Date.parse(String(ps.ts || '').replace(' ', 'T'));
      if(!(ts > 0) || Date.now() - ts > 6*3600*1000) return 'the last team-sync pull is more than 6 hours old';
      var sn = 0; try{ var sd = _seat(); sn = (sd && sd.n) || 0; }catch(e){ sn = 0; }
      if(sn > 1 && (ps.devices|0) < sn - 1)
        return 'only ' + (ps.devices|0) + ' of ' + (sn - 1) + ' other crew device(s) have synced';
    }
  }catch(e){ return 'phone storage is blocked'; }
  return '';
}
/* Which view a row that already passed every gate belongs to. Replies first: an inbound reply is
   unresolved work, not a fresh lead. Then any call, dial or outbound touch on this case or a
   sibling case of the same person (r.pcs) or a baked server-ledger stamp -> Retries. */
function _viewOf(r){
  if(_CBDUE[r.c]) return 'callbacks';
  if(_replyOpen(r)) return 'replies';
  if(_contactTier(r) > 0) return 'retries';
  var sib = (r.pcs || []).concat(r.hl || []);       /* same person key, then same household (hl) */
  for(var k = 0; k < sib.length; k++){ if(sib[k] !== r.c && lastCall(notes[sib[k]])) return 'retries'; }
  return _histWhy() ? 'history_unknown' : 'untouched';
}
/* The page-wide History-unknown banner. It is page-wide but it only moves a lead with no recorded
   contact, so it also says what it is costing in the counts above: a lane where every lead already
   has a contact has nothing to move, and the banner used to read as if it were hiding cards. */
function histBanner(hw){
  if(!hw) return '';
  var hn = _VIEWN.history_unknown|0;
  return '<div class="supn" style="background:#3d2c08;color:#F6E9C8"><b>History unknown:</b> '+esc(hw)
    + '. Nothing shows as untouched until that clears. '
    + (hn ? hn+' lead'+(hn===1?'':'s')+' counted above '+(hn===1?'is':'are')+' filed under History unknown because of it.'
          : 'No lead counted above is held back by it: every one already has a recorded contact.')
    + '</div>';
}
function viewBar(){
  var b = _qvShown().map(function(k){
    return '<button data-v="'+k+'" class="'+(QVIEW===k?'on':'')+'">'+_QVL[k]+' &middot; '+_VIEWN[k]+'</button>'; }).join('');
  var o = '<div class="lane">'+b+'</div>'
    + '<div class="supn">Counts: this seat, '+(lane==='all'?'all lanes':esc(laneDef(lane).lbl))+'. Lane buttons count the open tab ('+esc(_QVL[QVIEW]||'all')+'); "of N" is every lead in that lane on this seat, all tabs. Reached out = already called, texted or emailed; open it when you choose to.'
    + ((typeof HISTCOV==='object' && HISTCOV && HISTCOV.capped)
        ? ' <b>Partial:</b> '+HISTCOV.shipped+' of '+HISTCOV.total+' qualifying leads are loaded on the crew pages.' : '')
    + '</div>';
  o += histBanner(_histWhy());
  if(QVIEW === 'callbacks') o += cbNote();
  return o;
}
function viewEmptyHtml(){
  var n = _VIEWN, hw = _histWhy(), part = (typeof HISTCOV==='object' && HISTCOV && HISTCOV.capped)
    ? '<div class="sub">Partial inventory: only '+HISTCOV.shipped+' of '+HISTCOV.total+' qualifying leads are loaded, so this does not mean the crew is out of fresh leads.</div>' : '';
  if(QVIEW === 'untouched')
    return '<b>No untouched leads in the checked inventory for this seat.</b>'
      + '<div class="sub">Waiting elsewhere: '+n.callbacks+' callback'+(n.callbacks===1?'':'s')+', '+n.replies+' repl'+(n.replies===1?'y':'ies')+', '+n.retries+' reached out'
      + ', '+n.history_unknown+' with history unknown. Open one from the buttons above when you choose to.</div>'
      + (hw ? '<div class="sub">History is incomplete ('+esc(hw)+'), so uncontacted leads are listed as History unknown.</div>' : '') + part;
  if(QVIEW === 'callbacks') return '<b>No requested callbacks due now.</b><div class="sub">Reminders after a no-answer and inbound replies are not callbacks.</div>' + cbNote() + part;
  if(QVIEW === 'replies') return '<b>No open replies.</b><div class="sub">Switch view above.</div>' + part;
  if(QVIEW === 'retries') return '<b>Nobody reached out to is due for this seat.</b><div class="sub">Switch view above.</div>' + part;
  return '<b>Nothing with unknown history.</b><div class="sub">Switch view above.</div>' + part;
}
/* ONE CARD PER PERSON (2026-11-19). Rows are one per CASE, and an owner with two cases was two cards
   in the same list: the same human served twice, with two sale dates (5 owners in the 400-row queue
   measured that day). Suppression was already person-wide (r.pcs), so the second card only went
   away AFTER the first call. Now the list keeps one case per person key (r.pk).
   Which case: the one opened on purpose (_PKPIN), else the most-contacted state so a person reached
   on one case is never shown as untouched on the other (callback, reply, reached out, history
   unknown, untouched), else build rank order. Runs AFTER every gate, the seat split and the claim
   filter, so it can only REMOVE a row those already allowed: it never brings one back.
   _DUPN is said out loud in head(), same rule as every other count that shrinks the list. */
var _PKPIN = null, _DUPN = 0;
var _VWPRI = {callbacks:0, replies:1, retries:2, history_unknown:3, untouched:4};
function _onePerPerson(rows, vw){
  var best = {}, dup = 0;
  rows.forEach(function(r){
    var k = r.pk; if(!k) return;
    var p = _VWPRI[vw(r)], sc = (r.c === _PKPIN) ? -1 : (p == null ? 9 : p), b = best[k];
    if(!b){ best[k] = {c:r.c, sc:sc}; return; }
    dup++;
    if(sc < b.sc){ b.c = r.c; b.sc = sc; }
  });
  if(!dup) return {rows:rows, dup:0};
  return {rows:rows.filter(function(r){ return !r.pk || best[r.pk].c === r.c; }), dup:dup};
}
function pool(){
  /* Rebuilt here rather than in render() so EVERY caller gets a fresh index — advance() and
     screenOutcome() both call pool() outside a render, and a teammate's opt-out landing between
     paints would otherwise be missed. 0.05ms for 900 note keys; the O(rows x notes) version this
     replaced measured 36.8ms per pass at 400 rows, twice per paint. */
  optPhones(true);
  cbRefresh(); _CBHELD = [];
  _WQSET = null;                                       // fresh queue read once per pass, not per row
  /* ONE predicate per lane, shared with head()'s button counts so the number on the button and the
     list behind it can never disagree. Notes on the individual lanes:
     BUY-BOX — everything matching a standing acquisition criterion, in either board state, so it
       deliberately does NOT split on r.lp. UNDERWATER rows are dropped from this lane only (an
       upside-down owner still deserves the advisor call, but this lane answers "could we ACQUIRE").
     Date lanes / lp both exclude balloon rows: a balloon row has no lis pendens (lp=0) and would
       otherwise surface under "Sale soon" — an investor pitched the foreclosure script.
     email / worker overlap the date lanes on purpose: a follow-up is a follow-up regardless of the
       clock, and it is still one lead with one cooldown in suppressed(). */
  if(lane==='wq') lane='worker';                       // legacy key from an older stored state
  var base = ROWS.filter(laneDef(lane).pred);
  var n = 0, s = 0;
  var keep = base.filter(function(r){
    var sr = supReason(r, lane);
    if(sr.k && _CBDUE[r.c]) _CBHELD.push({c: r.c, why: sr.t, due: _CBDUE[r.c].due_utc});   // due request, held: shown, never dialled
    if(sr.k === 'soft'){ s++; return false; }          // reached on another channel — its own count
    if(sr.k){ n++; return false; }                     // compliance, or already called
    return true; });
  _SUPN = n; _SUPT = s;
  /* ONE PASS, EIGHT LANES. head() reads this instead of re-deriving its button numbers: a count
     derived a second way is a count that drifts, and this one drifted badly — the buttons used a
     bare ROWS.filter(pred) with NO suppression, so "Emailed / replied · 40" could sit above a lane
     holding three. Every row is evaluated per lane because the soft tier is lane-dependent by
     design; hard and cool short-circuit before any per-lane work. */
  /* THE NUMBER ON THE BUTTON IS THE LIST BEHIND IT (2026-11-19). `net` stopped at suppression, but
     the list goes on through the seat split, the claim filter, one card per person and the queue
     view. So "Has equity · 48" sat above an empty list whenever those 48 were all in Reached out
     (the default view is Untouched) or on the other seat. `n` walks the same steps the list below
     walks, in the same order; head() prints `n`. raw / net keep their meaning for the dim rule and
     for the tests that read them. The view and the seat/claim verdicts do not depend on the lane,
     so each is worked out once per row per pass. */
  var _vwc = {}, _mnc = {};
  var _vw1 = function(r){ return _vwc[r.c] || (_vwc[r.c] = _viewOf(r)); };
  var _seatOn = !!(_seat() && !SEAT_ALL);
  var _mine = function(r){
    var m = _mnc[r.c];
    if(m == null) m = _mnc[r.c] = ((_seatOn && !_seatMine(r)) ? 1 : (_clmOwner(r.c) ? 2 : 0));
    return m; };
  _LANEN = {};
  LANES.forEach(function(L){
    var raw = 0, net = 0, mine = [];
    ROWS.forEach(function(r){
      if(!L.pred(r)) return;
      raw++;
      if(supReason(r, L.k).k) return;
      net++;
      if(!_mine(r)) mine.push(r);
    });
    var shown = 0, _op1 = _onePerPerson(mine, _vw1).rows;
    _op1.forEach(function(r){ if(!QVIEW || _vw1(r) === QVIEW) shown++; });
    /* all: the same list in EVERY view (2026-11-30, "why the fuck does the call mode categories have
       0"): every lane read 0 on Untouched while 297 sat in Reached out, so the button says both. */
    _LANEN[L.k] = {raw:raw, net:net, n:shown, all:_op1.length};
  });
  /* SEAT FILTER LAST, so _SUPN keeps meaning "suppressed for a compliance reason" and does not
     silently absorb "belongs to the other caller" — two very different facts that must never
     share a counter. Counted separately and shown separately. */
  _SEATN = 0; _CLMN = 0;
  keep = keep.filter(function(r){
    /* SEAT filter is conditional — it is MY setting, so turning it off must hand me the list back.
       CLAIM filter is UNCONDITIONAL, and that difference is the point: a claim means a teammate is
       on the phone with that person RIGHT NOW, which is true whether or not I have split my own
       list. Gating it on _seat() meant switching myself to solo silently un-hid every lead Carlos
       was actively working — the exact double-dial this feature exists to prevent, reachable by
       tapping the one control that sounds harmless. Nothing writes a claim unless a seat is set,
       so on a genuinely solo crew this costs nothing. */
    var _m = _mine(r);
    if(_m === 1){ _SEATN++; return false; }
    if(_m === 2){ _CLMN++; return false; }
    return true; });
  /* one card per person, after every gate and before the view counts (see _onePerPerson) */
  var _op = _onePerPerson(keep, _vw1); keep = _op.rows; _DUPN = _op.dup;
  /* QUEUE VIEW, after every gate. Counts first (so the empty state can say what is waiting), then
     the narrowing. A view can only REMOVE rows the gates already allowed. */
  _VIEWN = {untouched:0, callbacks:0, replies:0, retries:0, history_unknown:0};
  var _vw = keep.map(function(r){ var v = _vw1(r); _VIEWN[v]++; return v; });
  if(QVIEW) keep = keep.filter(function(r, ix){ return _vw[ix] === QVIEW; });
  if(QVIEW === 'callbacks'){                           // due instant, overdue first; no fresh-first reorder
    keep.sort(function(a, b){ return (Date.parse(_CBDUE[a.c].due_utc) - Date.parse(_CBDUE[b.c].due_utc)) || (a.c < b.c ? -1 : 1); });
    _FRESHN = 0; return keep;
  }
  var _ff = _freshFirst(keep, lane);
  /* every untouched row, not a leading run: worker hand-offs now sort above the fresh ones */
  _FRESHN = 0; for(var _q=0; _q<_ff.length; _q++){ if(_contactTier(_ff[_q]) === 0) _FRESHN++; }
  return _ff;
}
/* NEVER-CALLED FIRST (2026-09-28). supReason() hides a no-answer for its 24h cooldown, and the
   next day it comes back at its old rank -- above every lead nobody has dialled yet, because the
   rank (sale date, equity) never changes. Alejandro, 09-28: "i have the same old people on my
   dealflow call mode list". Order only: nothing is added or removed here, supReason() and the seat
   and claim filters above still decide who is in the list.
   NEVER-CONTACTED FIRST (2026-09-30). The 09-28 split only asked lastCall(), so a lead emailed three
   times by cadence or texted by the worker still counted as "never called" and sat at the TOP with
   the genuinely untouched ones. Alejandro, 09-30: "every lead i see there ive contacted already".
   Three groups now: 0 = no outreach on any channel we can see (notes touches plus the baked server
   ledgers r.le / r.lt), 1 = reached another way but never called, 2 = called. Each group keeps its
   rank order; on Lis pendens group 0 is newest filing first, because the first call on a new
   filing is the edge. */
function _filedMs(r){
  var m = String(r.x||'').match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})/);
  if(m) return new Date(+m[3], +m[1]-1, +m[2]).getTime();
  var t = Date.parse(String(r.x||'')); return isFinite(t) ? t : 0;
}
function _contactTier(r){
  try{ if(lastCall(notes[r.c])) return 2; }catch(e){}
  if(r.le || r.lt || r.lu) return 1;
  try{ for(var k in lastOutreach(r)) return 1; }catch(e){}
  return 0;
}
/* WORKER HAND-OFF FIRST (2026-10-26, Alex: "the leads that get sent into call only from morning worker
   gets added and sent to call mode and gets distributed to me and Carlos"). The split is the seat
   partition already on this page: a worker lead is on exactly one phone, by household, and an owner who
   replied is baked onto Alejandro's seat (rp, call_rows). This only puts them at the top of whatever
   lane they are in: 0 = the owner replied, 1 = the Morning Worker queued it for a call (workerQ), 2 = the
   rest. Order only; supReason() and every gate in pool() still decide who is listed at all. */
function _isReplied(r){
  if(r.rp) return true;
  try{ var cs=[r.c].concat(r.pcs||[]);
    for(var i=0;i<cs.length;i++){ if((notes[cs[i]]||{}).replied) return true; } }catch(e){}
  try{ return !!mailHistCM(r).replied; }catch(e){ return false; }
}
function _wkTier(r){
  if(_isReplied(r)) return 0;
  try{ if(wqSet()[r.c]) return 1; }catch(e){}
  return 2;
}
function _wkChips(r){
  var h='';
  if(_isReplied(r)) h += '<span class="chip hot">owner replied &middot; talk like a person, no script</span>';
  try{ if(wqSet()[r.c]) h += '<span class="chip ok">from Morning Worker &middot; call list</span>'; }catch(e){}
  return h ? '<div class="chips">'+h+'</div>' : '';
}
/* Equity lane order: soonest sale first. A passed/held sale (-1) or a lead with no sale date (fresh
   filing) sorts after every dated sale. Applied inside the reply / worker / contact tiers, the same
   way the Fresh-filings lane applies newest-filing-first. */
function _eqSaleKey(r){ var d = liveDays(r); return (d === null || d < 0) ? 1e9 : d; }
/* 2026-11-30 audit (dial-day): two build rules were undone here. A sale 0-4 days out (call_rows band 3,
   parked LAST) sat at the top of the untouched tier ahead of every touched 7-45 day row, and in the
   Has-equity lane soonest-first put it first in every tier. And the eq/lp keys (sale date, filing date)
   outranked the build's mobile-before-landline rule (landlines reached 0 of 26). Now, inside each
   worker/contact tier: a 0-4 day sale goes last, and a lead whose first number is a landline goes
   after the mobile ones with the same sale/filing key. Order only: nothing is added or removed. */
function _lateSale(r){
  if(r.lc) return 1;           /* lis pendens case CLOSED with no dismissal (call_rows band 3, below) */
  var d = liveDays(r);
  return (d !== null && d <= 4) ? 1 : 0;
}
function _freshFirst(rows, ln){
  var tagged = rows.map(function(r, ix){
    var t = _contactTier(r);
    return {r:r, ix:ix, t:t, w:_wkTier(r), f:(ln==='lp' && t === 0) ? _filedMs(r) : 0,
            s:(ln==='eq') ? _eqSaleKey(r) : 0, z:_lateSale(r),
            /* other lanes keep the build rank (ix), which already orders landline inside each band */
            l:((ln==='eq' || ln==='lp') && String(r.pt||'').charAt(0) === 'l') ? 1 : 0};
  });
  tagged.sort(function(a, b){ return (a.w - b.w) || (a.t - b.t) || (a.z - b.z) || (a.s - b.s) || (b.f - a.f) || (a.l - b.l) || (a.ix - b.ix); });
  return tagged.map(function(o){ return o.r; });
}
/* How many leads in the lane just painted nobody has reached on any channel. Shown in head() so a
   list that is all retries says so instead of looking like fresh leads. */
var _FRESHN = -1;
var _SEATN = 0, _CLMN = 0;
function holdBakeFresh(q){
  /* Same window as text_hold.MAX_AGE_DAYS. A bake with no ok list, or an old one, is not fresh. */
  if(!q || q.ok !== true || !q.ts || !q.syncDay) return false;
  /* The 07:15 sync the bake saw must be TODAY's, by this phone's own calendar. */
  var n = new Date(), pad = function(v){ return (v < 10 ? '0' : '') + v; };
  if(q.syncDay !== n.getFullYear() + '-' + pad(n.getMonth() + 1) + '-' + pad(n.getDate())) return false;
  var t = Date.parse(q.ts);
  if(!isFinite(t)) return false;
  if(typeof q.maxAgeH !== 'number' || !(q.maxAgeH > 0)) return false;
  return (Date.now() - t) <= q.maxAgeH * 3600000;
}
/* BRIDGE-KEY-START  One helper for every call to the send bridge (bridge_auth.py, 2026-10-13).
   A request from the bridge computer itself needs no key; anything else (a phone, the desktop, a
   Tailscale address) must send X-Dealflow-Key. The key and the bridge address are per device, typed
   once into the Bridge key button, kept in this browser's localStorage only. They are never baked
   into the build, never committed, never logged. With no key set this adds NO header, so a laptop on
   127.0.0.1 behaves exactly as before. This block is byte-identical in call_mode.py and
   tracker_template.html; _callwiringtest.py fails if the two copies drift. */
function _bridgeBase(){
  var b = '';
  try{ b = String(localStorage.getItem('dfBridgeBase') || '').trim().replace(/\/+$/, ''); }catch(e){}
  return /^https?:\/\/[^\s\/]+(\/[^\s]*)?$/i.test(b) ? b : 'http://127.0.0.1:8823';
}
function _bridgeKey(){
  try{ return String(localStorage.getItem('dfBridgeKey') || '').trim(); }catch(e){ return ''; }
}
function _bridgeMsg(){
  return 'This device needs a bridge key; on the bridge PC run python bridge_auth.py add <name>';
}
function _bridgeDenied(){
  var now = Date.now();
  if(typeof window !== 'undefined' && window.__bridgeDeniedAt && now - window.__bridgeDeniedAt < 20000) return;
  if(typeof window !== 'undefined') window.__bridgeDeniedAt = now;
  var m = _bridgeMsg();
  try{
    if(typeof toast === 'function') toast(m, {bad:true, ms:6000});
    else if(typeof _nbWarn === 'function') _nbWarn(m);
    else if(typeof addLog === 'function') addLog('fail', '', m);
  }catch(e){}
}
function bridgeFetch(path, opts, f){
  var o = {}, h = {}, k;
  opts = opts || {};
  for(k in opts) o[k] = opts[k];
  for(k in (opts.headers || {})) h[k] = opts.headers[k];
  var key = _bridgeKey();
  if(key) h['X-Dealflow-Key'] = key;
  o.headers = h;
  var go = f || (typeof window !== 'undefined' && window.__bridgeOrigFetch) || fetch;
  return go(_bridgeBase() + path, o).then(function(r){
    if(!r || r.status !== 401) return r;
    return r.clone().json().then(function(j){
      if(!j || j.blocked !== 'device_key') return r;
      _bridgeDenied();
      return new Response(JSON.stringify({ok:false, blocked:'device_key', err:_bridgeMsg()}),
                          {status:401, headers:{'Content-Type':'application/json'}});
    }, function(){ return r; });
  });
}
function setBridgeKey(){
  var had = !!_bridgeKey();
  var v = prompt('Bridge key for THIS device (made on the bridge PC with: python bridge_auth.py add <name>). '
               + (had ? 'A key is set. Leave blank to remove it.' : 'None set yet.'), '');
  if(v === null) return;
  v = String(v).trim();
  var b = prompt('Bridge address for this device (blank = the same computer, http://127.0.0.1:8823). '
               + 'The --base address printed when the key was made, for a phone or the desktop.', '');
  try{
    if(v) localStorage.setItem('dfBridgeKey', v); else localStorage.removeItem('dfBridgeKey');
    if(b !== null){ b = String(b).trim(); if(b) localStorage.setItem('dfBridgeBase', b); else localStorage.removeItem('dfBridgeBase'); }
  }catch(e){}
  try{
    if(typeof toast === 'function') toast(v ? 'Bridge key saved on this device' : 'Bridge key removed');
    else if(typeof _shareToast === 'function') _shareToast(v ? 'Bridge key saved on this device' : 'Bridge key removed');
  }catch(e){}
}
/* Existing call sites keep their literal fetch('http://127.0.0.1:8823/...'): this wraps the page's fetch once, so
   a call to the default bridge address gets the key, the stored address and the plain 401 message, and every
   other URL passes through untouched. */
function _bridgeInstall(){
  try{
    if(typeof window === 'undefined' || window.__bridgeOrigFetch || typeof window.fetch !== 'function') return;
    var orig = window.fetch.bind(window);
    window.__bridgeOrigFetch = orig;
    window.fetch = function(u, o){
      var s = (typeof u === 'string') ? u : '';
      if(s.indexOf('http://127.0.0.1:8823/') === 0) return bridgeFetch(s.slice(21), o, orig);
      return orig(u, o);
    };
  }catch(e){}
}
_bridgeInstall();
/* BRIDGE-KEY-END */
/* CALL MODE -> DISK (2026-10-30). Every outcome Call Mode logs used to reach the team sync and nothing
   else: this page never posted to the bridge's /notes, so worker_notes.json (the scorecard, analyst.py)
   and the DNC ledger sweep (optout_sync.ledger_from_notes, run by /notes) only saw a call if the board
   was open on the bridge computer to relay it. saveNotes() calls this after every successful local
   write. Debounced, one request in flight, add-only on the server (_merge_note). Fails silent like the
   board's notesBridgePush: the local save and the team sync are unchanged when the bridge is down. A
   missing device key shows the plain message from bridgeFetch. workerLog / sentArchive are left out of
   the body on purpose: this page has none, and the server must not read an empty list as a deletion. */
var _cnT = null, _cnBusy = false, _cnRetryN = 0;
/* F-wire-02. A Do Not Contact tapped here is only on the opt-out list once /notes answers 2xx and not
   ok:false. This page used to ignore the answer, so a phone that could not reach the bridge held an
   opt-out nobody was told about. A DNC note is no==='hard', status 'DO NOT CONTACT', or an optout date.
   fcDncAck holds the DNC ids a good push already carried (ids only). A failed push with a DNC id not
   in it shows a strip and retries on the queueSync ladder (4 / 8 / 12 s, then stops until the next
   saveNotes). A failure with nothing new at stake changes nothing. The local save and the body sent
   are untouched. The helpers live inside callNotesPush so the one function carries its own wiring. */
function callNotesPushSoon(){ _cnRetryN = 0; clearTimeout(_cnT); _cnT = setTimeout(callNotesPush, 4000); }
function callNotesPush(){
  if(_cnBusy){ callNotesPushSoon(); return; }
  _cnBusy = true;
  var dev = ''; try{ dev = localStorage.getItem('fcDevice') || ''; }catch(e){}
  function dncIds(){
    var ids = [];
    try{ Object.keys(notes || {}).forEach(function(k){
      var n = notes[k];
      if(n && (n.no === 'hard' || n.status === 'DO NOT CONTACT' || n.optout)) ids.push(k);
    }); }catch(e){}
    return ids;
  }
  function acked(){
    try{ var a = JSON.parse(localStorage.getItem('fcDncAck') || '[]'); return Array.isArray(a) ? a : []; }catch(e){ return []; }
  }
  function strip(msg){
    try{
      var el = document.getElementById('notes-unsent-strip');
      if(!msg){ if(el && el.parentNode) el.parentNode.removeChild(el); return; }
      if(!el){
        el = document.createElement('div'); el.id = 'notes-unsent-strip';
        el.style.cssText = 'position:fixed;left:0;right:0;top:0;z-index:70;background:#b71c1c;color:#fff;'
          + 'padding:10px 14px;font-weight:800;font-size:14px;line-height:1.3;text-align:center';
        document.body.appendChild(el);
      }
      el.textContent = msg;
    }catch(e){}
  }
  /* Fail closed: delivered only for a 2xx whose body is a JSON object with ok === true. An HTML or text
     body (captive portal), JSON with no ok field, ok:false, a non-2xx, a rejection, or anything thrown
     while reading the answer all count as not delivered. send_server answers {ok:true,...} on success. */
  function good(r){
    try{
      if(!r || typeof r.status !== 'number' || r.status < 200 || r.status > 299 || typeof r.json !== 'function')
        return Promise.resolve(false);
      return (r.clone ? r.clone() : r).json().then(function(j){
        return !!(j && typeof j === 'object' && !Array.isArray(j) && j.ok === true);
      }, function(){ return false; });
    }catch(e){ return Promise.resolve(false); }
  }
  function done(sent, ok){
    _cnBusy = false;
    try{
      if(ok){
        _cnRetryN = 0;
        var have = acked();
        localStorage.setItem('fcDncAck', JSON.stringify(have.concat(sent.filter(function(k){ return have.indexOf(k) < 0; }))));
        strip('');
        return;
      }
      var seen = acked(), todo = dncIds().filter(function(k){ return seen.indexOf(k) < 0; });
      if(!todo.length) return;
      var cases = todo.filter(function(k){ return k.charAt(0) !== '#'; });
      strip('Not backed up to the bridge: ' + (cases.length || todo.length) + ' Do Not Contact change(s) have not '
        + 'reached the opt-out list. Keep this page open and get on the bridge network.');
      if((_cnRetryN || 0) < 3){ _cnRetryN = (_cnRetryN || 0) + 1; clearTimeout(_cnT); _cnT = setTimeout(callNotesPush, 4000 * _cnRetryN); }
    }catch(e){}
  }
  try{
    var sent = dncIds();
    bridgeFetch('/notes', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({_dealflow_notes: 1, exported: today(), device: dev, notes: notes})})
      .then(good, function(){ return false; })
      .then(function(ok){ done(sent, ok); }, function(){ _cnBusy = false; });
  }catch(e){ _cnBusy = false; }
}
/* The text ledger (text_sent.json) is what the 3-touch ladder reads across devices. Call Mode wrote
   the local touch only, so a text sent from here was invisible to the board and to the next phone.
   Same body the board posts (_textLedgerPost). confirmed:false = composer opened, true = "Yes, it sent". */
function callTextLedger(r, digits, confirmed, kind, stage, body){
  var dev = ''; try{ dev = localStorage.getItem('fcDevice') || ''; }catch(e){}
  try{
    bridgeFetch('/text', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({case: (r && r.c) || '', pkey: (r && r.pk) || '', to: String(digits || ''),
        owner: String((r && (firstName(r) || r.on || r.o)) || '').slice(0, 60), stage: String(stage || ''),
        tone: String(kind || ''), lang: lang(), body_len: String(body || '').length,
        confirmed: !!confirmed, device: dev})}).catch(function(){});
  }catch(e){}
}
function textingHeld(){
  /* A successful /health answer wins. If this page cannot poll the bridge, the bake is trusted
     only while the do-not-contact list it saw is still inside the age window. Otherwise held. */
  var q = (typeof TEXTHOLD === 'object' && TEXTHOLD) ? TEXTHOLD : null;
  if(typeof TEXTHOLDLIVE !== 'undefined' && TEXTHOLDLIVE && q) return !!q.held;
  return !holdBakeFresh(typeof TEXTHOLDBAKE === 'object' ? TEXTHOLDBAKE : null);
}
function textHoldWhy(){
  if(!textingHeld()) return '';
  var q = (typeof TEXTHOLD === 'object' && TEXTHOLD) ? TEXTHOLD : null;
  if(typeof TEXTHOLDLIVE !== 'undefined' && TEXTHOLDLIVE && q && q.why) return q.why;
  var b = (typeof TEXTHOLDBAKE === 'object' && TEXTHOLDBAKE) ? TEXTHOLDBAKE : null;
  if(b && b.held && b.why) return b.why;
  return 'Texting is held: this page was built before today\'s 07:15 opt-out sync, or from a do-not-contact list that is now too old. Run run-optout-sync.bat on the laptop, then rebuild Call Mode.';
}
/* PRE-FLIGHT for every Text button here (2026-10-09, Alex chose "Check first"). The bridge's /text
   only records a text after the composer opened, so it cannot stop one. This asks POST /text/check
   first and resolves {ok:true} only on an explicit ok:true: texting not held, the case, the owner's
   other cases and the number all off the do-not-contact ledger, the case clear of a 362 stay.
   A refusal, an error, a 3.5 s timeout, or a bridge that is down or too old to have the route all
   resolve {ok:false, why}, and the caller opens nothing. */
function textPreflight(c, num, pcs){
  return new Promise(function(resolve){
    var done = false, t = null;
    var fin = function(ok, why){ if(done) return; done = true; if(t) clearTimeout(t); resolve({ok: ok, why: why || ''}); };
    /* A PHONE cannot reach the laptop bridge (127.0.0.1 there is the phone itself). Alex chose
       "Allow if fresh" (2026-10-09): on a phone, an UNREACHABLE bridge falls back to the baked
       do-not-contact list, exactly as textingHeld() already does, so it opens only while that bake
       is fresh. A bridge that ANSWERS no still blocks everywhere. A laptop with the bridge down
       is not a phone and stays blocked. */
    var unreachable = function(why){
      var phone = false;
      try{ phone = /Android|iPhone|iPad|iPod/i.test(String(navigator.userAgent || '')); }catch(e){}
      var held = true;
      try{ held = textingHeld(); }catch(e){}
      if(!held) fin(true, '');   /* 2026-11-17 (Alejandro): any device, not only phones */
      else fin(false, why);
    };
    t = setTimeout(function(){ unreachable('the bridge did not answer the do-not-contact check'); }, 3500);
    try{
      fetch('http://127.0.0.1:8823/text/check', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({case: c || '', to: String(num || ''), pcs: pcs || []})})
        .then(function(rs){
          /* the bridge ANSWERED: a body we cannot read is a refusal, never the phone fallback */
          return rs.json().then(function(j){ fin(!!(j && j.ok === true), (j && j.err) || 'blocked by the do-not-contact check'); },
                                function(){ fin(false, 'the bridge answered something unreadable'); });
        }, function(){ unreachable('the bridge is not reachable'); });
    }catch(e){ unreachable('the bridge is not reachable'); }
  });
}
function pollTextHold(){
  var was = textingHeld();
  fetch('http://127.0.0.1:8823/health').then(function(r){ return r.json(); }).then(function(j){
    if(!j || typeof j.text_hold !== 'boolean'){ TEXTHOLDLIVE = false; }
    else {
      TEXTHOLDLIVE = true;
      TEXTHOLD = {held: !!j.text_hold, why: j.text_hold_why || '', live: true, ok: j.text_hold === false};
    }
    if(textingHeld() !== was){ try{ render(); }catch(e){} }
  }).catch(function(){
    TEXTHOLDLIVE = false;
    if(textingHeld() !== was){ try{ render(); }catch(e){} }
  });
}
/* SHARED 'OWNER' EMAILS (2026-11-30). Captures saved before the page-chrome rule carried the signed-in
   Whitepages account's email as an OWNER email on every lead, and notes.wpe feeds the morning worker.
   One address saved as the owner on 3+ different leads cannot be any one homeowner's: it is taken off
   all of them (kept in wpre as Skip so the record shows it was seen). Runs once per load, local only. */
function _wpcPurgeShared(){
  try{
    var by = {};
    Object.keys(notes || {}).forEach(function(c){ ((notes[c] || {}).wpe || []).forEach(function(e){
      var k = String(e || '').toLowerCase(); if(k){ (by[k] = by[k] || {})[c] = 1; } }); });
    var bad = Object.keys(by).filter(function(k){ return Object.keys(by[k]).length >= 3; });
    if(!bad.length) return 0;
    var n = 0;
    Object.keys(notes).forEach(function(c){ var x = notes[c]; if(!x || !x.wpe) return;
      var keep = x.wpe.filter(function(e){ return bad.indexOf(String(e || '').toLowerCase()) < 0; });
      if(keep.length !== x.wpe.length){ x.wpre = x.wpre || [];
        x.wpe.forEach(function(e){ if(bad.indexOf(String(e || '').toLowerCase()) >= 0) x.wpre.push({e:e, k:'x', ts:Date.now(), by:'auto: on every page'}); });
        x.wpe = keep; n++; } });
    if(n){ saveNotes(); try{ queueSync(); }catch(e){} }
    return n;
  }catch(e){ return 0; }
}
function start(){
  _wpcPurgeShared();
  /* The worker's queue is the DEFAULT when it has anything in it. Those leads were triaged this
     morning and are phone-only — the worker could not reach them any other way, so they are the
     highest-intent list on the device. Sale-soon and Fresh-filings stay one tap away. */
  /* NEVER OPEN ON 'email'. It shipped as the default on 2026-09-09 and that was wrong: it is a
     follow-up list — by definition people we have already written to — so opening on it put him
     straight onto leads he had already contacted, which is the complaint that produced this whole
     change. The lane stays, one tap away. Chosen on the NET count so we also never open on a lane
     whose every row is suppressed and land on "Nothing in this lane". */
  /* A new session opens on UNTOUCHED across ALL lanes (call workflow spec section 3). The worker
     lane and every other lane stay one tap away as a filter. */
  QVIEW = 'untouched'; lane = 'all';
  if(SEAT){
    try{ localStorage.removeItem('fcSeat'); }catch(e){}          // legacy per-phone seat is dead here
    try{ var _cw = caller();
      /* PLAIN TEXT. toast() sets textContent, so markup and HTML entities appear literally —
         tags here rendered as "<b>Carlos</b>" on the phone. */
      if(_cw && SEAT.w && _cw.toLowerCase() !== String(SEAT.w).toLowerCase())
        toast('This page is built for ' + SEAT.w + ' but you unlocked as ' + _cw
            + '. Calls will log under ' + _cw + '.', {bad:true, ms:9000}); }catch(e){}
  }
  // the lookup only exists once the payload is open — show it here, not in the gate
  try{
    var _lk = $('lkbtn');
    if(_lk){ _lk.style.display = 'block'; _lk.onclick = function(){ screenLookup(); }; }
  }catch(e){}
  i=0;
  try{ _posRestore(); }catch(e){ i=0; }   // back to the lead he was on, same lane, same day
  render();
  try{ _lkResume(); }catch(e){ logErr(e, 'lk-resume'); }   // or back on Find a number, where he was
  try{ _ocResume(); }catch(e){ logErr(e, 'oc-resume'); }   // or back on the call he had not logged yet
  freshCheck();
  paintSync();
  try{ pollTextHold(); }catch(e){}
  try{ mailHandoff(); }catch(e){ try{ logErr(e, 'mail-handoff'); }catch(_e){} }
  window.addEventListener('hashchange', function(){ try{ mailHandoff(); }catch(e){} });
}
/* EMAIL FROM THE BOARD (2026-11-02, Alex: "a direct link to email from the board routing the specific
   property to the searched up one ... and have the whole thing pre filled"). The board's link on an
   address pasted from Whitepages opens this page at #mail=<case> and leaves {c, to, ts} in
   localStorage.fcMailTo (same origin; the address never goes in the URL). This opens screenMail for
   that lead and address: the same composer, the same mailCheck, the same POST /send as pasting the
   address on the card, so the bridge still decides the From address and applies the opt-out ledger,
   the bounce list, the stay/county hold, the first-touch pause and the caps.
   Fails closed: a lead that is not on this page (held, suppressed, another seat, not built yet) opens
   nothing. With no handoff (the board was opened from a file, so another origin), an address is used
   only when it is the lead's single pasted Whitepages address; otherwise the lead's card opens and
   the addresses are one tap each under the paste box. */
var MAIL_HANDOFF_MS = 10 * 60 * 1000;
function mailHandoff(){
  var m = String(location.hash || '').match(/^#mail=([^&]+)/);
  if(!m) return false;
  var c = ''; try{ c = decodeURIComponent(m[1]); }catch(e){ c = m[1]; }
  try{ history.replaceState(null, '', location.pathname + location.search); }catch(e){ location.hash = ''; }
  /* Never over a call in progress: the outcome screen, the after-call panel and the Complete sheet
     each hold work that is not logged yet. The handoff stays put for the next tap of the link. */
  if(SCREEN !== 'lead'){ toast('Finish this call first, then tap the email link on the board again.', {bad:true, ms:6000}); return false; }
  var h = null;
  try{ h = JSON.parse(localStorage.getItem('fcMailTo') || 'null'); localStorage.removeItem('fcMailTo'); }catch(e){ h = null; }
  var addr = (h && h.c === c && typeof h.ts === 'number' && Math.abs(Date.now() - h.ts) < MAIL_HANDOFF_MS) ? _mailAddr(h.to) : '';
  var r = ROWS.filter(function(x){ return x.c === c; })[0];
  if(!r){
    var cv = (COV || []).filter(function(x){ return x && x.c === c && x.lk && _seatMine(x); })[0];
    if(cv) r = lkAsDial(cv, '');
  }
  if(!r){ toast('That lead is not on this Call Mode page (held, opted out, on the other seat, or not built yet). Nothing was opened.', {bad:true, ms:7000}); return false; }
  if(!addr){ var A = wpeAddrs(c); if(A.length === 1) addr = A[0]; }
  if(!addr || wpeAddrs(c).indexOf(addr) < 0){
    if(ROWS.indexOf(r) >= 0) _openCase(c);
    toast(addr ? 'That address is not one pasted from Whitepages on this lead. Pick one on the card.' : 'Pick the address on the card, under the paste box.', {bad:true, ms:6000});
    return false;
  }
  screenMail(r, addr, function(){ render(); });
  /* screenMail refuses with a toast (opt-out, hold, stale list, ladder closed, pause); then the lead's
     card opens, so he is at least on the property he clicked. */
  if(SCREEN !== 'mail'){ if(ROWS.indexOf(r) >= 0) _openCase(c); return false; }
  return true;
}
/* THE SYNC LINE, and it is now a BUTTON when sync is off.
   It used to read "Turn it on in the board" — technically true (same origin, so the board's
   fcTeamKey is this page's fcTeamKey) and useless in practice: the board is 6.4 MB, this page
   exists precisely because that does not open on cell data, and the moment someone needs team
   sync is the moment they are standing at a door holding the phone. Sending them to the heavy
   surface to type eight characters is how a feature ends up switched off forever.
   Everything needed was already here — startTeamSync, syncPush, syncPull, _deviceId. Only the
   input was missing. */
function paintSync(){
  var k=null; try{k=localStorage.getItem('fcTeamKey');}catch(e){}
  var el=$('sync'); if(!el) return;
  /* Seat shown inline, from _seat() itself — I reached for a _seatTxt() helper that does not
     exist, which would have thrown a ReferenceError on every paint of the one line that tells him
     sync is working. {n,i,w}: w is the optional name, i is 0-based and reads 1-based. */
  var _s=_seat(), seatTxt='';
  if(_s && !SEAT_ALL) seatTxt=' · '+esc(_s.w||('Seat '+(_s.i+1)))+' of '+_s.n;
  else if(_s && SEAT_ALL) seatTxt=' · ALL leads';
  if(k){ el.textContent='Team sync ON'+seatTxt;
    el.onclick=function(){ screenTeamKey(); };
    try{ syncPull().then(function(){ loadNotes();
      /* THE WRONG-KEY TELL. A mistyped team code is a perfectly valid team of one; the server holds
         ciphertext and can never detect it, so this line said "Team sync ON" forever while nothing
         arrived. What IS detectable: a full list of leads with almost no history behind it. Real
         state carries a touch on most leads (1050 of 1069 at the last good backup), so a near-empty
         notes store against a full ROWS means the history did not land — wrong code, cleared
         storage, or a genuine first run. Checked AFTER the pull so a cold start does not flash it. */
      try{
        var _nk = 0; try{ _nk = Object.keys(notes||{}).length; }catch(_e){}
        if(ROWS.length > 50 && _nk < Math.max(10, ROWS.length * 0.05)){
          el.innerHTML = '&#9888; <b style="color:#e2645f">NO LEAD HISTORY LOADED</b> &mdash; '+_nk
            + ' notes for '+ROWS.length+' leads. Every lead will look fresh and nothing will be '
            + 'hidden. Check the team code &mdash; one wrong character makes a silent team of one. '
            + '<b style="color:var(--gold)">Tap to check it</b>';
          el.onclick=function(){ screenTeamKey(); };
        }
      }catch(_e){}
      /* 2026-09-04: RE-POOL after the pull. The initial paint (and a lane switch) built the queue
         from pre-sync notes, so the first leads shown were ones a teammate or the other device had
         ALREADY worked -- "as soon as I land it puts me on people I already called". render() only
         repaints on the lead screen, so an in-progress call is never stomped. */
      if(SCREEN==='lead'){ try{ render(); }catch(_e){} }
    }); }catch(e){}
    return; }
  el.innerHTML='Team sync is OFF — outcomes log to this phone only. <b style="color:var(--gold)">Tap to turn it on</b>';
  el.onclick=function(){ screenTeamKey(); };
}
function screenTeamKey(){
  SCREEN='tkey';
  var cur_k=''; try{ cur_k=localStorage.getItem('fcTeamKey')||''; }catch(e){}
  $('app').innerHTML='<div class="card"><div class="ltag">TEAM SYNC</div>'
    + '<div class="mut" style="margin:6px 0 10px">Everyone dialing types the SAME code. It is the '
    + 'encryption key for your notes, not an account — nobody can read them without it, and there '
    + 'is nothing to recover if it is lost.</div>'
    /* THE FAILURE MODE, SAID OUT LOUD. A mistyped key is not an error — it is a valid team of one.
       Both phones say "sync ON" and neither ever sees the other, because the server only ever
       holds ciphertext it cannot compare. Nothing can detect this for them, so warn instead. */
    + '<div class="mut" style="margin-bottom:10px"><b>Paste it, do not retype it.</b> A single wrong '
    + 'character makes a second team that silently never syncs — both phones will still say ON.</div>'
    + '<input id="tkin" type="text" autocapitalize="off" autocorrect="off" spellcheck="false" '
    + 'placeholder="team code (8+ characters)" value="'+esc(cur_k)+'" '
    + 'style="width:100%;font-size:17px;padding:12px;border-radius:10px;border:1px solid #2c3a52;'
    + 'background:#0e1626;color:#fff">'
    + '<div id="tkerr" class="mut" style="color:#e0655f;margin-top:6px;display:none"></div>'
    + '<button id="tkgo" style="margin-top:12px">Turn team sync on</button>'
    + (cur_k?'<button id="tkoff" class="ghost" style="margin-top:8px">Turn sync OFF on this phone</button>':'')
    + '<button class="ghost" style="margin-top:8px" onclick="SCREEN=\'lead\';render();paintSync()">Back</button>'
    + '</div><div class="sheetpad"></div>';
  var go=function(){
    var v=($('tkin').value||'').trim();
    /* 8 is the board's minimum and they MUST agree — a key this page accepts and the board
       rejects would sync from the phone and silently never from the laptop. */
    if(v.length<8){ var e=$('tkerr'); e.style.display='block';
      e.textContent='Needs at least 8 characters — this is the encryption key.'; return; }
    try{ localStorage.setItem('fcTeamKey', v); if(!localStorage.getItem('fcDevice')) _deviceId();
      startTeamSync(); }catch(e){}
    try{ toast('Team sync ON — logging as ' + esc(caller() || 'this phone'), {ms:5000}); }catch(e){}
    /* FORCE the seat picker if none is set. Not a nag — a required next step. A team key without
       seats is the exact bug this whole feature exists to prevent: both phones read the same
       queue and the split does nothing. The wizard now ends with the caller SET, not just with
       sync ON. If they already have a seat (returning after turning sync off + back on), skip
       straight to the queue — no reason to re-ask. */
    if(!_seat() && !SEAT){
      SCREEN='lead'; render(); paintSync();
      setTimeout(function(){ try{ seatMenu(); }catch(e){} }, 250);
      return;
    }
    SCREEN='lead'; render(); paintSync();
  };
  $('tkgo').onclick=go;
  $('tkin').onkeydown=function(ev){ if(ev.key==='Enter') go(); };
  if($('tkoff')) $('tkoff').onclick=function(){
    try{ localStorage.removeItem('fcTeamKey'); }catch(e){}
    SCREEN='lead'; render(); paintSync();
  };
}

/* ADVANCE BY IDENTITY, NEVER BY `i++`.

   `i` indexes into pool(), and pool() is recomputed from live notes on every render. Logging an
   outcome can REMOVE the current lead from it — do-not-contact, wrong number and not-interested all
   become suppressed the moment they are written, and a worker-queue entry is retired on any outcome.
   When that happens the successor slides down into slot `i`, so `i++` lands one past them and a
   real person is silently skipped. (Suppression is new; this is a regression it introduced, and the
   worker lane had the same hole before it.)

   So: remember who was next BEFORE mutating, and go find them afterwards. Falls back to the worked
   lead's own position when the intended successor is also gone, and holds position when both
   vanished — because then everything at `i` has already shifted down. */
function advance(workedC, nextC){
  _wpWorkRelease(workedC);           /* keep the manual handoff through all numbers; drop it on leaving this prospect */
  var _wl = lane, _rest = _qvRestore();
  _MOVE = 1;                        /* a deliberate move: render() may leave the lead it is on */
  try{ vmClose(); }catch(e){}   /* never leave the full-screen voicemail over the next screen */   // _rest: he was on a one-off; view, lane and card are back
  /* a lead opened from Find a number goes back to that list once its call is done (2026-11-09) */
  if(LKFROM && workedC === LKFROM){ _NAVF.length = 0; return _lkReturn(); }
  if(workedC){ _NAVB.push({c:workedC, l:_wl}); if(_NAVB.length>300) _NAVB.shift(); } _NAVF.length=0;   // Back can return here; a real move forward drops the redo trail
  if(cur) delete cur._rcStay;       // the stay override is per-visit, never per-lead-forever
  SCREEN='lead';                    // leaving the interactive screen ON PURPOSE — render may paint
  var P = pool(), k;
  if(nextC) for(k=0;k<P.length;k++) if(P[k].c===nextC){ i=k; return render(); }
  /* One-off: the lead just worked was opened on purpose from elsewhere, so the card he was on is
     still due. Do not walk past it just because the one-off also sits in the restored pool. */
  if(_rest) return render();
  for(k=0;k<P.length;k++) if(P[k].c===workedC){
    /* A lead just dialled or texted drops behind the never-contacted ones (_freshFirst), so the next
       lead has already slid up into slot i. Stepping to k+1 would skip to the end of the list. */
    var _moved = false; try{ _moved = k > i && _contactTier(P[k]) > 0; }catch(e){}
    if(!_moved) i=k+1;
    return render(); }
  render();
}
/* BACK / NEXT (2026-09-30). View-only moves through the lane, like Skip.

   Both are BY IDENTITY, for the same reason advance() is: pool() re-sorts on every render
   (_freshFirst drops a dialled lead behind the never-called ones), so "slot i-1" is not the lead he
   just saw. _NAVB is the trail of leads left behind, _NAVF the ones Back stepped away from, each
   tagged with its lane. A move re-seeks the code in a FRESH pool(), so a lead that has since been
   suppressed (do-not-contact, opted out, claimed by the teammate, other seat) is not in the pool
   and is stepped over, never reopened. Nothing here writes a note, a dial, an outcome, a cooldown
   or _WORKED, and nothing syncs: Back never undoes or re-logs anything. */
var _NAVB=[], _NAVF=[];
function _navPush(c){ if(c){ _NAVB.push({c:c, l:lane}); if(_NAVB.length>300) _NAVB.shift(); } }
/* Walks this lane's entries newest first and removes each one it passes, found or not. Other
   lanes' entries stay put, so switching lanes and back keeps that lane's trail. The lead already on
   screen (e.g. opened from the lookup) is passed over, so a move always changes the lead. */
function _navSeek(stack, here){
  var P=pool(), e, j, k;
  for(j=stack.length-1;j>=0;j--){ e=stack[j]; if(e.l!==lane) continue;
    stack.splice(j,1); if(e.c===here) continue;
    for(k=0;k<P.length;k++) if(P[k].c===e.c) return k; }
  return -1;
}
/* WHERE HE WAS (2026-09-30). `i`, the lane and the Back/Next trail lived only in memory, so any
   reload -- pull-to-refresh, freshCheck() reloading silently for a new build when he comes back
   from another app, iOS evicting the tab while the dialer is open -- dropped him on slot 0 of the
   default lane. Every lead he had stepped past with Next is still in pool() (Next writes nothing),
   so slot 0 was the start of the leads he had already been through. Alejandro, 09-30: "refresh it
   takes me to the beginning of the leads I've called already".
   So each lead paint records the lane, the lead on screen, the next few leads after it and the
   trail, per page (each seat has its own URL), and start() puts him back. Restored BY IDENTITY in a
   fresh pool(): the lead on screen if it is still due, else the first of the ones that followed it,
   else the first lead he has not stepped past. Same calendar day only, so tomorrow's list starts at
   the top. Order and position only: pool() still decides who is shown, and nothing here writes a
   note, a dial or an outcome. */
var _POSK = 'fcCallPos:' + (typeof location !== 'undefined' ? location.pathname.replace(/index\.html?$/i, '') : '');
function _posSave(P, k){
  try{
    var a = [], v = QVIEW, l = lane, c = (k < P.length && P[k]) ? P[k].c : null;
    for(var j = k + 1; j < P.length && a.length < 40; j++) a.push(P[j].c);
    /* A one-off (a retry opened on purpose from a board list or the lookup) is saved as the SESSION
       it interrupted, so a reload lands back in that view and never turns into a retry session. */
    if(_QVBACK){ v = _QVBACK.v; l = _QVBACK.l; c = _QVBACK.c || null; a = []; }
    localStorage.setItem(_POSK, JSON.stringify({d:new Date().toDateString(), l:l, v:v,
      c:c, a:a, b:_NAVB.slice(-150), f:_NAVF.slice(-150)}));
  }catch(e){}
}
function _posRestore(){
  var s = null;
  try{ s = JSON.parse(localStorage.getItem(_POSK) || 'null'); }catch(e){ s = null; }
  if(!s || typeof s !== 'object' || s.d !== new Date().toDateString()) return false;
  if(!LANES.some(function(L){ return L.k === s.l; })) return false;
  /* A position saved by an older build has no view and was taken in the old mixed queue. Never
     restore that: it could reopen a retry. A KNOWN view is restored together with the place
     (2026-10-19). This used to refuse any view other than the one start() had just set, which is
     always Untouched, so a History unknown or Reached out session reopened on slot 0 of Untouched
     at every reload and the tab he was working started again from its top. Alejandro, 10-19: "if
     you were to refresh the page it sends you back to the beginning of the log where u started".
     The view is a filter over pool(), nothing more: every gate still runs, and a lead he already
     dialled has left this view on its own. */
  if(typeof s.v !== 'string' || _QV.indexOf(s.v) < 0) return false;
  var ok = function(x){ return !!x && typeof x.c === 'string' && typeof x.l === 'string'; };
  _NAVB = (Array.isArray(s.b) ? s.b : []).filter(ok);
  _NAVF = (Array.isArray(s.f) ? s.f : []).filter(ok);
  var was = lane, wasV = QVIEW; lane = s.l; QVIEW = s.v;
  var P = pool(), at = {}, k;
  if(!P.length){ lane = was; QVIEW = wasV; pool(); return false; }   // that view emptied since: open as usual
  for(k = 0; k < P.length; k++) at[P[k].c] = k;
  var want = [s.c].concat(Array.isArray(s.a) ? s.a : []);
  for(k = 0; k < want.length; k++) if(want[k] && at[want[k]] !== undefined){ i = at[want[k]]; return true; }
  var past = {};
  _NAVB.forEach(function(e){ if(e.l === lane) past[e.c] = 1; });
  for(k = 0; k < P.length; k++) if(!past[P[k].c]){ i = k; return true; }
  i = 0;   // every lead left was stepped past today: show them, never a false "Queue clear"
  return true;
}
/* Is there a lead Back can actually reach? (2026-11-13, F-site-03) This used to say yes for any trail
   entry in this lane, so after two outcomes the button sat at full strength while every lead behind
   him had already left pool(): a tap only toasted. Same test as navBack() + _navSeek, read-only:
   an entry of the lane Back seeks in, other than the lead on screen, that is still in that pool.
   ONE-OFF (2026-11-14): navBack() runs _qvRestore() before it seeks, so while a lead opened on purpose
   is up the answer comes from the view and lane it will put back, not the one on screen. That costs
   one more pool() pass, and only then; the view on screen is rebuilt right after so every counter
   pool() leaves behind is the one head() expects. Nothing is restored here: view, lane, place and
   _QVBACK stay as they were.
   P0 is a pool() the caller built this paint (Queue clear). _NAVP hands the one built here to the
   count line under the nav row, so a lead paint builds the pool twice, as before, not three times. */
var _NAVP = null;
function _navHasBack(P0){
  var b=_QVBACK, P, L, here, at={}, k;
  if(b){
    var v0=QVIEW, l0=lane;
    try{ QVIEW=b.v; lane=b.l; P=pool(); L=lane; }finally{ QVIEW=v0; lane=l0; }
    _NAVP=pool();
    here=(cur && P.length) ? cur.c : null;
  } else {
    P=_NAVP=P0||pool(); L=lane;
    here=(cur && i<P.length) ? cur.c : null;
  }
  for(k=0;k<P.length;k++) at[P[k].c]=1;
  for(k=0;k<_NAVB.length;k++) if(_NAVB[k].l===L && _NAVB[k].c!==here && at[_NAVB[k].c]) return true;
  return false;
}
function navBack(){
  _qvRestore();
  if(LKFROM && cur && cur.c === LKFROM){ return _lkReturn(); }
  var onLead = !!cur && i < pool().length, from = onLead ? cur.c : null;
  var k=_navSeek(_NAVB, onLead ? cur.c : null);
  if(k<0){ toast('No earlier lead in this lane'); return; }
  if(from) _NAVF.push({c:from, l:lane});
  if(cur) delete cur._rcStay;
  _MOVE = 1; SCREEN='lead'; i=k; render();
}
function navNext(){
  _qvRestore();
  var from = cur && cur.c, k=_navSeek(_NAVF, from);
  if(k<0) return advance(from, null);   // no redo trail: exactly the old Skip
  _navPush(from);
  if(cur) delete cur._rcStay;
  _MOVE = 1; SCREEN='lead'; i=k; render();
}
function _navRow(){
  _NAVP = null;   // never a pool from an earlier paint
  if(LKFROM && cur && cur.c === LKFROM)
    return '<div style="display:flex;gap:10px">'
      + '<button class="big" id="navback" style="flex:1;background:#2a3f6b">&lsaquo; Back to Find a number</button>'
      + '<button class="big" id="skip" style="flex:1;background:#2a3f6b">Next on Find a number &rsaquo;</button></div>';
  return '<div style="display:flex;gap:10px">'
    + '<button class="big" id="navback" style="flex:1;background:#2a3f6b'+(_navHasBack()?'':';opacity:.45')+'">&lsaquo; Previous lead</button>'
    + '<button class="big" id="skip" style="flex:1;background:#2a3f6b">Next lead &rsaquo;</button></div>';
}
/* WHICH SCREEN IS UP. The board's extracted mergeNotes ends with `render()` — harmless on the
   board, where render repaints a static list, and CATASTROPHIC here, where the page is a wizard.
   Returning from the tel: dialer or sms: composer fires visibilitychange -> syncPull -> mergeNotes
   -> render(), which replaced the outcome screen / after-call panel / "did it send?" confirm 1-2s
   after he got back, and reset phIdx to 0. That is why the FIRST call of a session worked (nothing
   to merge yet) and everything after it "went faulty": his own first push guaranteed every later
   return had a change to merge. The data must land; the REPAINT must wait. */
var SCREEN='lead';
/* THE CALL STILL UP (2026-11-19). Tapping dial writes a 'pending' dial row, and a pending row takes
   the lead out of pool() (PENDING_HOLD_H). Every side screen's Back was `SCREEN='lead'; render()`,
   and render() re-picks cur = pool()[i]: so opening the call log, Who texted me, call stats, routes or
   a record in the middle of a call came back on the NEXT lead, with the script at step 1 and the
   outcome screen gone. Two rules, both about the card already on screen and neither about who may
   be called (pool() and every gate in it are untouched):
     - Back from a side screen opened over the outcome screen returns to that outcome screen;
     - a repaint that nobody asked to move (same slot, lane and view as the last paint, no Next /
       Back / open-this-lead) keeps the lead whose call is still open instead of swapping it.
   "Open" is the same test _ocResume uses: the last dial row is this caller's pending / redial row,
   from today, under OC_RESUME_MS old, and the lead is not hard-suppressed. A deliberate move sets
   _MOVE, which render() spends once. screenLead() still runs its own do-not-contact and teammate
   checks on the lead it keeps. */
var _MOVE = 0, _PAINT = null, _SIDEUP = null;
/* A lead opened from the search outside the dial queue (_flForceOpen). Background repaints keep it on
   screen; any deliberate move (Next, a lane, another lead: _MOVE) lets it go. */
var _FORCEC = null;
function _callOpen(r){
  try{
    if(!r || hardSuppressed(r)) return false;
    var dl = (notes[r.c] || {}).dials || [], x = dl[dl.length - 1];
    return !!(x && (x.oc === 'pending' || x.oc === 'redial') && x.d === today() && (x.by || '') === (caller() || '')
              && (Date.now() - (+x.tsu || 0)) < OC_RESUME_MS);
  }catch(e){ return false; }
}
function _sideEnter(){
  if(SCREEN === 'outcome' && cur) _SIDEUP = cur.c;
  else if(SCREEN === 'lead' || SCREEN === 'after') _SIDEUP = null;
}
function _sideBack(){
  var up = _SIDEUP; _SIDEUP = null;
  if(up && cur && cur.c === up && _callOpen(cur)){ screenOutcome(); try{ window.scrollTo(0, 0); }catch(e){} return; }
  SCREEN = 'lead'; render();
}
/* Last afterCall args, so a language toggle can repaint that panel in place (it is built from
   closure args, not from `cur` alone the way the other screens are). */
var _lastAfter=null;
function render(){
  if(SCREEN!=='lead'){ return; }   // never stomp an interactive screen — advance() repaints fresh
  /* a number saved on a Find-a-number lead (here, on the board, or by a teammate's sync) */
  try{ promoteLookups(); }catch(e){ logErr(e, 'promoteLookups'); }
  try{ applyPasted(); }catch(e){ logErr(e, 'applyPasted'); }
  /* BOARD-LANE VIEW. Sits in front of the dial queue rather than filtering it: these lanes cover
     leads with no phone at all, which pool() cannot express and must not be taught to. */
  if(BLANE){
    /* a background repaint of the Find a number list keeps the box he is typing in, and its cursor */
    var _ae = document.activeElement, _fc = null, _ss = 0, _se = 0;
    try{ if(_ae && _ae.classList && _ae.classList.contains('lknum')){ _fc = _ae.getAttribute('data-c'); _ss = _ae.selectionStart; _se = _ae.selectionEnd; } }catch(e){}
    $('app').innerHTML = boardList(); wire();
    if(BLANE === '__lk'){
      try{ _lkWire(); }catch(e){ logErr(e, 'lk-wire'); }
      if(_fc){ try{ var _ni = document.querySelector('input.lknum[data-c="' + _fc.replace(/"/g, '') + '"]');
        if(_ni){ _ni.focus(); _ni.setSelectionRange(_ss, _se); } }catch(e){} }
      try{ var _sr = _sheetLead(); if(_sr) renderSheet(_sr); }catch(e){ logErr(e, 'lk-sheet'); }
      _lkSaveState();
    }
    return;
  }
  var P=pool();
  var _mv = _MOVE; _MOVE = 0;
  if(typeof _FORCEC !== 'undefined'){
    if(_mv) _FORCEC = null;
    else if(_FORCEC && cur && cur.c === _FORCEC){ screenLead(); return; }
  }
  if(!_mv && cur && _PAINT && _PAINT.i === i && _PAINT.l === lane && _PAINT.v === QVIEW && _callOpen(cur)
     && !P.some(function(x){ return x.c === cur.c; })){
    _clmTake(cur.c); wfResume(); screenLead(); return;      // see THE CALL STILL UP
  }
  /* An emptied lane and a never-populated lane are NOT the same event, and until now they printed the
     same words. Work every lead and the pool drains to zero, so a finished session was reporting
     "Nothing in this lane" — indistinguishable from a broken build or the wrong lane. Same rule as
     the fail-silent one on the auction horizon: an empty result must never look like missing data. */
  if(!P.length){
    var done = (_WORKED.length ? '<div class="sub">'+_WORKED.length+' lead'+(_WORKED.length===1?'':'s')+' worked this session.</div>' : '')
      + viewEmptyHtml();
    $('app').innerHTML=head()+'<div class="card">'+done+'</div><div class="sheetpad"></div>'; wire(); return;
  }
  /* Count what was ACTUALLY worked, not what is left in the pool. `P.length` was standing in for it,
     but the two diverge the moment an outcome removes a lead: log 5 do-not-contacts and the pool is
     empty, so it reported "0 worked" for a full session. A number on screen that is not the thing it
     is labelled is the same defect class as the "0% equity" and "$0 owed" bugs. */
  /* P is not empty here. `i` past its end means every lead left was stepped past with Next (which
     writes nothing) or the pool shrank behind him: they are all still due, so go back to the first
     one. "Queue clear" over a pool that still held leads stopped the dialing (F-site-02, 2026-11-13).
     The branch below is kept as a backstop and is not reached while this line stands. */
  if(i>=P.length){ i=0; try{ toast('Back to the first of '+P.length+' lead'+(P.length===1?'':'s')+' still in this list', {ms:2600}); }catch(e){} }
  if(i>=P.length){ _posSave(P, i); try{ WFT.pause('empty_queue'); }catch(e){}
    $('app').innerHTML=head()+'<div class="card"><b>Queue clear.</b><div class="sub">'
      +_WORKED.length+' lead'+(_WORKED.length===1?'':'s')+' worked this session.</div><div class="sub">'
      +viewEmptyHtml().replace(/^<b>[^<]*<\/b>/,'')+'</div>'
      +(_navHasBack(P)?'<button class="big" id="navback" style="background:#2a3f6b">&lsaquo; Back</button>':'')+'</div>'
      +'<div class="sheetpad"></div>'; if($('navback')) $('navback').onclick=navBack; wire(); return; }
  /* Keep the NUMBER position when the lead is unchanged. A legitimate lead-screen render (sync merge
     landing while he reads the card on number 2) must not snap him back to number 1. */
  var pc=cur&&cur.c, pp=phIdx;
  cur=P[i]; phIdx=(cur&&cur.c===pc&&pp<cur.p.length)?pp:0;
  _posSave(P, i);
  _PAINT = {i:i, l:lane, v:QVIEW};
  /* NEVER LAND ON A DEAD NUMBER. A lead can carry a number marked bad here or on the laptop's
     worker card; without this the card offers it as the one to dial. pool() has already dropped
     leads whose numbers are ALL bad, so this normally finds one — the second call is belt and
     braces for a mark that landed between the pool pass and this paint. */
  var _lv=nextLivePh(cur, phIdx); if(_lv<0) _lv=nextLivePh(cur, 0); if(_lv>=0) phIdx=_lv;
  /* Stake the claim on ARRIVAL at the lead, not on tapping dial. He reads the card, checks the
     file and rehearses the open before he dials — that whole stretch is exactly when the other
     phone must be told this one is taken. Claiming at dial-time would leave the most likely
     collision window completely unguarded. */
  _clmTake(cur.c);
  wfResume();
  screenLead();
}
/* ONE NAV ON EVERY SURFACE (2026-10-24): Board / Call Mode / Morning Worker, the same trio the
   board's control cluster leads with and the Morning Worker opens with. The board is the parent
   folder of this page on Pages (docs/call/ or docs/call/<seat>/ under docs/); on a file:// twin
   there is no board beside it, so the link is omitted rather than pointed at a 404. */
function head(){
  /* Every button counts with the SAME predicate pool() filters with — a count derived a second way
     is a count that drifts. Zero-count lanes are hidden (except Sale soon / Lis pendens, which
     always show so an empty build never reads as a broken build). */
  /* Read pool()'s per-lane pass rather than re-deriving. The old line here was
     `ROWS.filter(L.pred).length` — the same predicate but a DIFFERENT pipeline, with no
     suppression in it, so a button could read 40 above a lane that held 3.
     Hidden only at raw 0 (an empty build must never read as a broken build); a lane whose rows are
     all suppressed shows a dimmed 0, because hiding it would be exactly the silent cap the line
     below forbids. */
  var laneBtns = [laneDef('all'), laneDef('eq')].concat(LANES.filter(function(L){ return L.k !== 'all' && L.k !== 'eq'; })).map(function(L){
    var C = _LANEN[L.k] || {raw:0, net:0}, _cn = C.n || 0;
    if(!C.raw && L.hide0) return '';
    /* C.n: what the list holds if he taps this lane now (same seat, same view, one card per person) */
    return '<button data-l="'+L.k+'" class="'+(lane===L.k?'on':'')+(C.raw && !_cn?' dim':'')+'">'
         + L.lbl + (C.raw ? ' &middot; '+_cn : '')
         + ((QVIEW && (C.all|0) > _cn) ? ' <small style="opacity:.7">of '+C.all+'</small>' : '')+'</button>';
  }).join('');
  /* NO SILENT CAPS. Suppression is correct, but a list that quietly shrank looks identical to a list
     that was always that size — the exact confusion that hid 466 callable leads behind call_list's
     --max 30. Say the number out loud.
     Read from pool()'s last count rather than re-deriving it: this is THIS LANE's hidden count, and
     head() always renders downstream of a pool() call. */
  var sup = _SUPN;
  var _qh = (typeof textingHeld === 'function' && textingHeld())
    ? ('<div class="supn" style="background:#3d2c08;color:#F6E9C8">'+esc((typeof textHoldWhy==='function' && textHoldWhy()) || 'Texting is held — the do-not-contact list is stale.')+'</div>')
    : '';
  var _lkN = lkRows().length;
  var _lkBtn = (_lkN || lkSkippedRows().length || lkVacantRows().length) ? '<button data-lk="1" class="' + (BLANE === '__lk' ? 'on' : '') + '">&#128269; Find a number &middot; ' + _lkN + '</button>' : '';
  /* Bankruptcy check button RETIRED 2026-12-06: he marks bankruptcy by hand from the call log. */
  if(BLANE === '__bk') BLANE = null;
  /* THE CLOCK SITS ON TOP (2026-11-19). It was the last thing in viewBar(), under the lane and view
     buttons, which put Pause / +30 min / End work about 415-490px down the first screen. The script
     bar is fixed to the bottom, so on a short screen (375x553, an iPhone SE with Safari's bars up) it
     covered those buttons until he scrolled. Up here they are clear of it on every phone. */
  /* FIND A LEAD (2026-11-19): the search over every lead on this phone, first in the lane row. Opened
     by the document-level [data-find] listener, so it works on screens that never run wire(). */
  var _flBtn = '<button data-find="1" title="Find a lead by case, owner or street">&#128270; Find a lead</button>';
  try{
    var _rl = recentLeads()[0];
    if(_rl && !(SCREEN === 'lead' && BLANE !== '__lk' && cur && cur.c === _rl.c))
      _flBtn += '<button data-reclast="' + esc(_rl.c) + '" title="The last lead you worked">&#8617; ' + esc(String(ownerLabel(_rl.r)).slice(0, 22)) + '</button>';
  }catch(e){}
  return DFNAV + _qh + '<div class="top">'+wfBar()+'<div class="lane">'+_flBtn+laneBtns+_lkBtn+'</div>'
    + viewBar()
    + boardBar()
    +(sup?('<div class="supn">'+sup+' hidden &mdash; wrong number, opted out, dead, or <b>already called</b> '
          +'(by you or a teammate) &middot; <a href="#" id="reglink" style="color:var(--gold)">see the call log</a></div>'):'')
    /* TIER 3, on its own line and never folded into the number above it. "Opted out" and "we
       emailed them Tuesday" are different facts; a caller who cannot tell them apart cannot tell
       whether the list is short because it is clean or short because it is stale. */
    /* ALL RETRIES, SAID OUT LOUD (2026-09-30). When every lead left in the lane has been reached
       before, the list is a follow-up list, and it must read like one. */
    +((!QVIEW && _FRESHN >= 0)?('<div class="supn">'+(_FRESHN
          ? ('<b>'+_FRESHN+'</b> never contacted &middot; replies and Morning Worker hand-offs first, then fresh, then retries')
          : '<b>No fresh leads left in this lane</b> &mdash; every lead here was already called, emailed or texted. '
            +'New ones arrive with the next board rebuild.')+'</div>'):'')
    +(_DUPN?('<div class="supn">'+_DUPN+' more case'+(_DUPN===1?'':'s')+' folded in &mdash; <b>same owner, more than one case</b>, one card per person</div>'):'')
    +(_SUPT?('<div class="supn">'+_SUPT+' more hidden &mdash; <b>we already reached them another way</b> '
          +'(email, text, letter or door) within '+COOL_DEFAULT_H+'h</div>'):'')
    /* SEAT CHIP. Always rendered, even solo, because "am I splitting the list right now" is a
       question the caller must be able to answer without opening a menu — a partition you cannot
       see is one you assume is on when it is off, and that is the whole bug he asked to fix.
       The two hidden counts are printed SEPARATELY and never folded into `sup`: "carlos has it"
       and "opted out" are different facts and a caller must be able to tell them apart. */
    +seatChip()
    /* The build stamp, in the TOP bar on purpose. BUILT was baked into the page and rendered
       nowhere, so a phone serving last week's list had no visible tell — the operator's only signal
       was leads that felt stale. The bottom of the screen belongs to the sheet (fixed, z-40), which
       covers anything placed there; the top bar is the one strip nothing ever overlays. */
    +'<div class="supn">list built '+esc(BUILT.replace('T',' '))+errChip()+' &middot; <a href="#" id="cstatslink" style="color:var(--gold)">call stats</a>'
    +(function(){ var _rn = 0; try{ _rn = routeOpenN(); }catch(e){} return ' &middot; <a href="#" id="routeslink" style="color:var(--gold)">mail/knock' + (_rn ? ' ' + _rn : '') + '</a>'; })()
    +'</div>'
    +sessStrip()
    +'</div>';
}
/* ══════════════ THE BOARD'S NINE LANES, ON THE PHONE (2026-09-17) ══════════════
   A second strip under the dial lanes, not a replacement for them. The lanes above answer "who do I
   dial next"; these answer "where does the whole book stand", which is the question the laptop was
   the only place to ask. Same nine keys, same classifier, same counts — so a lane that reads 129 on
   the board reads 129 here, and tapping it lists the same 129 leads.

   COLLAPSED BY DEFAULT to one summary line. Nine more buttons permanently above the card would push
   the opener down the screen, and this page's whole reason for existing is that the thing he needs
   is reachable in one tap on a handset. */
var BBAR_OPEN = false;
function boardBar(){
  var c = funnelCounts(), tot = 0;
  FUNNEL_ORDER.forEach(function(k){ tot += c[k]; });
  if(!tot) return '';
  if(!BBAR_OPEN){
    /* The summary line names the two lanes that are ACTIONABLE-BUT-NOT-DIALABLE, because those are
       the ones that were invisible here before and they are the bulk of the book: TRACE is work for
       the skip-tracer, LETTER is work for the mail run. */
    var bits = [];
    if(c.trace)  bits.push(c.trace + ' to skip-trace');
    if(c.letter) bits.push(c.letter + ' to mail');
    if(c.door)   bits.push(c.door + ' to knock');
    return '<div class="supn"><a href="#" onclick="BBAR_OPEN=true;render();return false" '
         + 'style="color:var(--gold)">Board lanes &middot; ' + tot + ' leads</a>'
         + (bits.length ? ' &mdash; ' + bits.join(' &middot; ') : '') + '</div>';
  }
  var btns = FUNNEL_ORDER.map(function(k){
    var F = FUNNEL[k];
    return '<button data-b="' + k + '" class="' + (BLANE === k ? 'on' : '')
         + (c[k] ? '' : ' dim') + '">' + F.ic + ' ' + esc(F.t) + ' &middot; ' + c[k] + '</button>';
  }).join('');
  return '<div class="lane" style="margin-top:2px">' + btns + '</div>'
       + '<div class="supn">Every lead on the board, in the board\'s own lanes &middot; '
       + '<a href="#" onclick="BBAR_OPEN=false;BLANE=null;i=0;render();return false" '
       + 'style="color:var(--gold)">hide</a></div>';
}

/* The list behind a board-lane button. Read-only on purpose for the rows that are not dialable:
   the point of putting TRACE on the phone is to be able to SEE and HAND OFF the 1,068 leads nobody
   can call yet, not to invent a way to call them. */
function wpStreetFmt(street){
  /* Whitepages search needs the explicit apartment/unit word. A hash can be read as part of the
     street and suggest a different property. Same street and unit parsing rules as wp_web._wp_street. */
  var SUF = {st:1, ave:1, ct:1, ter:1, dr:1, rd:1, ln:1, pl:1, blvd:1, way:1, cir:1, pkwy:1, hwy:1, trl:1,
             street:1, avenue:1, court:1, terrace:1, drive:1, road:1, lane:1, place:1, circle:1};
  var ROUTE = {road:1, rd:1, highway:1, hwy:1, sr:1, us:1, route:1, rte:1, cr:1};
  var DIR = {n:1, s:1, e:1, w:1, ne:1, nw:1, se:1, sw:1};
  var ord = function(n){ n = parseInt(n, 10); var m = n % 100, d = n % 10;
    return n + ((m >= 10 && m <= 20) ? 'th' : (d === 1 ? 'st' : d === 2 ? 'nd' : d === 3 ? 'rd' : 'th')); };
  var s = String(street || '').replace(/\b([NSEW])APT\b/ig, '$1 APT'), unit = '', unitWord = 'Apt';
  var um = s.match(/(?:\b(?:apt|unit|ste|suite)\b\.?|#)\s*#?\s*([0-9A-Za-z\-]+)/i);
  if(um){ unit = um[1];
    if(/\bunit\b/i.test(um[0])) unitWord='Unit';
    else if(/\bsuite\b/i.test(um[0])) unitWord='Suite';
    else if(/\bste\b/i.test(um[0])) unitWord='Ste';
    s = s.replace(um[0], ' '); }
  /* A BARE UNIT AFTER THE SUFFIX ("100 SW 5 ST 9-14"): taken whole, before the split below would
     cut "9-14" into two numbers and make them "9th 14th" (2026-11-18, found against the paid
     Whitepages records, which spell it "Apt 9-14"). */
  if(!unit){
    var _rw = s.trim().split(/\s+/);
    if(_rw.length >= 3){
      var _lt = _rw[_rw.length-1], _pt = _rw[_rw.length-2].toLowerCase().replace(/[^a-z]/g, '');
      if(/\d/.test(_lt) && SUF[_pt] && !ROUTE[_pt]){ unit = _lt.replace(/[^0-9A-Za-z\-]/g, ''); _rw.pop(); s = _rw.join(' '); }
    }
  }
  /* "12 1/2 SW 3 ST": the fraction stays one token ("/" kept), never "1st 2nd" (judge, 2026-11-18) */
  var t = s.replace(/[^A-Za-z0-9 \/]/g, ' ').replace(/\s*\/\s*/g, '/').trim().split(/\s+/)
           .filter(function(w){ return w && w !== '/'; });
  if(!unit && t.length >= 3 && /^\d+$/.test(t[t.length-1]) && SUF[t[t.length-2].toLowerCase()]
     && !ROUTE[t[t.length-2].toLowerCase()]) unit = t.pop();
  /* A number after a building word is a label, not a street: "Bldg 3", "Lot 12", "Ph 2", never "3rd". */
  var NOORD = {bldg:1, building:1, lot:1, ph:1, spc:1, space:1, trlr:1, rm:1, room:1, fl:1, floor:1, apt:1, unit:1, ste:1};
  var out = t.map(function(w, i){
    var lo = w.toLowerCase();
    if(/\//.test(w)) return w;
    if(i > 0 && /^\d+$/.test(w)) return (ROUTE[t[i-1].toLowerCase()] || NOORD[t[i-1].toLowerCase()]) ? w : ord(w);
    if(DIR[lo] || lo === 'us' || lo === 'sr' || lo === 'cr') return w.toUpperCase();
    /* letters and digits mixed ("A1A", "B105") are codes: upper case; "5TH" stays an ordinal */
    if(/\d/.test(w) && /[a-z]/i.test(w) && !/^\d+(st|nd|rd|th)$/i.test(w)) return w.toUpperCase();
    return w.charAt(0).toUpperCase() + w.slice(1).toLowerCase();
  });
  /* Never emit a bare # into Whitepages: it misread this as another street number. Preserve Apt / Unit
     from the source; a bare unit after a street suffix defaults to Apt. Also split fused "CIR NAPT". */
  /* "# 7" WITH A SPACE (2026-12-18, Alejandro: the spelling Whitepages itself shows in its search bar and in
     Recent searches: "6947 W 7th Ave # 7"). 72d002c made this his call on 11-19 and the 12-06 audit put "Apt" back as a
     stale test; the glued "#111" is the form that failed on 11-18, the spaced one is what the bar accepts. */
  if(unit) out.push('#', unit.toUpperCase());
  return out.join(' ');
}
/* COPY ADDRESS (2026-11-18, Alejandro: "add a copy address button"). The string to paste into the
   Whitepages search bar, including an explicit "Apt N" / "Unit N" word (a bare # gave a wrong match).
   Street through wpStreetFmt (ordinal numbered streets and the unit, title case), then the
   city, FL and the ZIP. Ours is "5800 MARGATE BLVD APT 111, MARGATE, 33063" with no state, which the
   search bar does not match as reliably. */
function wpSearchFull(r){
  var a = String((r && r.a) || '').trim();
  if(!a) return '';
  var parts = a.split(',').map(function(x){ return x.trim(); }).filter(Boolean);
  var zip = (a.match(/(\d{5})(?:-?\d{4})?\s*$/) || [])[1] || String((r && r.z) || '');
  /* no commas ("123 NW 5TH ST 33125"): the trailing ZIP (and FL) is not a unit */
  var st0 = parts[0] || '';
  if(parts.length === 1) st0 = st0.replace(/\s+(FL|FLA|FLORIDA)?\.?\s*\d{5}(-?\d{4})?\s*$/i, '');
  var street = wpStreetFmt(st0);
  var city = '';
  for(var k = 1; k < parts.length && !city; k++){
    var c = parts[k].replace(/\b(FL|FLA|FLORIDA)\b\.?/ig, ' ').replace(/\d{5}(-\d{4})?/g, ' ')
                    .replace(/[^A-Za-z .'\-]/g, ' ').replace(/\s+/g, ' ').trim().replace(/^[\-.' ]+|[\-.' ]+$/g, '');
    if(/[A-Za-z]/.test(c)) city = c.toLowerCase().replace(/(^|[\s\-'])([a-z])/g, function(m, p1, p2){ return p1 + p2.toUpperCase(); });
  }
  return street + (city ? ', ' + city : '') + ', FL' + (zip ? ' ' + zip : '');
}
/* STREET ONLY (2026-12-18, Alejandro, from a screenshot of the search bar: "15260 Lincoln Dr", no city, no
   state, no ZIP). That is what Copy address, the Whitepages addr link and Copy all vacant addresses put on the
   clipboard: the street line with its ordinal and unit, and Whitepages' own dropdown supplies the city.
   wpSearchFull (the old city, FL and ZIP spelling) stays only so a link is still refused when the row carries
   no city: that check is what keeps a street-only search from opening a page that matches nothing. */
function wpSearchAddr(r){
  var f = wpSearchFull(r);
  return f ? f.split(', ')[0] : '';
}
function wpCopyBtn(r){
  var q = wpSearchAddr(r);
  if(!q) return '';
  return '<button type="button" class="wpcopy" data-addr="' + esc(q) + '" title="' + esc(q) + '" '
       + 'style="margin-left:6px;padding:2px 10px;min-height:30px;border-radius:8px;border:1px solid #2a3f6b;background:#132244;color:var(--gold);font:700 12.5px system-ui,sans-serif">'
       + '&#128203; Copy address</button>';
}
/* One listener for every Copy address button, so a repaint never leaves one unwired. */
if(typeof document !== 'undefined') document.addEventListener('click', function(ev){
  var lk = ev.target && ev.target.closest ? ev.target.closest('a[href^="https://www.whitepages.com/reverse-address#"]') : null;
  if(lk){
    /* the link still opens; the address rides to the clipboard on the same tap */
    var qa = ''; try{ qa = decodeURIComponent(String(lk.getAttribute('href')).split('#')[1] || ''); }catch(e){}
    if(qa && navigator.clipboard && navigator.clipboard.writeText){
      navigator.clipboard.writeText(qa).then(function(){ toast('Address copied: paste it in the Whitepages search bar.'); }, function(){});
    }
    return;
  }
  var b = ev.target && ev.target.closest ? ev.target.closest('button.wpcopy') : null;
  if(!b) return;
  ev.preventDefault(); ev.stopPropagation();
  var q = b.getAttribute('data-addr') || '';
  var done = function(){ toast('Copied: ' + q + '. Paste it in the Whitepages search bar.'); };
  try{
    if(navigator.clipboard && navigator.clipboard.writeText){ navigator.clipboard.writeText(q).then(done, function(){ prompt('Copy this:', q); }); }
    else prompt('Copy this:', q);
  }catch(e){ prompt('Copy this:', q); }
}, true);
function propertyLabel(r){
  if(r.a) return r.a;
  if(r.ag) return 'Possible property: ' + r.ag + ' — unverified';
  return 'Property address unresolved — check the case record';
}
function ownerLabel(r){
  return r.o || r.on || 'Owner name unresolved — check the case record';
}
/* ══════════════ BANKRUPTCY CHECK (2026-12-06, Alejandro) ══════════════
   Leads held as a POSSIBLE bankruptcy: a federal bankruptcy case under the owner's name with nothing
   on it that ties it to this owner (no address, no county). Nobody calls them until a person
   compares the filing with the owner. Each open case gets two taps:
     Not them  -> the engine adds that case to bk_overrides.json for this lead (a person's decision).
                  When the last case of a lead is cleared, the next build releases it to the normal
                  gates.
     It's them -> the engine turns the match exact: a hard hold that never comes back here. Permanent.
   The tap is saved on the lead note (notes[c].bkrev[case] = {d, ts, tsu, by}) and goes to the send
   bridge with every other note (saveNotes + queueSync). bk_review.py --from-notes applies it in the
   nightly bankruptcy run. Nothing on this page clears a hold by itself. Skip only moves a case to the
   end of the list on this phone, for this session. */
function bkrDec(c, no){
  var b = (notes[c] || {}).bkrev, x = b && b[no];
  return x && (x.d === 'is' || x.d === 'not') ? x.d : '';
}
function bkrOpen(r){ return (r.k || []).filter(function(k){ return !bkrDec(r.c, k.n); }); }
function bkrRows(){ return (BKR || []).filter(function(r){ return bkrOpen(r).length > 0; }); }
function bkrSave(c, no, d){
  if(d !== 'is' && d !== 'not') return;
  var r = (BKR || []).filter(function(x){ return x.c === c; })[0];
  if(!r || !(r.k || []).some(function(k){ return k.n === no; })) return;
  var n = notes[c] = notes[c] || {};
  n.bkrev = n.bkrev || {};
  if(n.bkrev[no] && n.bkrev[no].d === 'is') return;          /* It's them is permanent */
  n.bkrev[no] = {d:d, ts:nowTS(), tsu:Date.now(), by:caller()};
  delete BKSKIP[c + '|' + no];
  saveNotes(); try{ queueSync(); }catch(e){}
  toast(d === 'is' ? 'Saved: it is them. This lead stays held for bankruptcy.'
                   : (bkrOpen(r).length ? 'Saved: not them. This lead has another case to check.'
                                        : 'Saved: not them. The lead is released on the next build if nothing else holds it.'));
  render();
}
function bkrSkip(c, no){ BKSKIP[c + '|' + no] = Date.now(); render(); }
function bkrList(){
  var rows = bkrRows().map(function(r, ix){
    var open = bkrOpen(r), sk = open.every(function(k){ return BKSKIP[r.c + '|' + k.n]; });
    return {r:r, open:open, ix:ix, sk:sk};
  }).sort(function(a, b){ return (a.sk ? 1 : 0) - (b.sk ? 1 : 0) || a.ix - b.ix; });
  var nCases = rows.reduce(function(t, x){ return t + x.open.length; }, 0);
  var head_ = '<div class="card"><b>&#9878; Bankruptcy check &middot; ' + rows.length + '</b>'
            + '<div class="sub">These owners share a name with someone in a federal bankruptcy case, and nothing on '
            + 'the case ties it to this owner yet. They are held: nobody calls them until a person decides.</div>'
            + '<div class="sub">Open the case on CourtListener and compare the debtor with the owner and the property. '
            + '<b>Not them</b> clears that case for this lead. <b>It\'s them</b> keeps the lead held for good. '
            + 'Both are saved and applied in the nightly run; a cleared lead comes back on the next build.</div>'
            + '<div class="sub">' + nCases + ' open case' + (nCases === 1 ? '' : 's') + ' to check.</div></div>';
  if(!rows.length) return head() + head_ + '<div class="card">Nothing to check right now.</div><div class="sheetpad"></div>';
  var body = rows.map(function(x){
    var r = x.r;
    return '<div class="card"' + (x.sk ? ' style="opacity:.6"' : '') + '><b>' + esc(ownerLabel(r)) + '</b>'
         + (r.ct ? ' <span class="chip">' + esc(r.ct) + '</span>' : '')
         + '<div class="sub">' + esc(propertyLabel(r)) + '</div>'
         + x.open.map(function(k){
             var key = r.c + '|' + k.n;
             return '<div style="margin-top:10px;padding-top:8px;border-top:1px solid #2a3f6b">'
               + '<div><b>' + esc(k.n) + '</b>' + (k.ct ? ' &middot; ' + esc(k.ct) : '') + (k.f ? ' &middot; filed ' + esc(k.f) : '')
               + (BKSKIP[key] ? ' <span class="chip">skipped</span>' : '') + '</div>'
               + '<div class="sub">Why it is held: ' + esc(k.w || 'same name as the owner, no address or county on the case') + '</div>'
               + (k.u ? '<div class="flinks" style="margin-top:6px"><a href="' + esc(k.u) + '" target="_blank" rel="noopener">CourtListener search</a></div>' : '')
               + '<div style="display:flex;gap:6px;margin-top:8px">'
               + '<button class="bkdec" data-c="' + esc(r.c) + '" data-n="' + esc(k.n) + '" data-d="not" '
               + 'style="flex:1;min-width:0;min-height:44px;background:#132244;border:1px solid #2a3f6b;color:var(--ink);border-radius:10px">Not them</button>'
               + '<button class="bkdec" data-c="' + esc(r.c) + '" data-n="' + esc(k.n) + '" data-d="is" '
               + 'style="flex:1;min-width:0;min-height:44px;background:#132244;border:1px solid var(--gold);color:var(--gold);border-radius:10px">It\'s them</button>'
               + '<button class="bkskip" data-c="' + esc(r.c) + '" data-n="' + esc(k.n) + '" '
               + 'style="flex:0 0 auto;min-height:44px;padding:0 12px;background:#132244;border:1px solid #2a3f6b;color:var(--ink);border-radius:10px">Skip</button></div></div>';
           }).join('')
         + '</div>';
  }).join('');
  return head() + head_ + body + '<div class="sheetpad"></div>';
}
/* ══════════════ FIND A NUMBER (2026-10-22, Alejandro) ══════════════
   "all leads even ones with no phone numbers scraped throw them in ... call mode because then i
   can use whitepage to verify the number". The build marks lk on the coverage row of every lead
   that passed EVERY dial-queue gate (opt-outs, stays, diligence, equity floor, sale window) and is
   missing only a number; a lead whose own numbers are do-not-call is never marked. This list shows
   those leads for THIS seat with the Whitepages links. A number typed here is saved to the lead's
   note (n.phone, the same field the board's phone box writes) and the lead becomes an ordinary
   dial row with that one number, so the card, the outcome screen, the cooldowns and
   hardSuppressed() all apply to it exactly as to a traced number. Nothing here dials a lead the
   build held: an unmarked coverage row is never offered. */
var LKDONE = {}, LKSHOW = 200, LKEQ = false, LKSALE = false, LK30 = false, LKCLIPTEXT = {};
/* LKFOCUS: the list lead tapped last (its card has the gold border and the script drawer is filled
   for it). LKFROM: the lead opened from this list, so logging its call comes back here. LKDRAFT: what
   was typed in each box and not saved yet. All three are saved on this phone (_lkSaveState). */
var LKFOCUS = null, LKFROM = null, LKDRAFT = {};
function _lkDigits(v){ var d = String(v || '').replace(/\D/g, ''); if(d.length === 11 && d.charAt(0) === '1') d = d.slice(1); return d.length === 10 ? d : ''; }
/* PHONES OUT OF WHATEVER WAS COPIED (2026-11-18, Carlos: copy, paste, call, log is the slow part).
   A Whitepages copy is rarely just the number: a name, "Age 54", the number, "Mobile", city and ZIP
   has 17 digits, so _lkDigits refused it and he had to clean it by hand. This pulls each US number
   out of the text, in order, de-duplicated: (NPA) NXX-XXXX with optional +1 and the usual
   separators, or a bare run of 10 digits. Area code and exchange must start 2-9, and a number
   glued to more digits is skipped, so ages, ZIP codes and house numbers are never read as one. */
function _lkPhones(v){
  /* An email address is never a number (ten digits before the @), and a foreign number (a +57 mobile)
     is not a US one: both are blanked out before the search. */
  var t = String(v || '').slice(0, 20000).replace(/[^\s@]+@[^\s@]+/g, ' ')
            .replace(/\+(?!1)\d{1,3}[\s.\-]?\(?\d[\d\s.\-()]{5,}\d/g, ' '), out = [], m;
  var re = /(?:^|[^\d])(?:\+?1[\s.\-]?)?\(?([2-9]\d{2})\)?[\s.\-]{0,3}([2-9]\d{2})[\s.\-]{0,3}(\d{4})(?!\d)/g;
  while((m = re.exec(t))){ var d = m[1] + m[2] + m[3]; if(out.indexOf(d) < 0) out.push(d); }
  return out;
}
function lkAsDial(r, num){
  var o = {c:r.c, o:(r.o || r.on || ''), on:(r.on || ''), a:(r.a || ''), x:(r.x || ''), d:(typeof r.d === 'number' ? r.d : 9999),
           p:(num ? [num] : []), r:(num ? [''] : []), nl:1, sb:r.sb, pk:(r.pk || ('C' + r.c))};
  /* eqc / ab / ma (2026-11-11): the equity card, absentee flag and mailing address, so a No answer on a
     pasted number can route the lead to mail like any traced lead (noAnswerRoute). */
  ['ag','aw','xf','lp','e','ct','fo','z','pl','pcs','bq','bu','ne','st','rp','le','ln','lt','lu','eqc','cm','v','ab','ma','tx0'].forEach(function(k){
    if(r[k] !== undefined && r[k] !== null && r[k] !== '') o[k] = r[k]; });
  // dial rows carry st only for balloons; a tax deed keeps st so the text button picks the
  // tax-deed text (textFlags reads r.st === 'TD', and dial-row td is the back-taxes amount)
  if(o.st !== 'BAL' && o.st !== 'TD') delete o.st;
  return o;
}
/* VERIFIED EQUITY IS ON BOTH PHONES (2026-11-25, Alejandro: "im not seeing any new verified leads
   showing up there"). The seat split sent 108 of the 201 no-number Has equity leads, and 8 of the 11
   the equity worker verified on 11-24, to the other phone, where nobody on this one could see them.
   They are the scarcest leads on the book, so a Has equity lead ignores the seat split here and when
   its typed number becomes a dial row. A live claim (_clmOwner) still keeps two people off one lead,
   and every touch syncs, so the cooldowns hold across both phones. Everything else stays split. */
function _lkSeatOk(r){ return _seatMine(r) || isEquity(r); }
/* THE DIAL ROW A FIND-A-NUMBER LEAD BECOMES (2026-12-06). promoteLookups stamped a Has equity lead from
   the other seat's half onto this phone's seat; lkSave and the Whitepages capture did not, so the row
   they pushed kept the other seat's number. It opened only while the 90-minute _wpWork hold lasted (and
   a relative-only capture never takes that hold, so it did not open at all: the card left the list and
   the number sat on a row nobody here could reach). One builder for all three. */
function _lkDialRow(r, num){
  var row = lkAsDial(r, num);
  if(r && !_seatMine(r) && isEquity(r)){ var _ms = _seat(); if(_ms) row.sb = _ms.i; }
  return row;
}
function _lkOk(r){
  if(!r || !r.lk || LKDONE[r.c] || !_lkSeatOk(r) || _clmOwner(r.c)) return false;
  return !hardSuppressed(lkAsDial(r, ''));
}
/* SET ASIDE FROM THE LIST (2026-11-19, Alejandro). Two things stop a lookup before it starts, and
   both used to stay in the way while he scrolled for the next prospect:
     - the address is not on Whitepages  -> "Show skipped", one tap brings it back
     - the property is VACANT            -> the Vacant list: nobody lives there to call, so it is
       worked a different way (the vacant rundown: owner of record, why it is empty, who to reach)
   Each is a 'lookup' touch on the case note, so it syncs to the other seat and the board like any
   touch, is never counted as a dial, and is tied to the address it was said about: a lead whose
   address changes comes back to the list. The newest mark of each kind wins. */
var LKSKIPPED = false, LKVACANT = false;
function _lkMark(r, key){
  var latest = null;
  (((notes[r.c] || {}).touches) || []).forEach(function(t){
    if(t.ch !== 'lookup' || !t[key] || t[key].a !== (r.a || '')) return;
    if(!latest || +t.tsu > +latest.tsu) latest = t;
  });
  return latest ? latest[key] : null;
}
function lkAddressMissing(r){ var m = _lkMark(r, 'wpaddr'); return !!(m && m.missing); }
function lkIsVacant(r){ var m = _lkMark(r, 'vac'); return !!(m && m.on); }
function lkRows(){ return (COV || []).filter(_lkOk).filter(function(r){ return !lkAddressMissing(r) && !lkIsVacant(r); }); }
function lkSkippedRows(){ return (COV || []).filter(_lkOk).filter(function(r){ return lkAddressMissing(r) && !lkIsVacant(r); }); }
function lkVacantRows(){ return (COV || []).filter(_lkOk).filter(lkIsVacant); }
function _lkMarkSave(c, out, key, val){
  var r = (COV || []).filter(function(x){ return x.c === c && x.lk; })[0];
  if(!r) return;
  var n = notes[c] = notes[c] || {};
  n.touches = n.touches || [];
  var last = n.touches.reduce(function(at, t){ return Math.max(at, +t.tsu || 0); }, 0);
  var t = {ch:'lookup', d:today(), ts:nowTS(), tsu:Math.max(Date.now(), last + 1), out:out, by:caller()};
  val.a = r.a || '';
  t[key] = val;
  n.touches.push(t);
  saveNotes(); try{ queueSync(); }catch(e){}
  LKFOCUS = null;
  render(); _lkSaveState(); _lkScroll(false);
}
function lkAddressResult(c, missing){
  _lkMarkSave(c, missing ? 'Whitepages address not found' : 'Whitepages lookup restored', 'wpaddr', {missing:!!missing});
}
function lkVacantResult(c, on){
  _lkMarkSave(c, on ? 'Marked VACANT: moved to the Vacant list' : 'Vacant mark removed', 'vac', {on:!!on});
  if(on) toast('Moved to Vacant. It is under the Vacant button at the top of this list.');
}
/* Every vacant address, one per line, in the Whitepages spelling: what the vacant rundown takes. */
function lkVacantCopy(){
  var q = lkVacantRows().map(function(r){ return wpSearchAddr(r) || r.a || ''; }).filter(Boolean).join('\n');
  if(!q) return;
  var done = function(){ toast('Copied ' + lkVacantRows().length + ' vacant address(es).'); };
  try{
    if(navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(q).then(done, function(){ prompt('Copy this:', q); });
    else prompt('Copy this:', q);
  }catch(e){ prompt('Copy this:', q); }
}
/* A number already saved on the lead (this phone, the board, or a teammate's sync) makes it a
   dial row on load, so a lookup done yesterday is not done again today. */
function promoteLookups(){
  var n = 0;
  (COV || []).forEach(function(r){
    if(!r || !r.lk || LKDONE[r.c]) return;
    var num = _lkDigits((notes[r.c] || {}).phone), rel = false;
    /* RELATIVE-ONLY CAPTURES STAY OFF THE LIST TOO (2026-12-08, Alejandro: the same prospect kept coming
       back after every refresh). A Whitepages capture with 0 owner numbers and relatives saved them to
       notes.wpr only; wpcSave took the lead off Find a number for that session, but on the next load this
       read notes.phone alone, so the lead came back to the top of the list, already captured and already
       dialed. A saved relative / not-sure number that would pass the paste checks now promotes it the same
       way (applyPasted then adds the rest, tagged wpr). */
    if(!num){
      var _probe = _lkDialRow(r, '');
      wprList(r.c).some(function(e){ if(!pasteCheck(_probe, e.n).why){ num = e.n; rel = true; return true; } return false; });
    }
    if(!num) return;
    if(ROWS.some(function(x){ return x.c === r.c; })){ LKDONE[r.c] = 1; return; }
    /* a Has equity lead from the other seat's half joins THIS phone's dial queue (see _lkSeatOk) */
    var row = _lkDialRow(r, num);
    if(hardSuppressed(row)) return;
    if(rel) row.ps = ['wpr'];
    else if(wpmNums(r.c).indexOf(num) >= 0) row.ps = ['wpm'];
    ROWS.push(row); LKDONE[r.c] = 1; n++;
  });
  if(n){ ROWS = _dropExpired(ROWS); }
  return n;
}
/* WHAT TO LOOK UP FIRST (2026-10-26, Alex: "the leads you scrape up you can still throw them our way and
   we look them up through whitepages"). 0 = the Morning Worker sent it over (.wq), 1 = filed in the last
   14 days, newest first (the first call on a new filing is the edge), 2 = a dated sale, soonest first,
   3 = the rest, newest filing first. Order only: lkRows() still decides who is on the list. */
/* SALE SOON FIRST (2026-11-19, Alejandro: "where are the other leads? with a sale date and the ones
   that are about to hit their sale?"). 405 lis pendens filed in the last 14 days sat above every
   dated sale, so a lead going to auction this week was hundreds of cards down. Now a sale in the next
   14 days comes right after the Morning Worker picks, soonest first, ahead of the new filings. */
function _lkSoon(r){ return !!r && !r.lp && !r.xf && typeof r.d === 'number' && r.d >= 0 && r.d <= 14; }
function _lkGroup(r){
  try{ if(wqSet()[r.c]) return 0; }catch(e){}
  if(_lkSoon(r)) return 1;
  /* 2026-11-29 audit: a sale 15-45 days out is call_rows' band 0 (the prime window); it was below every
     new filing. 1.5 keeps _lkSoon, its "Sale in 14 days" button and the group-1/2 chips as they were. */
  if(!r.lp && !r.xf && typeof r.d === 'number' && r.d > 14 && r.d <= 45) return 1.5;
  var f = _filedMs(r);
  if((r.lp || r.xf) && f && (Date.now() - f) <= 14*86400000) return 2;
  if(!r.lp && !r.xf && typeof r.d === 'number' && r.d >= 0 && r.d < 9999) return 3;
  return 4;
}
function lkSorted(){
  _WQSET = null;
  return (LKVACANT ? lkVacantRows() : LKSKIPPED ? lkSkippedRows() : lkRows()).map(function(r, ix){ return {r:r, ix:ix, g:_lkGroup(r)}; }).sort(function(a, b){
    if(a.g !== b.g) return a.g - b.g;
    /* company owners after the people in the same group (Whitepages finds people, not LLCs); worker picks keep their order */
    if(a.g !== 0 && !a.r.co !== !b.r.co) return a.r.co ? 1 : -1;
    /* worker picks keep the worker panel's order: soonest sale, then newest filing */
    if(a.g === 0){ var da = (typeof a.r.d === 'number' && a.r.d >= 0) ? a.r.d : 99999,
                         db = (typeof b.r.d === 'number' && b.r.d >= 0) ? b.r.d : 99999;
                   return (da - db) || (_filedMs(b.r) - _filedMs(a.r)) || (a.ix - b.ix); }
    if(a.g === 1 || a.g === 1.5 || a.g === 3) return (a.r.d - b.r.d) || (a.ix - b.ix);
    return (_filedMs(b.r) - _filedMs(a.r)) || (a.ix - b.ix);
  }).map(function(o){ return o.r; });
}
function lookupList(){
  var all = lkSorted();
  /* "Has equity" (2026-10-26, Alex: "i need their information ... for them to have equity"): only
     rows with a known, positive equity figure. Unknown equity is not zero, so the default shows all. */
  /* 2026-11-15, Alex: "get phone numbers for the 210 verified leads". The button used the scraped `e`
     figure, which is not the Has equity lane: the 166 recorded-debt leads were missing from it. It now
     asks the lane's own question (isEquity: verified chain, net above zero), so what is under this
     button is exactly the verified-equity leads that still need a number. */
  var nEq = all.filter(isEquity).length, nSoon = all.filter(_lkSoon).length, n30 = all.filter(isEq30).length;
  var rows = LK30 ? all.filter(isEq30) : LKSALE ? all.filter(_lkSoon) : LKEQ ? all.filter(isEquity) : all;
  var head_ = '<div class="card"><b>&#128269; Find a number &middot; ' + all.length + '</b>'
            + ((_seat() && !SEAT_ALL) ? '<div class="sub">Only the leads assigned to this phone; the other seat holds the rest of the no-number leads.</div>' : '')
            + '<div class="sub">Look up the owner on Whitepages and enter a number you trust. '
            + 'Recent filings can appear before a sale date or verified equity is available.</div>'
            + '<div class="sub">The call script at the bottom is for the lead you tapped last (gold border). '
            + 'After you log the call you come back here, to the next lead on this list.</div>'
            + '<div style="display:flex;gap:6px;margin-top:8px;flex-wrap:wrap">'
            + '<button class="lkf' + (LKEQ || LKSALE || LK30 ? '' : ' on') + '" data-eq="0">All ' + all.length + '</button>'
            + '<button class="lkf' + (LK30 ? ' on' : '') + '" data-eq="3">&#9989; Verified 30%+ ' + n30 + '</button>'
            + '<button class="lkf' + (LKSALE && !LK30 ? ' on' : '') + '" data-eq="2">Sale in 14 days ' + nSoon + '</button>'
            + '<button class="lkf' + (LKEQ && !LKSALE && !LK30 ? ' on' : '') + '" data-eq="1">Has equity ' + nEq + '</button>'
            + '<button id="lkskipped" class="lkf' + (LKSKIPPED ? ' on' : '') + '">'
            + (LKSKIPPED ? 'Back to prospects' : 'Show skipped ' + lkSkippedRows().length) + '</button>'
            + '<button id="lkvacant" class="lkf' + (LKVACANT ? ' on' : '') + '">'
            + (LKVACANT ? 'Back to prospects' : '&#127962; Vacant ' + lkVacantRows().length) + '</button></div>'
            + (LKVACANT ? '<div class="sub" style="margin-top:8px">Marked vacant: nobody lives there to call. These are off the '
                + 'calling list and waiting for the vacant rundown (owner of record, why it is empty, who to reach).</div>'
                + (all.length ? '<button id="lkvaccopy" style="width:100%;min-height:44px;margin-top:8px">&#128203; Copy all ' + all.length + ' vacant address' + (all.length === 1 ? '' : 'es') + '</button>' : '')
              : LKSKIPPED ? '<div class="sub" style="margin-top:8px">Skipped because Whitepages did not have the address. Restore one to look it up again.</div>' : '')
            + '</div>';
  if(!rows.length) return head() + head_ + '<div class="card">' + (LKVACANT ? 'No lead is marked vacant.' : LKSKIPPED ? 'Nothing skipped.' : 'Nothing to look up right now.') + '</div><div class="sheetpad"></div>';
  var CAP = LKSHOW, shown = rows.slice(0, CAP);
  /* the script drawer is for the lead with the gold border: the first card until he taps another */
  if(!shown.some(function(r){ return r.c === LKFOCUS; })) LKFOCUS = shown[0].c;
  var body = shown.map(function(r){
    var bv = _bView(r);
    var clock = bv.auction ? 'Sale ' + esc(bv.auction) : 'no sale date on file';
    if(bv.auction && bv.days != null && bv.days < NO_SALE){
      clock += bv.days < 0 ? ' (date passed)' : bv.days === 0 ? ' (today)' : ' (in ' + bv.days + 'd)';
    } else if(!bv.auction && (r.lp || r.xf) && r.x){
      clock = 'Filed ' + esc(r.x) + ' &middot; ' + clock;
    }
    var c = r.eqc;
    var eq = c && c.q && c.n != null ? 'Net equity ' + money(c.n)
           : typeof r.e === 'number' ? r.e + '% equity estimate' : 'equity unknown';
    var eqStatus = '';
    if(c && !(c.q && c.n != null)){
      if(c.f && c.j == null) eqStatus = 'Recorded liens checked, judgment not posted';
      else if(!c.f && c.lb) eqStatus = esc(c.lb);
    }
    /* FRESH FILING (2026-11-16, Alex). A lis pendens case has no judgment yet: what is owed is in the
       COMPLAINT. So a new filing says what the complaint claims, or says plainly that the complaint
       has not been read and falls back to the recorded mortgage. "Judgment not posted" is kept for a
       case that should have one (a dated sale). A pleaded principal is not a payoff, and says so. */
    var owedLine = '';
    if(r.lp && !(c && c.j != null)){
      var m = r.cm || {};
      if(+m.p > 0){
        eq = 'Complaint claims ' + money(+m.p) + ' principal';
        owedLine = (m.dd ? 'In default since ' + esc(String(m.dd)) + '. ' : '')
                 + 'Interest and fees are on top of that'
                 + (+m.jr > 0 ? '. ' + m.jr + ' other lienholder' + (m.jr === 1 ? '' : 's') + ' named in the complaint' : '')
                 + (m.pg ? '. Read ' + (m.rd || 0) + ' of ' + m.pg + ' pages' : '');
        if(typeof r.v === 'number' && r.v > 0) owedLine += '. Value less that principal: ' + money(r.v - (+m.p));
      } else if(+m.o > 0){
        eq = 'Complaint: original loan ' + money(+m.o);
        owedLine = 'The complaint states no balance as a figure. That is the amount borrowed'
                 + (m.dd ? '. In default since ' + esc(String(m.dd)) : '')
                 + (+m.jr > 0 ? '. ' + m.jr + ' other lienholder' + (m.jr === 1 ? '' : 's') + ' named in the complaint' : '')
                 + (m.pg ? '. Read ' + (m.rd || 0) + ' of ' + m.pg + ' pages' : '');
      } else if(+m.fc > 0){
        eq = 'Foreclosed mortgage recorded at ' + money(+m.fc);
        owedLine = 'Recorded amount of the loan, not the balance. Complaint not read';
      } else if(+m.rm > 0){
        eq = 'Recorded open mortgage ' + money(+m.rm);
        owedLine = 'Complaint not read yet. That is the recorded amount, not the balance';
      } else {
        owedLine = 'Complaint not read yet, so what is owed is not known';
      }
      if(eqStatus === 'Recorded liens checked, judgment not posted') eqStatus = 'Recorded liens checked';
    }
    var links = fileLinks({fo:r.fo, ct:r.ct, o:(r.o || r.on || ''), a:(r.a || ''), c:r.c, z:r.z, mw:r.mw}).filter(function(x){
      return /Whitepages|People search|Coach/.test(x[0]); });
    var _g = _lkGroup(r), _on = (LKFOCUS === r.c);
    return '<div class="card lkcard" data-lkc="' + esc(r.c) + '"' + (_on ? ' style="border:1px solid var(--gold)"' : '') + '><b>' + esc(ownerLabel(r)) + '</b>'
         + (_on ? ' <span class="chip ok lkon">script below</span>' : '')
         + (_g === 0 ? ' <span class="chip ok">from Morning Worker</span>' : (_g === 1 ? ' <span class="chip hot">sale soon</span>' : (_g === 2 ? ' <span class="chip hot">new filing</span>' : '')))
         + '<div class="sub">' + esc(propertyLabel(r)) + wpCopyBtn(r) + '</div>'
         + (r.mw ? '<div class="sub">Owner\'s mailing address (tax roll): ' + esc(r.mw) + '</div>' : '')
         + '<div class="sub">' + clock + ' &middot; ' + eq + (r.ne ? ' &middot; has an email' : '') + '</div>'
         + (typeof r.v === 'number' && r.v > 0 ? '<div class="sub">Property value ' + money(r.v) + '</div>' : '')
         + (owedLine ? '<div class="sub">' + owedLine + '</div>' : '')
         + (eqStatus ? '<div class="sub">' + eqStatus + '</div>' : '')
         + (r.bq ? '<div class="sub" style="color:var(--gold)">Bankruptcy not checked. Ask first: Have you filed for bankruptcy?</div>' : '')
         + '<div class="flinks" style="margin-top:8px">' + links.map(function(x){
             return '<a href="' + esc(x[1]) + '" target="_blank" rel="noopener">' + esc(x[0]) + '</a>'; }).join('') + '</div>'
         + wpBlock(r)
         + '<div style="display:flex;gap:6px;margin-top:8px"><input class="lknum" data-c="' + esc(r.c) + '" type="text" autocapitalize="off" '
         + 'placeholder="Number or email you found" style="flex:1;min-width:0" value="' + esc(LKDRAFT[r.c] || '') + '">'
         + '<button class="lkadd" data-c="' + esc(r.c) + '">Call or email</button></div>'
         + (navigator.clipboard && navigator.clipboard.readText
             ? '<button class="lkclip big" data-c="' + esc(r.c) + '" style="width:100%;margin-top:6px;background:#1F6FEB'
               + (typeof _LKRING !== 'undefined' && _LKRING && _LKRING.c === r.c && Date.now() < _LKRING.until ? ';box-shadow:0 0 0 3px var(--gold)' : '') + '">&#128203; Paste &amp; call</button>' : '')
         + _lkPickHtml(r.c)
         + mailOnFileBtn(lkAsDial(r, ''))
         + wpcBtn(r.c)
         + '<div style="display:flex;gap:6px;margin-top:8px">'
         + (LKVACANT ? '' : '<button class="lkaddress" data-c="' + esc(r.c) + '" data-missing="' + (LKSKIPPED ? '0' : '1')
             + '" style="flex:1;min-width:0;min-height:44px;background:#132244;border:1px solid #2a3f6b;color:var(--ink);border-radius:10px">'
             + (LKSKIPPED ? 'Restore prospect' : 'Not on Whitepages') + '</button>')
         + '<button class="lkvac" data-c="' + esc(r.c) + '" data-on="' + (LKVACANT ? '0' : '1')
         + '" style="flex:1;min-width:0;min-height:44px;background:#132244;border:1px solid var(--gold);color:var(--gold);border-radius:10px">'
         + (LKVACANT ? 'Not vacant: back to prospects' : '&#127962; Vacant') + '</button></div>'
         + (wpeAddrs(r.c).length ? '<div class="sub">Owner email on file (Morning Worker sends it): ' + esc(wpeAddrs(r.c).join(', ')) + '</div>' : '')
         + '</div>';
  }).join('');
  var more = rows.length > CAP ? '<div class="card"><b>' + (rows.length - CAP) + ' more.</b><div class="sub">'
    + 'Showing the first ' + CAP + '.</div><button id="lkmore" style="margin-top:8px">Show ' + Math.min(200, rows.length - CAP)
    + ' more</button></div>' : '';
  return head() + head_ + body + more + '<div class="sheetpad"></div>';
}
/* ══════════════ WHITEPAGES NUMBERS ALREADY ON A LEAD ══════════════
   The paid lookup (POST /wp/lookup, about $0.22 a tap) was RETIRED 2026-11-13: the API key is
   gone and nothing on this page spends money on Whitepages any more. What stays is the record of
   lookups already made, notes.wpl {ts, n, cached, k}, so the numbers that were paid for remain one
   tap from a dial. A lead with no earlier lookup shows nothing here; the Whitepages links above
   and the paste box below are the way to find a number now. */
function wpDone(c){ var l = (notes[c] || {}).wpl; return (l && l.ts) ? l : null; }
function wpBlock(r){
  var c = r.c, l = wpDone(c), q = esc(c);
  if(!l) return '';
  var ks = l.k || {}, nums = Object.keys(ks);
  return '<div class="sub">Whitepages lookup on file, ' + (l.n || 0) + ' number' + ((l.n || 0) === 1 ? '' : 's') + '</div>'
       + (nums.length ? nums.map(function(n){
           return '<div class="wpnum"><button class="wpdial" data-c="' + q + '" data-n="' + esc(n) + '">&#9742; ' + esc(fmt(n))
                + ' &middot; ' + (ks[n] === 'owner' ? 'owner' : 'likely owner') + '</button></div>'; }).join('')
         : '<div class="sub">Whitepages had no number for the owner.</div>');
}
/* MORE THAN ONE NUMBER IN THE PASTE: one button per number, under the box. Built from the box's own
   draft, so a background repaint of the list keeps them. Each button goes through lkSave like a
   typed number: same do-not-call and hardSuppressed checks, nothing loosened. */
function _lkPickHtml(c){
  var ph = _lkPhones(LKDRAFT[c] || '');
  if(ph.length < 2) return '';
  return '<div class="sub" style="margin-top:6px">' + ph.length + ' numbers in what you pasted. Tap the one to call:</div>'
       + '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px">' + ph.slice(0, 8).map(function(n){
           return '<button class="lkpn" data-c="' + esc(c) + '" data-n="' + esc(n) + '">&#9742; ' + esc(fmt(n)) + '</button>'; }).join('') + '</div>';
}
/* PASTE & CALL (2026-11-18): one tap reads the clipboard (the tap is the gesture iOS and Android
   require), takes the number out of whatever was copied, saves it and dials, the same as typing it
   and tapping Call. Two or more numbers: they become buttons under the box. */
function lkClip(c){
  var inp = document.querySelector('input.lknum[data-c="' + String(c).replace(/"/g, '') + '"]');
  var manual = function(){ if(inp) inp.focus(); toast('Long-press the box and choose Paste, then tap Call'); };
  if(!(navigator.clipboard && navigator.clipboard.readText)){ manual(); return; }
  navigator.clipboard.readText().then(function(t){
    t = String(t || '');
    var _lr=_wpcRow(c), _wi=_wpCaptureItems(_lr,t);
    if(_wi){ _wpcRemember(c,_wi); WPC={c:c,items:_wi,back:null,from:'lk',txt:t}; wpcSave(c); return; }
    var ph = _lkPhones(t);
    if(ph.length === 1){ lkSave(c, t, true); return; }
    if(ph.length > 1){ LKCLIPTEXT[c]=t; LKDRAFT[c] = ph.map(fmt).join(' / '); LKFOCUS = c; _lkSaveState(); render();
      toast(ph.length + ' numbers found. Tap the one to call.'); return; }
    var em = (t.match(/[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}/) || [])[0];
    if(em && MAIL_OK){ LKDRAFT[c] = em; _lkSaveState(); render(); toast('An email was copied. Tap Call or email to write to it.'); return; }
    toast('No phone number on the clipboard. Copy it on Whitepages first.', {bad:true});
  }).catch(manual);
}
function lkSave(c, raw, viaClip){
  var r = (COV || []).filter(function(x){ return x.c === c && x.lk; })[0];
  if(!r){ toast('This lead is no longer on the lookup list', {bad:true}); return; }
  var _wi=_wpCaptureItems(r, raw);
  if(_wi){ _wpcRemember(c,_wi); WPC={c:c,items:_wi,back:null,from:'lk',txt:String(raw||'')}; wpcSave(c); return; }
  var _ph = _lkPhones(raw);
  if(_ph.length > 1){ LKCLIPTEXT[c]=String(raw||''); LKDRAFT[c] = _ph.map(fmt).join(' / '); LKFOCUS = c; _lkSaveState(); render();
    toast(_ph.length + ' numbers in that. Tap the one to call.'); return; }
  /* the old digits-only reading, only for text that is nothing but a number: "Age 54 33172 Apt 123"
     must not glue its digits into one number and dial it */
  var num = _ph[0] || (/^[\d\s().+\-]*$/.test(String(raw || '')) ? _lkDigits(raw) : '');
  if(!num){ toast('Type a 10-digit number', {bad:true}); return; }
  if(dncElsewhere(num)){ toast('Not saved: that number is on the do-not-call list', {bad:true}); return; }
  var row = _lkDialRow(r, num), why = hardSuppressed(row);
  if(why){ toast('Not saved: ' + why, {bad:true}); return; }
  var n = notes[c] || (notes[c] = {});
  n.phone = num;
  n.wpm = n.wpm || []; if(n.wpm.indexOf(num) < 0) n.wpm.push(num);
  _wpContactFromText(r, num, LKCLIPTEXT[c] || raw);
  delete LKCLIPTEXT[c];
  _wpWorkTake(c);  // the person who found this owner number gets this card for the work-through
  row.ps = ['wpm'];
  try{ recAdd(c); }catch(e){}
  saveNotes(); try{ queueSync(); }catch(e){}
  var existing = ROWS.filter(function(x){ return x.c === c; })[0];
  if(existing){ _addNum(existing, num); row = existing; }
  else ROWS.push(row);
  /* Where to come back to: the lead after this one on the list, so the call's outcome returns him
     to the next lead to look up, not to the dial queue (2026-11-09). */
  var _lks = lkSorted(), _nx = null;
  for(var _q = 0; _q < _lks.length; _q++) if(_lks[_q].c === c){ _nx = (_lks[_q + 1] || _lks[_q - 1] || {}).c || null; break; }
  var wasScreen = SCREEN, wasBoard = BLANE;
  SCREEN = 'lead';
  LKFROM = c;
  if(!_openCase(c, num)){
    LKFROM = null; SCREEN = wasScreen; BLANE = wasBoard;
    LKDRAFT[c] = num;
    _lkSaveState();
    return;
  }
  LKDONE[c] = 1;
  delete LKDRAFT[c];
  LKFOCUS = _nx;
  _lkSaveState();
  /* SAVE & CALL means call: the card is open on that number, so tap its dial button for him. The
     same handler logs the attempt and opens the outcome screen; outside 8-8 it only arms. */
  if(cur && cur.c === c && SCREEN === 'lead'){ var _d = $('dial'); if(_d){
    /* Paste & call reaches here after the clipboard promise, outside his tap. Clicking the dial link
       then may be stopped by the popup blocker (a dialer that opens a new tab), and the click would
       still have logged a dial and opened the outcome screen for a call that never rang. When the
       browser cannot confirm his tap is still active, the card asks for the tap instead. */
    if(viaClip && !_lkInTap()) _lkTapToDial(_d, num); else _d.click(); } }
}
function _lkInTap(){
  try{ return !!(navigator.userActivation && navigator.userActivation.isActive); }catch(e){ return false; }
}
function _lkTapToDial(a, num){
  if(!a || a.getAttribute('href') === '#') return;   /* log-only or outside-hours button: leave it as it is */
  a.classList.add('tapdial');
  a.innerHTML = '&#128222; Tap to dial<br>' + esc(fmt(num));
  try{ a.scrollIntoView({block:'center'}); }catch(e){}
  toast('Number saved. Tap the big green button to dial.', {ms:4000});
}
/* ══════════════ FIND A NUMBER: SAVED PLACE AND THE WAY BACK (2026-11-09, Alex) ══════════════
   "From whenever you land on the page, I want you to save a ... format for you to retrace and go back
   and have a saved format on the find a number category." Saved on this phone only, per page (each seat
   has its own URL), in localStorage fcLkState:<path> as JSON:
     on    the Find a number list was open          eq/show  the All / Has equity filter, how many shown
     f     the lead tapped last (gold border)       y        scroll position on the list
     from  the lead opened from the list            dr       numbers or emails typed and not saved yet
   A reload (pull to refresh, a new build, iOS dropping the tab while the dialer is open) puts him back:
   on the list at that lead, or on the card he opened from it. Same calendar day for the place; typed
   drafts are kept 7 days, and only for leads still on the list. Nothing here is synced or sent, and it
   decides nothing about who may be called: lkRows() and hardSuppressed() still do. */
var _LKK = 'fcLkState:' + (typeof location !== 'undefined' ? location.pathname.replace(/index\.html?$/i, '') : '');
var _LKY = 0;
function _lkSaveState(){
  try{
    if(BLANE === '__lk') _LKY = window.scrollY || 0;
    localStorage.setItem(_LKK, JSON.stringify({d: new Date().toDateString(), ts: Date.now(),
      on: BLANE === '__lk' ? 1 : 0, eq: LKEQ ? 1 : 0, e30: LK30 ? 1 : 0, sale: LKSALE ? 1 : 0, skipped:LKSKIPPED ? 1 : 0, vacant:LKVACANT ? 1 : 0, show: LKSHOW, f: LKFOCUS, from: LKFROM, y: _LKY, dr: LKDRAFT}));
  }catch(e){}
}
function _lkLoadState(){
  var s = null;
  try{ s = JSON.parse(localStorage.getItem(_LKK) || 'null'); }catch(e){ s = null; }
  if(!s || typeof s !== 'object') return null;
  if(s.dr && typeof s.dr === 'object' && typeof s.ts === 'number' && (Date.now() - s.ts) < 7*86400000){
    Object.keys(s.dr).forEach(function(c){ var v = s.dr[c]; if(typeof v === 'string' && v && LKDRAFT[c] === undefined) LKDRAFT[c] = v.slice(0, 200); });
  }
  if(s.d !== new Date().toDateString()) return null;
  LKEQ = s.eq === 1; LKSALE = s.sale === 1; LK30 = s.e30 === 1;
  LKSKIPPED = s.skipped === 1; LKVACANT = s.vacant === 1 && !LKSKIPPED;
  if(typeof s.show === 'number' && s.show >= 200) LKSHOW = Math.min(s.show, 5000);
  if(typeof s.f === 'string') LKFOCUS = s.f;
  if(typeof s.y === 'number') _LKY = s.y;
  return s;
}
/* start(): back to the list, or to the card opened from it */
function _lkResume(){
  var s = _lkLoadState();
  var on = {}; lkRows().forEach(function(r){ on[r.c] = 1; });
  Object.keys(LKDRAFT).forEach(function(c){ if(!on[c]) delete LKDRAFT[c]; });
  if(!s) return false;
  if(typeof s.from === 'string' && s.from && ROWS.some(function(r){ return r.c === s.from; })){
    LKFROM = s.from; BLANE = null;
    _openCase(s.from);
    if(cur && cur.c === s.from) return true;
    LKFROM = null;
  }
  /* on the list, or on a card from it that cannot reopen (just dialled, so it is cooling down): the list */
  if((s.on || s.from) && lkRows().length){ BLANE = '__lk'; render(); _lkScroll(!s.from); return true; }
  return false;
}
function _lkScroll(useY){
  try{
    var el = LKFOCUS ? document.querySelector('.lkcard[data-lkc="' + String(LKFOCUS).replace(/"/g, '') + '"]') : null;
    if(el && el.scrollIntoView) el.scrollIntoView({block: 'center'});
    else if(useY) window.scrollTo(0, _LKY || 0);
  }catch(e){}
}
/* The list lead the script drawer is filled for: the one tapped last, else the first on the list.
   Off the list it is the open card, as before. */
function _sheetLead(){
  if(BLANE === '__lk' && SCREEN === 'lead'){
    var hit = null, k;
    if(LKFOCUS) for(k = 0; k < (COV || []).length; k++) if(COV[k] && COV[k].c === LKFOCUS){ hit = _lkOk(COV[k]) ? COV[k] : null; break; }
    if(!hit){ var L = lkSorted(); if(L.length){ hit = L[0]; LKFOCUS = hit.c; } }
    if(hit) return lkAsDial(hit, '');
  }
  return cur;
}
/* The call on a lead opened from the list is over (outcome logged, Next, Back): go back to the list,
   at the lead after it. Undoes the one-off view switch _openCase made, so the dial queue is where he
   left it when he goes back to it. */
function _lkReturn(){
  LKFROM = null;
  try{ _qvRestore(); }catch(e){}
  if(cur) delete cur._rcStay;
  SCREEN = 'lead'; BLANE = '__lk';
  render();
  _lkScroll(false);
  _lkSaveState();
}
/* The list is rebuilt on every render (a sync landing, the worker banner). Keep what he was typing
   and where the cursor was. */
function _lkWire(){
  var app = $('app'); if(!app) return;
  Array.prototype.forEach.call(app.querySelectorAll('input.lknum'), function(inp){
    inp.oninput = function(){ var c = inp.getAttribute('data-c'); if(!c) return;
      if(inp.value) LKDRAFT[c] = inp.value.slice(0, 200); else delete LKDRAFT[c]; _lkSaveState(); };
  });
  Array.prototype.forEach.call(app.querySelectorAll('.lkcard'), function(el){
    var pick = function(){ var c = el.getAttribute('data-lkc'); if(!c || c === LKFOCUS) return;
      var old = app.querySelector('.lkcard[data-lkc="' + String(LKFOCUS || '').replace(/"/g, '') + '"]');
      if(old){ old.style.border = ''; var oc = old.querySelector('.lkon'); if(oc) oc.remove(); }
      LKFOCUS = c; el.style.border = '1px solid var(--gold)';
      var b = el.querySelector('b'); if(b && !el.querySelector('.lkon')) b.insertAdjacentHTML('afterend', ' <span class="chip ok lkon">script below</span>');
      try{ var r = _sheetLead(); if(r) renderSheet(r); }catch(e){ logErr(e, 'lk-sheet'); }
      _lkSaveState(); };
    el.addEventListener('focusin', pick);
    el.addEventListener('click', pick, true);
    Array.prototype.forEach.call(el.querySelectorAll('.flinks a'), function(a){
      a.addEventListener('click', function(){ _LKWP = {c: el.getAttribute('data-lkc'), t: Date.now()}; });
    });
  });
}
/* BACK FROM WHITEPAGES (2026-11-18). He taps a Whitepages link on a list card, copies the number in
   the other tab and comes back. A sync landing while he was away repaints the list, so the card he
   searched for can be off screen. On return the page scrolls that card to the middle of the screen
   and rings its Paste & call button: one tap to save and dial. Only within 20 minutes. */
var _LKWP = null, _LKRING = null;
if(typeof document !== 'undefined') document.addEventListener('visibilitychange', function(){
  try{
    if(document.visibilityState !== 'visible' || !_LKWP || BLANE !== '__lk') return;
    if(Date.now() - _LKWP.t > 20 * 60000){ _LKWP = null; return; }
    var c = _LKWP.c; _LKWP = null;
    var el = document.querySelector('.lkcard[data-lkc="' + String(c).replace(/"/g, '') + '"]');
    if(!el) return;
    el.scrollIntoView({block: 'center'});
    /* the ring is page state, so a repaint in the next few seconds draws it again */
    _LKRING = {c: c, until: Date.now() + 4000};
    var b = el.querySelector('button.lkclip');
    if(b){ b.style.boxShadow = '0 0 0 3px var(--gold)';
      setTimeout(function(){ var b2 = document.querySelector('.lkcard[data-lkc="' + String(c).replace(/"/g, '') + '"] button.lkclip'); if(b2) b2.style.boxShadow = ''; }, 4100); }
  }catch(e){ logErr(e, 'lk-back'); }
});
var _lkScrollT = null;
if(typeof window !== 'undefined') window.addEventListener('scroll', function(){
  if(BLANE !== '__lk' || SCREEN !== 'lead') return;
  clearTimeout(_lkScrollT); _lkScrollT = setTimeout(_lkSaveState, 400);
}, {passive: true});
/* ══════════════ PASTE A NUMBER AND CALL (2026-10-24, Alejandro) ══════════════
   "a input for us to put the phone number copied from the whitepages and paste it and act as a
   regular call button and transitions over to the outcome page where we log everything". On every
   lead card. The number is checked, added to this lead's numbers (tagged 'wpm'), saved to the
   lead's note (notes.wpm, and notes.phone when that is empty, the board's phone box) and synced;
   then the card's own dial button is tapped, so the dial is logged, the cooldown and team claim
   are set and the outcome screen opens exactly as for a traced number.
   NOT LOOSENED: a number on this lead's do-not-call list, a number marked bad, and anything
   hardSuppressed() refuses (person opt-out, stay, never-contact) is refused here too. A pasted
   number is NOT checked against the do-not-call registry; that is open with the attorney, and the
   card says so next to the box. */
function wpmNums(c){
  var out = [];
  (((notes[c]||{}).wpm)||[]).forEach(function(x){ var d = _lkDigits(x); if(d && out.indexOf(d) < 0) out.push(d); });
  return out;
}
function _addNum(r, num, tag){
  var p = r.p = r.p || [];
  for(var k=0;k<p.length;k++){ if(String(p[k]).replace(/\D/g,'').slice(-10) === num) return k; }
  r.r = r.r || []; r.ps = r.ps || [];
  while(r.r.length < p.length) r.r.push('');
  while(r.ps.length < p.length) r.ps.push('');
  p.push(num); r.r.push(''); r.ps.push(tag || 'wpm');
  return p.length - 1;
}
/* Whitepages knows which person a number appeared under; keep the mapping by digits so adding
   or reordering phone entries never attaches a name to the wrong line. */
function wpContactName(r, ix){
  if(!r || !r.c || ix < 0) return '';
  var d=_lkDigits((r.p||[])[ix]); if(d.length!==10) return '';
  var a=(notes[r.c]||{}).wpmContacts||[];
  for(var j=a.length-1;j>=0;j--){
    var x=a[j], n=x&&_lkDigits(x.n), s=String(x&&x.name||'').replace(/\s+/g,' ').trim();
    if(n===d && s && s.length<=80 && !/[<>\r\n]/.test(s)) return s;
  }
  return '';
}
function _wpContactSet(c, num, name){
  var d=_lkDigits(num), s=String(name||'').replace(/\s+/g,' ').trim();
  if(!c || d.length!==10 || !s || s.length>80 || /[<>\r\n]/.test(s)) return false;
  var n=notes[c]||(notes[c]={}), a=n.wpmContacts=n.wpmContacts||[], x=null;
  for(var j=0;j<a.length;j++) if(a[j] && _lkDigits(a[j].n)===d){ x=a[j]; break; }
  if(!x){ x={n:d}; a.push(x); }
  x.n=d; x.name=s; x.ts=Date.now(); x.by=caller(); return true;
}
function _wpContactFromText(r, num, raw){
  if(!r || !raw || typeof wpParse!=='function') return false;
  var d=_lkDigits(num), a=[];
  try{ a=wpParse(String(raw), r.o || r.on || ownerLabel(r), r.c) || []; }catch(e){ return false; }
  for(var j=0;j<a.length;j++) if(a[j] && a[j].t==='p' && _lkDigits(a[j].v)===d && a[j].nm)
    return _wpContactSet(r.c, d, a[j].nm);
  return false;
}
function wpContactFirst(r, ix){
  var n=wpContactName(r,ix); return n ? firstName({o:n,on:n}) : '';
}
/* Pasted numbers saved on this phone, the board or a teammate's phone ride along on their lead. */
function applyPasted(){
  ROWS.forEach(function(r){
    wpmNums(r.c).forEach(function(num){ if(!pasteCheck(r, num).why) _addNum(r, num); });
    wprList(r.c).forEach(function(e){ if(!pasteCheck(r, e.n).why) _addNum(r, e.n, 'wpr'); });
  });
}
/* ══════════════ WHOSE NUMBER: OWNER / RELATIVE / NOT SURE (2026-11-03, Alex) ══════════════
   "I need a better system for logging the phone calls I am dialing on the relatives from Whitepages."
   He dials relatives he finds on whitepages.com; those calls were placed on his phone and never
   reached the lead's log, so the dial count, the outcome and the next session knew nothing.
   The paste boxes (card and after-call) now ask whose number it is. Owner keeps the old path
   (notes.wpm). Relative and Not sure go to notes.wpr = [{n, k:'r'|'u', ts, by}], a list nothing else
   reads as an owner number: the board's text batch, the worker, the send bridge and notes.phone never
   see it. Both are call only, never texted from Call Mode. A tag on a number the lead already had (a
   traced number that turned out to be the sister's) is recorded the same way and wins over its source.
   LEGAL REVIEW: calling relatives is not cleared by the attorney. With RELDIAL false (the default) a
   relative number's initial button records a call he already placed so
   it still counts as one dial with an outcome. A visible warning shows whenever Relative is picked and
   on the card of a relative number. The outcome screen's current-number Redial link is available
   at Alejandro's direction (2026-11-19). Not checked against the do-not-call registry, same as any paste. */
var PASTEKIND = 'o', PASTEKIND_C = null;
function wprList(c){
  var out = [], seen = {};
  (((notes[c]||{}).wpr)||[]).forEach(function(e){
    var d = _lkDigits(e && e.n), k = e && e.k;
    if(!d || (k !== 'r' && k !== 'u')) return;
    if(seen[d] != null){ if(k === 'r') out[seen[d]].k = 'r'; return; }   /* relative wins over not sure */
    seen[d] = out.length; out.push({n:d, k:k});
  });
  return out;
}
function relKindNum(c, num){
  var d = _lkDigits(num); if(!d) return '';
  var l = wprList(c);
  for(var j=0;j<l.length;j++) if(l[j].n === d) return l[j].k;
  return '';
}
function relKind(r, i){ return r ? relKindNum(r.c, (r.p||[])[i]) : ''; }
function relLogOnly(r, i){ return !RELDIAL && relKind(r, i) === 'r'; }
function _pasteKind(r){ if(!r || PASTEKIND_C !== r.c){ PASTEKIND = 'o'; PASTEKIND_C = r ? r.c : null; } return PASTEKIND; }
function _kindHtml(id){
  return '<div class="pckind" id="' + id + '" role="group" aria-label="Whose number is it">'
    + '<span class="pcklab">Whose number?</span>'
    + [['o','Owner'],['r','Relative'],['u','Not sure']].map(function(x){
        return '<button type="button" data-k="' + x[0] + '" class="' + (PASTEKIND === x[0] ? 'on' : '') + '">' + x[1] + '</button>'; }).join('')
    + '</div><div class="pckwarn" id="' + id + 'w">' + _kindWarn(PASTEKIND) + '</div>';
}
function _kindWarn(k){
  if(k === 'r') return '<div class="warnbar" style="margin:6px 0 0">&#9888; RELATIVE: calling relatives is <b>not cleared by the attorney</b> yet. '
    + 'Ask only for the owner to call you back. Do not say foreclosure, auction, sale, case or any amount to a relative.'
    + (RELDIAL ? '' : '<br><b>Call Mode will not dial it.</b> Dial it on your phone, then tap the log button so the call counts and gets an outcome.')
    + '</div>';
  if(k === 'u') return '<div class="nc" style="margin-top:6px">Not sure whose: ask for the owner by name and confirm who you are speaking with before you mention the filing.</div>';
  return '';
}
function _wireKind(id, onChange){
  var box = $(id); if(!box) return;
  Array.prototype.forEach.call(box.querySelectorAll('button[data-k]'), function(b){
    b.onclick = function(){
      PASTEKIND = b.getAttribute('data-k');
      Array.prototype.forEach.call(box.querySelectorAll('button[data-k]'), function(x){ x.classList.toggle('on', x === b); });
      var w = $(id + 'w'); if(w) w.innerHTML = _kindWarn(PASTEKIND);
      if(onChange) onChange();
    };
  });
}
/* The go-button label for a pasted number of the chosen kind. */
function _kindGoLabel(num){
  if(PASTEKIND === 'r' && !RELDIAL) return 'Save & log a call to ' + fmt(num);
  return 'Save & call ' + fmt(num);
}
/* Save a relative / not-sure number: notes.wpr only (never wpm, never notes.phone). Same refusals as
   any paste (pasteCheck). Returns the _savePasted shape or null. */
function _saveOther(r, raw, k){
  var v = pasteCheck(r, raw);
  if(!v.num || v.why){ toast(v.why || 'Paste a 10-digit US number', {bad:true}); return null; }
  var p0 = (r.p||[]).length;
  var n = notes[r.c] = notes[r.c] || {status:'', note:''};
  n.wpr = n.wpr || [];
  var hit = null;
  n.wpr.forEach(function(e){ if(e && _lkDigits(e.n) === v.num) hit = e; });
  if(!hit) n.wpr.push({n:v.num, k:k, ts:Date.now(), by:caller()});
  else if(k === 'r') hit.k = 'r';
  saveNotes(); try{ queueSync(); }catch(e){}
  var idx = _addNum(r, v.num, 'wpr');
  return {k:idx, num:v.num, was:(idx < p0)};
}
/* A number that is do-not-call on ANY lead is do-not-call here (2026-11-01). pasteCheck and lkSave used to look
   only at the lead's own `dn`, so a number flagged on lead B could be typed into lead A and dialled. Two sources:
   every row's `dn`, and the build's whole-book list (payload `n`), which also covers a lead with no dial row. */
function dncElsewhere(num){
  if(!num) return false;
  if((DNCALL||[]).some(function(x){ return String(x||'').replace(/\D/g,'').slice(-10) === num; })) return true;
  return (ROWS||[]).some(function(rw){ return (rw.dn||[]).some(function(x){
    return String((x||[])[0]||'').replace(/\D/g,'').slice(-10) === num; }); });
}
function pasteCheck(r, raw){
  /* A COPIED BLOCK, NOT JUST DIGITS (2026-12-06). "Name, Age 54 / number Mobile / Miami FL ZIP" has
     more than ten digits, so _lkDigits refused it on the card's box with "Paste a 10-digit US number"
     while Find a number's box (_lkPhones, 2026-11-18) read it. One number in the text is that number;
     text that is nothing but a number keeps the old digits reading; two or more says so. */
  var _s = String(raw == null ? '' : raw), _ph = _lkPhones(_s);
  var num = _ph.length === 1 ? _ph[0] : (/^[\d\s().+\-]*$/.test(_s) ? _lkDigits(_s) : '');
  if(!num && _ph.length > 1) return {why:_ph.length + ' numbers in what you pasted. Paste one number at a time.'};
  if(!num) return {why:'Paste a 10-digit US number'};
  if((r.dn||[]).some(function(x){ return String((x||[])[0]||'').replace(/\D/g,'').slice(-10) === num; }))
    return {num:num, why:'That number is on the do-not-call list for this lead. It cannot be dialed from here.'};
  if(dncElsewhere(num)) return {num:num, why:'That number is on the do-not-call list. It cannot be dialed from here.'};
  if(badSet(r)[num]) return {num:num, why:'You marked that number bad on this lead.'};
  var probe = {}; for(var k in r){ if(Object.prototype.hasOwnProperty.call(r, k)) probe[k] = r[k]; }
  probe.p = [num]; probe.r = [''];
  var h = hardSuppressed(probe);
  if(h) return {num:num, why:'Not dialed: ' + h};
  return {num:num, why:''};
}
/* ---- EMAIL FROM THE CARD (2026-10-24 paste; the send is the bridge's).
   The address goes in the same box as a number. The card composes the board's email for this
   lead's stage (the block above, one copy) and hands it to POST /send, the same request the
   Morning Worker uses. That is what decides the address is verified, picks the From address
   (warm-up aliases, Reply-To on bsgflorida.com), and applies the opt-out ledger, the bounce
   list, the stay/county hold, the first-touch pause, the slow restart and the daily caps.
   This page does not open the mail app or Gmail. Those would leave from whatever account the
   phone is signed into, and none of those checks would run.
   What this page still refuses before the screen opens, because it can see it without the
   ledger: hardSuppressed() (person opt-out, hard no, wrong number, dead), a reply on file, the
   closed three-email ladder, a baked first-touch rule of 'paused', and the investor lane.
   slow_restart and the daily caps are not reimplemented here. The bridge applies them when
   Send is tapped, and a refusal is shown as the bridge wrote it. `ln` (confirmed bridge
   sends) still seeds the stage so a lead cadence already emailed does not get a second
   first touch. A touch is written only after /send answers ok. */
var MAIL_OK = (typeof _mailBodies === 'function' && typeof _subjLine === 'function' && typeof _mailPick === 'function');
var _MAIL = null;
var _mailSendP = null;
function _mailAddr(raw){
  var m = String(raw||'').trim().toLowerCase().match(/[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}/);
  return m ? m[0] : '';
}
function wpeAddrs(c){
  var out = [];
  (((notes[c]||{}).wpe)||[]).forEach(function(x){ var a = _mailAddr(x); if(a && out.indexOf(a) < 0) out.push(a); });
  return out;
}
/* ══════════════ PASTE THE WHOLE WHITEPAGES PAGE (2026-11-18, Alejandro) ══════════════
   "when i search the prospects up on whitepage i can input the prospects email if i find it there
   including relatives or something intelligent to log the emails". Select-all on the Whitepages
   person page, copy, paste it here. Every phone and email on it is pulled out and sorted:
   OWNER   = found under the owner's own name (or before any relatives heading). Phones go to
             notes.wpm like any owner paste; emails go to notes.wpe, which the board now hands to
             the Morning Worker as a sendable address (tracker _applyWpe), so the next run emails it.
   RELATIVE / NOT SURE = found under a relatives / associates / neighbors heading or another
             person's name. Phones go to notes.wpr (call only, same as the paste box); emails go to
             notes.wpre [{e, k:'r'|'u', ts, by}], which NOTHING sends: the worker, the bridge and the
             composer never read it. It is a record of who to ask for the owner.
   Every item can be re-tagged (Owner / Relative / Not sure / Skip) before the one Save tap. The
   same refusals as the single paste box apply: pasteCheck for numbers, the do-not-call list, and
   hardSuppressed for the lead. Masked values (j***@gmail.com, (305) 555-****) are never read. */
var WPC = null;   /* {c, items:[{t:'p'|'e', v, k:'o'|'r'|'u'|'x', nm}], back} */
function _wpcNameTokens(s){
  return String(s||'').toUpperCase().replace(/\b(LLC|INC|CORP|TRUST|TR|EST|ESTATE|OF|THE|JR|SR|II|III|IV|AKA|ET|AL|UNKNOWN|HEIRS?)\b/g, ' ')
    .replace(/[^A-Z ]/g, ' ').split(/\s+/).filter(function(w){ return w.length >= 3; });
}
var _WPC_LABEL = {'address':1,'addresses':1,'alerts':1,'apartment':1,'api':1,'app':1,'appreciation':1,'ave':1,'background':1,'blog':1,'blvd':1,'careers':1,'cell':1,'center':1,'checks':1,'choices':1,'cities':1,'city':1,'clear':1,'company':1,'comparable':1,'comps':1,'condo':1,'counties':1,'county':1,'ct':1,'data':1,'details':1,'directory':1,'documentation':1,'dr':1,'email':1,'emails':1,'est':1,'estimate':1,'falls':1,'family':1,'forecast':1,'free':1,'ft':1,'gardens':1,'get':1,'help':1,'hialeah':1,'home':1,'homes':1,'info':1,'intel':1,'landline':1,'ln':1,'locka':1,'lookup':1,'miramar':1,'more':1,'mortgage':1,'nearby':1,'neighbor':1,'neighbors':1,'occupancy':1,'occupied':1,'opa':1,'owner':1,'owners':1,'pembroke':1,'people':1,'phone':1,'phones':1,'pod':1,'pricing':1,'privacy':1,'properties':1,'property':1,'purchase':1,'ranches':1,'rd':1,'rented':1,'resident':1,'residents':1,'reverse':1,'sale':1,'search':1,'see':1,'signal':1,'signals':1,'single':1,'sitemap':1,'sold':1,'southwest':1,'sq':1,'st':1,'status':1,'street':1,'tax':1,'taxes':1,'ter':1,'terms':1,'vacant':1,'value':1,'view':1,'watch':1,'way':1};
function _wpcIsName(line){
  /* a person-name line: 2-5 words, letters only, no digits, not a heading or a field label */
  if(/\d|@|:|\$/.test(line) || line.length > 48) return false;
  var w = line.replace(/[.,'’-]/g, ' ').trim().split(/\s+/);
  if(w.length < 2 || w.length > 5) return false;
  if(/^(view|see|show|get|unlock|age|lives|lived|current|previous|phone|email|address|relatives?|associates?|neighbors?|family|background|report|contact|possible|people|other|more|resident|landline|mobile|wireless|voip|home|work)\b/i.test(line)) return false;
  /* Address pages (2026-11-19): "Cell Phone", "Silver Falls", "Nearby Homes", "Free and Clear" passed as
     names, and each one reset the current person, so the owner's numbers came out "Not sure". A label
     word anywhere on the line means it is not a person. */
  if(w.some(function(x){ return _WPC_LABEL[x.toLowerCase()]; })) return false;
  return w.every(function(x){ return /^[A-Za-z]+$/.test(x); });
}
/* PAGE CHROME (2026-11-30, Alex: "my email ... being there from all scrapes thats fucking weird").
   A select-all copy of a Whitepages page carries the SIGNED-IN ACCOUNT's email in the header, above
   any person. It came out tagged Owner on every capture, and an Owner email feeds the morning worker.
   (1) an email before the page's first person or phone is chrome: dropped. (2) backstop: an email
   seen on captures for 2+ different leads is the page, not the owner: it defaults to Skip, labelled.
   Kept as FNV hashes in this browser only; no address is written into this public source. */
function _wpcHash(s){ var h = 0x811c9dc5; s = String(s || '').toLowerCase().trim();
  for(var i = 0; i < s.length; i++){ h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; } return h.toString(36); }
function _wpcSeenMap(){ try{ return JSON.parse(localStorage.getItem('wpc_seen_v1') || '{}') || {}; }catch(e){ return {}; } }
function _wpcRemember(c, items){
  try{ var m = _wpcSeenMap();
    (items || []).forEach(function(it){ if(it.t !== 'e') return; var k = _wpcHash(it.v), a = m[k] = m[k] || [];
      if(a.indexOf(c) < 0 && a.length < 6) a.push(c); });
    localStorage.setItem('wpc_seen_v1', JSON.stringify(m)); }catch(e){}
}
function _wpcEverywhere(email, c){ var a = _wpcSeenMap()[_wpcHash(email)] || [];
  return a.filter(function(x){ return x !== c; }).length >= 2; }
function _wpCaptureItems(r, raw){
  var s=String(raw||''); if(!r || !s || typeof wpParse!=='function') return null;
  var a=[]; try{ a=wpParse(s, r.o || r.on || ownerLabel(r), r.c) || []; }catch(e){ return null; }
  var page=/owners?\s*(?:&|and)\s*residents?|cell\s+phone|landline|email\s+address|relatives|associates/i.test(s);
  /* ONE NUMBER IS A PASTE, NOT A PAGE (2026-12-06). "Name / number / Landline" copied off one
     person matched the page test on the word Landline, so Paste & call saved it as a capture: when the
     name was not the owner's it went in as Not sure (notes.wpr, call only) and n.phone stayed empty, so
     the card opened on a number its dial button would not ring. A single number with no email, not
     under a relatives heading, takes the Paste & call path again: owner number, name kept. */
  if(a.length === 1 && a[0] && a[0].t === 'p' && a[0].k !== 'r') return null;
  /* A full copied page still counts when Whitepages supplied an email but its name line did not
     survive select-all. Keep that address in the capture instead of falling back to phone-only. */
  return page && a.some(function(x){ return x && (x.nm || x.t === 'e'); }) ? a : null;
}
function wpParse(text, owner, c){
  var own = _wpcNameTokens(owner), out = [], seen = {}, body = false;   /* body: a person or phone has appeared */
  var REL = /^(possible\s+)?(relatives?|family( members)?|associates?|associated people|people associated|neighbors?|household( members)?|other residents|current residents|roommates?|related to|may be related)\b/i;
  var sect = 'o', cur = null, curOwn = null, labeled = false;   /* labeled: the page has named its Owner   /* cur: the last person-name line; curOwn: does it match the owner */
  String(text||'').split(/\r?\n/).forEach(function(raw){
    var line = raw.replace(/\s+/g, ' ').trim(); if(!line) return;
    if(REL.test(line)){ sect = 'r'; cur = null; curOwn = null; return; }
    if(/^owner$/i.test(line)){ if(cur){ curOwn = true; labeled = true; } return; }
    if(_wpcIsName(line)){
      body = true;
      var t = _wpcNameTokens(line), hit = own.filter(function(x){ return t.indexOf(x) >= 0; }).length;
      cur = line; curOwn = own.length ? (hit >= Math.min(2, own.length)) : (labeled ? false : null);
      return;
    }
    var who = curOwn === true ? 'o' : (curOwn === false ? (sect === 'r' ? 'r' : 'u') : (sect === 'r' ? 'r' : 'o'));
    /* Don't turn an email with no confidently mapped person into a sendable owner address. */
    var emailWho = curOwn === true ? 'o' : (sect === 'r' ? 'r' : 'u');
    /* emails: a masked local part (j***n@) must not yield the tail after the stars */
    var re = /[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/g, m;
    while((m = re.exec(line))){
      var prev = m.index > 0 ? line.charAt(m.index - 1) : '';
      if(prev === '*' || /\*/.test(m[0])) continue;
      var a = m[0].toLowerCase();
      if(/@(whitepages|ekata|example)\./.test(a) || seen['e' + a]) continue;
      seen['e' + a] = 1;
      if(!body) continue;                                        /* header / account menu: not a person's email */
      if(c && _wpcEverywhere(a, c)){ out.push({t:'e', v:a, k:'x', nm:'on every Whitepages page you paste - your account?'}); continue; }
      out.push({t:'e', v:a, k:emailWho, nm:cur || ''});
    }
    var rp = /(?:\+?1[\s.-]?)?\(?([2-9]\d{2})\)?[\s.-]?(\d{3})[\s.-]?(\d{4})(?![\d*])/g, q;
    while((q = rp.exec(line))){
      if(q.index > 0 && /\d/.test(line.charAt(q.index - 1))) continue;
      var d = q[1] + q[2] + q[3];
      if(seen['p' + d]) continue;
      seen['p' + d] = 1; body = true; out.push({t:'p', v:d, k:who, nm:cur || ''});
    }
  });
  return out;
}
/* The lead row a capture saves onto: the open dial card, or the Find-a-number row as a dial row. */
function _wpcRow(c){
  var r = (ROWS || []).filter(function(x){ return x.c === c; })[0];
  if(r) return r;
  var lr = (COV || []).filter(function(x){ return x.c === c && x.lk; })[0];
  return lr ? _lkDialRow(lr, '') : null;
}
function wpcBtn(c){
  return '<button type="button" class="ghost wpcopen" data-c="' + esc(c) + '" style="margin-top:8px;width:100%">'
       + '&#128203; Paste the whole Whitepages page (owner + relatives)</button>';
}
function wireWpcBtns(){
  Array.prototype.forEach.call(document.querySelectorAll('button.wpcopen'), function(b){
    /* From the lead card (not a Find-a-number card) the capture comes back to the card: Back returns to
       it and Save lands on it (2026-11-19, Alex: "now do the same for the call mode lead card"). */
    b.onclick = function(){ var c = b.getAttribute('data-c'); if(!c) return;
      var onCard = !(b.closest && b.closest('.lkcard'));
      screenWpPaste(c, onCard ? function(){ SCREEN = 'lead'; screenLead(); } : null, onCard ? 'card' : 'lk'); };
  });
}
function _wpcRowHtml(it, j){
  var lab = it.t === 'e' ? esc(it.v) : esc(fmt(it.v));
  return '<div class="wpcit" style="border-top:1px solid var(--line,#2a3550);padding:8px 0">'
    + '<div><b>' + (it.t === 'e' ? '&#9993; ' : '&#9742; ') + lab + '</b>'
    + (it.nm ? ' <span class="sub" style="display:inline">under ' + esc(it.nm) + '</span>' : '') + '</div>'
    + '<div class="pckind" style="margin-top:4px">' + [['o','Owner'],['r','Relative'],['u','Not sure'],['x','Skip']].map(function(x){
        return '<button type="button" data-j="' + j + '" data-k="' + x[0] + '" class="' + (it.k === x[0] ? 'on' : '') + '">' + x[1] + '</button>'; }).join('')
    + '</div></div>';
}
function screenWpPaste(c, back, from){
  var r = _wpcRow(c);
  if(!r){ toast('This lead is no longer on the list', {bad:true}); return; }
  WPC = {c:c, items:(WPC && WPC.c === c) ? WPC.items : [], back:back || (WPC && WPC.c === c ? WPC.back : null),
         from:from || (WPC && WPC.c === c ? WPC.from : 'lk'), txt:(WPC && WPC.c === c) ? WPC.txt : ''};
  SCREEN = 'wppaste';
  try{ document.getElementById('sheet').classList.add('hid'); }catch(e){}
  var nP = 0, nE = 0;
  WPC.items.forEach(function(it){ if(it.k !== 'x'){ if(it.t === 'e') nE++; else nP++; } });
  $('app').innerHTML = '<div class="card">'
    + '<div class="ltag">WHITEPAGES CAPTURE</div>'
    + '<b>' + esc(ownerLabel(r)) + '</b><div class="sub">' + esc(propertyLabel(r)) + '</div>'
    + '<div class="sub" style="margin-top:6px">On the Whitepages page: select all, copy, paste below. Every number and email is pulled out and sorted owner vs relative. Check the tags, then save once.</div>'
    + '<textarea id="wpctxt" rows="6" style="width:100%;margin-top:8px" placeholder="Paste the Whitepages page here">' + esc(WPC.txt || '') + '</textarea>'
    + '<div id="wpclist">' + (WPC.items.length ? WPC.items.map(_wpcRowHtml).join('')
        : (WPC.txt ? '<div class="sub" style="margin-top:8px">No full number or email found in that text. Masked ones (***) are not readable.</div>' : '')) + '</div>'
    + (WPC.items.some(function(it){ return it.k === 'r'; }) ? _kindWarn('r') : '')
    + '<button type="button" id="wpcsave" class="pcgo" style="margin-top:10px"' + ((nP + nE) ? '' : ' disabled') + '>Save ' + nP + ' number' + (nP === 1 ? '' : 's') + ' + ' + nE + ' email' + (nE === 1 ? '' : 's') + '</button>'
    + '<div class="sub">Owner emails go to the Morning Worker&rsquo;s next run. Relative emails are logged only, never emailed.</div>'
    + '<button type="button" id="wpcback" class="ghost" style="margin-top:12px">&#8592; Back</button>'
    + '</div><div class="sheetpad"></div>';
  var ta = $('wpctxt'), tm = null;
  ta.oninput = function(){ clearTimeout(tm); tm = setTimeout(function(){
    WPC.txt = ta.value; WPC.items = wpParse(ta.value, r.o || r.on || ownerLabel(r), c); _wpcRemember(c, WPC.items);
    screenWpPaste(c, back); var t2 = $('wpctxt'); if(t2){ t2.focus(); t2.selectionStart = t2.selectionEnd = t2.value.length; } }, 350); };
  Array.prototype.forEach.call(document.querySelectorAll('.wpcit button[data-j]'), function(b){
    b.onclick = function(){ var it = WPC.items[+b.getAttribute('data-j')]; if(it){ it.k = b.getAttribute('data-k'); screenWpPaste(c, back); } };
  });
  $('wpcsave').onclick = function(){ wpcSave(c); };
  $('wpcback').onclick = function(){ _wpcLeave(); };
}
function _wpcLeave(){
  var b = WPC && WPC.back; WPC = null; SCREEN = 'lead';
  if(b) return b();
  render();
}
/* One tap saves everything tagged. Returns {p, e, rel, refused} for the toast (and the tests). */
function wpcSave(c){
  var r = _wpcRow(c); if(!r || !WPC) return null;
  var why = hardSuppressed(r);
  if(why){ toast('Not saved: ' + why, {bad:true}); return null; }
  var n = notes[c] = notes[c] || {status:'', note:''};
  var res = {p:0, e:0, rel:0, refused:0, anyPhone:''};
  WPC.items.forEach(function(it){
    if(it.k === 'x') return;
    if(it.t === 'p'){
      var v = pasteCheck(r, it.v);
      if(!v.num || v.why || dncElsewhere(v.num)){
        res.refused++;
        /* SHOW WHAT WAS REFUSED (2026-12-09, Alex: "the call mode did not catch a number there"). A number
           on a do-not-call list vanished with only "1 refused" in the toast. Keep it on this lead's card,
           struck through with the reason, never dialable (it is not added to r.p). */
        if(v.num){
          var _dw = dncElsewhere(v.num) ? 'on the do-not-call list (flag on file)' : String(v.why || 'refused').replace(/^Not dialed: /, '');
          n.wpdn = n.wpdn || [];
          if(!n.wpdn.some(function(e){ return e && e.n === v.num; })) n.wpdn.push({n:v.num, why:_dw, nm:String(it.nm||'').slice(0,40), ts:Date.now()});
          (res.refl = res.refl || []).push(fmt(v.num) + ': ' + _dw);
        }
        return;
      }
      _wpContactSet(c, v.num, it.nm);
      if(!res.anyPhone) res.anyPhone=v.num;
      if(it.k === 'o'){
        n.wpm = n.wpm || []; if(n.wpm.indexOf(v.num) < 0) n.wpm.push(v.num);
        if(!_lkDigits(n.phone)) n.phone = v.num;
        if(WPC && WPC.from !== 'card') _wpWorkTake(c);
        _addNum(r, v.num); if(!res.first) res.first = v.num; res.p++;
      } else {
        n.wpr = n.wpr || [];
        var hit = n.wpr.filter(function(e){ return e && _lkDigits(e.n) === v.num; })[0];
        if(!hit) n.wpr.push({n:v.num, k:it.k, ts:Date.now(), by:caller()}); else if(it.k === 'r') hit.k = 'r';
        _addNum(r, v.num, 'wpr'); res.rel++;
      }
    } else {
      var a = _mailAddr(it.v); if(!a){ res.refused++; return; }
      if(it.k === 'o'){
        n.wpe = n.wpe || []; if(n.wpe.indexOf(a) < 0) n.wpe.push(a); res.e++;
      } else {
        n.wpre = n.wpre || [];
        var h2 = n.wpre.filter(function(e){ return e && e.e === a; })[0];
        if(!h2) n.wpre.push({e:a, k:it.k, ts:Date.now(), by:caller()}); else if(it.k === 'r') h2.k = 'r';
        res.rel++;
      }
    }
  });
  if(!res.first) res.first=res.anyPhone;
  if(res.p || res.e || res.rel){
    n.touches = n.touches || [];
    n.touches.push({d:today(), ts:nowTS(), tsu:Date.now(), ch:'lookup',
                    out:'Whitepages capture: ' + res.p + ' owner number(s), ' + res.e + ' owner email(s), ' + res.rel + ' relative/not-sure', by:caller()});
    if(!ROWS.some(function(x){ return x.c === c; }) && res.anyPhone) ROWS.push(r);
    /* Off the list only when the lead now has a number to dial or an owner email to send. Relative or
       Not sure emails alone send nothing (2026-12-06): the card stays, and the code below lands on it. */
    if((!WPC || WPC.from !== 'card') && (res.anyPhone || res.e)) LKDONE[c] = 1;
    saveNotes(); try{ queueSync(); }catch(e){}
  }
  toast('Saved: ' + res.p + ' owner number' + (res.p === 1 ? '' : 's') + ', ' + res.e + ' owner email' + (res.e === 1 ? '' : 's')
        + (res.rel ? ', ' + res.rel + ' relative/not sure' : '')
        + (res.refused ? ' · NOT saved: ' + (res.refl && res.refl.length ? res.refl.join('; ') : res.refused + ' (do-not-call or bad)') : ''),
        res.refused ? {bad:true, ms:12000} : undefined);
  if(res.refl && res.refl.length) saveNotes();
  /* GO TO THE PROSPECT (2026-11-19, Alex: "it saved but it didnt take me directly to that prospects page
     to call ... it took me out to look at the other prospects"). Same hand-off as Save & call on the
     list (lkSave): an owner number opens this lead's card on that number with the way back to the next
     lead to look up, but it does not dial by itself. An owner email with no number opens the composer. */
  var _back = WPC && WPC.back, _from = WPC && WPC.from; WPC = null; SCREEN = 'lead';
  /* LEAD CARD: stay on this lead. A new owner number becomes the number on the dial button; otherwise
     (relatives only, or nothing new) the card simply repaints with whatever was added. An owner email
     with no new number still opens the composer below, and comes back to this card. */
  if(_from === 'card' && cur && cur.c === c){
    if(res.p){ var _ki = (r.p || []).map(function(x){ return _lkDigits(x); }).indexOf(_lkDigits(res.first));
      if(_ki >= 0) phIdx = _ki; screenLead(); return res; }
    if(!res.e){ screenLead(); return res; }
  }
  if(res.first){
    var _lks = (typeof lkSorted === 'function') ? lkSorted() : [], _nx = null;
    for(var _q = 0; _q < _lks.length; _q++) if(_lks[_q].c === c){ _nx = (_lks[_q + 1] || _lks[_q - 1] || {}).c || null; break; }
    delete LKDRAFT[c];
    LKFOCUS = _nx; BLANE = null; LKFROM = c;
    _openCase(c, res.first);
    /* WRONG LEAD (2026-11-30, Alex: "after putting save it took me to dennis's file ... thats not the
       person i was on"). When this lead cannot open in a dial lane (other caller's half, claimed,
       held) _openCase only toasts, and render() then showed the queue's FIRST card - another
       homeowner. Land back on THIS lead's Find a number card instead; the number is saved there. */
    if(!(cur && cur.c === c)){ LKFROM = null; LKFOCUS = c; SCREEN = 'lead'; BLANE = '__lk';
      try{ _lkSaveState(); }catch(e){} render(); return res; }
    else { var _k = (r.p || []).map(function(x){ return _lkDigits(x); }).indexOf(_lkDigits(n.phone)); if(_k >= 0){ phIdx = _k; screenLead(); } }
    try{ _lkSaveState(); }catch(e){}
    return res;
  }
  /* An email that the page could not confidently map to the owner is saved as Not sure and is
     deliberately not opened in the email composer. Keep the user on the exact prospect card. */
  if(_from === 'lk' && !res.e){
    LKFOCUS = c; BLANE = '__lk'; SCREEN = 'lead';
    try{ _lkSaveState(); }catch(e){}
    render(); return res;
  }
  if(res.e){
    var _em = (n.wpe || [])[n.wpe.length - 1];
    screenMail(r, _em, _back || function(){ SCREEN = 'lead'; BLANE = '__lk'; render(); });
    if(SCREEN === 'mail') return res;
  }
  if(_back) _back(); else render();
  return res;
}
/* The signature fields the board keeps in localStorage.fcSender (same origin), on top of this page's
   SENDER; the company falls back to the baked legal display name. Same heals as SENDER above. */
function _mailSender(){
  var s = {name:SENDER.name, phone:SENDER.phone, llc:MAIL_LLC||'', title:'', email:'', addr:'', web:''};
  try{
    var v = JSON.parse(localStorage.getItem('fcSender')||'{}');
    ['llc','title','email','addr','web'].forEach(function(k){ if(typeof v[k]==='string' && v[k].trim()) s[k] = v[k].trim(); });
  }catch(e){}
  if(/^\s*miami\s+solutions\s+group/i.test(s.llc)) s.llc = MAIL_LLC||'';
  return s;
}
/* cold | follow | final | done | replied, the board's _mailStage read from this page's notes plus the
   confirmed bridge count baked on the row. max(), never sum(): a send logged here is also in the
   next bake, so adding the two would retire a lead a stage early. */
function mailHistCM(r){
  var sends = 0, replied = false;
  [r.c].concat(r.pcs||[]).forEach(function(c){
    (((notes[c]||{}).touches)||[]).forEach(function(t){
      if((t.ch||'') !== 'email') return;
      if(/replied/i.test(t.out||'')){ replied = true; return; }
      sends++;
    });
  });
  if((r.ln||0) > sends) sends = r.ln;
  return {sends:sends, replied:replied};
}
function mailStageCM(r){
  var H = mailHistCM(r);
  if(H.replied) return 'replied';
  if(H.sends >= 3) return 'done';
  if(H.sends === 2) return 'final';
  if(H.sends === 1) return 'follow';
  return 'cold';
}
function mailCheck(r, raw){
  var addr = _mailAddr(raw);
  if(!addr) return {why:'Paste a full email address'};
  if(!MAIL_OK) return {addr:addr, why:'The email templates did not bake into this page. Use the board\'s Email button.'};
  if(r.st === 'BAL') return {addr:addr, why:'Investor lane: the balloon email lives on the board. Use its Email button.'};
  var h = hardSuppressed(r);
  if(h) return {addr:addr, why:'Not emailed: ' + h};
  if(r.tx0) return {addr:addr, why:'Not emailed: ' + r.tx0};
  /* SAME LIST, SAME HOLD (2026-10-26 audit). The do-not-contact list this page checks a text against
     is the one a homeowner email must clear too (CLAUDE.md: a stale or unreadable ledger blocks
     sends; the hold banner itself says "Email is held by the same list"). The card used to open the
     mail app anyway while the page was showing that banner. */
  if(typeof textingHeld === 'function' && textingHeld())
    return {addr:addr, why:'Not emailed: the do-not-contact list is not confirmed fresh. ' + (typeof textHoldWhy === 'function' ? textHoldWhy() : '')};
  var st = mailStageCM(r);
  if(st === 'replied') return {addr:addr, why:'They already replied by email. Answer them in your inbox, not with a template.'};
  if(st === 'done') return {addr:addr, why:'Three emails already went to this person and the last one promised no more. Call only.'};
  return {addr:addr, why:'', stage:st};
}
/* The email for this lead, this stage, this language: the board's block, the board's values. */
function composeMail(r, addr, lg){
  var s = _mailSender(), bv = _bView(r), stage = mailStageCM(r);
  var dt = bv.auction || '', td = !!r.td, early = !td && !dt;
  var street = _safeStreet(r.a), full = _safeAddr(r.a);
  var pl = String(r.pl||'').trim();
  var B = _mailBodies({first:firstName(r), street:street, addr:full, dt:dt, td:td, caseNo:r.c,
                       plaintiff:(pl.length < 46 ? pl : ''),   /* r.pl is cut at 46; a cut name is no name */
                       sN:s.name, sL:s.llc, sP:s.phone, sig:_mailSig(s)});
  var subj = _subjLine(street, dt, td, lg === 'es' ? 'es' : 'en');
  if(stage !== 'cold') subj = 'Re: ' + subj;   /* threads under the first email, same as the board */
  return {to:addr, subj:subj, body:_mailPick(B, stage, early, lg), stage:stage, early:early, lang:lg};
}
/* COMPLETE STEP (2026-10-30, Alex: "when you press next it shows you what did you do, did you email,
   did you call them, or multiple things, so we can have it logged"). Pressing Next on a lead, or Next
   lead on the post-outcome screen, opens ONE sheet first. Chips write plain touches by hand:
   {d, ts, tsu, ch, out, src:'manual', mk, by}, then ONE saveNotes(), exactly like the pasted-email and
   text-sent code. What it never does: add a dial, a conversation, an appointment, a stage or a status;
   touch no / dnc / notint, badph / dntph, opt-out or the ledgers; post /text or /notes itself; write
   mail_sent.json or text_sent.json; add a phone number or a wpRelatives entry. "Spoke to someone else" is
   a note on ch 'other', which OUTREACH_CH does not read, so it never makes anyone callable and never moves
   a lead out of Untouched by itself. A manual call or text touch DOES count toward _tele24 (FTSA 3 in
   24h): the safe direction. */
var _CMP = null;
var CMP_CHIPS = [
  {k:'call',  lbl:'Called',                  ch:'call',  out:'Called'},
  {k:'text',  lbl:'Texted',                  ch:'text',  out:'Texted'},
  {k:'email', lbl:'Emailed',                 ch:'email', out:'Emailed'},
  {k:'vm',    lbl:'Left a voicemail',        ch:'call',  out:'Left a voicemail'},
  {k:'letter',lbl:'Mailed a letter',         ch:'letter',out:'Mailed a letter'},
  {k:'door',  lbl:'Knocked on the door',     ch:'door',  out:'Knocked on the door'},
  {k:'spoke', lbl:'Spoke to someone else',   ch:'other', out:'Spoke to someone else'},
  {k:'other', lbl:'Other',                   ch:'other', out:'Other'}
];
var CMP_WHO = ['son','daughter','spouse','relative','neighbour','other'];
/* Which chips are already on the record TODAY for this case: ticked and locked, never written twice. */
function cmpDone(r){
  var n = notes[r.c] || {}, td = today(), d = {};
  (n.touches||[]).forEach(function(t){
    if(t.d !== td || _inbound(t)) return;
    if(t.mk && t.src === 'manual'){ if(t.mk !== 'spoke' && t.mk !== 'other') d[t.mk] = 1; return; }
    if(t.ch === 'call') d.call = 1;
    else if(t.ch === 'text') d.text = 1;
    else if(t.ch === 'email') d.email = 1;
    else if(t.ch === 'letter') d.letter = 1;
    else if(t.ch === 'door') d.door = 1;
  });
  (n.dials||[]).forEach(function(x){
    if(x.d !== td) return;
    if(x.oc === 'voicemail') d.vm = 1;
    if(x.oc && x.oc !== 'pending' && x.oc !== 'redial') d.call = 1;
  });
  return d;
}
/* Write the ticked chips: one touch each, one save. Returns the number written. */
function cmpLog(r, sel, who, note){
  var done = cmpDone(r), n, cnt = 0, td = today();
  who = String(who||'').replace(/\s+/g,' ').trim().slice(0,40);
  note = String(note||'').replace(/\s+/g,' ').trim().slice(0,200);
  CMP_CHIPS.forEach(function(c){
    if(!sel[c.k] || done[c.k]) return;
    if(!n){ n = notes[r.c] = notes[r.c] || {status:'', note:''}; n.touches = n.touches || []; }
    var t = {d:td, ts:nowTS(), tsu:Date.now(), ch:c.ch, out:c.out + ' (logged by hand)', src:'manual', mk:c.k, by:caller()};
    if(c.k === 'spoke'){ t.who = who; t.out = 'Spoke to ' + (who || 'someone else') + ' (logged by hand)' + (note ? ' — ' + note : ''); }
    else if(c.k === 'other'){ t.out = 'Other (logged by hand)' + (note ? ' — ' + note : ''); }
    if(note && (c.k === 'spoke' || c.k === 'other')) t.note = note;
    n.touches.push(t); cnt++;
  });
  if(cnt){ try{ _FCGEN++; }catch(e){} saveNotes(); try{ queueSync(); }catch(e){} }
  return cnt;
}
function completeThen(r, after){
  /* A person who just became do-not-contact / opted out / dead is not asked anything and nothing is
     logged on them here: the sheet is for work on a live lead. */
  if(!r || hardSuppressed(r)) return after();
  _CMP = {r:r, after:after, sel:{}, who:'', note:''};
  screenComplete();
}
function screenComplete(){
  var S = _CMP, r = S.r, done = cmpDone(r);
  SCREEN = 'complete';
  try{ document.getElementById('sheet').classList.add('hid'); }catch(e){}
  var chips = CMP_CHIPS.map(function(c){
    var lock = !!done[c.k], on = lock || !!S.sel[c.k];
    return '<button type="button" class="cmpchip' + (on ? ' on' : '') + (lock ? ' lock' : '') + '" data-k="' + c.k + '"'
      + ' aria-pressed="' + (on ? 'true' : 'false') + '"' + (lock ? ' disabled' : '') + '>'
      + (lock ? '&#10003; ' : '') + esc(c.lbl) + (lock ? ' <span class="cmplk">logged today</span>' : '') + '</button>';
  }).join('');
  var whoQ = CMP_WHO.map(function(w){
    return '<button type="button" class="cmpwho' + (S.who === w ? ' on' : '') + '" data-w="' + w + '">' + w + '</button>';
  }).join('');
  $('app').innerHTML = '<div class="card">'
    + '<div class="addr" style="font-size:17px">What did you do on this lead?</div>'
    + '<div class="own">' + esc(propertyLabel(r)) + ' &middot; ' + esc(ownerLabel(r)) + '</div>'
    + '<div class="mut" style="font-size:12.5px;margin-top:6px">Tick everything you did. What is already logged today is ticked and locked.</div>'
    + '<div class="cmpgrid">' + chips + '</div>'
    + '<div id="cmpwhobox" style="display:' + (S.sel.spoke ? 'block' : 'none') + '">'
    +   '<div class="afterlab">Who?</div><div class="cmpgrid">' + whoQ + '</div></div>'
    + '<div id="cmpnotebox" style="display:' + ((S.sel.spoke || S.sel.other) ? 'block' : 'none') + '">'
    +   '<div class="afterlab">Note</div>'
    +   '<input id="cmpnote" maxlength="200" autocomplete="off" placeholder="What happened (short)" value="' + esc(S.note) + '"'
    +   ' style="width:100%;min-height:48px;padding:10px 12px;border-radius:12px;border:1px solid #2a3f6b;background:#0f1d3a;color:var(--ink);font-size:16px"></div>'
    + '<button id="cmplog" class="big" style="margin-top:16px"></button>'
    + '<button id="cmpskip" class="ghost" style="margin-top:8px">Skip, log nothing</button>'
    + '</div><div class="sheetpad"></div>';
  var upd = function(){
    var k, picked = 0;
    for(k in S.sel) if(S.sel[k] && !done[k]) picked++;
    $('cmplog').innerHTML = picked ? ('Log ' + picked + ' and next lead &rarr;') : 'Next lead &rarr;';
  };
  upd();
  Array.prototype.forEach.call(document.querySelectorAll('.cmpchip'), function(b){
    b.onclick = function(){
      var k = b.getAttribute('data-k');
      if(done[k]) return;
      S.sel[k] = !S.sel[k];
      b.classList.toggle('on', !!S.sel[k]); b.setAttribute('aria-pressed', S.sel[k] ? 'true' : 'false');
      $('cmpwhobox').style.display = S.sel.spoke ? 'block' : 'none';
      $('cmpnotebox').style.display = (S.sel.spoke || S.sel.other) ? 'block' : 'none';
      upd();
    };
  });
  Array.prototype.forEach.call(document.querySelectorAll('.cmpwho'), function(b){
    b.onclick = function(){
      var w = b.getAttribute('data-w'); S.who = (S.who === w) ? '' : w;
      Array.prototype.forEach.call(document.querySelectorAll('.cmpwho'), function(x){ x.classList.toggle('on', x.getAttribute('data-w') === S.who); });
    };
  });
  $('cmpnote').oninput = function(){ S.note = $('cmpnote').value; };
  $('cmplog').onclick = function(){
    var cnt = cmpLog(r, S.sel, S.who, S.note), a = S.after; _CMP = null;
    if(cnt) toast('Logged ' + cnt + (cnt === 1 ? ' action' : ' actions'));
    a();
  };
  $('cmpskip').onclick = function(){ var a = S.after; _CMP = null; a(); };
}
function _stageWord(st){
  return st==='cold' ? 'first touch' : st==='follow' ? 'follow-up #2' : st==='final' ? 'final note #3'
       : st==='replied' ? 'they replied' : 'ladder closed';
}
/* One ch:'email' touch, written only after /send answers ok. The address is saved on the
   lead (notes.wpe) so the board shows it and the next visit offers it again. */
function mailLog(r, M, how){
  var n = notes[r.c] = notes[r.c] || {status:'', note:''};
  n.wpe = n.wpe || []; if(n.wpe.indexOf(M.to) < 0) n.wpe.push(M.to);
  n.touches = n.touches || [];
  n.touches.push({d:today(), ts:nowTS(), tsu:Date.now(), ch:'email',
                  out:'Email sent — ' + _stageWord(M.stage) + ' (' + how + ', address pasted from Whitepages)',
                  to:M.to, by:caller()});
  saveNotes(); try{ queueSync(); }catch(e){}
}
/* POST /send, the Morning Worker's request. Success is j.ok === true and nothing else: a 200
   with ok false (stale opt-out ledger, unreadable list) is a refusal. The bridge's err is the
   message shown. A phone cannot reach 127.0.0.1 on the laptop, and that is a refusal too.
   Nothing here opens a mail client when the bridge is down. */
function mailViaBridge(r, M){
  return new Promise(function(resolve){
    var done = false;
    var fin = function(res){ if(done) return; done = true; resolve(res); };
    var slow = setTimeout(function(){
      fin({ok:false, why:'The send bridge has not answered yet. This email was not logged. If the laptop may still be sending it, check the mail ledger before trying again.'});
    }, 150000);
    var payload = {
      to: M.to, subj: M.subj, body: M.body,
      meta: {c: r.c || '', owner: String(firstName(r) || r.on || r.o || '').slice(0, 80),
             addr: String(r.a || '').slice(0, 120), lang: M.lang || 'en',
             pcs: r.pcs || []}
    };
    /* On-file send: no address leaves this page (it does not have one). The bridge resolves the
       lead's addresses from the case. wl is the Morning Worker's lane name, so the ledger row and
       the From address match what the worker would have used. */
    if(M.onfile){ payload.to = ''; payload.meta.onfile = 1; payload.meta.wl = M.early ? 'early' : 'active'; }
    var unreachable = 'The send bridge on the laptop did not answer, so this email was not sent. Paste-an-email goes out only through that bridge, from the company address, after the same checks as every other send. Open Call Mode on the laptop that runs the bridge and try again.';
    var fail = function(why){ clearTimeout(slow); fin({ok:false, why:why}); };
    try{
      fetch('http://127.0.0.1:8823/send', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify(payload)
      }).then(function(rs){
        return rs.json().then(function(j){
          clearTimeout(slow);
          j = j || {};
          if(j.ok === true) fin({ok:true, to: _mailAddr(j.to) || M.to, why:''});
          else fin({ok:false, why: String(j.err || 'The send bridge refused this email.')});
        }, function(){ fail('The send bridge answered something this page could not read, so this email was not sent.'); });
      }, function(){ fail(unreachable); });
    }catch(e){ fail(unreachable); }
  });
}
/* ══════════════ ONE-TAP EMAIL TO THE ADDRESS ON FILE (2026-11-13, Alejandro) ══════════════
   "I don't want to send email like that, I want to send emails the way Morning Worker would."
   A lead that has an email on file (r.ne, a count: the page never carries the address) gets one
   button. One tap composes the same template the Morning Worker sends for this lead's stage
   (cold, follow-up, final) and posts it to the laptop bridge with meta.onfile, which looks the
   address up by case and runs every send check. No compose screen, no Gmail window, nothing typed.
   The same holds as a pasted address apply first (mailCheck's list, minus the address itself).
   The answer comes back with the address the bridge chose; it is shown masked and logged as a
   touch so the three-email ladder and the Complete sheet count it. */
function mailOnFileWhy(r){
  if(!MAIL_OK) return 'The email templates did not bake into this page.';
  if(!(r.ne > 0)) return 'No email address on file for this lead. Find one on Whitepages and paste it.';
  if(r.st === 'BAL') return 'Investor lane: the balloon email lives on the board.';
  var h = hardSuppressed(r);
  if(h) return 'Not emailed: ' + h;
  if(typeof textingHeld === 'function' && textingHeld())
    return 'Not emailed: the do-not-contact list is not confirmed fresh. ' + (typeof textHoldWhy === 'function' ? textHoldWhy() : '');
  var st = mailStageCM(r);
  if(st === 'replied') return 'They already replied by email. Answer them in your inbox, not with a template.';
  if(st === 'done') return 'Three emails already went to this person and the last one promised no more. Call only.';
  return '';
}
function _maskAddr(a){
  a = String(a || ''); var i = a.indexOf('@');
  if(i < 1) return 'the address on file';
  return a.charAt(0) + '\u2022\u2022\u2022' + a.slice(i);
}
function mailOnFileBtn(r){
  if(!MAIL_OK || !(r.ne > 0) || r.st === 'BAL') return '';
  var why = mailOnFileWhy(r);
  if(why) return '<div class="pcnote" style="margin-top:8px">&#9993; ' + esc(why) + '</div>';
  return '<button type="button" class="mlone" data-c="' + esc(r.c) + '" style="display:block;width:100%;min-height:48px;margin-top:8px;'
       + 'border-radius:12px;border:0;background:#1F6FEB;color:#fff;font-weight:800;font-size:15px">&#9993; Send email &middot; '
       + esc(_stageWord(mailStageCM(r))) + '</button>';
}
var _MLONE = {};
function mailOnFile(r, btn, after){
  var why = mailOnFileWhy(r);
  if(why){ toast(why, {bad:true}); return; }
  if(_MLONE[r.c]) return;
  _MLONE[r.c] = 1;
  var label = btn ? btn.innerHTML : '';
  if(btn){ btn.disabled = true; btn.textContent = 'Sending\u2026'; }
  var M = composeMail(r, '', lang());
  M.onfile = true;
  _mailSendP = mailViaBridge(r, M).then(function(res){
    _MLONE[r.c] = 0;
    if(res.ok){
      M.to = res.to || '';
      var n = notes[r.c] = notes[r.c] || {status:'', note:''};
      n.touches = n.touches || [];
      n.touches.push({d:today(), ts:nowTS(), tsu:Date.now(), ch:'email',
                      out:'Email sent \u2014 ' + _stageWord(M.stage) + ' (company mail, address on file)',
                      to:M.to, by:caller()});
      saveNotes(); try{ queueSync(); }catch(e){}
      toast('Email sent to ' + _maskAddr(M.to));
      if(typeof after === 'function') after(); else render();
      return;
    }
    toast(res.why || 'The send bridge refused this email.', {bad:true});
    if(btn){ btn.disabled = false; btn.innerHTML = label; }
  });
}
/* back: where Back / confirm return. The dial card by default; the Find-a-number list passes its own,
   because a lead with no number has no dial card to return to. */
function screenMail(r, raw, back){
  var v = mailCheck(r, raw);
  if(v.why){ toast(v.why, {bad:true}); return; }
  var ret = back || screenLead;
  SCREEN = 'mail'; _MAIL = [r, v.addr, back];
  var composer = _MAIL;
  document.getElementById('sheet').classList.add('hid');
  var M = composeMail(r, v.addr, lang()), s = _mailSender();
  $('app').innerHTML = '<div class="card mailcard">'
    + '<div class="ltag" style="display:flex;justify-content:space-between;align-items:center">EMAIL &middot; ' + esc(_stageWord(M.stage).toUpperCase()) + langChips() + '</div>'
    + '<div class="mailk">To</div><div class="mailv">' + esc(M.to) + ' <span class="chip">pasted from Whitepages</span></div>'
    + '<div class="mailk">Subject</div><div class="mailv"><b>' + esc(M.subj) + '</b></div>'
    + '<div class="mailk">Message</div><pre class="mailbody">' + esc(M.body) + '</pre>'
    + (s.addr ? '' : '<div class="pcnote bad">No mailing address in your signature. Set it on the board under Sender so the email carries one (CAN-SPAM).</div>')
    + '<div class="pcnote">This send goes through the laptop bridge, from the company address (the bsgfl.com and biscaynesolutionsgroup.com warm-up aliases, Reply-To on bsgflorida.com). The bridge sends it only when the address is one the pipeline already verified, the lead is clear to contact, and the daily limits have room. Your mail app is not opened.</div>'
    + '<button type="button" id="mlgo" class="pcgo">Send from the company address</button>'
    + '<div id="mlwhy" class="pcnote bad" style="display:none"></div>'
    + '<button type="button" id="mlprospect" class="ghost" style="margin-top:12px">Continue to prospect</button>'
    + '<button type="button" id="mlback" class="ghost" style="margin-top:12px">&#8592; Back to the card</button>'
    + '</div><div class="sheetpad"></div>';
  wireLang();
  var sending = false;
  $('mlgo').onclick = function(){
    if(sending) return;
    /* Re-check at the irreversible boundary: another device/sync may have
       changed opt-out, hold, reply, or ladder state since preview. */
    var fresh = mailCheck(r, M.to);
    if(fresh.why){
      var gate = $('mlwhy');
      if(gate){ gate.textContent = fresh.why; gate.style.display = 'block'; }
      return;
    }
    /* Rebuild from the fresh row so stale preview text cannot be sent. */
    M = composeMail(r, fresh.addr, lang());
    sending = true;
    $('mlgo').disabled = true;
    $('mlgo').textContent = 'Sending\u2026';
    var why = $('mlwhy'); if(why) why.style.display = 'none';
    _mailSendP = mailViaBridge(r, M).then(function(res){
      if(res.ok){
        if(res.to) M.to = res.to;
        mailLog(r, M, 'company mail');
        toast('Email sent from the company address');
        if(SCREEN === 'mail' && _MAIL === composer) ret();
        return;
      }
      sending = false;
      if(SCREEN !== 'mail' || _MAIL !== composer) return;
      var b = $('mlgo');
      if(b){ b.disabled = false; b.textContent = 'Send from the company address'; }
      var box = $('mlwhy');
      if(box){ box.textContent = res.why || 'The send bridge refused this email.'; box.style.display = 'block'; }
    });
  };
  $('mlback').onclick = function(){ ret(); };
  $('mlprospect').onclick = function(){ screenMailProspect(r); };
}
function screenMailProspect(r){
  var dial = ROWS.filter(function(x){ return x.c === r.c; })[0];
  SCREEN = 'lead'; BLANE = null;
  if(dial && _openCase(r.c)) return;
  cur = dial || r; phIdx = 0;
  var hold = dial ? (supReason(dial, 'all') || {}).t : '';
  SCREEN = 'prospect'; _MAIL = null;
  document.getElementById('sheet').classList.remove('hid');
  $('app').innerHTML = '<div class="card"><div class="addr">' + esc(propertyLabel(cur)) + '</div>'
    + '<div class="own">' + esc(ownerLabel(cur)) + '</div>'
    + eqCardHtml(cur)
    + (hold ? '<div class="warnbar">' + esc(hold) + '</div>' : '')
    + '<div class="sub">Enter a phone number from Whitepages to open this prospect for a call.</div>'
    + '<div class="pastecall"><div class="pcrow"><input class="lknum" data-c="' + esc(r.c) + '" placeholder="Phone number" type="tel"></div>'
    + '<button class="lkadd pcgo" data-c="' + esc(r.c) + '">Save &amp; call</button>'
    + '<button id="mlreturn" class="pcgo keep">Back to Find a number</button></div></div><div class="sheetpad"></div>';
  wire();
  $('mlreturn').onclick = function(){ SCREEN = 'lead'; BLANE = '__lk'; render(); };
  renderSheet(cur);
}
/* Addresses already pasted on this lead (here, the board or a teammate's phone): one tap each. */
function _wpeList(r){
  if(!MAIL_OK) return '';
  var A = wpeAddrs(r.c);
  if(!A.length) return '';
  return '<div class="pcsaved">' + A.map(function(a){
    var v = mailCheck(r, a);
    return v.why
      ? '<div class="pcnote bad">&#9993; ' + esc(a) + ' &mdash; ' + esc(v.why) + '</div>'
      : '<button type="button" class="pcem" data-em="' + esc(a) + '">&#9993; Email ' + esc(a) + ' &middot; ' + esc(_stageWord(v.stage)) + '</button>';
  }).join('') + '</div>';
}
/* KEEP SEARCHING (2026-11-02, Alex: "when i paste the number in there and i proceed i need there to be
   a way for me to keep searching up numbers"). The one button here used to save AND dial, so the
   first pasted number took him off the card to the outcome screen while the next number was still
   sitting on Whitepages. Now: "Save, keep searching" adds the number to this lead's list and leaves
   him on the same card with the box cleared for the next one; "Save & call now" is the old
   behaviour. Both go through the same pasteCheck (lead's DNC list, any-lead DNC, marked bad,
   hardSuppressed) and the same save. The lead's Whitepages links sit above the box so the next
   search is one tap from where he pastes. */
function _pcWpLinks(r){
  var L = (typeof fileLinks === 'function' ? fileLinks(r) : []).filter(function(x){ return /^Whitepages/.test(x[0]); });
  if(!L.length && !r.a) return '';
  return '<div class="pcwp">' + L.map(function(x){
    return '<a href="' + esc(x[1]) + '" target="_blank" rel="noopener">' + esc(x[0] === 'Whitepages' ? 'Whitepages by name' : 'Whitepages by address') + ' &#8599;</a>';
  }).join('') + wpCopyBtn(r) + '</div>';
}
function pasteBlock(r){
  var em = MAIL_OK;
  return '<div class="pastecall">'
    + '<div class="ltag" style="margin:0 0 6px">' + (em ? 'FOUND A NUMBER OR EMAIL ON WHITEPAGES?' : 'FOUND ANOTHER NUMBER ON WHITEPAGES?') + '</div>'
    + _pcWpLinks(r)
    + (_pasteKind(r), _kindHtml('pck'))
    + '<div class="pcrow"><input id="pcnum" type="text" inputmode="' + (em ? 'email' : 'tel') + '" autocomplete="off" autocapitalize="off" spellcheck="false" '
    +   'placeholder="' + (em ? 'Paste the number or email here' : 'Paste the number here') + '" aria-label="' + (em ? 'Phone number or email from Whitepages' : 'Phone number from Whitepages') + '">'
    + (navigator.clipboard && navigator.clipboard.readText ? '<button type="button" id="pcclip" class="pcclip">Paste</button>' : '')
    + '</div>'
    + '<div class="pcbtns"><button type="button" id="pcsave" class="pcgo keep" disabled>Save, keep searching</button>'
    + '<button type="button" id="pcgo" class="pcgo" disabled>Save &amp; call now</button></div>'
    + '<div class="pcnote" id="pcwhy">Save, keep searching: the number joins this lead\'s list and you stay on this card for the next one. Save &amp; call: dials it and logs it like any call' + (em ? '. An email goes out only through the laptop send bridge, from the company address' : '') + '. Pasted numbers are not checked against the do-not-call registry or line-checked with Twilio.</div>'
    + mailOnFileBtn(r)
    + _wpeList(r)
    + wpcBtn(r.c)
    + '</div>';
}
/* THE PASTE BEFORE THE BOX FLATTENED IT (2026-12-08). Every paste box here is a one-line <input>, and the
   browser strips the line breaks out of anything pasted into one: a whole Whitepages page arrived as one
   run-on line, wpParse (which reads it line by line) found nothing, and the box read it as one email
   ("Email addresstomq_owner@...ann") or as too many numbers. The raw text is kept per box, keyed by id or
   data-c so a repaint of the list keeps it, and _rawOf() hands it back while the box still holds that
   paste (same characters once whitespace is ignored). Typing over it drops it. Nothing is stored. */
var _RAWP = {};
function _rawKey(el){ return el ? (el.id || ('c:' + (el.getAttribute('data-c') || ''))) : ''; }
function _rawSet(el, t){ if(el) _RAWP[_rawKey(el)] = String(t == null ? '' : t); }
function _rawOf(el){
  if(!el) return '';
  var v = String(el.value || ''), raw = _RAWP[_rawKey(el)];
  if(raw && (raw.indexOf(String.fromCharCode(10)) >= 0 || raw.indexOf(String.fromCharCode(13)) >= 0) && raw.replace(/\s+/g, '') === v.replace(/\s+/g, '')) return raw;
  return v;
}
if(typeof document !== 'undefined') document.addEventListener('paste', function(ev){
  try{
    var el = ev.target; if(!el || el.tagName !== 'INPUT') return;
    var t = ev.clipboardData && ev.clipboardData.getData('text');
    if(t) _rawSet(el, t);
  }catch(e){}
}, true);
function _wirePaste(r){
  wireWpcBtns();
  Array.prototype.forEach.call(document.querySelectorAll('.pastecall .mlone'), function(b){
    b.onclick = function(){ mailOnFile(r, b); };
  });
  var inp = $('pcnum'), go = $('pcgo'), why = $('pcwhy'), clip = $('pcclip'), sv = $('pcsave');
  if(!inp || !go) return;
  var base = why ? why.innerHTML : '';
  /* A WHOLE WHITEPAGES PAGE IN THIS BOX (2026-12-08, Carlos: copies the entire page, presses paste and go,
     gets an error). This box read every paste as one number or one email: a page carries several numbers
     ("N numbers in what you pasted. Paste one number at a time.") and an '@' (so it tried to email the
     whole page), and the button stayed off. Only Find a number ran the page reader. Now a page here goes
     through the same capture (_wpCaptureItems -> wpcSave): owner numbers join this lead and the first one
     lands on the dial button, relatives are kept call only, owner emails are saved. */
  function capItems(){ return _wpCaptureItems(r, _rawOf(inp)); }
  function capSave(items){
    _wpcRemember(r.c, items);
    WPC = {c:r.c, items:items, back:function(){ SCREEN = 'lead'; screenLead(); }, from:'card', txt:_rawOf(inp)};
    wpcSave(r.c);
  }
  function isMail(){ return MAIL_OK && String(inp.value||'').indexOf('@') >= 0 && !capItems(); }
  function upd(){
    var _cap = capItems();
    if(_cap){
      var _np = 0, _ne = 0; _cap.forEach(function(it){ if(it.k !== 'x'){ if(it.t === 'e') _ne++; else _np++; } });
      go.disabled = !(_np + _ne);
      go.textContent = 'Save the Whitepages page (' + _np + ' number' + (_np === 1 ? '' : 's') + ', ' + _ne + ' email' + (_ne === 1 ? '' : 's') + ')';
      go.className = 'pcgo';
      if(sv) sv.style.display = 'none';
      if(why){ why.innerHTML = 'Whole Whitepages page: owner numbers go on this lead (the first one on the dial button), relatives are kept call only.'; why.className = 'pcnote'; }
      return;
    }
    if(isMail()){
      var e = mailCheck(r, inp.value);
      go.disabled = !e.addr || !!e.why;
      go.textContent = e.addr ? '\u2709 Email ' + e.addr : 'Email this address';
      go.className = 'pcgo mail';
      if(sv) sv.style.display = 'none';
      if(why){ why.innerHTML = (e.addr && e.why) ? '<b>' + esc(e.why) + '</b>' : base; why.className = 'pcnote' + (e.addr && e.why ? ' bad' : ''); }
      return;
    }
    var v = pasteCheck(r, inp.value);
    go.disabled = !v.num || !!v.why;
    go.textContent = v.num ? _kindGoLabel(v.num) : (PASTEKIND === 'r' && !RELDIAL ? 'Save & log a call' : 'Save & call now');
    go.className = 'pcgo';
    if(sv){ sv.style.display = ''; sv.disabled = go.disabled; }
    if(why){ why.innerHTML = (v.num && v.why) ? '<b>' + esc(v.why) + '</b>' : base; why.className = 'pcnote' + (v.num && v.why ? ' bad' : ''); }
  }
  Array.prototype.forEach.call(document.querySelectorAll('.pcem'), function(b){
    b.onclick = function(){ screenMail(r, b.getAttribute('data-em')); };
  });
  _wireKind('pck', upd);
  inp.addEventListener('input', upd);
  inp.addEventListener('paste', function(){ setTimeout(upd, 0); });
  inp.addEventListener('keydown', function(ev){ if(ev.key === 'Enter' && !go.disabled){ ev.preventDefault(); go.click(); } });
  if(clip) clip.onclick = function(){
    navigator.clipboard.readText().then(function(t){ inp.value = t || ''; _rawSet(inp, t || ''); var _ci = capItems(); if(_ci){ capSave(_ci); return; } upd(); })
      .catch(function(){ inp.focus(); toast('Long-press the box and choose Paste'); });
  };
  go.onclick = function(){ var _ci = capItems(); if(_ci){ capSave(_ci); return; } if(isMail()) screenMail(r, inp.value); else pasteCall(r, inp.value); };
  if(sv) sv.onclick = function(){ if(!isMail()) pasteSave(r, inp.value); };
}
/* Save a checked pasted number on this lead (notes.wpm, the board's phone box when empty, the dial
   list). Returns {k: its index in r.p, was: true when it was already on the lead} or null. */
function _savePasted(r, raw){
  var _kd = _pasteKind(r);
  if(_kd === 'r' || _kd === 'u') return _saveOther(r, raw, _kd);
  var v = pasteCheck(r, raw);
  if(!v.num || v.why){ toast(v.why || 'Paste a 10-digit US number', {bad:true}); return null; }
  var p0 = (r.p||[]).length;
  var n = notes[r.c] = notes[r.c] || {status:'', note:''};
  n.wpm = n.wpm || []; if(n.wpm.indexOf(v.num) < 0) n.wpm.push(v.num);
  _wpContactFromText(r, v.num, raw);
  if(!_lkDigits(n.phone)) n.phone = v.num;
  saveNotes(); try{ queueSync(); }catch(e){}
  try{ recAdd(r.c); }catch(e){}
  var k = _addNum(r, v.num);
  return {k:k, num:v.num, was:(k < p0)};
}
function pasteCall(r, raw){
  var s = _savePasted(r, raw); if(!s) return;
  phIdx = s.k;
  screenLead();
  var a = $('dial'); if(a) a.click();
}
/* Save, stay on this card, clear the box, put the cursor back in it. The number on the dial button
   does not change: he is still verifying. */
function pasteSave(r, raw){
  var s = _savePasted(r, raw); if(!s) return;
  screenLead();
  toast(s.was ? fmt(s.num) + ' is already number ' + (s.k + 1) + ' on this lead'
              : 'Saved ' + fmt(s.num) + ' as number ' + (s.k + 1) + '. Paste the next one.');
  var inp = $('pcnum'); if(inp){ try{ inp.focus(); }catch(e){} }
}
function boardList(){
  if(BLANE === '__lk') return lookupList();
  if(BLANE === '__bk') return bkrList();
  var k = BLANE, F = FUNNEL[k] || {t:k, ic:'', d:''}, rows = funnelRows(k);
  var head_ = '<div class="card"><b>' + F.ic + ' ' + esc(F.t) + ' &middot; ' + rows.length + '</b>'
            + '<div class="sub">' + esc(F.d) + '</div></div>';
  if(!rows.length){
    return head() + head_ + '<div class="card">Nothing in this lane.</div><div class="sheetpad"></div>';
  }
  /* CAPPED AT 200 ROWS PER PAINT, and it says so. 1,068 rows of DOM on a handset is a locked tab,
     and a list that silently stopped at 200 is the same silent cap this file already carries two
     comments about. The COUNT above is always the true one. */
  var CAP = 200, shown = rows.slice(0, CAP);
  var body = shown.map(function(r){
    var dial = _dialable(r), bv = _bView(r);
    var clock = (!bv.auction) ? 'no sale date'
              : (bv.days == null || bv.days >= NO_SALE) ? esc(bv.auction)
              : (bv.days < 0 ? 'sale passed' : 'sale in ' + bv.days + 'd');
    var eq = (typeof r.e === 'number') ? (r.e + '% equity') : 'equity not checked';
    /* WHAT IS ACTUALLY BLOCKING THIS LEAD, named. "Not callable" is not an answer a caller can act
       on; "no traced number" sends it to the skip-tracer and "sale is 94 days out" does not. */
    /* NAME THE BLOCKER. "Not callable" is not something a caller can act on; "the only number on
       file is do-not-call" and "the sale is 94 days out" send the lead to two different places. */
    var why = dial ? ''
      : r.client ? '<b style="color:var(--gold)">CLIENT</b> &mdash; existing client, Alejandro handles directly. Not a lead.'
      : (r.kd && r.kd >= bv.phones.length) ? 'do-not-call on every number — mail or door only'
      : bv.phones.length ? 'not in today\'s dial queue'
      : bv.emails.length ? 'no phone — email only'
      : 'no phone, no email — skip-trace first';
    return '<div class="card"' + (dial ? ' data-open="' + esc(r.c) + '" style="cursor:pointer"' : '')
         + '><b>' + esc(ownerLabel(r)) + '</b>'
         + '<div class="sub">' + esc(propertyLabel(r)) + '</div>'
         + '<div class="sub">' + clock + ' &middot; ' + eq
         + (why ? ' &middot; ' + why : ' &middot; <b style="color:var(--gold)">tap to call</b>') + '</div></div>';
  }).join('');
  var more = rows.length > CAP
    ? '<div class="card"><b>' + (rows.length - CAP) + ' more in this lane.</b><div class="sub">'
      + 'Showing the first ' + CAP + ' by equity. The count above is the whole lane — the rest are '
      + 'on the board.</div></div>' : '';
  return head() + head_ + body + more + '<div class="sheetpad"></div>';
}
function seatChip(){
  var s=_seat();
  if(SEAT){
    /* Baked page: no "change", no "show all" — the other seat's rows are not in this payload. */
    var bb2 = []; if(_CLMN) bb2.push(_CLMN+' being worked now');
    return '<div class="supn"><b>'+esc(SEAT.w||('Seat '+(SEAT.i+1)))+'</b> &mdash; seat '+(SEAT.i+1)
      +' of '+SEAT.n+' (built in)'+(bb2.length?' &middot; '+bb2.join(' &middot; '):'')+'</div>';
  }
  /* THE BUG STATE ALEJANDRO FLAGGED: a team key is on and no seat is set. Both phones read
     the same queue and the whole partition is a decoration. The old chip said "Solo — whole
     list", which reads as a valid choice, not a warning. Called out in red now, with the
     evidence — how many teammates we've actually seen dialing — so it cannot be dismissed
     as a cosmetic default. */
  if(!s){
    var hasKey = false; try{ hasKey = !!localStorage.getItem('fcTeamKey'); }catch(e){}
    if(hasKey){
      var mates = _teammatesSeen();
      var who = mates.length
        ? '<b>' + mates.slice(0,3).map(esc).join(', ') + '</b>'
        : '';
      return '<div class="supn" style="color:#e2645f;font-weight:600">'
        + '&#9888; Team sync ON but no seat set &mdash; you and '
        + (who || 'your teammate') + ' see the SAME leads &middot; '
        + '<a href="#" onclick="seatMenu();return false" style="color:var(--gold)">split now</a>'
        + '</div>';
    }
    return '<div class="supn">Solo &mdash; whole list &middot; '
    + '<a href="#" onclick="seatMenu();return false" style="color:var(--gold)">split with a teammate</a></div>';
  }
  var bits = [];
  if(_SEATN) bits.push(_SEATN+' on the other phone'+(s.n>2?'s':''));
  if(_CLMN)  bits.push(_CLMN+' being worked now');
  return '<div class="supn">'
    + (SEAT_ALL ? '<b style="color:var(--gold)">Showing EVERYONE\'S leads</b>'
                : '<b>'+esc(s.w||('Seat '+(s.i+1)))+'</b> &mdash; seat '+(s.i+1)+' of '+s.n)
    + (bits.length ? ' &middot; '+bits.join(' &middot; ') : '')
    + ' &middot; <a href="#" onclick="seatMenu();return false" style="color:var(--gold)">change</a>'
    + (s ? ' &middot; <a href="#" onclick="SEAT_ALL=!SEAT_ALL;i=0;render();return false" style="color:var(--gold)">'
           + (SEAT_ALL?'back to mine':'show all')+'</a>' : '')
    + '</div>';
}
/* Deliberately a prompt() and not a styled modal: this is set once per phone and then never
   touched, and a wizard for it would be more code to break than the feature itself. */
function seatMenu(){
  if(SEAT){ alert('This page is built for '+(SEAT.w||'seat '+(SEAT.i+1))+' (seat '+(SEAT.i+1)+' of '+SEAT.n
      +').\n\nThe split is fixed at build time — the other half lives on the other page.'); return; }
  var s=_seat()||{n:1,i:0,w:''};
  var n = parseInt(prompt('How many people are calling this list?\n\n1 = solo (you get everything)\n2 = you and one teammate\n3 or 4 also work.\n\nEVERY caller must enter the SAME number.', String(s.n)), 10);
  if(!n || n<1){ return; }
  if(n===1){ _seatSet(1); alert('Solo. You now get the whole list.'); return; }
  var idx = parseInt(prompt('Which seat is THIS phone?\n\nEnter 1 for the first caller, 2 for the second, and so on.\nEvery phone must pick a DIFFERENT number.', String((s.i||0)+1)), 10);
  if(!idx || idx<1 || idx>n){ alert('Seat must be between 1 and '+n+'.'); return; }
  var w = (prompt('Your first name (shows on your teammate\'s phone when you are working a lead):', s.w||'')||'').trim();
  _seatSet(n, idx-1, w);
  alert('Seat '+idx+' of '+n+'.\n\nYou now see about 1/'+n+' of the list and your teammate sees the rest — '
      + 'the same lead is never on both phones at once.\n\nUse "show all" if you finish early and want to work outside your lane.');
}
/* TODAY vs OLDER. The log is a ring buffer that never expires, so an error from last week kept the
   red "6 errors logged" chip up on a morning with 0 dials (2026-09-29) and read as "the page is
   broken, don't dial". Only errors stamped today (e.d) go red; older ones, and entries written
   before e.d existed, show as a quiet "older errors" link that still opens the same log. */
function errChip(){
  var log=[]; try{ log=JSON.parse(localStorage.getItem('fcErrLog')||'[]'); }catch(e){}
  if(!Array.isArray(log) || !log.length) return '';
  var td=today(), n=0;
  for(var k=0;k<log.length;k++){ if(log[k] && log[k].d===td) n++; }
  var old=log.length-n;
  return n ? (' &middot; <span class="errchip" onclick="showErrs()">'+n+' error'+(n===1?'':'s')+' today &mdash; tap</span>'
              + (old ? ' <span class="errold" onclick="showErrs()">+'+old+' older</span>' : ''))
           : (' &middot; <span class="errold" onclick="showErrs()">'+old+' older error'+(old===1?'':'s')+' (not today)</span>');
}
function showErrs(){
  var log=[]; try{ log=JSON.parse(localStorage.getItem('fcErrLog')||'[]'); }catch(e){}
  if(!Array.isArray(log)) log=[];
  // alert() so it can be screenshotted whole, then offer to clear
  var td=today();
  alert(log.map(function(e){ return (e.d===td?'TODAY ':'')+e.t+' ['+e.w+'] '+e.m+'\n'+e.s; }).join('\n\n') || 'empty');
  if(confirm('Clear the error log?')){ try{ localStorage.removeItem('fcErrLog'); }catch(e){} render(); }
}
/* FTSA calling window, 8am-8pm EASTERN. WARN, never block — same call the board makes: a hard block
   would stop him documenting a callback the homeowner themselves asked for, and the statute governs
   solicitation hours, not every dial. The banner has to state the time THERE, not here. */
function flClock(){
  try{
    var p = new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',hour:'numeric',minute:'2-digit',hour12:true}).format(new Date());
    var h = +new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',hour:'numeric',hour12:false}).format(new Date());
    return {txt:p, ok:(h>=8 && h<20)};
  }catch(e){ return {txt:'', ok:true}; }
}
/* NOT CHECKED vs ZERO. Payoff is absent on 54% of leads, back taxes on 98%. A blank reads as
   "it is fine" and a $0 reads as "they owe nothing" - both are lies about data nobody gathered. */
function money(n){ return (n==null) ? '<span class="nc">not checked</span>' : '$'+Math.round(n).toLocaleString(); }
function kv(k,v,sm){ return '<div class="kv"><div class="k">'+k+'</div><div class="v'+(sm?' sm':'')+'">'+v+'</div></div>'; }
function has(r,ch){ return (r.f||'').indexOf(ch)>=0; }
function band(lbl,inner){ return '<div class="band"><div class="blab">'+lbl+'</div>'+inner+'</div>'; }

/* What we have already said to this person, from the SAME notes store the board writes.
   n.dials is the only thing separating "3 dials, no answer" from "never tried". */
/* "YOU HAVE ALREADY REACHED OUT TO THIS PERSON" — the thing a cooldown expiry must never hide.
   histLine below answers a different question (how many, what status) and lives in the FOURTH band,
   below the fold on a phone. This one is the FIRST thing in the card, above even the FTSA bar,
   because it changes the opening SENTENCE of the call, not merely the decision to make it.
   Deliberately NOT gated on the cooldown: the whole point is the lead that came back legitimately
   after its cooldown expired and now looks brand new. */
function priorBar(r){
  var lo = lastOutreach(r), best = null;
  /* The server send ledgers (stamp_ledger): cadence and bridge deliveries that never wrote a touch
     into notes. Display copy only -- `lo` here is local to this function. */
  if(r.le && (!lo.email || r.le > lo.email.ts)) lo.email = {ts:r.le, by:'auto'};
  if(r.lt && (!lo.text || r.lt > lo.text.ts)) lo.text = {ts:r.lt, by:'auto'};
  for(var k in lo){ if(!best || lo[k].ts > best.ts) best = {ch:k, ts:lo[k].ts, by:lo[k].by}; }
  if(!best) return '';
  var chips = Object.keys(lo).sort(function(a,b){ return lo[b].ts - lo[a].ts; })
    .map(function(k){ return '<span class="chip bad">'+esc(k)+' &middot; '+esc(agoTxt(lo[k].ts))
        + (lo[k].by ? ' &middot; '+esc(lo[k].by) : '')+'</span>'; }).join('');
  return '<div class="warnbar">&#9888; <b>ALREADY CONTACTED</b> &mdash; '+esc(best.ch)+' '
       + esc(agoTxt(best.ts)) + (best.by ? ' by <b>'+esc(best.by)+'</b>' : '')
       + '. Not a fresh lead &mdash; open like someone you have already reached out to.'
       + '<div class="chips">'+chips+'</div></div>';
}
function histLine(r){
  var n=notes[r.c]||{}, ts=n.touches||[], dl=n.dials||[], out=[], byCh={};
  ts.forEach(function(t){ byCh[t.ch]=(byCh[t.ch]||0)+1; });
  ['call','text','email','letter','door'].forEach(function(ch){ if(byCh[ch]) out.push(byCh[ch]+'x '+ch); });
  if(dl.length) out.push(dl.length+' dial'+(dl.length>1?'s':''));
  if(n.status) out.push('status: '+esc(n.status));
  var last = ts.length ? ts[ts.length-1] : null;
  return '<div class="hist">'+(out.length ? ('Already: '+out.join(' &middot; ')+(last?(' &middot; last '+esc(last.d)):''))
                                          : 'No contact logged yet.')+'</div>';
}
/* WARM or COLD. A person with a prior real conversation — Talked, Appointment, Callback — on ANY of
   their cases gets the familiar opener ("Hector!"), not the stranger disarm. Reading the cold script
   to someone he spoke with yesterday reads as amnesia and burns the rapport the last call built. */
function isWarm(r){
  var warm = false;
  var chk = function(c){
    var n = notes[c]||{};
    if(/^(Contacted|Appointment|Callback)$/.test(n.status||'')) warm = true;
    (n.touches||[]).forEach(function(t){
      if(t.ch==='call' && /talked|appointment|callback/i.test(t.out||'')) warm = true;
    });
  };
  chk(r.c);
  (r.pcs||[]).forEach(chk);
  return warm;
}
/* CALLSTATS-BEGIN
   DAILY CALL-STATS EXPORT (2026-10-15). READ-ONLY over notes[case].dials[]; writes nothing and
   changes no queue, cooldown or disposition. Mirrors call_stats.py (the command-line twin);
   _callstatstest.py runs both on one fixture and fails if they disagree.
   One row per day per seat. A dial = a logged outcome, plus any dial-tap/redial row that never got
   an outcome that day (no_outcome). dial_to_log_min is dial tap -> outcome tap on ANSWERED calls only
   (ring time + talk + the seconds before the tap), 0 < gap <= 60 min. TALK TIME (2026-11-05) exists only
   when "They picked up" was tapped during the call: logOutcome writes talk = whole seconds from that tap
   to the outcome tap on an answered outcome, 0 < talk <= 3600. talk_min / talked_calls / avg_talk_min
   read that field and nothing else; a row without it is untimed, never zero. */
var CS_ANSWERED = {talked:1,callback:1,appt:1,notint:1,dnc:1,gate:1};
var CS_NOANS = {noanswer:1,voicemail:1};
var CS_BAD = {badnum:1,wrong:1};
function callStatsRows(nts, who, days, nowMs){
  var by = {}, cutoff = '';
  if(days){ var c = new Date((nowMs||Date.now()) - (days-1)*86400000);
    cutoff = c.getFullYear()+'-'+String(c.getMonth()+1).padStart(2,'0')+'-'+String(c.getDate()).padStart(2,'0'); }
  Object.keys(nts||{}).forEach(function(k){
    if(k.charAt(0)==='@' || k.charAt(0)==='#') return;
    var dl = (nts[k] && nts[k].dials) || [];
    for(var i=0;i<dl.length;i++){
      var d = dl[i];
      if(!d || typeof d!=='object' || !d.d) continue;
      if(cutoff && d.d < cutoff) continue;
      if(who && d.by && d.by!==who) continue;
      var seat = d.by || '', oc = d.oc || '', key = d.d+'|'+seat;
      var r = by[key] = by[key] || {date:d.d, seat:seat, dials:0, answered:0, no_answer_vm:0,
        wrong_or_disconnected:0, appointments:0, no_outcome:0, other:0, dial_to_log_min:0, timed_calls:0,
        talk_s:0, talked_calls:0};
      if(oc==='pending' || oc==='redial'){
        var resolved = false;
        for(var j=i+1;j<dl.length;j++){ if(dl[j] && dl[j].d===d.d && dl[j].oc!=='pending' && dl[j].oc!=='redial'){ resolved = true; break; } }
        if(!resolved){ r.dials++; r.no_outcome++; }
        continue;
      }
      r.dials++;
      if(CS_ANSWERED[oc]){
        r.answered++;
        var g = (+d.tsu - +d.tsd) / 1000;
        if(d.tsd && g > 0 && g <= 3600){ r.dial_to_log_min += g/60; r.timed_calls++; }
        var tk = +d.talk;
        if(d.talk != null && tk > 0 && tk <= 3600 && Math.round(tk) === tk){ r.talk_s += tk; r.talked_calls++; }
      }
      else if(CS_NOANS[oc]) r.no_answer_vm++;
      else if(CS_BAD[oc]) r.wrong_or_disconnected++;
      else r.other++;
      if(oc==='appt') r.appointments++;
    }
  });
  return Object.keys(by).map(function(k){ return by[k]; }).sort(function(a,b){
    return a.date < b.date ? 1 : a.date > b.date ? -1 : (a.seat < b.seat ? -1 : a.seat > b.seat ? 1 : 0); });
}
var CS_COLS = ['date','seat','total_dials','answered','no_answer_vm','wrong_or_disconnected','appointments',
  'no_outcome_tapped','other','dial_to_log_min','timed_calls','talk_min','talked_calls','avg_talk_min',
  'answer_rate','appt_rate'];
function callStatsCsv(rows){
  var out = [CS_COLS.join(',')];
  rows.forEach(function(r){
    var logged = r.dials - r.no_outcome;
    out.push([r.date, r.seat, r.dials, r.answered, r.no_answer_vm, r.wrong_or_disconnected, r.appointments,
      r.no_outcome, r.other, (Math.round(r.dial_to_log_min*10)/10).toFixed(1), r.timed_calls,
      (Math.round(r.talk_s/60*10)/10).toFixed(1), r.talked_calls,
      r.talked_calls ? (Math.round(r.talk_s/60/r.talked_calls*10)/10).toFixed(1) : '',
      logged ? (r.answered/logged).toFixed(3) : '', logged ? (r.appointments/logged).toFixed(3) : ''].join(','));
  });
  return out.join('\n');
}
var CS_NOTE = 'DealFlow Call Mode daily stats. total_dials = logged outcomes + dials with no outcome tapped. '
  + 'answered = a person picked up (talked, callback, appointment, soft no, hard no, not the owner). '
  + 'wrong_or_disconnected = wrong number + bad number. answer_rate and appt_rate = over logged dials '
  + '(total_dials minus no_outcome_tapped). dial_to_log_min is the minutes from the dial tap to the outcome '
  + 'tap on answered calls (includes ringing), timed_calls says how many had it. Talk time is tracked only '
  + 'when \'They picked up\' is tapped during the call: talk_min is the sum of talk seconds on answered calls '
  + 'with a pickup tap, talked_calls is how many, avg_talk_min is its average.';
/* CALLSTATS-END */
/* THE SESSION STRIP — on every screen. "How many calls have I made, how many people have I been
   through" answered where he is looking, and the number MOVING on each logged outcome is the live
   proof the logging works. Today = from notes (survives reloads, includes what synced in);
   session = _WORKED (this open page). Person keys ('@'/'#') are ledger rows, not leads — skipped.
   DIALS = dial taps, not dials[] rows (2026-10-17, "it's wrong about the amount I've dialed today").
   A redial left three rows for two taps (the dial's 'pending', the 'redial', then the outcome, since
   logOutcome only replaces a trailing 'pending'), and a 'pending' that logOutcome replaced comes back
   when another device's older blob merges in (_mergeLead unions dials). Both counted twice. An
   outcome row whose tsd is the tap time of a marker still in the list is that marker's outcome, so it
   is not a second dial. */
function _dialTaps(dl, td, me){
  var mine = (dl||[]).filter(function(x){ return x && x.d===td && (!me || !x.by || x.by===me); });
  var marks = {};
  mine.forEach(function(x){ if((x.oc==='pending' || x.oc==='redial') && +x.tsu) marks[+x.tsu] = 1; });
  return mine.filter(function(x){
    return x.oc==='pending' || x.oc==='redial' || !(+x.tsd && marks[+x.tsd]);
  }).length;
}
function sessStrip(){
  var me = caller(), dials = 0, rels = 0, cases = {}, appts = 0, convs = 0, mails = 0, td = today();
  var goal = dialGoal(), st = dayStats();
  Object.keys(notes||{}).forEach(function(c){
    if(c.charAt(0)==='@' || c.charAt(0)==='#') return;
    var n = notes[c]||{}, hit = false;
    var k = _dialTaps(n.dials, td, me);
    if(k){ dials += k; hit = true; rels += _dialTaps((n.dials||[]).filter(function(x){ return x && x.rel; }), td, me); }
    (n.touches||[]).forEach(function(t){
      if(t.d===td && t.ch==='call' && (!me || !t.by || t.by===me)){
        hit = true;
        if(t.rel) return;   /* a relative is not the owner: no conversation or appointment counted */
        if(/APPOINTMENT/i.test(t.out||'')) appts++;
        if(/talked|appointment|callback/i.test(t.out||'')) convs++;
      }
      if(t.d===td && t.ch==='email' && (!me || !t.by || t.by===me) && !/replied/i.test(t.out||'')){ hit = true; mails++; }
    });
    if(hit) cases[c] = 1;
  });
  var ppl = Object.keys(cases).length;
  return (_SAVEFAIL ? '<div class="sess" style="background:#5a1010;color:#fff"><b>NOT SAVED since '
      + new Date(_SAVEFAIL).toLocaleTimeString() + '.</b> This phone refused to store your notes. Do not '
      + 'reload this page: what you log now lives only in it.</div>' : '')
    + '<div class="sess" id="sess" title="Tap to set today\'s dial goal">'
    + '<div class="sessbar"><i style="width:'+Math.round(Math.min(1, dials/goal)*100)+'%"></i></div>'
    + 'TODAY: <b>'+dials+'</b>'+(goal?'<span class="goal"> / '+goal+'</span>':'')+' dial'+(dials===1?'':'s')+(rels?' ('+rels+' to relatives or not-sure numbers)':'')+' &middot; <b>'+ppl+'</b> '
    + (ppl===1?'person':'people') + (convs?(' &middot; <b>'+convs+'</b> conv'+(convs===1?'':'s')):'')
    + (appts?(' &middot; <b>'+appts+'</b> appt'+(appts===1?'':'s')):'')
    + (mails?(' &middot; <b>'+mails+'</b> email'+(mails===1?'':'s')):'')
    + ' &middot; this session: <b>'+_WORKED.length+'</b> worked'
    + ' &middot; <span id="bkeybtn" style="text-decoration:underline" title="Key for the send bridge, kept on this device only">bridge key'+(_bridgeKey()?' &#10003;':'')+'</span>'
    + (st.streak>1?' &middot; <b>'+st.streak+'</b>-day streak':'')
    + (st.best && st.best.n>dials?' &middot; best day '+st.best.n:(st.best && dials>=st.best.n && dials>0 && st.best.d!==td?' &middot; <b>new best day</b>':''))
    + '</div>';
}
/* ══════════════ KEEP CALLING (2026-10-24, Alejandro: "engaging call mode for the callers") ══════════════
   What makes a caller place the next dial is seeing the count move, a goal in reach and the streak
   at stake. Everything here is read from the same notes the queue reads (dials and touches by this
   caller), so it can never say more than was logged. Counts only; nothing new is written except
   the goal, on this phone. */
var DIAL_GOAL_DEFAULT = 30;
function dialGoal(){ var g = 0; try{ g = parseInt(localStorage.getItem('fcDialGoal')||'',10); }catch(e){} return (g>0 && g<1000) ? g : DIAL_GOAL_DEFAULT; }
function setDialGoal(){
  var v = prompt('Dials you want to make today?', String(dialGoal()));
  if(v==null) return;
  var g = parseInt(String(v).replace(/\D/g,''),10);
  if(!(g>0 && g<1000)){ toast('A number from 1 to 999', {bad:true}); return; }
  try{ localStorage.setItem('fcDialGoal', String(g)); }catch(e){}
  toast('Goal: '+g+' dials today'); render();
}
/* Per day, this caller: dials and real conversations (talked / callback / appointment). */
function dayStats(){
  var me = caller(), by = {};
  function day(d){ return by[d] || (by[d] = {n:0, c:0}); }
  Object.keys(notes||{}).forEach(function(c){
    if(c.charAt(0)==='@' || c.charAt(0)==='#') return;
    var n = notes[c]||{};
    /* Counted the way the strip counts (_dialTaps): an outcome row that replaced a pending dial is
       one dial, not two, so the goal and the strip never disagree. */
    var days = {};
    (n.dials||[]).forEach(function(x){ if(x && x.d) days[x.d] = 1; });
    Object.keys(days).forEach(function(d){ day(d).n += _dialTaps(n.dials, d, me); });
    (n.touches||[]).forEach(function(t){
      if(t && t.d && t.ch==='call' && (!me || !t.by || t.by===me) && /talked|appointment|callback/i.test(t.out||'')) day(t.d).c++;
    });
  });
  var td = today(), best = null, streak = 0;
  Object.keys(by).forEach(function(d){ if(d!==td && (!best || by[d].n>best.n)) best = {d:d, n:by[d].n}; });
  var cur = new Date(); if(!(by[td]||{}).n) cur.setDate(cur.getDate()-1);
  for(var k=0;k<400;k++){
    var key = cur.getFullYear()+'-'+String(cur.getMonth()+1).padStart(2,'0')+'-'+String(cur.getDate()).padStart(2,'0');
    if(!(by[key]||{}).n) break;
    streak++; cur.setDate(cur.getDate()-1);
  }
  return {by:by, today:by[td]||{n:0,c:0}, best:best, streak:streak};
}
/* The line after a logged outcome: what this dial just did for the day. Milestones get a longer,
   louder toast and a short buzz where the phone allows one. */
function cheer(o){
  var st = dayStats(), n = st.today.n, c = st.today.c, goal = dialGoal(), msg = '', big = false;
  if(o && o.k==='appt'){ msg = 'APPOINTMENT SET. That is the whole job.'; big = true; }
  else if(o && (o.k==='talked'||o.k==='callback') && c===1){ msg = 'First real conversation today.'; big = true; }
  else if(n===goal){ msg = 'GOAL: '+goal+' dials today.'+(st.streak>1?' '+st.streak+' days in a row.':''); big = true; }
  else if(n>goal && st.best && n===st.best.n+1){ msg = 'New best day: '+n+' dials.'; big = true; }
  else if(n>0 && n%10===0 && n<goal){ msg = n+' down, '+(goal-n)+' to go.'; }
  else if(n<goal){ msg = n+' of '+goal+(c?' &middot; '+c+' conv'+(c===1?'':'s'):''); }
  else { msg = n+' dials &middot; past goal'; }
  if(big){ try{ if(navigator.vibrate) navigator.vibrate([40,60,40]); }catch(e){} }
  return {msg: msg.replace(/&middot;/g,'\u00b7'), big: big};
}

/* ===== THE CALL REGISTRY =========================================================================
   Every call this team has logged, newest first, across every device — because the touches live in
   notes and team sync merges teammates' notes into the same store. Durable by construction: it is
   the same data the queue reads to decide what to skip, so the log and the skipping can never
   disagree. Reachable from the hidden-count line in the top bar. */
function screenRegistry(){
  _sideEnter();
  SCREEN='reg';
  var rows = [];
  Object.keys(notes || {}).forEach(function(c){
    var n = notes[c] || {};
    var lc = lastCall(n);
    /* a touch logged by hand from the Complete sheet (any channel) is in the log too */
    var lm = null;
    (n.touches||[]).forEach(function(t){
      if(t.src !== 'manual') return;
      var mts = +t.tsu || +new Date(t.ts || t.d || 0) || 0;
      if(mts && (!lm || mts > lm.ts)) lm = {ts:mts, out:t.out || '', by:t.by || ''};
    });
    if(lm && (!lc || lm.ts > lc.ts)) lc = lm;
    if(!lc) return;
    var row = ROWS.filter(function(x){ return x.c === c; })[0] || null;
    rows.push({
      c: c, ts: lc.ts, by: lc.by, out: lc.out,
      who: (row && (row.o || row.f)) || (n.owner || ''),
      addr: (row && row.a) || '',
      n: ((_ringRows(n.dials).length) || ((n.touches||[]).filter(function(t){return t.ch==='call';}).length) || 1),
      status: n.status || ''
    });
  });
  rows.sort(function(a,b){ return b.ts - a.ts; });
  var mine = 0, team = 0, me = caller();
  rows.forEach(function(x){ if(x.by && me && x.by !== me) team++; else mine++; });
  var list = rows.length ? rows.slice(0, 300).map(function(x){
    return '<div class="regrow" data-regc="' + esc(x.c) + '" role="button" tabindex="0" style="cursor:pointer">'
      + '<div class="regtop"><b>' + esc(x.who || x.c) + '</b>'
      + '<span class="regago">' + agoTxt(x.ts) + '</span></div>'
      + (x.addr ? '<div class="regsub">' + esc(x.addr) + '</div>' : '')
      + '<div class="regsub">' + esc(x.out || 'called')
      + (x.n > 1 ? ' &middot; ' + x.n + ' dials' : '')
      + (x.status ? ' &middot; ' + esc(x.status) : '')
      + '<span class="regby">' + esc(x.by || 'this phone') + '</span></div>'
      + '</div>';
  }).join('') : '<div class="regsub" style="padding:14px 2px">No calls logged yet. Every outcome you '
      + 'tap lands here, and so does every call your teammates log on their phones.</div>';
  $('app').innerHTML = head()
    + '<div class="card">'
    +   '<div class="band"><div class="bl">THE CALL LOG</div>'
    +     '<div class="regsum"><b>' + rows.length + '</b> people logged &middot; '
    +       mine + ' by you &middot; ' + team + ' by teammates</div>'
    +     '<div class="regsub" style="margin-top:6px">Anyone on this list inside their cooldown is '
    +       'skipped in the queue &mdash; that is how two people never dial the same owner.</div>'
    +   '</div>'
    +   '<div class="reglist">' + list + '</div>'
    +   '<button class="big" id="regback" style="margin-top:14px">&larr; Back to the queue</button>'
    + '</div><div class="sheetpad"></div>';
  $('regback').onclick = _sideBack;
  /* A row opens that case's read-only record (2026-11-13, F-site-03). Nothing is dialled, written or
     re-queued from there, and its Back returns here. */
  Array.prototype.forEach.call(document.querySelectorAll('[data-regc]'), function(b){
    b.onclick = function(){ screenRecord(b.getAttribute('data-regc'), 'reg'); };
    /* the row says role=button, so Enter and Space open it too */
    b.onkeydown = function(ev){ if(ev && (ev.key === 'Enter' || ev.key === ' ' || ev.key === 'Spacebar')){ ev.preventDefault(); b.onclick(); } };
  });
}
/* EXPORT TODAY'S CALL STATS (2026-10-15). Read-only screen: counts from notes[].dials[], this seat
   only (same `by` filter as sessStrip), copy-paste text or a CSV download. Reachable from the top
   bar ("call stats"). Touches nothing in the queue. */
var _csDays = 1;
function screenCallStats(){
  _sideEnter();
  SCREEN = 'cstats';
  var me = caller(), rows = callStatsRows(notes, me, _csDays);
  var csv = callStatsCsv(rows);
  var text = CS_NOTE + '\n\n' + csv + '\n';
  var shown = rows.length ? rows.map(function(r){
    var logged = r.dials - r.no_outcome;
    return '<div class="regrow"><div class="regtop"><b>' + esc(r.date) + '</b><span class="regago">'
      + esc(r.seat || 'this phone') + '</span></div>'
      + '<div class="regsub">' + r.dials + ' dials &middot; ' + r.answered + ' answered &middot; '
      + r.no_answer_vm + ' no answer/VM &middot; ' + r.wrong_or_disconnected + ' wrong/disconnected &middot; '
      + r.appointments + ' appt' + (r.no_outcome ? ' &middot; ' + r.no_outcome + ' with no outcome tapped' : '')
      + (logged ? ' &middot; answer rate ' + Math.round(100*r.answered/logged) + '%' : '')
      + (r.talked_calls ? ' &middot; talk ' + (Math.round(r.talk_s/60*10)/10).toFixed(1) + ' min on ' + r.talked_calls
         + ' call' + (r.talked_calls === 1 ? '' : 's') : '') + '</div></div>';
  }).join('') : '<div class="regsub" style="padding:14px 2px">No dials logged ' + (_csDays===1 ? 'today' : 'in this window') + ' on this seat.</div>';
  $('app').innerHTML = head()
    + '<div class="card"><div class="band"><div class="bl">CALL STATS' + (me ? ' &middot; ' + esc(me) : '') + '</div>'
    +   '<div class="regsub" style="margin-top:6px">Talk time is tracked only when &lsquo;They picked up&rsquo; is tapped '
    +   'during the call: talk_min is the sum of talk seconds on answered calls with a pickup tap, avg_talk_min is its '
    +   'average. dial_to_log_min is dial tap to outcome tap on answered calls, ringing included.</div></div>'
    + (function(){
        /* WEEKLY SCORECARD (2026-11-11): Monday to Sunday, this seat against the targets, the team total,
           and on Fridays the week in review with a copy for an AI. Counts only. */
        var W = weekStats(notes, Date.now()), s = W.seats[me || ''] || {cur:{}, prev:{}}, c = s.cur, pv = s.prev;
        var v = function(f){ return (c[f] || 0); }, p = function(f){ return (pv[f] || 0); };
        return '<div class="band" style="margin-top:10px"><div class="bl">' + (W.friday ? 'WEEK IN REVIEW' : 'THIS WEEK') + ' &middot; from ' + esc(_md(W.week)) + '</div>'
          + '<div class="regsub">Dials ' + v('dials') + ' of ' + WEEK_TARGETS.dials + ' &middot; doors ' + v('doors') + ' of ' + WEEK_TARGETS.doors
          + ' &middot; letters ' + v('letters') + ' of ' + WEEK_TARGETS.letters + '</div>'
          + '<div class="regsub">Conversations ' + v('conversations') + ' &middot; appointments ' + v('appointments')
          + ' &middot; last week: ' + p('dials') + ' dials, ' + p('conversations') + ' conversations, ' + p('appointments') + ' appt</div>'
          + '<div class="regsub">Team: offers ' + W.total.cur.offers + ' &middot; under contract ' + W.total.cur.contracts + ' &middot; closed ' + W.total.cur.closed + '</div>'
          + '<button class="ghost" id="cswk" style="margin-top:8px">Copy week for AI</button></div>';
      })()
    + '<div class="reglist">' + shown + '</div>'
    + '<button class="big" id="cscopy" style="margin-top:14px">Copy as text</button>'
    + '<button class="big" id="csdl" style="margin-top:8px">Download CSV</button>'
    + '<button class="ghost" id="cswin" style="margin-top:8px">' + (_csDays===1 ? 'Show last 14 days' : 'Show today only') + '</button>'
    + '<button class="ghost" id="csback" style="margin-top:8px">&larr; Back to the queue</button>'
    + '</div><div class="sheetpad"></div>';
  $('csback').onclick = _sideBack;
  $('cswin').onclick = function(){ _csDays = (_csDays===1 ? 14 : 1); screenCallStats(); };
  if($('cswk')) $('cswk').onclick = function(){ _copyOut(weekText(weekStats(notes, Date.now())), 'Week copied: paste it into Claude or another AI'); };
  $('cscopy').onclick = function(){
    var done = function(){ toast('Copied'); };
    try{
      if(navigator.clipboard && navigator.clipboard.writeText){ navigator.clipboard.writeText(text).then(done, function(){ prompt('Copy this:', text); }); }
      else prompt('Copy this:', text);
    }catch(e){ prompt('Copy this:', text); }
  };
  $('csdl').onclick = function(){
    try{
      var a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([csv + '\n'], {type:'text/csv'}));
      a.download = 'call-stats-' + today() + (me ? '-' + me.replace(/[^A-Za-z0-9_-]/g,'') : '') + '.csv';
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
    }catch(e){ prompt('Copy this:', text); }
  };
}
/* ===== WHO TEXTED ME? ===========================================================================
   An inbound text is the highest-value event in this business — a reply outranks every score and
   tier — and it arrives as an anonymous number. Before this, the only way to identify it was to
   scroll the 400-lead queue hoping to spot it, which could not work: only 1,202 of our 3,638
   numbers are on this page at all. PHIDX carries every lead that has a phone (inside the encrypted
   payload — these are phone numbers and the repo is public).                                   */
function digitsOf(s){ return String(s == null ? '' : s).replace(/\D/g, ''); }
/* NUMBERS SAVED ON A LEAD (2026-11-19, Alejandro: "I put their number, because I saved their number,
   they don't show up"). PHIDX is baked at the last refresh, so a number typed or pasted since
   (notes.phone, notes.wpm, notes.wpr: this phone, the board, or a teammate's sync) was in no index and
   the lookup said "No lead in the database has this number". These are read live from the notes. */
function savedNums(c){
  var n = notes[c] || {}, out = [];
  var add = function(x){ var d = _lkDigits(x); if(d && out.indexOf(d) < 0) out.push(d); };
  add(n.phone);
  (n.wpm || []).forEach(add);
  (n.wpr || []).forEach(function(e){ add(e && typeof e === 'object' ? e.n : e); });
  return out;
}
function savedLookup(d){
  var hits = [], by = Object.create(null);
  if(String(d || '').length < 4) return hits;
  try{ _flIndex().forEach(function(e){ by[e.c] = e.r; }); }catch(e){}
  Object.keys(notes || {}).forEach(function(c){
    if(hits.length >= 12) return;
    savedNums(c).forEach(function(num){
      var ok = d.length >= 10 ? (num === d.slice(-10)) : (num.slice(-d.length) === d);
      if(!ok) return;
      var r = by[c] || {};
      /* THE BUILD'S OWN HOLD ON A COVERAGE ROW (2026-12-06). screenLookup runs hardSuppressed on a probe
         built from the hit, and the probe does not carry a coverage row's oo / client / saleBkAct, so a
         number saved on an opted-out, client or stayed lead came back with Call back and Text. Same
         words lookup_hold_fn bakes into the phone index for these. */
      var _ch = r.oo ? 'on the do-not-contact list' : r.client ? 'CLIENT' : r.saleBkAct ? 'bankruptcy stay on the docket' : '';
      hits.push({num: num, owner: r.o || r.on || '', street: r.a || '', c: c,
                 d: (typeof r.d === 'number' ? r.d : null), eq: null, fo: r.fo, ct: r.ct, h: _ch,
                 pcs: r.pcs || null, saved: 1});
    });
  });
  return hits;
}
function phLookup(q){
  var d = digitsOf(q), a = _phIndexLookup(q), seen = Object.create(null);
  a.forEach(function(h){ seen[h.c + '|' + h.num] = 1; });
  savedLookup(d).forEach(function(h){ if(!seen[h.c + '|' + h.num]){ seen[h.c + '|' + h.num] = 1; a.push(h); } });
  return a;
}
function _phIndexLookup(q){
  var d = digitsOf(q);
  if(!PHIDX || !PHIDX.d || d.length < 4) return [];
  var t = PHIDX.t || [], map = PHIDX.d, hits = [], seenIdx = {};
  var push = function(num, idx){
    if(idx == null || seenIdx[idx + '|' + num]) return;
    seenIdx[idx + '|' + num] = 1;
    var row = t[idx] || [];
    hits.push({num:num, owner:row[0]||'', street:row[1]||'', c:row[2]||'',
               d:row[3], eq:row[4], fo:row[5], ct:row[6], h:row[7]||(PHIDX.h&&PHIDX.h[num])||'',
               pcs:row[8]||null});
  };
  var ten = d.slice(-10);
  if(d.length >= 10 && map[ten] != null){ push(ten, map[ten]); return hits; }
  // 4-9 digits: suffix match, because he often only has the tail of a number in front of him
  for(var k in map){ if(k.slice(-d.length) === d) push(k, map[k]); if(hits.length >= 12) break; }
  return hits;
}
/* What we already sent this person. He should never call back blind — three emails and a text in
   the last two weeks changes the opening line completely. Reads the same notes the board writes. */
function contactHistory(caseId){
  var n = notes[caseId] || {}, out = [];
  (n.doclog || []).forEach(function(e){
    out.push({t:e.ts || '', w:({'worker-email':'email sent','worker-text':'text sent',
      'worker-callq':'queued to call','worker-letter':'letter'}[e.key] || e.key || 'contact')});
  });
  (n.touches || []).forEach(function(e){
    out.push({t:e.ts || e.d || '', w:(e.ch || '') + (e.out ? ' — ' + e.out : '')});
  });
  out.sort(function(a,b){ return String(b.t).localeCompare(String(a.t)); });
  return out.slice(0, 6);
}
function screenLookup(prefill){
  _sideEnter();
  SCREEN = 'lookup';
  try{ document.getElementById('sheet').classList.add('hid'); }catch(e){}
  $('app').innerHTML = '<div class="card">'
    + '<div class="addr" style="font-size:18px">&#128269; Who texted me?</div>'
    + '<div class="mut" style="font-size:12.5px;margin-top:4px">Paste the number, or just the last 4 digits.</div>'
    + '<input id="lkq" inputmode="tel" autocomplete="off" placeholder="305-555-0100  or  0100" '
    +   'style="width:100%;margin-top:12px;padding:14px;border-radius:12px;border:1px solid #2a3f6b;'
    +   'background:#0f1d3a;color:var(--ink);font-size:17px;-webkit-user-select:text;user-select:text">'
    + '<div id="lkout" style="margin-top:14px"></div>'
    + '<button id="lkback" class="ghost" style="margin-top:14px">&larr; Back to the queue</button>'
    + '</div><div class="sheetpad"></div>';
  $('lkback').onclick = _sideBack;
  var run = function(){
    var q = $('lkq').value, hits = phLookup(q), box = $('lkout');
    if(digitsOf(q).length < 4){ box.innerHTML = ''; return; }
    if(!hits.length){
      box.innerHTML = '<div class="nc">No lead in the database has this number.<br>'
        + 'It may be a wrong number, a new person, or someone we have not traced yet.</div>'
        + '<a class="flinks" style="display:block;margin-top:10px" href="https://www.truepeoplesearch.com/resultphone?phoneno='
        + esc(digitsOf(q).slice(-10)) + '" target="_blank" rel="noopener">'
        + '<span style="display:inline-flex;min-height:44px;align-items:center;padding:10px 14px;'
        + 'border-radius:10px;background:#12213f;border:1px solid #2a3f6b;color:var(--ink);font-weight:600">'
        + 'Reverse-search this number &rarr;</span></a>';
      return;
    }
    box.innerHTML = hits.map(function(h){
      var r = null;
      for(var j=0;j<ROWS.length;j++){ if(ROWS[j].c === h.c){ r = ROWS[j]; break; } }
      var hist = contactHistory(h.c);
      var money = (h.eq != null)
        ? ('equity <b style="color:' + (h.eq > 0 ? '#7ad48f' : '#ff8a80') + '">$'
           + Math.abs(Math.round(h.eq/1000)) + 'k' + (h.eq < 0 ? ' UNDERWATER' : '') + '</b>')
        : '';
      var clock = (h.d != null && h.d < 9000)
        ? (h.d < 0 ? '<b style="color:#ff8a80">sale PASSED</b>'
                   : '<b style="color:' + (h.d <= 7 ? '#ff8a80' : '#F4E5A7') + '">sale in ' + h.d + ' day' + (h.d===1?'':'s') + '</b>')
        : '<span class="mut">no auction date yet</span>';
      var _hs0 = h.h || hardSuppressed(r || {c:h.c, p:[h.num], pcs:h.pcs || []});
      return '<div class="refbox" style="margin-top:10px">'
        + '<div class="ltag" style="margin:0 0 6px">' + fmt(h.num) + (h.saved ? ' <span class="chip">number you saved</span>' : '') + '</div>'
        + '<div style="font:800 16px \'Segoe UI\',Arial;color:var(--ink)">' + esc(h.owner || 'name unknown') + '</div>'
        + '<div style="margin-top:3px">' + esc(h.street) + '</div>'
        + '<div style="margin-top:6px">' + clock + (money ? ' &middot; ' + money : '') + '</div>'
        + (hist.length
            ? '<div class="ltag" style="margin:10px 0 4px">WHAT WE ALREADY SENT THEM</div>'
              + hist.map(function(e){ return '<div class="mut" style="font-size:12px">'
                  + esc(String(e.t).slice(0,16)) + ' &middot; ' + esc(e.w) + '</div>'; }).join('')
            : '<div class="mut" style="margin-top:8px;font-size:12px">no contact logged yet</div>')
        + '<div class="flinks" style="margin-top:10px">'
        /* DIAL-TIME GATE ON THE LOOKUP SCREEN (2026-09-25). These two links used to render for ANY
           indexed number: a person who said "stop" after the build could be called and texted from
           here with no check at all. Same predicate the queue uses, on the row when we have it. */
        /* pcs: the same person's other cases, so a hard no logged on a sibling closes this one
           too (2026-10-08). The Text link also obeys the text hold, as the queue's composer does:
           a lookup is not a way around a stale do-not-contact list. */
        +   ((function(){ var _hs = _hs0;
              if(_hs === 'CLIENT') return clientBar();
              if(_hs) return '<span class="nc" style="color:#ff8a80;font-weight:800">&#9940; DO NOT CONTACT &mdash; ' + esc(_hs) + '</span>';
              return '<a href="'+dialHref(esc(h.num))+'"'+dialTarget()+'>&#128222; Call back</a>'
                   + (textingHeld()
                      ? '<span class="nc lkth">' + esc(textHoldWhy() || 'Texting is held.') + '</span>'
                      : '<a href="sms:' + esc(h.num) + '" class="lktx" data-c="' + esc(h.c) + '" data-n="' + esc(h.num)
                        + '" data-pcs="' + esc(JSON.stringify(h.pcs || [])) + '">&#128172; Text</a>'); })())
        +   fileLinks({fo:h.fo, ct:h.ct, o:h.owner, a:h.street, c:h.c}).map(function(x){
              return '<a href="' + esc(x[1]) + '" target="_blank" rel="noopener">' + esc(x[0]) + '</a>'; }).join('')
        + '</div>'
        + '<div class="brhost" data-c="' + esc(h.c) + '"></div>'
        /* THE NOTICE TEXT ASKS FOR C OR R (2026-11-20). Replies land on his phone, so this screen is
           where they get routed: C books the appointment the text promised (next business day, 9:00
           am), R flags the lead for a reschedule call. Both are inbound text touches, synced like
           any touch. Never on a held lead: the hold bar above already said why. */
        + (_hs0 ? '' : '<div style="display:flex;gap:6px;margin-top:10px">'
        +   '<button class="lkrc" data-c="' + esc(h.c) + '" style="flex:1;min-width:0;min-height:44px;'
        +     'background:#286c34;border:1px solid #286c34;color:#fff;border-radius:10px">&#10003; Texted C &mdash; book it</button>'
        +   '<button class="lkrr" data-c="' + esc(h.c) + '" style="flex:1;min-width:0;min-height:44px;'
        +     'background:#132244;border:1px solid var(--gold);color:var(--gold);border-radius:10px">&#8635; Texted R &mdash; new time</button></div>')
        + '<button class="lkrep" data-c="' + esc(h.c) + '" style="margin-top:' + (_hs0 ? '10' : '8') + 'px;background:' + (_hs0 ? '#286c34' : '#1b2c50') + ';'
        +   'border-color:#2a3f6b;color:#fff">&#10003; They replied (anything else) &mdash; flag it</button>'
        + (r ? '<button class="lkgo" data-c="' + esc(h.c) + '" class="ghost" style="margin-top:8px">Open the full card &rarr;</button>' : '')
        + '<div class="fcase">case ' + esc(h.c) + '</div></div>';
    }).join('');
    /* Brief buttons per hit — use the FULL row when the lead is on this page (money, flags,
       plaintiff all present); fall back to the index's slice, whose brief states its unknowns. */
    Array.prototype.forEach.call(box.querySelectorAll('.brhost'), function(host){
      var c = host.dataset.c, full = null;
      for(var j=0;j<ROWS.length;j++){ if(ROWS[j].c === c){ full = ROWS[j]; break; } }
      var hh = null;
      hits.forEach(function(x){ if(x.c === c) hh = x; });
      var rr = full || {a: (hh && hh.street) || '', o: (hh && hh.owner) || '', c: c,
                        d: hh && hh.d, fo: hh && hh.fo, ct: hh && hh.ct,
                        p: hh ? [hh.num] : []};
      host.innerHTML = briefButtons(rr);
      wireBrief(host, rr);
    });
    /* DELIBERATE TAP, never automatic on lookup: a reply retires the cold ladder and changes the
       cadence, so merely looking someone up must not do it. */
    /* The lookup Text link asks the bridge before it navigates (textPreflight). */
    Array.prototype.forEach.call(box.querySelectorAll('.lktx'), function(a){
      a.onclick = function(ev){
        ev.preventDefault();
        if(a.dataset.chk) return;
        var pcs = []; try{ pcs = JSON.parse(a.dataset.pcs || '[]'); }catch(e){}
        var lbl = a.innerHTML, href = a.getAttribute('href');
        a.dataset.chk = '1'; a.textContent = 'Checking\u2026';
        textPreflight(a.dataset.c, a.dataset.n, pcs).then(function(v){
          delete a.dataset.chk; a.innerHTML = lbl;
          if(!v.ok){ toast('NOT texted \u2014 ' + v.why, {bad:true, ms:9000}); return; }
          location.href = href;
        });
      };
    });
    function _nextBiz(){
      var d = new Date(Date.now() + 864e5);
      while(d.getDay() === 0 || d.getDay() === 6) d = new Date(d.getTime() + 864e5);
      return {iso: d.getFullYear() + '-' + ('0' + (d.getMonth() + 1)).slice(-2) + '-' + ('0' + d.getDate()).slice(-2),
              say: ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'][d.getDay()] + ' ' + (d.getMonth() + 1) + '/' + d.getDate()};
    }
    Array.prototype.forEach.call(box.querySelectorAll('.lkrc'), function(b){
      b.onclick = function(){
        var c = b.dataset.c, n = notes[c] = notes[c] || {status:'',note:''}, nb = _nextBiz();
        n.touches = n.touches || [];
        n.touches.push({d:today(), ts:nowTS(), tsu:Date.now(), ch:'text', out:'THEY TEXTED C (inbound) - confirmed the consultation'});
        n.replied = today();
        /* same walk-back guard as the after-the-yes panel: Offer made / Under contract never regress */
        if(AY_STAGES.indexOf(n.status) < 1) n.status = 'Appointment';
        n.stageAt = n.stageAt || {};
        if(!n.stageAt['Appointment']) n.stageAt['Appointment'] = today();
        n.nextStep = {date: nb.iso, what: 'Consultation 9:00 am - they texted C'};
        n.next = nb.iso;
        touched = true; saveNotes(); queueSync();
        b.textContent = '\u2713 booked ' + nb.say + ' 9:00 am'; b.disabled = true;
        var rr = box.querySelector('.lkrr[data-c="' + c + '"]'); if(rr) rr.disabled = true;
        toast('Appointment logged - next step ' + nb.say + ' 9:00 am. Text them the confirmation.');
      };
    });
    Array.prototype.forEach.call(box.querySelectorAll('.lkrr'), function(b){
      b.onclick = function(){
        var c = b.dataset.c, n = notes[c] = notes[c] || {status:'',note:''}, nb = _nextBiz();
        n.touches = n.touches || [];
        n.touches.push({d:today(), ts:nowTS(), tsu:Date.now(), ch:'text', out:'THEY TEXTED R (inbound) - wants another time'});
        n.replied = today(); n.status = n.status || 'Contacted';
        n.nextStep = {date: nb.iso, what: 'They texted R - call to pick the new time'};
        n.next = nb.iso;
        touched = true; saveNotes(); queueSync();
        b.textContent = '\u2713 flagged for ' + nb.say; b.disabled = true;
        var rc = box.querySelector('.lkrc[data-c="' + c + '"]'); if(rc) rc.disabled = true;
        toast('Flagged - call them to set the time; they jump the queue.');
      };
    });
    Array.prototype.forEach.call(box.querySelectorAll('.lkrep'), function(b){
      b.onclick = function(){
        var c = b.dataset.c, n = notes[c] = notes[c] || {status:'',note:''};
        n.replied = today(); n.status = n.status || 'Contacted';
        n.touches = n.touches || [];
        n.touches.push({d:today(), ts:nowTS(), tsu:Date.now(), ch:'text', out:'THEY REPLIED (inbound)'});
        touched = true; saveNotes(); queueSync();
        b.textContent = '✓ flagged as replied'; b.disabled = true;
        toast('Flagged — they jump the queue now');
      };
    });
    Array.prototype.forEach.call(box.querySelectorAll('.lkgo'), function(b){
      b.onclick = function(){
        var c = b.dataset.c;
        for(var j=0;j<ROWS.length;j++){ if(ROWS[j].c === c){
          var _hs = hardSuppressed(ROWS[j]);
          if(_hs){ toast('DO NOT CONTACT — ' + _hs, {bad:true, ms:5000}); return; }
          cur = ROWS[j]; phIdx = 0; SCREEN='lead'; return screenLead(); } }
        toast('That lead is not in this page’s call list');
      };
    });
  };
  $('lkq').oninput = run;
  if(prefill){ $('lkq').value = prefill; run(); }
  try{ $('lkq').focus(); }catch(e){}
}
/* ===== HIS FILE — the research links, built on the page ==========================================
   Call Mode shipped with ZERO links to a lead's records: standing on a call you had to leave the
   page and hunt the county sites by hand (2026-08-18 field report: "I have to struggle to find
   this guy"). Every URL below is DERIVED from two seed fields (folio + county) instead of shipping
   five long strings per lead — 400 rows x ~450 chars of URL is ~180 KB on a page that has to open
   on a phone at a door. Deep docket links can't be derived (the MD clerk uses an opaque token), so
   those go to the county's case-search page, which is one paste away. */

function fileLinks(r){
  // alphanumeric — Broward parcel ids contain letters (494213BA0140)
  var fo = String(r.fo || '').replace(/[^0-9A-Za-z]/g, '').toUpperCase();
  var ct = String(r.ct || 'MI').toUpperCase().slice(0, 2);
  var L = [];
  var dash = function(s, groups){                    // 40434504140060130 -> 40-43-45-04-14-006-0130
    var out = [], p = 0;
    for(var i = 0; i < groups.length && p < s.length; i++){ out.push(s.substr(p, groups[i])); p += groups[i]; }
    if(p < s.length) out.push(s.substr(p));
    return out.join('-');
  };
  if(fo){
    if(ct === 'PA'){                                  // PALM BEACH
      L.push(['Appraiser', 'https://pbcpao.gov/Property/Details?parcelId=' + fo]);
      L.push(['Taxes', 'https://pbctax.publicaccessnow.com/PropertyTax.aspx?s=ParcelID%3A'
        + encodeURIComponent(dash(fo, [2,2,2,2,2,3,4])) + '&pg=1&g=-1&moduleId=449']);
    } else if(ct === 'BR'){                           // BROWARD
      L.push(['Appraiser', 'https://bcpa.net/RecInfo.asp?URL_Folio=' + fo]);
      L.push(['Taxes', 'https://broward.county-taxes.com/public/real_estate/parcels/'
        + dash(fo, [6,2,4]) + '/bills']);
    } else {                                          // MIAMI-DADE
      L.push(['Appraiser', 'https://apps.miamidadepa.gov/PropertySearch/#/?folio=' + fo]);
      L.push(['Taxes', 'https://miamidade.county-taxes.com/public/real_estate/parcels/' + fo]);
    }
  } else {
    /* NO FOLIO RESOLVED. These two links used to simply VANISH — so on a folio-less lead (the
       'no cadastral match' class) he had no way to check taxes at all, mid-call, with nothing on
       screen explaining why. Fall back to the county's OWN address search, pre-filled where the
       site accepts it. Never a web search: the board's old Google punt is exactly the complaint
       that started this (2026-08-22). Street number + street only — a unit designator is the very
       thing the county roll disagrees with (court '#107' vs county '#L7'), so including one turns
       a working search into zero results. */
    var st = String(r.a || '').split(',')[0]
               .replace(/\s+(?:APT|UNIT|STE|#)\s*[\w-]+\s*$/i, '').trim();
    var qs = encodeURIComponent(st);
    if(ct === 'PA'){
      L.push(['Appraiser (search)', 'https://pbcpao.gov/']);
      L.push(['Taxes (search)', 'https://pbctax.publicaccessnow.com/PropertyTax.aspx?s=' + qs]);
    } else if(ct === 'BR'){
      L.push(['Appraiser (search)', 'https://web.bcpa.net/BcpaClient/#/Record-Search']);
      L.push(['Taxes (search)', 'https://broward.county-taxes.com/public/search?search_query=' + qs]);
    } else {
      L.push(['Appraiser (search)', 'https://apps.miamidadepa.gov/propertysearch/#/?address=' + qs]);
      L.push(['Taxes (search)', 'https://miamidade.county-taxes.com/public/search?search_query=' + qs]);
    }
  }
  L.push(['Court docket', ct === 'PA' ? 'https://appsgp.mypalmbeachclerk.com/eCaseView/'
        : ct === 'BR' ? 'https://www.browardclerk.org/Web2/CaseSearchECA/'
        : 'https://www2.miamidadeclerk.gov/ocs/']);
  var nm = String(r.o || '').replace(/[,&]/g, ' ').replace(/\s+/g, ' ').trim();
  if(nm) L.push(['People search', 'https://www.truepeoplesearch.com/results?name='
        + encodeURIComponent(nm) + (r.z ? '&citystatezip=' + encodeURIComponent(r.z) : '')]);
  /* WHITEPAGES. Call Mode shipped with none — the board has three Whitepages links on every row
     and the phone had zero, so standing on a doorstep the reverse-ADDRESS page (the one whose FREE
     tier prints the household's shared landline unmasked, plus residents and relatives by name and
     age) was unreachable. Same two URL shapes the board builds in _wpSlug/_wpAddrUrl/_wpNameUrl,
     derived here from the seed fields the row already carries (r.a, r.o) rather than shipping two
     more long strings per lead. The /property/{id} deep-link is deliberately NOT here: the id is
     per-lead, so it would be exactly the per-row string this band exists to avoid. */
  var wpSlug = function(s){ return String(s || '').replace(/[^A-Za-z0-9 ]/g, ' ').trim().replace(/\s+/g, '-'); };
  var ap = String(r.a || '').split(',');
  /* "123 MAIN ST, FL 33401": the second part is the state and ZIP, not a city (2026-11-29) */
  var wpCity = (ap.length >= 2 && /[A-Za-z]/.test(ap[1].replace(/\b(FL|FLA|FLORIDA)\b|[^A-Za-z]/gi, ''))) ? wpSlug(ap[1]) : '';
  /* WELL-FORMED ONLY (2026-11-29, 3 Find a number rows on the 11-29 twin): a search with no house
     number or no city opens a Whitepages page that matches nothing. Then no address link; the
     address stays on the card and the name search below is the lookup. */
  var wpOk = function(q){ return /^\d/.test(q) && q.split(', ').length >= 3; };
  var wpQ = wpSearchAddr(r), wpQFull = wpSearchFull(r);
  if(wpOk(wpQFull))
    /* REVERSE-ADDRESS SEARCH, not /address/<slug> (2026-11-18, live test). A Whitepages house page
       is /address/<slug>/<City>-FL/<opaque id>; without the id the slug falls back to the city's
       property list. So the link opens the reverse-address search, and tapping it copies the
       search-bar spelling (wpSearchAddr, carried after the #) for one paste. */
    L.push(['Whitepages addr', 'https://www.whitepages.com/reverse-address#' + encodeURIComponent(wpQ)]);
  /* OWNER'S MAILING ADDRESS (2026-11-29). A one-parcel LP row (lp_leads mailTrace) carries the tax-roll
     mailing address of the parcel owner; when it is not the property, it is a second place to look
     the owner up. Florida only: the full spelling carries ", FL". */
  if(r.mw){
    var mqFull = wpSearchFull({a: r.mw}), mq = wpSearchAddr({a: r.mw});
    var mst = (String(r.mw).toUpperCase().match(/\b([A-Z]{2})\s+\d{5}(?:-?\d{4})?\s*$/) || [])[1];
    var mfl = mst === 'FL' || /,\s*(FL|FLORIDA)\b[^,]*$/i.test(String(r.mw));   // a positive Florida match only
    if(wpOk(mqFull) && mfl && mqFull !== wpQFull)
      L.push(["Whitepages owner's mailing addr", 'https://www.whitepages.com/reverse-address#' + encodeURIComponent(mq)]);
  }
  if(nm && wpSlug(nm))
    L.push(['Whitepages', 'https://www.whitepages.com/name/' + wpSlug(nm) + '/' + (wpCity ? wpCity + '-FL' : 'FL')]);
  if(r.a) L.push(['Map', 'https://www.google.com/maps/search/?api=1&query=' + encodeURIComponent(r.a)]);
  /* LIVE CALL COACH (2026-11-04). Deep link into the recorder + live-transcript coach
     (call_coach_server.py, 127.0.0.1:8777) with THIS lead preselected — the coach pre-fills the
     name, street and sale date off the same leads_final row. Laptop only by design: the server
     binds loopback, so on a phone the link simply does not resolve; the coach's mic IS the laptop
     (speakerphone + laptop mic). Plain http on purpose — an <a> navigation to a loopback origin
     is allowed from the https page, and the coach is its own tab, not a fetch.
     EQUITY VERDICT (2026-11-15). The link also carries this row's equity state (eqc.st) and, only
     when the card says it may be quoted, the net. leads_final has no state, so the coach showed
     every lead as Not verified; now it shows the board's verdict and never works out its own. */
  if(r.c) L.push(['Coach', 'http://127.0.0.1:8777/?case=' + encodeURIComponent(r.c)
    + ((r.eqc && r.eqc.st) ? '&eq=' + encodeURIComponent(r.eqc.st)
        + ((r.eqc.q && r.eqc.n != null && isFinite(+r.eqc.n)) ? '&en=' + Math.round(+r.eqc.n) : '') : '')]);
  return L;
}
/* COACH DOCK (2026-11-07, Alex: "have it in the call mode"). On a computer, the Coach link no longer
   opens a second tab: it docks the live coach (call_coach_server.py on THIS machine, 127.0.0.1:8777)
   as a panel on the right of Call Mode, with this lead preselected, so the script, objections and
   transcript sit next to the dial screen. The coach keeps its own consent gate, recorder and save
   path; Call Mode only frames it. On a phone (narrow screen or touch-only) the link is left alone:
   the server is the computer's, so it cannot answer there. Nothing here reads or sends lead data;
   the frame loads only the case number and the equity verdict in its URL. */
var COACH_ORIGIN = 'http://127.0.0.1:8777';
function _coachDockable(){ return window.innerWidth >= 900 && !(window.matchMedia && matchMedia('(pointer:coarse)').matches && !matchMedia('(any-pointer:fine)').matches); }
function coachDock(url){
  var d = document.getElementById('coachdock');
  if(!d){
    var st = document.createElement('style');
    st.textContent = '#coachdock{position:fixed;top:0;right:0;bottom:0;width:min(58vw,1100px);z-index:9000;background:#0b0e11;'
      + 'border-left:2px solid #4aa8ff;box-shadow:-8px 0 24px rgba(0,0,0,.5);display:flex;flex-direction:column}'
      + '#coachdock .cdbar{display:flex;gap:8px;align-items:center;padding:6px 10px;background:#14181d;color:#e6edf3;font:13px/1.4 system-ui,sans-serif}'
      + '#coachdock .cdbar b{flex:1}#coachdock .cdbar button{font:inherit;padding:4px 10px;border-radius:6px;border:1px solid #333;background:#1b2129;color:#e6edf3;cursor:pointer}'
      + '#coachdock .cdhint{padding:4px 10px;color:#8b98a6;font:12px/1.4 system-ui,sans-serif;background:#101418}'
      + '#coachdock iframe{flex:1;border:0;width:100%;background:#0b0e11}'
      + 'body.coachon{margin-right:min(58vw,1100px)}';
    document.head.appendChild(st);
    d = document.createElement('div'); d.id = 'coachdock';
    d.innerHTML = '<div class="cdbar"><b>Live coach</b><button id="cdtab" title="Open in its own tab">Pop out</button>'
      + '<button id="cdclose" title="Hide the coach (stop and save the call in the coach first)">Hide</button></div>'
      + '<div class="cdhint">Blank or "can\'t connect"? Start it on this computer: <code>python call_coach_server.py</code>, then Reload.'
      + ' <button id="cdreload" style="font:inherit;padding:1px 8px">Reload</button></div>'
      + '<iframe id="cdframe" allow="microphone; display-capture; autoplay" referrerpolicy="no-referrer"></iframe>';
    document.body.appendChild(d);
    document.getElementById('cdclose').onclick = function(){ d.style.display = 'none'; document.body.classList.remove('coachon'); };
    document.getElementById('cdtab').onclick = function(){ window.open(d._url || document.getElementById('cdframe').src, '_blank', 'noopener'); };
    document.getElementById('cdreload').onclick = function(){ var f = document.getElementById('cdframe'); f.src = d._url || f.src; };
  }
  var f = document.getElementById('cdframe');
  /* Same lead already docked: just show it. Switching leads reloads the coach, which ends a call that
     is recording without its stop-and-save, so ask first. */
  /* SWITCHING LEADS (2026-11-17, Alex: "switch out prospect to the other and it'll have all the
     information of the prospect there ready to go"). The coach is no longer reloaded and nothing is
     asked: it is told which lead is up, saves the call it has on screen by itself and loads the new
     lead in its place, with the microphone still on. d._url is the lead it was last given. */
  var cur = d._url || f.getAttribute('src');
  if(cur !== url){
    if(!cur) f.src = url;
    else { try{ f.contentWindow.postMessage({src:'bsg-callmode', v:1, type:'lead', 'case':(new URL(url)).searchParams.get('case'), qs:url.split('?')[1] || ''}, COACH_ORIGIN); }catch(x){ f.src = url; } }
    d._url = url;
  }
  d.style.display = 'flex'; document.body.classList.add('coachon');
}
/* COACH HANDOFF (2026-11-16, Alex: "we have to have a follow through system for when we put an
   appointment"). Everything after an appointment already lives here: the Appointment stage, the
   calendar link, the confirm / reminder / missed texts, the callback date. The coach was not wired to
   any of it, so a time booked on a coached call had to be remembered and typed in again. The docked
   coach now posts its outcome and the day and time it heard; this keeps it for that lead only, shows
   it on the outcome screen, and logOutcome / afterCall use it. Nothing is logged without his tap.
   coachDonePick is the whole trust boundary: our coach's origin, a known outcome, plain short text. */
var COACH_OC = {appointment:'appt', callback:'callback', talked:'talked', not_interested:'notint', voicemail:'voicemail', bad_number:'badnum'};
var _coachDone = null;
function coachDonePick(d, origin, nowMs){
  if(origin !== COACH_ORIGIN || !d || d.src !== 'bsg-coach') return null;
  /* 11-18: the coach now sends our own code (d.code, one of OUTCOMES); COACH_OC reads an older coach's
     names. Either way it only lights a button: logging stays his tap, through every check. */
  var k = '';
  for(var j = 0; j < OUTCOMES.length; j++) if(OUTCOMES[j].k === d.code) k = d.code;
  var _old = String(d.outcome||'');
  k = k || (Object.prototype.hasOwnProperty.call(COACH_OC, _old) ? COACH_OC[_old] : '');
  var c = String(d['case']||'');
  if(!k || !c || c.length > 40 || /[<>"'&]/.test(c)) return null;
  var iso = /^\d{4}-\d{2}-\d{2}$/.test(String(d.iso||'')) ? String(d.iso) : '';
  var hm = /^([01]\d|2[0-3]):[0-5]\d$/.test(String(d.hm||'')) ? String(d.hm) : '';
  var when = String(d.when||'').replace(/[^A-Za-z0-9 :]/g, '').slice(0, 60).trim();
  /* The wrap-up note is free text he read and edited in the coach; it goes into n.note, which is free
     text too. Markup characters are dropped, never escaped twice. */
  var plain = function(v, n){ return String(v||'').replace(/[<>&"`\\]/g, '').replace(/\s+/g, ' ').trim().slice(0, n); };
  var want = String(d.want||''); want = (want==='keep'||want==='sell'||want==='undecided') ? want : '';
  return {c:c, k:k, when:when, iso:iso, hm:hm, note:plain(d.note, 320), want:want, objection:plain(d.objection, 80), at:nowMs};
}
/* The handoff for THIS lead, while it is still the call just made (30 minutes). */
function coachDoneFor(r){
  var d = _coachDone;
  return (d && r && d.c === r.c && Date.now() - d.at < 30*60*1000) ? d : null;
}
function coachDoneLabel(d){
  var t = '';
  for(var i=0;i<OUTCOMES.length;i++) if(OUTCOMES[i].k === d.k) t = OUTCOMES[i].t;
  return t + (d.when ? ' \u00b7 ' + d.when : '');
}
window.addEventListener('message', function(e){
  var d = coachDonePick(e.data, e.origin, Date.now());
  if(!d) return;
  _coachDone = d;
  try{ if(SCREEN === 'outcome' && cur && cur.c === d.c){ screenOutcome();
    /* Pre-selected, never submitted: bring the lit outcome into view so the one confirming tap is right there. */
    var _cb = document.getElementById('coachdone'); if(_cb && _cb.scrollIntoView) _cb.scrollIntoView({block:'nearest'}); } }catch(x){}
});
document.addEventListener('click', function(e){
  var a = e.target && e.target.closest ? e.target.closest('a[href^="' + COACH_ORIGIN + '/"]') : null;
  if(!a || !_coachDockable() || e.ctrlKey || e.metaKey || e.shiftKey) return;
  e.preventDefault(); coachDock(a.getAttribute('href'));
}, true);
/* What to type into Whitepages' own Reverse Address box: our street in Whitepages' spelling, ordinal
   and suffix included, no unit ("920 N 70 TER" -> "920 N 70th Ter"). Our county spelling often
   matches nothing; Whitepages' own spelling brings up the drop-down and the right house (and unit)
   is picked from it (Alex, 10-22). Same rule as wp_web._search_stem / fileLinks' wpStreet. */
function _wpStem(street){
  var SUF = {st:1, ave:1, ct:1, ter:1, dr:1, rd:1, ln:1, pl:1, blvd:1, way:1, cir:1, pkwy:1, hwy:1, trl:1,
             street:1, avenue:1, court:1, terrace:1, drive:1, road:1, lane:1, place:1, circle:1};
  var ROUTE = {road:1, rd:1, highway:1, hwy:1, sr:1, us:1, route:1, rte:1, cr:1};
  var DIR = {n:1, s:1, e:1, w:1, ne:1, nw:1, se:1, sw:1};
  var ord = function(n){ n = parseInt(n, 10); var m = n % 100, d = n % 10;
    return n + ((m >= 10 && m <= 20) ? 'th' : (d === 1 ? 'st' : d === 2 ? 'nd' : d === 3 ? 'rd' : 'th')); };
  var s = String(street || ''), unit = false;
  var um = s.match(/(?:\b(?:apt|unit|ste|suite)\b\.?|#)\s*#?\s*([0-9A-Za-z\-]+)/i);
  if(um){ unit = true; s = s.replace(um[0], ' '); }
  var t = s.replace(/[^A-Za-z0-9 ]/g, ' ').trim().split(/\s+/).filter(Boolean);
  if(!unit && t.length >= 3 && /^\d+$/.test(t[t.length-1]) && SUF[t[t.length-2].toLowerCase()]
     && !ROUTE[t[t.length-2].toLowerCase()]) t.pop();
  return t.map(function(w, i){
    var lo = w.toLowerCase();
    if(i > 0 && /^\d+$/.test(w)) return ROUTE[t[i-1].toLowerCase()] ? w : ord(w);
    if(DIR[lo] || lo === 'us' || lo === 'sr' || lo === 'cr') return w.toUpperCase();
    return w.charAt(0).toUpperCase() + w.slice(1).toLowerCase();
  }).join(' ');
}
function fileBand(r){
  var L = fileLinks(r);
  if(!L.length) return '';
  var stem = _wpStem(String(r.a || '').split(',')[0]);
  return '<div class="band"><div class="bl">HIS FILE</div><div class="flinks">'
    + L.map(function(x){
        return '<a href="' + esc(x[1]) + '" target="_blank" rel="noopener">' + esc(x[0]) + '</a>';
      }).join('')
    + (stem ? '<a href="#" class="wpcopy" data-q="' + esc(stem) + '" title="Copies &quot;' + esc(stem)
        + '&quot; for the Whitepages Reverse Address box: paste, then pick the house from the drop-down">'
        + '&#128203; Copy for Whitepages search</a>' : '')
    + '</div>'
    + briefButtons(r)
    + '<div class="fcase">case ' + esc(r.c || '') + (r.fo ? ' &middot; folio ' + esc(r.fo) : '')
    + '</div></div>';
}
/* ===== BRIEF JESSE — one tap mid-call ============================================================
   The live-call flow: owner on the line, Jesse joining, and he fires his standard questions —
   plaintiff? bank or HOA? what's owed? sale when? listed? — while Alejandro scrambles. Every answer
   is ALREADY on the row; this assembles them IN JESSE'S ORDER and hands them off. mailto: keeps a
   human on the send button (a page can't verify delivery, so it must not pretend to send).
   Recipient is HARDCODED — this can never mail an owner. */
var JESSE = '';   /* the advisor's address is not on this page: sealed (p.s.advisor), set by _applySealedSender */
function advisorBrief(r){
  var L = [];
  var money = function(v){ v = +v || 0;
    return v >= 1e6 ? '$' + (v/1e6).toFixed(2) + 'M' : '$' + Math.round(v).toLocaleString(); };
  var fl = String(r.f || '');
  L.push('LIVE CALL BRIEF — ' + (r.a || 'address unknown'));
  L.push('Owner: ' + (r.o || 'unknown')
    + (r.hs ? ' — lives there (homestead)' : (r.ab ? ' — ABSENTEE (mails elsewhere)' : ''))
    + (fl.indexOf('C') >= 0 ? ' [company/trust]' : ''));
  var hasSale = (r.d != null && r.d < 9000);
  L.push('Sale: ' + (!hasSale
      ? ((r.x || 'n/a') + ' filed — NO auction date yet (months of runway)')
      : (r.d < 0 ? (r.x + ' — PASSED ' + (-r.d) + 'd ago (surplus talk only)')
                 : (r.x + ' — in ' + r.d + ' day' + (r.d === 1 ? '' : 's'))))
    + (r.sv ? ' | survived ' + r.sv + ' prior sale date' + (r.sv === 1 ? '' : 's') + ' (staller)' : ''));
  /* ja = TOTAL interest accrued (FS 55.03), not per-day — and a payoff already CONTAINS it, so
     it only prints beside a bare judgment (first draft said "+$X/day": a 384%/yr absurdity). */
  var owed = (r.py || r.jg);
  L.push('Money: value ' + (r.v ? money(r.v) + ' (county)' : 'UNKNOWN')
    + ' | owed ' + (owed ? money(owed)
                            + (r.py ? ' payoff (incl. interest' + (r.jd ? ', as of ' + r.jd : '') + ')'
                                    : ' judgment' + (r.jd ? ' (' + r.jd + ')' : '')
                                      + (r.ja ? ' + ' + money(r.ja) + ' interest accrued' : ''))
                  : (fl.indexOf('J') >= 0 ? 'NOT POSTED yet' : 'unknown')));
  if(r.v && owed){
    var eq = r.v - owed;
    L.push('  -> equity ~' + money(Math.abs(eq)) + (eq < 0 ? ' UNDERWATER' : '')
      + (fl.indexOf('E') >= 0 ? ' (gross upper bound — liens unverified)' : ''));
  }
  L.push('Foreclosing: ' + (r.pl || 'plaintiff not on file') + (r.ft ? ' [' + r.ft + ']' : ''));
  if(fl.indexOf('H') >= 0) L.push('HOA co-defendant: YES — check for a second case');
  if(fl.indexOf('S') >= 0) L.push('SECOND CASE EXISTS on this person — pull it before advising');
  if(fl.indexOf('M') >= 0) L.push('A FIRST MORTGAGE SURVIVES this sale');
  if(r.ss) L.push('Surviving senior lien: ' + money(r.ss));
  if(fl.indexOf('T') >= 0) L.push('Tax certificate sold — second clock running');
  if(r.txd) L.push('Back taxes due: ' + money(r.txd));
  L.push(r.zs ? ('Listing: ' + r.zs + (r.zap ? ' — agent ' + (r.zag || '') + ' ' + fmt(r.zap) : (r.zag ? ' — agent ' + r.zag : '')))
              : 'Listing: not listed');
  if(fl.indexOf('D') >= 0) L.push('Condo — estoppel letter needed');
  L.push('Case ' + (r.c || '?') + (r.ct ? ' (' + (r.ct === 'BR' ? 'BROWARD' : r.ct === 'PA' ? 'PALM BEACH' : 'MIAMI-DADE') + ')' : '')
    + (r.fo ? ' | folio ' + r.fo : ''));
  fileLinks(r).forEach(function(x){ if(x[0] !== 'Map' && x[0] !== 'People search') L.push(x[0] + ': ' + x[1]); });
  if(r.p && r.p.length) L.push('Phones: ' + r.p.map(fmt).join(' | '));
  return L.join('\n').slice(0, 1500);
}
function briefButtons(r){
  return '<div class="flinks" style="margin-top:10px">'
    + '<a href="#" class="briefjesse" style="background:#3d2c08;border-color:#A8720C;color:#F6E9C8;font-weight:800">&#9889; Brief Jesse</a>'
    + '<a href="#" class="briefcopy">&#128203; Copy brief</a>'
    /* 2026-11-11: the prospect record (every dial, letter, knock, route and note, plus the next action)
       and the same record as a prompt for Claude or another AI to challenge the plan. */
    + '<a href="#" class="precord" data-c="' + esc(r.c) + '">&#128221; Record</a>'
    + '<a href="#" class="praicopy" data-c="' + esc(r.c) + '">Copy for AI</a></div>';
}
function wireBrief(root, r){
  Array.prototype.forEach.call(root.querySelectorAll('.wpcopy'), function(b){
    b.onclick = function(ev){
      if(ev) ev.preventDefault();
      var q = b.getAttribute('data-q') || '', done = function(){ toast('Copied "' + q + '": paste it in Whitepages, pick the house from the list'); };
      try{
        if(navigator.clipboard && navigator.clipboard.writeText){ navigator.clipboard.writeText(q).then(done, function(){ prompt('Copy this:', q); }); }
        else prompt('Copy this:', q);
      }catch(e){ prompt('Copy this:', q); }
      return false;
    };
  });
  var mark = function(){
    var n = notes[r.c] = notes[r.c] || {status:'',note:''};
    n.doclog = n.doclog || [];
    n.doclog.push({ts: nowTS(), tsu: Date.now(), key: 'advisor-brief', src: 'call-mode'});
    touched = true; saveNotes(); queueSync();
  };
  Array.prototype.forEach.call(root.querySelectorAll('.briefjesse'), function(b){
    b.onclick = function(ev){
      ev.preventDefault();
      var body = advisorBrief(r);
      if(!JESSE) toast('Advisor address not set on this build - pick the recipient');
      var url = 'mailto:' + (JESSE || '') + '?subject=' + encodeURIComponent((r.a || r.c || 'lead') + ' — live call brief')
              + '&body=' + encodeURIComponent(body);
      var a = document.createElement('a');
      a.href = url; a.style.display = 'none';
      document.body.appendChild(a); a.click(); document.body.removeChild(a);
      mark(); toast('Gmail opened — hit Send and keep talking');
    };
  });
  Array.prototype.forEach.call(root.querySelectorAll('.precord'), function(b){
    b.onclick = function(ev){ ev.preventDefault(); screenRecord(r.c, 'lead'); };
  });
  Array.prototype.forEach.call(root.querySelectorAll('.praicopy'), function(b){
    b.onclick = function(ev){ ev.preventDefault(); _copyOut(prospectPrompt(r.c), 'Copied: paste it into Claude or another AI'); };
  });
  Array.prototype.forEach.call(root.querySelectorAll('.briefcopy'), function(b){
    b.onclick = function(ev){
      ev.preventDefault();
      var body = advisorBrief(r);
      var done = function(){ mark(); toast('Brief copied — paste to Jose'); };
      if(navigator.clipboard && navigator.clipboard.writeText){
        navigator.clipboard.writeText(body).then(done, function(){ prompt('Copy this:', body); done(); });
      } else { prompt('Copy this:', body); done(); }
    };
  });
}
/* BALLOON CARD — the same four bands as a homeowner card, different facts: the clock is the note's
   est. maturity, the money is the loan + LTV verdict, "who is foreclosing" becomes THE NOTE. Kept in
   its own builder so the homeowner branches in screenLead stay untouched. */
function _balCard(r){
  var B = r.bal||{};
  var mny_ = function(n){ return (n==null||n==='') ? '<span class="nc">not known</span>' : ('$'+Math.round(+n).toLocaleString()); };
  var dd = (B.days==null) ? null : +B.days;
  var when = ((dd==null) ? 'note maturity not estimated'
           : (dd<0 ? ('note PAST its 24-month wall by '+(-dd)+' days') : (dd===0 ? 'note matures TODAY' : ('note matures in '+dd+' days'))))
           + (B.maturity ? (' &middot; est. '+esc(B.maturity)) : '');
  var who = '<div class="addr">'+esc(r.a||'(property address not resolved)')+'</div>'
          + '<div class="own">'+esc(r.on||'(no officer on file — ask for whoever handles the financing)')
          + (r.o ? (' <span class="mut">&middot; '+esc(r.o)+'</span>') : '')+'</div>'
          + '<div class="chips"><span class="chip">investor &middot; LLC borrower</span>'
          + (B.fits ? ('<span class="chip ok">FITS &middot; '+esc(B.verdict||'DSCR')+'</span>') : (B.verdict ? ('<span class="chip">'+esc(B.verdict)+'</span>') : ''))
          + '</div>';
  var clock = '<div class="when">'+when+'</div><div class="chips">'
            + (B.age_mo!=null ? ('<span class="chip">'+B.age_mo+' months since origin'+(B.origin?(' &middot; '+esc(B.origin)):'')+'</span>') : '')
            + '<span class="chip">24-mo balloon is a PROXY &mdash; ask the real maturity</span>'
            + ((dd!=null && dd<=30) ? '<span class="chip hot">extend-or-refi decision is NOW</span>' : '')
            + '</div>';
  var gap = B.amt ? Math.round((+B.amt)*(0.12-0.07)/12/50)*50 : 0;
  var mny = '<div class="grid">'
    + kv('Recorded note', mny_(B.amt))
    + kv('Lender', B.lender ? esc(B.lender) : '<span class="nc">unknown</span>', 1)
    + kv('Property value', mny_(r.v))
    + kv('LTV', B.ltv ? (Math.round(B.ltv)+'%') : '<span class="nc">not priced</span>')
    + kv('12% vs 7%, per month', gap ? ('~$'+gap.toLocaleString()) : '<span class="nc">n/a</span>')
    + '</div>'
    + (B.why ? ('<div class="chips"><span class="chip">'+esc(B.why)+'</span></div>') : '');
  var whoFc = '<div class="grid">'
    + kv('Program', 'DSCR 6&ndash;8% &middot; 70&ndash;80 LTV &middot; ~2 wk close', 1)
    + kv('Or', 'Hard equity 60&ndash;70 LTV &middot; 5&ndash;10 business days', 1)
    + '</div>';
  return {when:when, who:who, clock:clock, mny:mny, whoFc:whoFc};
}
/* BANKRUPTCY NOT CHECKED (2026-10-13). A row with r.bq is on the list only because the attorney approved
   contacting unchecked Broward / Palm Beach homeowners. His condition is the first question, on every card. */
function _bqBar(){
  return '<div class="warnbar">&#9888; <b>Bankruptcy not checked.</b> Ask first: &ldquo;Have you filed for bankruptcy?&rdquo; '
    + 'If yes: end the call, say nothing else, and tap <b>Do Not Contact</b>.</div>';
}
/* EXISTING CLIENT (clients.py, 2026-11-06). Not a do-not-contact and not a lead: Alejandro talks to
   this person directly, so neither seat dials, texts, mails, knocks or searches them from here. */
function clientBar(){
  return '<div class="warnbar" style="border-color:var(--gold)">&#11088; <b>CLIENT</b> &mdash; this is an existing client. '
    + 'Alejandro handles them directly. Do not work them as a lead: no cold call, text, letter, door or Whitepages search.</div>';
}
/* THE COACH FOLLOWS THE CARD (2026-11-17, Alex: "it will show up because it's connected and wired to
   everything like the call mode"). With the coach docked and showing, opening a lead tells the coach
   that this is the prospect now. The coach ignores it while a conversation is going (speech in the
   last 20 seconds), so reading another card mid-call never cuts the call in two. */
function coachFollow(r){
  var d = document.getElementById('coachdock');
  if(!d || d.style.display === 'none' || !d._url || !r || !r.c) return;
  var L = fileLinks(r), url = null;
  for(var i = 0; i < L.length; i++) if(L[i][0] === 'Coach') url = L[i][1];
  if(!url || url === d._url) return;
  var f = document.getElementById('cdframe');
  try{ f.contentWindow.postMessage({src:'bsg-callmode', v:1, type:'lead', auto:true, 'case':r.c, qs:url.split('?')[1] || ''}, COACH_ORIGIN); d._url = url; }catch(x){}
}
function screenLead(){
  try{ coachFollow(cur); }catch(x){}
  SCREEN='lead';
  document.getElementById('sheet').classList.remove('hid');   // the script belongs to the call screen
  _autoNextPh(cur);
  var r=cur, d=r.p[phIdx], rk=r.r[phIdx]||'', _wpDialName=wpContactName(r,phIdx);
  /* DIAL-TIME GATES (2026-09-25). Every path that paints a lead ends here, so this is where "may
     we contact this person at all" is asked one last time -- pool() is built once per render and a
     sync can land a hard no between the build and the tap. */
  var _hs = hardSuppressed(r);
  if(_hs){
    $('app').innerHTML = head()
      + '<div class="card"><div class="warnbar">&#9940; DO NOT CONTACT &mdash; ' + esc(_hs) + '. This person is not to be called or texted.'
      + '</div><div class="addr">' + esc(propertyLabel(r)) + '</div><div class="own">' + esc(ownerLabel(r)) + '</div>'
      + '<button class="big" id="skip" style="background:#2a3f6b;margin-top:12px">Next lead</button></div>';
    $('skip').onclick = function(){ advance(r.c); };
    return;
  }
  /* Teammate already called this lead and the operator has not chosen to stay: take over the
     paint entirely. Covers every arrival path — queue advance on a stale pool, the lookup jump,
     the back path from a text panel — because they all end here. */
  if(!r._rcStay && _teammateCall(r)){ setTimeout(teamRecheck, 0); }
  var when = r.lp ? ('lis pendens filed '+esc(r.x||''))
                  : ((r.d===0?'auction TODAY':(r.d===1?'auction TOMORROW':'auction in '+r.d+' days'))+(r.x?' &middot; '+esc(r.x):''));

  var who = '<div class="addr">'+esc(propertyLabel(r))+'</div>'
          + '<div class="own">'+esc(ownerLabel(r))+'</div>';
  if(!r.a && r.ag) who += '<div class="warnbar">Verify this candidate against the case record before quoting it.'
    + (r.aw ? ' ' + esc(r.aw) : '') + '</div>';
  var wc='';
  if(r.ab) wc += '<span class="chip">absentee &middot; call, do not knock</span>';
  if(r.hs) wc += '<span class="chip ok">homestead &middot; they live there</span>';
  if(has(r,'C')) wc += '<span class="chip">company owner &middot; ask for the manager</span>';
  if(has(r,'W')) wc += '<span class="chip">elder signal</span>';
  if(wc) who += '<div class="chips">'+wc+'</div>';
  who += _wkChips(r);
  if(r.po) who += '<div class="warnbar">Roll owner is now <b>'+esc(r.po)+'</b> &mdash; do NOT open with the name above. Ask who you are speaking with.</div>';
  if(r.wo && r.wo.length) who += '<div class="warnbar">Whitepages lists a different owner: <b>'+esc(r.wo.join(' / '))+'</b>. Our county / court record says <b>'+esc(r.on||r.o||'the name above')+'</b>. Verify who owns it: ask for the owner of the house, not a name.</div>';
  /* BANKRUPTCY NOT CHECKED (2026-10-13). This lead is on the list only because the attorney approved
     contacting unchecked Broward / Palm Beach homeowners. His condition is the first question. */
  if(r.bq) who += _bqBar();
  /* DIALED TODAY, NO OUTCOME. The one hole cooldown suppression cannot cover: a dial with no logged
     outcome starts no cooldown, so the lead resurfaces everywhere — which is exactly "why am I
     calling the same people". Say it on the card instead of letting it happen silently. */
  /* CLOSED CASE, NO SALE DATE (2026-12-08 call: "your property is in preforeclosure" to an owner whose
     case the clerk shows RECLOSED; she said it isn't, and hung up). lc stays dialable on purpose (closed
     without a dismissal can mean judgment), but the opener must not assert a live foreclosure. */
  if(r.lc && (r.xf || !String(r.x || '').trim() || r.lp))
    who += '<div class="warnbar">The court shows this case <b>CLOSED</b>' + (r.cs ? ' (' + esc(r.cs) + ')' : '')
      + ' and there is no sale date. It may already be resolved. Do not say it is in foreclosure. Ask: '
      + '&ldquo;I saw a foreclosure case filed on the property. Did that get taken care of?&rdquo;</div>';
  var _n0 = notes[r.c]||{};
  var _dT = (_n0.dials||[]).filter(function(x){ return x.d===today(); }).length;
  var _oT = (_n0.touches||[]).some(function(t){ return t.d===today() && t.ch==='call'; });
  if(_dT && !_oT) who += '<div class="warnbar">You DIALED this lead today ('+_dT+'x) but no outcome '
    + 'was logged &mdash; log one or this lead keeps coming back in every lane.</div>';

  var clock = '<div class="when">'+when+'</div><div class="chips">';
  /* THE SAME CASE IS ON THE CALENDAR TWICE, and the copy we dropped sells SOONER than the one on
     this card. call_rows keeps the fullest row (the newer posting is usually un-enriched: no
     address, no folio) and stamps the earlier date here rather than discarding it. FIRST chip,
     red, because "your sale is 39 days out" when it is really 17 is the one thing said on these
     calls that a homeowner cannot recover from. Verify against the clerk before quoting a date. */
  if(r.dupd) clock += '<span class="chip bad">ALSO CALENDARED ' + esc(r.dupd)
    + ' &mdash; SOONER than above. Verify the sale date before you quote it.</span>';
  if(r.sv!=null && r.sv>=2) clock += '<span class="chip bad">STALLER &middot; dodged '+r.sv+' sales</span>';
  /* STUCK LISTING (Jesse): on Zillow 90+ days. The owner already wants out and the agent is out of ideas. */
  if(r.zk) clock += '<span class="chip hot" title="Listed on Zillow for '+r.zk+' days'+(r.zc?' and the ask has come down '+r.zc+'%':'')+'. Jesse: a listing over 90 days is a bigger dip forming.">STUCK LISTING &middot; '+r.zk+' days'+(r.zc?' &middot; ask cut '+r.zc+'%':'')+'</span>';
  /* OLD CASE (Jesse): a 2019-2023 filing is a serial-staller risk, called after every fresh one */
  if(r.cy) clock += '<span class="chip bad" title="Filed '+r.cy+'. Jesse: 2019-2023 filings are serial stallers, 3 or 4 bankruptcies deep. Called after the fresh ones.">OLD CASE &middot; filed '+r.cy+'</span>';
  else if(r.sv===0)         clock += '<span class="chip ok">FRESH &middot; first sale</span>';
  /* Sales SCHEDULED, the counterpart to sales survived. `sc` shipped on every lead and nothing read
     it. Only shown when it exceeds `sv`, because then it means a sale is on the calendar that has
     not happened yet — which is the difference between "they have dodged three" and "they have
     dodged three and a fourth is booked". Equal values would just restate the chip above. */
  if(r.sc!=null && r.sv!=null && r.sc>r.sv)
                     clock += '<span class="chip">'+r.sc+' sales scheduled, '+(r.sc-r.sv)+' still ahead</span>';
  if(r.sw==='bank')  clock += '<span class="chip">bank keeps postponing</span>';
  if(r.sw==='owner') clock += '<span class="chip">owner fights</span>';
  if(r.bk)           clock += '<span class="chip bad">'+r.bk+' bankruptcy filing'+(r.bk>1?'s':'')+'</span>';
  if(r.sl)           clock += '<span class="chip hot">stay LIFTED '+esc(r.sl)+'</span>';
  if(r.cs)           clock += '<span class="chip">case '+esc(r.cs)+(_closedWithSale(r, r.cs) ? ' &middot; normal: judgment entered, sale still set' : '')+'</span>';
  if(r.sr){ var _sm=function(i){var m=String(i||'').match(/^\d{4}-(\d{2})-(\d{2})$/);return m?m[1]+'/'+m[2]:'';};
    var _sl={held:'SOLD '+_sm(r.sr.d), cancelled:'sale CANCELLED '+_sm(r.sr.d), reset:'sale MOVED to '+_sm(r.sr.nd)+(r.sr.was?' (was '+_sm(r.sr.was)+')':''),
             vacated:'sale SET ASIDE', redeemed:'REDEEMED after sale', at_risk:'sale AT RISK', unknown:'result not on docket yet', unread:'result UNREAD, sale passed'}[r.sr.st]||'';
    if(_sl && r.sr.st!=='unread' && typeof r.sr.stale==='number') _sl += ' (read '+r.sr.stale+'d ago)';
    if(_sl) clock += '<span class="chip '+((r.sr.st==='cancelled'||r.sr.st==='reset')?'hot':(r.sr.st==='held'?'bad':''))+'" title="'+esc((r.sr.why||'')+((r.sr.ev&&r.sr.ev.length)?' | docket: '+r.sr.ev.map(function(e){return _sm(e.d)+' '+e.x;}).join(' | '):''))+'">'+esc(_sl)+'</span>';
    if(r.sr.bkb && r.sr.st==='held') clock += '<span class="chip bad">BK filed '+esc(_sm(r.sr.bkb))+', sale may not stand</span>';
    if(r.sr.amj) clock += '<span class="chip">amended judgment '+esc(_sm(r.sr.amj))+(r.sr.ama?' $'+Math.round(r.sr.ama).toLocaleString():'')+'</span>'; }
  clock += '</div>';

  var mny = eqCardHtml(r) + '<div class="grid">'
    + kv('They owe (with interest)', (r.jf && r.py!=null ? 'at least ' : '') + money(r.py))
    + kv('Property value', money(r.v))
    + kv('Equity', r.e==null ? '<span class="nc">not known</span>' : (Math.round(r.e)+'%'+(has(r,'E')?' <span class="nc">gross</span>':'')
         // Say which kind of number this is, on the surface where it gets spoken out loud. A
         // traced chain is the difference between "you have equity" and "you might".
         // `el`: the equity above already has a recorded lien off it, which "They owe" does not
         // include. Without this, owe + value on the card do not add up to the percent.
         + (r.el ? ' <span class="nc">after a $'+Math.round(r.el).toLocaleString()+' recorded lien, indicative</span>' : '')
         + (eqFact(r) ? ' <span class="ok">VERIFIED</span>' : ' <span class="nc">Equity not verified -- do not quote a number</span>')))
    + kv('Surviving 1st', r.ss==null ? '<span class="nc">not checked</span>' : (r.ss===0?'none':money(r.ss)), 1)
    + '</div>';
  var mc='';
  // jf = no judgment entry on the docket; interest runs from the notice of sale, a MINIMUM
  if(r.py!=null && r.ja) mc += '<span class="chip">includes '+(r.jf?'at least ':'')+'$'+Math.round(r.ja).toLocaleString()+' interest'+(r.jd?(' since '+esc(r.jd)):(r.jf?(' since the notice of sale '+esc(r.jf)):''))+'</span>';
  if(r.py==null && r.jg!=null) mc += '<span class="chip">judgment as entered $'+Math.round(r.jg).toLocaleString()+'</span>';
  if(has(r,'J')) mc += '<span class="chip bad">judgment not posted</span>';
  if(has(r,'M')) mc += '<span class="chip bad">a 1st mortgage SURVIVES this sale</span>';
  if(r.txd)      mc += '<span class="chip bad">back taxes $'+Math.round(r.txd).toLocaleString()+'</span>';
  /* The ESTIMATE, only when the real delinquent balance is unknown — which is 98% of leads, where
     the taxes line was simply blank. `et` was serialized on every lead and read by nothing.
     Labelled "est. annual" and never "owed": it is a millage estimate of the yearly bill, not a
     delinquent balance, and presenting it as debt would be the same lie money() exists to prevent. */
  else if(r.et)  mc += '<span class="chip">est. annual tax $'+Math.round(r.et).toLocaleString()
                     + (has(r,'e')?' (estimate)':'')+'</span>';
  if(has(r,'T')) mc += '<span class="chip bad">tax certificate sold</span>';
  if(r.arv)      mc += '<span class="chip">ARV $'+Math.round(r.arv).toLocaleString()+(r.an?(' &middot; '+r.an+' comps'):'')+'</span>';
  /* orconf is the CONFIDENCE of the lien-chain SEARCH, not a statement about liens. Rendering it raw
     printed "lien chain: none" — which mid-call reads as "there are no liens", the opposite of what
     it means ("the chain was never resolved"), on the screen he uses to decide what to tell someone
     about their equity. 'bd' rendered as "lien chain: bd", pure jargon. Same rule as money(): a
     not-checked state must announce itself, never pose as a clean result. */
  var _OCONF = {ok:  ['',    'lien chain verified'],
                low: ['bad', 'lien chain LOW confidence &mdash; common name, may include a stranger'],
                bd:  ['',    'lien chain from property data, not the records'],
                none:['bad', 'lien chain NOT RESOLVED &mdash; do not treat it as clear']};
  var _oc = r.oc ? (_OCONF[r.oc] || ['', 'lien chain: '+esc(r.oc)]) : null;
  if(_oc)        mc += '<span class="chip '+_oc[0]+'">'+_oc[1]+'</span>';
  if(mc) mny += '<div class="chips">'+mc+'</div>';

  var whoFc = '<div class="grid">'
    + kv('Plaintiff', r.pl ? esc(r.pl) : '<span class="nc">not resolved</span>', 1)
    + kv('Type', r.ft ? esc(r.ft) : '<span class="nc">unknown</span>', 1)
    + (r.dk ? kv('Court status', '<b>' + esc(r.dk.s || '?') + '</b>'
        + (_closedWithSale(r, r.dk.s) ? ' <span class="nc">(normal before a sale: Florida closes the case at final judgment)</span>' : '')
        + (r.dk.t ? ' &middot; ' + esc(r.dk.t) : '')
        + (r.dk.f ? ' &middot; filed ' + esc(r.dk.f) : ''), 1) : '')
    /* Jesse's first question on a 3-day lead: does the owner have a lawyer? The docket parties say. */
    + (r.dk ? kv('Owner’s attorney', r.dk.a ? '<b>'+esc(r.dk.a)+'</b>' : '<span class="nc">none of record</span>', 1) : '')
    + '</div>';
  /* LIVE DOCKET on the handset (gen_dockets.py -> row.dk). The clerk's site cannot be deep-linked
     to a case from a URL, so the filings RIDE WITH THE ROW instead of being a link the caller has
     to go retype a case number into mid-dial. Newest first: the last thing that happened is what
     decides the call — a stay motion, a certificate of title, a dismissal. Collapsed by default so
     it never pushes the dial buttons off the first screen. */
  if(r.dk && (r.dk.e || []).length){
    var _de = r.dk.e.slice().reverse();
    whoFc += '<details style="margin-top:6px"><summary style="cursor:pointer;font-size:12px;opacity:.85">'
      + 'Docket &mdash; newest ' + _de.length + ' of ' + esc(String(r.dk.n || _de.length)) + ' filings</summary>'
      + '<div style="margin-top:4px;max-height:220px;overflow:auto">'
      + _de.map(function(e){
          return '<div style="font-size:11px;padding:3px 0;border-top:1px solid rgba(255,255,255,.08)">'
               + '<b>' + esc(e.d || '') + '</b> ' + esc(e.x || '') + '</div>';
        }).join('')
      + '</div></details>';
  }
  var fc='';
  if(has(r,'S')) fc += '<span class="chip bad">SECOND CASE on this property</span>';
  if(has(r,'H')) fc += '<span class="chip">open HOA lien</span>';
  if(has(r,'X')) fc += '<span class="chip">code enforcement</span>';
  if(has(r,'I')) fc += '<span class="chip">individual plaintiff</span>';
  if(has(r,'D')) fc += '<span class="chip">condo &middot; estoppel</span>';
  if(fc) whoFc += '<div class="chips">'+fc+'</div>';

  /* MISCALCULATED DEAL banner (8/17 masterclass): actively listed with the sale weeks out — the
     agent is burning the client's clock protecting a fantasy price. This call may be a GATEKEEPER
     call: drill card 12 (same property pays the agent twice). Agent's number dials from here. */
  var mlBan = '';
  if(r.ml){
    mlBan = '<div style="margin:8px 0;padding:9px 12px;border-radius:8px;background:#3d2c08;border:1px solid #A8720C;color:#F6E9C8;font:700 12.5px/1.5 -apple-system,Segoe UI,Arial">'
      + '🏷 LISTED with the sale '+(r.d!=null?r.d+'d':'weeks')+' out — MISCALCULATED DEAL. '
      + 'Gatekeeper play: <b>card 12</b> — full commission on the buy + the re-listing. Same property pays the agent twice.'
      + (r.zag ? '<br>Agent: <b>'+esc(r.zag)+'</b>' : '')
      + (r.zap ? ' &middot; <a style="color:#F4E5A7;font-weight:800" href="'+dialHref(String(r.zap).replace(/^1/,''))+'"'+dialTarget()+'>&#128222; call the agent</a>' : '')
      + '</div>';
  }

  var prop = (r.dd||r.bd||r.sf||r.zs) ? ('<div class="hist">'+(r.dd?esc(r.dd):'')
      + (r.bd?(' &middot; '+r.bd+'bd'):'') + (r.ba?('/'+r.ba+'ba'):'')
      + (r.sf?(' &middot; '+Number(r.sf).toLocaleString()+' sqft'):'')
      + (r.zs?(' &middot; listed '+esc(r.zs)):'')+'</div>') : '';

  var fl = flClock();
  var ftsaBar = fl.ok ? '' :
    '<div class="warnbar">FL FTSA &mdash; solicitation calling hours are 8:00 AM to 8:00 PM Eastern. '
    + 'It is ' + esc(fl.txt) + ' there. Dialing anyway is your call; a callback they asked for is different from a cold dial.</div>';

  /* Balloon rows swap the four bands' CONTENT (see _balCard); layout, dial link, file band and the
     outcome flow are shared. Done last so nothing above has to know the lane exists. */
  var _isBal = (r.st==='BAL');
  if(_isBal){ var _B=_balCard(r); who=_B.who; clock=_B.clock; mny=_B.mny; whoFc=_B.whoFc;
    /* the balloon card builds its own WHO band; the bankruptcy question is the attorney's condition
       and must open every released card, this lane included */
    if(r.bq) who += _bqBar();
    who += _wkChips(r); }
  $('app').innerHTML = head()
    + '<div class="card">'
    +   priorBar(r)
    +   ftsaBar
    +   mlBan
    +   band('WHO', who)
    +   band('THE CLOCK', clock)
    +   band('THE MONEY', mny)
    +   band(_isBal ? 'THE NOTE' : 'WHO IS FORECLOSING', whoFc + prop + histLine(r))
    +   fileBand(r)
    +   cbCard(r)
    +   '<a class="dial" href="'+dialHref(d)+'"'+dialTarget()+' id="dial">'+fmt(d)+'</a>'
    +   '<div class="sub">number '+(phIdx+1)+' of '+r.p.length+' you can dial'
    /* 'N' (not the owner) is new; an unmapped letter used to fall through to "last resort", which
       reads as a bad number rather than a different person. */
    +     (rk?(' &middot; '+(rk==='C'?'call first':rk==='O'?'ok':rk==='N'?'not the owner':'last resort')):'')
    +     (_wpDialName ? '<br><b>Whitepages lists this number under: '+esc(_wpDialName)+'</b> &middot; confirm who answered before discussing the case.'
                       : (String((r.ps||[])[phIdx]||'')==='wpm' ? '<br><span>Person name not captured for this pasted number. Paste the whole Whitepages page to link its name.</span>' : ''))
    /* WHOSE NUMBER THIS IS, above the fold and next to the dial button, because it changes the
       first sentence out of your mouth. The script on this page greets the owner by first name;
       on these two it is "is <owner> home?" instead. */
    +     (_phSrcNote(r, phIdx) ? '<br><b>'+_phSrcNote(r, phIdx)+'</b>' : '')
    +     _dncNote(r)+'</div>'
    +   _txMarkBtn(r, d)
    +   _numChecks(r, phIdx)
    +   _numList(r)
    +   pasteBlock(r)
    /* NEXT-STEP ORDER (2026-11-02, Alex: "what if i want to click through other numbers on whitepages
       to verify but its instantly telling me to skip"). The card now reads top to bottom: dial the
       number on the button, what has been checked on it, every other number (tap to switch), the
       Whitepages paste box, and only then leaving the lead. Previous / Next used to sit between the
       number list and the paste box, labelled just "Back" and "Next", so the button under his
       numbers read as "skip this lead". */
    +   '<div class="stepl">DONE WITH THIS LEAD?</div>'
    +   _navRow()
    + '</div>'
    + '<div class="sub">'+(i+1)+' of '+(_NAVP||pool()).length+' &middot; showing '+SHOWN+' of '+TOTAL+' that qualify</div>'
    + '<div class="sheetpad"></div>'
    + '<button class="lkfab vmquick" id="vmquick">Voicemail script</button>';
  $('vmquick').onclick = function(){ vmOpen(r); };
  // Render the outcome screen SYNCHRONOUSLY on tap and let the tel: navigation proceed. iOS
  // backgrounds the tab the instant the dialer opens; painting after would never happen.
  _wirePaste(r);
  _wireTxMark(r, d);
  _wireNumList();
  $('dial').addEventListener('click', function(){
    // A dial IS work in progress. `touched` used to be set only on the first LOGGED outcome, so a
    // deploy landing during the first call of a session made freshCheck location.reload() the page
    // he was mid-call on. Three deploys shipped today while he was dialing.
    touched = true;
    try{ if(WFT.state().status === 'running'){ WFDIAL = true; WFHID = false; WFT.launchDialer(); wfPaint(); } }catch(e){}
    /* RECORD THE ATTEMPT AT DIAL TIME, not just on the tapped outcome (2026-09-08 field report:
       "me and my cousin keep getting people we already called"). A call he never tags an outcome
       for -- distracted, or iOS backgrounds the tab the instant the dialer opens on a 100-dial
       day -- used to write NOTHING: no touch, no dial row, no cooldown, no sync. So the lead stayed
       in pool() (suppressed() saw no lastCall) AND nothing pushed to the teammate, and the same
       person resurfaced on BOTH phones -- the double-dial this whole team layer exists to stop.
       A 'pending' dial gives lastCall()/suppressed()/teamRecheck() something to hold on (a short 6h
       cooldown, set ONLY when no real outcome cooldown already exists) and queueSync() pushes it to
       the cousin immediately. logOutcome() replaces this trailing 'pending' when the real outcome is
       tapped, so the dial-through count stays one row per attempt, never doubled. */
    try{
      var n = notes[r.c] = notes[r.c] || {status:'',note:''};
      n.dials = n.dials || [];
      var _pr = {d:today(), ts:nowTS(), tsu:Date.now(), ph4:String(d).slice(-4), oc:'pending', by:caller()};
      if(relKind(r, phIdx)) _pr.rel = relKind(r, phIdx);   /* relative / not-sure dial: still ONE dial, tagged */
      n.dials.push(_pr);
      /* 2026-09-10: this used to write n.cooldownH = 6. That field is the CONTACT cooldown and it
         SYNCS — it reached the board on a bare-date tie, where the clock never reads dials, so the
         6 suppressed nothing there and instead sat on the note permanently, rescaling the next
         real outcome. The hold is read-side now: suppressed() sees oc:'pending' and holds
         PENDING_HOLD_H. Same protection, nothing written, nothing propagated. */
      saveNotes(); queueSync();
      _ocPendSave(r, phIdx, d);
    }catch(e){ try{ logErr(e,'dial-prelog'); }catch(_e){} }
    /* top of the outcome screen, where the one-tap No answer / Voicemail sit: the card was scrolled
       down to its dial button, and that offset used to carry over to a random spot on this screen */
    setTimeout(function(){ screenOutcome(); try{ window.scrollTo(0, 0); }catch(e){} }, 0);
  });
  /* OUTSIDE FTSA HOURS: the first tap does not dial. It arms the button and says why; the second
     tap dials (a callback they asked for is legitimate outside the window, a cold dial is not, and
     the rep is the one who knows which this is). The capture-phase listener runs before the
     outcome-screen handler above, so an un-armed tap paints nothing. (2026-09-25) */
  /* RELATIVE, SWITCH OFF: the button records, it does not dial (see RELDIAL). Capture phase,
     preventDefault only, so the logging handler above still runs and opens the outcome screen. */
  var _lo = relLogOnly(r, phIdx);
  if(_lo){
    var _dl = $('dial');
    _dl.setAttribute('href', '#'); _dl.removeAttribute('target');
    _dl.innerHTML = '&#9998; Log a call you placed to ' + fmt(d);
    _dl.addEventListener('click', function(ev){ ev.preventDefault(); }, true);
  }
  if(!fl.ok && !_lo){
    var _da = $('dial');
    _da.dataset.href = _da.getAttribute('href');
    _da.setAttribute('href', '#');
    _da.addEventListener('click', function(ev){
      if(_da.dataset.armed) return;
      ev.preventDefault(); ev.stopImmediatePropagation();
      _da.dataset.armed = '1';
      _da.setAttribute('href', _da.dataset.href);
      _da.textContent = 'Outside FTSA hours (' + fl.txt + ' in FL) — tap again to dial anyway';
    }, true);
  }
  /* Skip was the last raw i++ in the file — the same bug class already fixed for advance(), and
     reachable without any teammate involvement: in the worker lane retireFromWorkerQ() shrinks the
     pool on the first logged number, so i++ from there lands one past the next person. Skipping is
     also the one action that must NOT count as work, so it does not touch _WORKED. */
  $('skip').onclick=function(){ completeThen(cur, navNext); };
  $('navback').onclick=function(){ navBack(); };
  wireBrief(document, cur);
  wire();
  // Refresh the sheet for THIS lead. It is not re-created — it lives outside #app — so its
  // open/closed state and the chosen CIOC beat survive advancing to the next person.
  renderSheet(r);
}
/* ---- text ladder, person-keyed --------------------------------------------------------------
   Mirrors the board's _textStage. The cap is per HUMAN, not per case: three messages about property
   A plus three about property B is six messages to one phone. WITHIN a case we take max(local,
   ledger) because a send made in this browser is also in the next bake and summing would retire
   someone a stage early; ACROSS cases we sum, because those really are separate messages. */
var TEXT_MAX_TOTAL = 3;
/* Every case belonging to this person that this device can see.
   🔴 ROWS ALONE IS NOT ENOUGH. ROWS is the 400 DIALABLE leads of 783 qualifying, out of ~1,700 in
   the pipeline — so a person's other property, or a case whose auction already passed, is simply not
   in it. Counting texts over that subset lets a 4th message go to someone the ladder thinks is on
   their 2nd, which is the exact FTSA exposure the cap exists to prevent.
   `r.pcs` is the person's FULL case list from the build's own grouping, shipped inside the encrypted
   payload for exactly this lookup. (A previous version scanned notes for a `pkey` field instead —
   dead code: nothing ever writes pkey into a note, and the test that "proved" it passed on a
   hand-fabricated one. notes carries the TOUCHES for these cases; pcs carries WHICH cases.)
   TEXTPERSON (the server ledger) remains the authoritative backstop in textStage for cases that have
   left the pipeline entirely. */
function personCases(r){
  var k = r.pk, seen = {}, out = [];
  function add(c){ if(c && !seen[c]){ seen[c]=1; out.push(c); } }
  ROWS.forEach(function(x){ if(x.pk === k) add(x.c); });
  (r.pcs||[]).forEach(add);
  add(r.c);
  return out;
}
function textStage(r){
  var sends = 0, replied = false;
  personCases(r).forEach(function(c){
    var n = notes[c] || {}, local = 0;
    (n.touches||[]).forEach(function(t){
      if((t.ch||'') !== 'text') return;
      if(/replied|inbound|answered|said stop/i.test(t.out||'')){ replied = true; return; }
      local++;
    });
    sends += local;
  });
  var P = TEXTPERSON[r.pk] || 0;
  if(P > sends) sends = P;           // authoritative — includes cases that never shipped here
  if(replied) return 'replied';
  if(sends >= TEXT_MAX_TOTAL) return 'retired';
  return ['cold','follow','final'][sends] || 'retired';
}
/* ══════ THE TEXT BODIES — extracted VERBATIM too, same rule again ══════
   _textTone (which rung) + _textBodies (the words, EN and ES). This page used to hold a THIRD set
   of bodies: the board sent "A case was just filed at the courthouse on <street>" from the text
   batch while the phone sent its own after-call ladder to the same homeowner about the same case.
   Both scripts are still here on purpose — the after-call ladder opens with "I just tried calling",
   which is true only on this screen — but the BATCH script is now the board's own bytes rather than
   a copy of them. See call_mode.extract_text_js. */
__TEXTTPLJS__
/* ---- EMAIL BODIES: the board's own compose block (call_mode.extract_mail_js), baked with the same
   words the Morning Worker and the nightly sender use. Empty when the bake failed; MAIL_OK is then
   false and the card shows no email box. Composed on this page, sent by POST /send on the laptop. */
__MAILJS__
var MAIL_LLC = __MAILLLC__;       /* entity.display_llc(): the company name as it may legally be shown */
/* ══════════════════════════════════════════════════════════════════════════════════════════ */

/* Bodies are the board's t1/t2/t3 shapes. Compliance rides along: identify, one ask, opt-out on
   every message (the FTSA 15-day cure safe harbor is worthless if the STOP line is missing).

   Written as TEMPLATES and run through fillScript rather than interpolated here. SENDER is an
   OBJECT — a raw `+ SENDER +` renders "this is [object Object] with Biscayne Solutions Group", which is
   the same failure as the {sender} bug that already reached a live read-aloud script. Going through
   fillScript also inherits the Jose heal and the company-name heal for free. */
/* 2026-09-04 (Alejandro): the ladder is 1:1 human texts now. No confirm-CTA.
   2026-09-26: counsel replaced the carrier-keyword instruction. The line is still appended to every
   template below (TEXT_OPTOUT). Inbound STOP replies stay permanent opt-outs; the sentence itself
   only tells the owner to say it is not a good time. Jeremy Miner / NEPQ voice: curiosity,
   self-qualify, ONE soft question that earns a reply on its own. Still identifies the sender and
   names the street; no em dashes (reads as AI in a text); 'keep my number' is drill card 14's
   read-back close at SMS size. Run through fillScript -- SENDER is an OBJECT, a raw `+ SENDER +`
   renders "[object Object]". The opt-out sentence is longer than the old STOP line, so a filled
   body can run past two GSM segments. ES pending a language path. */
/* 2026-10-22 (Alejandro: "lowercaps unbothered", "human asf", Spanish "like how i text"): every
   ladder and situational text below is lower case, with no ¿ / ¡ and no accent marks (ñ stays).
   _lcNames lower-cases {first} and {sender} before fillScript runs, so a capitals record cannot
   shout inside a casual text; the street keeps its casing. */
var TEXT_T = {
  cold:   'hi{first}, it\'s {sender} with biscayne solutions group. just tried calling about {st1}. '
        + 'might be off base so tell me if it is. i work with a few owners going through the same '
        + 'court filing you have, and there\'s one part of it almost nobody gets told. can i ask you '
        + 'something about it?',
  follow: 'hi{first}, {sender} again about {st1}. not trying to crowd you. if you already have a plan '
        + 'you trust, honestly ignore me and i hope it works out. if you\'re not fully sure it will, '
        + 'that\'s the part i\'d want a second set of eyes on for you. worth a quick look?',
  final:  'hi{first}, last one from me, {sender} with biscayne solutions group about {st1}. i really do '
        + 'hope your plan lands on time. if anything slips before the sale date, one quick call with '
        + 'our senior advisor lays out what still works. either way, keep my number in your phone.'
};
/* ES ladder (2026-09-05) — his first client was a Spanish speaker; Miami runs bilingual. Usted
   register throughout, same NEPQ voice, no dashes, no confirm-CTA. Picked by the fcLang toggle
   (the same EN|ES chips as the call script). */
var TEXT_T_ES = {
  cold:   'hola{first}, soy {sender} de biscayne solutions group. acabo de intentar llamarle por '
        + '{st1}. puede que este equivocado, y si es asi digame. trabajo con varios dueños que van por '
        + 'el mismo proceso en la corte, y hay una parte que a casi nadie le explican. le puedo hacer '
        + 'una pregunta sobre eso?',
  follow: 'hola{first}, {sender} otra vez por {st1}. no quiero presionarlo. si ya tiene un plan en el '
        + 'que confia, ignoreme y ojala le funcione. si no esta cien por ciento seguro de que llega a '
        + 'tiempo, esa es la parte que yo quisiera revisarle. vale la pena una mirada rapida?',
  final:  'hola{first}, ultimo mensaje mio, {sender} de biscayne solutions group por {st1}. de verdad '
        + 'espero que su plan salga a tiempo. si algo se atrasa antes de la fecha de subasta, una '
        + 'llamada rapida con nuestro asesor principal le muestra lo que todavia funciona. de '
        + 'cualquier forma, guarde mi numero.'
};
var TEXT_OPTOUT = {en:" if now's not a good time, just let me know and i won't text you again.",
                   es:' si ahora no es buen momento, solo digamelo y no le vuelvo a escribir.'};
Object.keys(TEXT_T).forEach(function(k){ if(TEXT_T[k].indexOf("won't text you again") < 0) TEXT_T[k] += TEXT_OPTOUT.en; });
Object.keys(TEXT_T_ES).forEach(function(k){ if(TEXT_T_ES[k].indexOf('vuelvo a escribir') < 0) TEXT_T_ES[k] += TEXT_OPTOUT.es; });
/* {first} and {sender} in lower case, resolved the way fillScript resolves them (balloon rows
   introduce the advisor), so fillScript finds nothing left to fill for either. */
function _lcNames(t, r){
  var f = String(firstName(r) || '').trim().toLowerCase();
  var s = String(((r && r.st==='BAL' && SENDER.bsigner) ? SENDER.bsigner : (SENDER.name || '')) || '').toLowerCase();
  return String(t || '').split('{first}').join(f ? ' ' + f : '').split('{sender}').join(s);
}
/* 2026-10-13 (Alejandro: "i want call mode to send this out what morning worker does for texts").
   Every homeowner text from this page is now the Morning Worker's own message, the same bytes the
   text batch sends: boardTextBody, English then Spanish. TEXT_T / TEXT_T_ES above survive only for
   balloon (investor) rows, which the worker's foreclosure copy has nothing to say to. */
function textBody(r, stage){
  if(!(r && r.st === 'BAL')) return boardTextBody(r);
  var T = (lang()==='es') ? TEXT_T_ES : TEXT_T;
  return fillScript(_lcNames(T[stage] || T.cold, r), r);
}
/* ── SITUATIONAL TEXTS (2026-09-05) — sequences beyond the cold ladder ──────────────────────────
   Appointment confirm/remind/no-show, post-conversation, callback-promised, and the self-serve
   booking link. These are RESPONSIVE messages to a person who just engaged on a call — they are
   offered by outcome on the after-call panel and still pass every hard gate (opt-out, DNT, FTSA
   hours). Voice rules unchanged: identify, one ask, no dashes, name situations never outcomes,
   "five minutes" is the advisor consult. {book} is the Cal.com link with their info prefilled. */
var TEXT_SIT = {
  apptconfirm:{ t:'Confirm appt',
    en:'hi{first}, it\'s {sender} with biscayne solutions group. good talking with you. you\'re set, '
      +'our senior advisor will call you at this number. if your mortgage paperwork is nearby when he '
      +'calls, even better. anything changes, just text me here.',
    es:'hola{first}, soy {sender} de biscayne solutions group. un gusto hablar con usted. ya '
      +'quedo, nuestro asesor principal lo va a llamar a este numero. si tiene el papeleo de la hipoteca '
      +'a la mano cuando llame, mejor. cualquier cambio, escribame aqui.'},
  booklink:{ t:'Send booking link',
    en:'hi{first}, {sender} here. easiest way, pick the time yourself and our senior advisor calls '
      +'you right at it: {book} takes 20 seconds and your info is already filled in.',
    es:'hola{first}, soy {sender}. lo mas facil, escoja usted la hora y nuestro asesor principal lo '
      +'llama justo a esa hora: {book} toma 20 segundos y sus datos ya van puestos.'},
  apptremind:{ t:'Appt reminder',
    en:'hi{first}, {sender} here. quick reminder on your call with our senior advisor. he set that '
      +'time aside just for your case on {st1}. if the time stopped working, tell me and we move it, '
      +'no problem.',
    es:'hola{first}, soy {sender}. un recordatorio de su llamada con nuestro asesor principal. aparto '
      +'ese tiempo solo para su caso de {st1}. si la hora ya no le sirve, digame y la movemos sin '
      +'problema.'},
  noshow:{ t:'Missed appt',
    en:'hi{first}, {sender} with biscayne solutions group. we missed you for the advisor call. no '
      +'worries at all, life happens. he has openings today and tomorrow. which works better for you?',
    es:'hola{first}, {sender} de biscayne solutions group. no pudimos conectarlo con el asesor. no se '
      +'preocupe, pasa. tiene espacio hoy y mañana. cual le queda mejor?'},
  aftertalk:{ t:'After the talk',
    en:'hi{first}, {sender} here. appreciated you being straight with me today. one thing to keep in '
      +'mind, the balance keeps growing every time that date moves. whenever you want the real '
      +'numbers, five minutes with our senior advisor gets them. i\'m here.',
    es:'hola{first}, soy {sender}. le agradezco lo directo que fue hoy. solo tenga presente que el '
      +'saldo sigue creciendo cada vez que esa fecha se mueve. cuando quiera los numeros reales, '
      +'cinco minutos con nuestro asesor principal y los tiene. aqui estoy.'},
  cbtext:{ t:'Callback promised',
    en:'hi{first}, {sender} with biscayne solutions group. you asked me to reach back out about '
      +'{st1}, so this is me keeping my word. what time works for you today?',
    es:'hola{first}, {sender} de biscayne solutions group. me pidio que lo contactara de nuevo sobre '
      +'{st1}, y aqui estoy cumpliendo. a que hora le queda bien hoy?'}
};
/* The prefilled Cal.com link, SMS-sized: name + the number he actually dialled. The full notes
   payload (address, case, sale date) stays on HIS book-it button — a homeowner does not need their
   own case number in a link, and a shorter URL survives SMS truncation. */
function bookUrl(r){
  return BOOKURL + '?name=' + encodeURIComponent(String(r.on||firstName(r)||'').trim())
       + '&attendeePhoneNumber=' + encodeURIComponent('+1' + String(r.p[phIdx]||'').replace(/\D/g,'').slice(-10));
}
function sitBody(r, key){
  var s = TEXT_SIT[key]; if(!s) return '';
  var raw = (lang()==='es' && s.es) ? s.es : s.en;
  return fillScript(_lcNames(raw, r).split('{book}').join(bookUrl(r)), r);
}
/* ── THE BOARD'S BATCH SCRIPT, on the phone (2026-09-18, Alejandro) ─────────────────────────────
   Same words the Morning Worker's text batch sends, because they are the same bytes: _textBodies is
   extracted from tracker_template.html at build time (call_mode.extract_text_js), not copied. This
   function is only the ADAPTER — it resolves what the board resolves from a board row (r.owners,
   r.addr, r.days) out of a phone row (r.on, r.a, r.d) and hands it over.

   Differences from the board's own call, both deliberate:
     - (Until 2026-10-13 this sent ONE language off the EN|ES chips. Alejandro asked for the
       worker's message, so it now sends English then Spanish in one text, like smsMsg 'both'.)
     - The street falls back INSIDE _textBodies, which picks the fallback in the right language
       ('su propiedad', not 'your property' in a Spanish body). So pass '' and let it choose. */
function boardTextBody(r){
  var st1 = String((r && r.a) || '').split(',')[0].trim();
  /* The live count, the same one the voicemail's sale sentence reads, for BOTH the body and the
     tone. Only when the row carries a date (r.x: the auction, or the filing date on a lis pendens,
     which liveDays never counts): a dateless row is baked d=0, which would read as "the sale is today". Held after the hammer is -1, which _textBodies never counts. */
  var dd = (r && !r.xf && String(r.x || '').trim()) ? liveDays(r) : null;
  var B = _textBodies({
    first:  firstName(r),
    sender: SENDER.name || '',
    stEN:   st1, stES: st1,
    td:     !!(r && (r.td || r.st === 'TD')),
    lp:     !!(r && (r.lp || r.st === 'LP')),
    days:   dd,
    /* The rung comes from THIS device's stage count fed through the board's own rule, so touch 2
       gets the follow-up body and touch 3 gets the one that promises it is the last. */
    tone:   _textTone(textStage(r), dd, !!(r && (r.lp || r.st === 'LP')))
  });
  /* English first, Spanish below it, in ONE message: what the Morning Worker sends (smsMsg 'both'). */
  /* English only since 2026-11-20 (later). Conditional so an empty es never ships a blank line. */
  return B.en + (B.es ? '\n\n' + B.es : '');
}
/* The label on the send button, and the label written into the touch log. Each was built inline in
   two places (the initial render and the chip handler), and adding a third script to choose from is
   exactly when those two drift apart. One function, called from both. */
function txLabel(k, st){
  if(k === 'ladder') return st === 'cold' ? 'Send 1st text'
                          : st === 'follow' ? 'Send follow-up (2 of 3)' : 'Send final text (3 of 3)';
  return 'Send: ' + ((TEXT_SIT[k] || {}).t || '');
}
function txKind(k, st){
  return k === 'ladder' ? st : k;
}
/* Callback. Writes n.next, the same field the board reads to re-surface a lead — so a promise made
   on the phone shows up on the laptop instead of living in his head. */
function setCallback(r, hours, label){
  /* A NUMBER OF HOURS OR NOTHING (2026-11-19). The after-call screen once wired this onto every
     `.cb` button, and the Mail / Knock / Neither route buttons share that class with no data-h:
     +undefined is NaN, the Date below was Invalid, and n.next was saved as "NaN-NaN-NaN" and
     synced to the board. Whatever calls this, a non-number writes nothing. */
  hours = +hours;
  if(!r || !isFinite(hours)) return;
  var n = notes[r.c] = notes[r.c] || {status:'',note:''};
  var t = new Date(Date.now() + hours*3600*1000);
  /* LOCAL date parts, mirroring the board's _setNext. toISOString() is UTC, and Miami is UTC-4 —
     so any callback set between 8pm and midnight lands on TOMORROW's date, which is precisely the
     window he works. The board renders n.next as "due today"/"overdue Nd" against a local today(),
     so a UTC string is an off-by-one-day that only shows up in the evening. */
  n.next = t.getFullYear() + '-' + String(t.getMonth()+1).padStart(2,'0') + '-' + String(t.getDate()).padStart(2,'0');
  n.nextTs = t.getTime();
  /* NO SYNTHETIC TOUCH. A touch is a CONTACT record; scheduling a callback is not a contact, and the
     board has no 'note' channel anyway (call/door/email/letter/worker/text/surplus). Inventing one
     would inflate the very counts this system exists to make trustworthy — and `_lastTouchD` uses
     the last touch to break merge ties, so a fake one would let a reminder outrank a real outcome.
     The board itself sets follow-ups this way: _setNext writes n.next and pushes nothing.
     The human-readable trace goes in n.note, which is free text and is what n.note is for. */
  var line = today() + ' callback set ' + label;
  n.note = n.note ? (n.note.indexOf(line) >= 0 ? n.note : (n.note + '\n' + line)) : line;
  saveNotes(); queueSync();
  toast('Callback ' + label);
}

/* CALLPICKUP-BEGIN  "THEY PICKED UP" (2026-11-05). The page cannot see the call: tel: hands it to the
   phone's dialer and the page gets no answer / hang-up event. So talk time is one manual tap. It stamps
   tsa (ms) on the open dial row (the trailing pending/redial row for THIS number today), once; a second
   tap changes nothing. logOutcome carries tsa onto the outcome row and turns it into talk seconds. An
   unanswered call never touches it. The live mm:ss readout is repainted by clkTick (no second timer). */
function puRow(r, d){
  var n = notes[r.c], dl = n && n.dials, x = dl && dl[dl.length-1];
  return (x && (x.oc==='pending' || x.oc==='redial') && x.d===today() && x.ph4===String(d).slice(-4)) ? x : null;
}
function puMmss(ms){
  var s = Math.max(0, Math.floor(ms/1000));
  return String(Math.floor(s/60)).padStart(2,'0') + ':' + String(s%60).padStart(2,'0');
}
function puHtml(r, d){
  var x = puRow(r, d);
  if(!x) return '';
  if(x.tsa) return '<div class="puon">On call <span id="pu-t" data-tsa="' + (+x.tsa) + '">'
    + puMmss(Date.now() - x.tsa) + '</span></div>';
  return '<button class="pubtn" id="pubtn">&#9742;&nbsp; They picked up</button>';
}
function puPaint(r, d){
  var el = document.getElementById('pubox');
  if(!el) return;
  el.innerHTML = puHtml(r, d);
  var b = document.getElementById('pubtn');
  if(b) b.onclick = function(){
    var x = puRow(r, d);
    if(x && !x.tsa){ x.tsa = Date.now(); touched = true; saveNotes(); }
    puPaint(r, d);
  };
}
function puTick(){
  var el = document.getElementById('pu-t');
  if(el && SCREEN === 'outcome') el.textContent = puMmss(Date.now() - (+el.getAttribute('data-tsa') || Date.now()));
}
/* CALLPICKUP-END */
function screenOutcome(){
  SCREEN='outcome';
  /* THE SHEET STAYS. This screen is not "the logging screen" — it paints the instant he taps dial
     and is what he looks at for the WHOLE call, so hiding the script here stripped the dialogue
     from the exact minutes it exists for ("you forgot to put the whole dialogue up on that screen
     when I'm dialing" — correct, I had misread the workflow). The burial bug the hiding was meant
     to fix is already solved by the full-size sheetpad on every screen; collapsed, the sheet no
     longer steals taps. afterCall still hides it — there the call is genuinely over. */
  document.getElementById('sheet').classList.remove('hid');
  var r=cur, d=r.p[phIdx];
  /* THE SCRIPT IS FOR THIS CALL (2026-11-19). Nothing here painted the sheet: it kept whatever lead
     screenLead() last filled it for. After a reload start() paints the first lead in the queue and
     then _ocResume() reopens this screen for the lead on the phone, so the script under the outcome
     buttons carried the NEXT owner's name and street, at step 1. */
  try{ if(_SHEETC !== r.c) renderSheet(r); }catch(e){ logErr(e, 'oc-sheet'); }
  // Captured BEFORE any outcome is written — see advance(). Once logOutcome runs, pool() may no
  // longer contain either this lead or the same neighbours, so there is nothing left to read it from.
  var nextC = (function(){ var P=pool(); for(var k=0;k<P.length;k++) if(P[k].c===r.c) return (P[k+1]||{}).c; return null; })();
  var _cd = coachDoneFor(r);
  var btns=OUTCOMES.map(function(o){
    var cls=o.k==='dnc'?'dnc':(o.k==='wrong'||o.k==='notint')?'warn':'';
    var hot=(_cd && _cd.k===o.k) ? ' style="outline:3px solid #4aa3ff;outline-offset:2px"' : '';
    return '<button class="'+cls+'" data-oc="'+o.k+'"'+hot+'>'+esc(o.t)+'</button>';
  }).join('');
  if(_cd) btns = '<div class="nc" id="coachdone" style="border-color:#4aa3ff;color:#bcdcff">Coach: '+esc(coachDoneLabel(_cd))
    +'. Tap the lit outcome to log it.' + (_cd.note ? '<br><span style="color:#8aa2b8">Note that will be saved: '+esc(_cd.note)+'</span>' : '') + '</div>' + btns;
  // Use the resolved first name, not the raw roll string — `(r.o).split(' ')[0]` on the county's
  // "GORDON,STEVE" has no space to split on, so the question read "How did it go with GORDON,STEVE?"
  /* THE DIALOGUE, ON the screen he stares at for the whole call — not behind a tap. Same named/
     anonymous opener choice as the sheet (greeting a company or a name the card said not to use is
     worse than asking for the owner). EN with ES stacked, the board's proven pattern: in South
     Florida you do not know which language you need until they pick up. The full apparatus — CIOC,
     objections, MARS — stays one tap away in the sheet below. */
  var named=!!firstName(r);
  /* WARM vs COLD, picked off the lead's own history. His field style: a person he has talked to
     gets their NAME and energy ("Hector!"), never the stranger script. */
  var warm = named && isWarm(r);
  var _opE = warm ? SCRIPT.op.wen : (named ? SCRIPT.op.en : SCRIPT.op.aen);
  var _opS = warm ? SCRIPT.op.wes : (named ? SCRIPT.op.es : SCRIPT.op.aes);
  var talk = (SCRIPT.rec ? '<div class="nc" style="border-color:#e07b6a;color:#f2b8ad">'+esc(SCRIPT.rec)+'</div>' : '')
    + '<div class="ltag" style="margin-top:12px">WHEN THEY PICK UP '
    + (warm ? '<span style="color:#7ad48f">&middot; WARM &mdash; you two have talked</span> ' : '')
    + langChips()+'</div>'
    + say(_opE, _opS, r)
    + '<div class="mut" style="font-size:12px;margin-top:4px">Close with: <b>'
    + (lang()==='es' ? '&iquest;Verdad que s&iacute;?' : 'That&rsquo;s fair, right?')
    + '</b> &middot; CIOC + objections in the script drawer below.</div>';
  /* THE REFERENCE BLOCK. This screen is up for the WHOLE call and carried only a first name and
     the number he dialled — so mid-conversation he could not see the address, the owner, what is
     owed, or when the sale is, and had to leave the page to look it up (2026-08-18: "add all of
     the information about the address etc so i can have the reference"). Everything below is
     already on the row; none of it costs a byte more of payload. */
  var _money = function(v){
    v = +v || 0;
    return v >= 1e6 ? '$' + (v/1e6).toFixed(2) + 'M' : v ? '$' + Math.round(v/1000) + 'k' : '';
  };
  var refRows = '';
  var addRef = function(k, v){ if(v) refRows += '<tr><td class="rk">'+k+'</td><td>'+v+'</td></tr>'; };
  addRef('Property', esc(propertyLabel(r)));
  addRef('Owner', esc(ownerLabel(r)));
  if(r.v || r.jg || r.py){
    /* RULE 6 (2026-10-29): this used to print value minus payoff/judgment as "equity" with no check on
       how well the debt was known. A dollar equity or UNDERWATER figure now comes only from eqc.n, which
       exists only when eqc.q (fact AND judgment known). Otherwise the line says the equity is unverified. */
    var _en = (eqMay(r) && r.eqc.n != null) ? +r.eqc.n : null;
    addRef('Money', (r.v ? 'worth <b>' + _money(r.v) + '</b>' : '')
      + ((r.py || r.jg) ? ' &middot; owed ' + _money(r.py || r.jg) : ' &middot; owed <b>not posted</b>')
      + (_en != null && _en > 0 ? ' &middot; equity <b style="color:#7ad48f">' + _money(_en) + '</b>'
         : (_en != null && _en < 0 ? ' &middot; <b style="color:#ff8a80">UNDERWATER ' + _money(-_en)
                      + '</b> <span class="mut">(no equity &mdash; short sale / lender workout, not cash-for-keys)</span>'
            : (isRecordedEquity(r)
               ? ' &middot; <b style="color:#ffb74d">Liens verified, recorded debt only (not a payoff) -- do not quote a number</b>'
               : ' &middot; <b style="color:#ff8a80">Equity not verified -- do not quote a number</b>'
                 + ((r.eqc && typeof r.eqc.je === 'number')
                    ? ' <b style="color:#ffb74d">&middot; JUDGMENT-BASED EST ~' + r.eqc.je + '% (chain unverified)</b>' : '')))));
  }
  /* THE DATE LINE — three honest states, because r.x and r.d don't mean one thing. r.x is
     auction OR filed date; r.d uses 9999 as the NO-AUCTION sentinel. The first version tested
     only d>=0 and rendered "SALE 8/7/2026 in 9999 days" on AMLONG's LP — the FILED date wearing
     a SALE label with the sentinel as a countdown, live, mid-call (2026-08-19). Same class as
     the worker's old 9999 burn: a sentinel must never cross a rendering boundary unlabeled. */
  if(r.x){
    var hasSale = (r.d != null && r.d < 9000);   // 9999 = no-auction sentinel, never a countdown
    if(!hasSale){
      addRef('Filed', esc(r.x) + ' <span class="mut">&middot; no auction date yet &mdash; months of runway</span>');
    } else if(r.d < 0){
      addRef('SALE', esc(r.x) + ' <b style="color:#ff8a80">PASSED ' + (-r.d) + ' day' + (r.d===-1?'':'s')
        + ' ago</b> <span class="mut">(surplus talk only)</span>');
    } else {
      addRef('SALE', esc(r.x) + ' <b style="color:' + (r.d <= 7 ? '#ff8a80' : '#F4E5A7') + '">in '
        + r.d + ' day' + (r.d===1?'':'s') + '</b>');
    }
  }
  if(r.dd || r.bd || r.sf) addRef('Property type', [r.dd || '', (r.bd ? r.bd + 'BR' : ''),
      (r.ba ? r.ba + 'BA' : ''), (r.sf ? r.sf + ' sf' : '')].filter(Boolean).map(function(x){ return esc(x); }).join(' &middot; '));
  if(r.pl) addRef('Foreclosing', esc(r.pl));
  addRef('Case', esc(r.c || '') + (r.fo ? ' &middot; folio ' + esc(r.fo) : ''));
  if(r.p && r.p.length > 1) addRef('Their numbers',
    r.p.map(function(x, i){ return (i === phIdx ? '<b>' + fmt(x) + ' (dialing)</b>' : fmt(x)); }).join(' &middot; '));
  var refBlock = refRows
    ? eqCardHtml(r) + '<div class="refbox"><div class="ltag" style="margin:0 0 6px">THE FILE &mdash; for reference on this call</div>'
      + '<table class="reft">' + refRows + '</table>'
      + '<div class="flinks" style="margin-top:9px">'
      + fileLinks(r).map(function(x){
          return '<a href="' + esc(x[1]) + '" target="_blank" rel="noopener">' + esc(x[0]) + '</a>'; }).join('')
      + '</div>'
      + briefButtons(r)
      + '</div>'
    : '';
  /* ONE TAP FROM THE CALL TO THE NEXT DIAL (2026-11-18). No answer and voicemail are most of a
     calling day, and logging one took four or five taps over four screens (outcome, after-call
     panel, "call another number?", the Complete sheet), with the outcome buttons ~700px below the
     fold on a 390px phone. These two buttons sit under the number: one tap logs the outcome through
     the same logOutcome() as the full buttons (same cooldown, same 3-touch count, same pending-row
     replace) and goes straight to the next dial: this lead's next number not yet rung today, else
     the next lead through advance() (pool() re-applies every gate; a Find a number lead goes back
     to that list). No follow-up text from this path: the full No answer button below still opens
     the after-call panel with the text, callbacks and the paste box. */
  var _fk = _fastNextPh(r, phIdx);
  var _fto = _fk >= 0 ? ('number ' + (_fk + 1) + ' of ' + r.p.length) : 'next lead';
  /* WE SPOKE, FIRST AND GREEN (2026-12-08, Alejandro: "make it super easy to not miss ... to log that we
     spoke to this person"). Talked sat in the full outcome grid under the script and the file box, so a
     real conversation was the one outcome that took scrolling to log. This proxies the grid's own Talked
     button: same logOutcome, same after-call panel (callback time, notes, text). */
  var fast = '<div class="ocfast">'
    + '<button class="big" id="ocspoke" style="background:#2e7d32;border-color:#43a047;color:#fff">&#10003; We spoke &mdash; log the conversation</button>'
    + '<button class="big" data-fast="noanswer">No answer &rarr; ' + _fto + '</button>'
    + (_vmHold(r, phIdx) ? '' : '<button class="big" data-fast="voicemail">Left voicemail &rarr; ' + _fto + '</button>')
    + '<button class="ghost" id="ocjump">Other outcome &darr; callback, appointment, no, wrong</button>'
    + '</div>';
  $('app').innerHTML='<div class="card"><div class="addr" style="font-size:18px">How did it go with '+esc(wpContactFirst(r,phIdx)||firstName(r)||'them')+'?</div>'
    +'<div class="own">'+fmt(d)+'</div>'
    +'<a class="redial" href="'+dialHref(d)+'"'+dialTarget()+' id="redial">&#8635;&nbsp; Redial '+fmt(d)+'</a>'
    + fast
    /* BACK TO THE NUMBERS (2026-11-02, Alex: "from when you click on a number ... i want to be able to
       go back in case i wanted to press on another number"). Returns to this lead's card, same number
       on the button, so another number can be picked. Logs no outcome and does not advance. The dial
       tap's 'pending' row stays: the dialer did open, so it is an attempt, and it keeps counting toward
       the 3-in-24h FTSA cap (the safe direction); the card's "dialed, no outcome logged" bar says so. */
    +'<button id="ocback" class="ghost" style="margin:8px 0 2px">&lsaquo; Back to the numbers (nothing logged)</button>'
    +sessStrip()
    /* They picked up / voicemail: the two first events of a call, stacked at the top. */
    +'<div id="pubox"></div>'
    /* FIRST thing under the number: the moment it goes to voicemail there is no time to scroll. */
    +(_vmHold(r, phIdx) ? '<div class="nc">'+esc(_vmHold(r, phIdx))+'</div>'
      : '<button class="vmbtn" id="vmbtn">&#127897;&nbsp; Voicemail &mdash; show the script</button>')
    + refBlock
    + talk
    +'<div class="oc" style="margin-top:10px">'+btns+'</div>'
    +'</div><div class="sheetpad"></div>'
    + '<button class="lkfab vmquick" id="vmquick">Voicemail script</button>';
  $('vmquick').onclick = function(){ vmOpen(r); };
  /* A redial IS a dial — record it, or the dial-through count undercounts the actual work (the
     exact logging gap this page exists to close). oc:'redial' marks it as outcome-pending; the
     outcome he eventually taps logs its own entry for that attempt. */
  wireBrief(document, r);
  puPaint(r, d);
  if($('vmbtn')) $('vmbtn').onclick = function(){ vmOpen(r); };
  if($('ocback')) $('ocback').onclick = function(){
    window._tapShieldUntil = Date.now() + 400;
    _ocPendClear();
    screenLead();
  };
  if($('ocspoke')) $('ocspoke').onclick = function(){
    var t = document.querySelector('.oc button[data-oc="talked"]');
    if(t && !t.disabled) t.click();
  };
  if($('ocjump')) $('ocjump').onclick = function(){
    var g = document.querySelector('.oc');
    if(g){ try{ g.scrollIntoView({block:'start'}); }catch(e){ g.scrollIntoView(); } }
  };
  Array.prototype.forEach.call(document.querySelectorAll('[data-fast]'), function(b){
    b.onclick = function(){
      var all = document.querySelectorAll('.oc button, [data-fast]');
      Array.prototype.forEach.call(all, function(x){ x.disabled = true; });
      try{
        var o = OUTCOMES.filter(function(z){ return z.k === b.dataset.fast; })[0];
        var _fresh = logOutcome(r, o, d);
        _ocPendClear();
        var _ch = cheer(o);
        var _msg = (_fresh ? ('✓ ' + o.t + ' — logged') : ('✓ dial counted — ' + o.t + ' already logged today')) + ' · ' + _ch.msg;
        window._tapShieldUntil = Date.now() + 400;
        try{ vmClose(); }catch(_e){}   /* the next-number path goes to screenLead, which does not close it */
        /* re-read after the write: the number on the label could have been marked bad elsewhere */
        var k = hardSuppressed(r) ? -1 : _fastNextPh(r, phIdx);
        toast(_msg, {ms: _ch.big ? 3200 : 1800});
        if(b.dataset.fast === 'noanswer' && !hardSuppressed(r)){
          /* A held lead (do-not-contact landed mid-call) gets NO follow-up card: nothing on it may
             be texted or emailed, so the old path runs and the queue moves on (pin in _calllogfasttest).
             The dialled number is `d` on this screen; `num` never existed here, so every No answer
             tap threw "num is not defined" into the catch below (field report 2026-11-20, 2 of 2). */
          var num = d;
          /* Offer follow-up for the number just dialled before moving to the next one. This
             confirmation is optional: skip advances normally. Contact actions reuse afterCall's
             mailCheck/textPreflight, bridge, DNT and cadence gates. */
          var _email = _afterMail(r);
          var _fastDnt = false;
          try{ _fastDnt = (JSON.parse(localStorage.getItem('fcDNT')||'[]')||[]).indexOf(num) >= 0; }catch(_de){}
          if(!_fastDnt) _fastDnt = ((notes[r.c]||{}).dntph||[]).indexOf(num) >= 0;
          var _fastClock = flClock();
          /* ANY NUMBER IS TEXTABLE (2026-12-08, Alejandro: "make any number textable"). Relative, not sure,
             household and name-only numbers no longer hide the button. What still does, each named: an
             opt-out / stay on the lead, the do-not-text list, a stale do-not-contact list, FTSA hours, and a
             case the bridge's stay check refuses (tx0). */
          var _txWhy = hardSuppressed(r) ? 'this lead is suppressed (' + hardSuppressed(r) + ')'
            : textingHeld() ? (textHoldWhy() || 'the do-not-contact list is not confirmed fresh')
            : _fastDnt ? 'this number is on the do-not-text list'
            : !_fastClock.ok ? 'it is ' + _fastClock.txt + ' in Florida; texting hours are 8:00 AM to 8:00 PM'
            : r.tx0 ? r.tx0 : '';
          var _txtOk = !_txWhy;
          /* NO DEAD LINES (2026-12-09, Alejandro: "remove this shit right now"). The screen used to print
             "No eligible saved email" and the full texting-hold paragraph. Only actions that can run are
             shown; with neither an email nor a text available the screen is skipped and the queue moves on. */
          if(_email || _txtOk){
          var _textAction = _txtOk ? '<button class="ghost" id="fasttxt">Prefill text for '+fmt(num)+'</button>' : '';
          $('app').innerHTML='<div class="card"><div class="addr">No answer logged</div>'
            +'<div class="own">'+fmt(num)+' &middot; '+_ch.msg+'</div>'
            +'<div class="afterlab">Quick follow-up for this number</div>'
            +(_email || '')
            +_textAction
            +'<button class="ghost" id="fastnext">'+(k>=0?'Skip follow-up and call number '+(k+1)+' of '+r.p.length:'Skip follow-up and go to next lead')+'</button></div>';
          SCREEN='fastfollow';
          var _fastNext=function(){
            if(k>=0){phIdx=k;screenLead();_ocScroll('#dial',true);}
            else {advance(r.c,nextC);if(SCREEN==='lead'&&!BLANE)_ocScroll('#app .card',false);}
          };
          if($('aem')) $('aem').onclick=function(){screenMail(r,$('aem').getAttribute('data-em'),_fastNext);};
          if($('fasttxt')) $('fasttxt').onclick=function(){
            afterCall(r,o,nextC);
            var _tx=$('tx'); if(_tx) _tx.click();
          };
          $('fastnext').onclick=_fastNext;
          return;
          }
        }
        if(k >= 0){ phIdx = k; screenLead(); _ocScroll('#dial', true); return; }
        advance(r.c, nextC);
        if(SCREEN === 'lead' && !BLANE) _ocScroll('#app .card', false);
      }catch(err){
        Array.prototype.forEach.call(all, function(x){ x.disabled = false; });
        logErr(err, 'outcome-fast:' + (b.dataset.fast || ''));
        toast('Error logging that — buttons re-enabled, try again');
      }
    };
  });
  if($('redial')) $('redial').addEventListener('click', function(ev){
    var check = pasteCheck(r, d);
    if(check.why){ ev.preventDefault(); toast(check.why, {bad:true}); return; }
    var n=notes[r.c]=notes[r.c]||{status:'',note:''};
    n.dials=n.dials||[];
    var _rr = {d:today(), ts:nowTS(), tsu:Date.now(), ph4:String(d).slice(-4), oc:'redial', by:caller()};
    if(relKind(r, phIdx)) _rr.rel = relKind(r, phIdx);
    n.dials.push(_rr);
    touched=true; saveNotes(); queueSync();
    puPaint(r, d);                 /* a redial is a new call: the pickup button comes back for it */
  });
  Array.prototype.forEach.call(document.querySelectorAll('.oc button'), function(b){
    b.onclick=function(){
      Array.prototype.forEach.call(document.querySelectorAll('.oc button'),function(x){x.disabled=true;});
      /* EVERYTHING inside try/catch, and the catch RE-ENABLES the buttons. The handler's first act
         is disabling all seven buttons; any throw after that left a screen of dead buttons with no
         message — "sometimes those buttons do not work at all", reported from the field. A dead
         screen is now impossible: on any error the buttons come back, the error is toasted, and
         the details land in the error log (top bar) for a screenshot. */
      try{
      var _reen = function(){ Array.prototype.forEach.call(document.querySelectorAll('.oc button'),function(x){x.disabled=false;}); };
      var o=OUTCOMES.filter(function(z){return z.k===b.dataset.oc;})[0];
      /* WRONG NUMBER WHILE THE LEAD STILL HAS OTHER NUMBERS (2026-10-21, Alejandro: "every time we
         call it just skips the lead to another prospect"). 'wrong' is the WHOLE-LEAD verdict -- it
         writes n.wrongown, which hides the lead everywhere (board, worker, cadence). Skip trace
         returns several numbers per person and some are recycled lines, so the stranger on line 1
         does not prove lines 2-4 are wrong too. Ask which one he means. "Only this number" is the
         existing badnum path (this number marked bad, lead stays, next number offered); "every
         number" is today's wrong path, unchanged. Nothing here writes a new kind of mark. */
      if(o.k==='wrong'){
        var _others = otherLivePh(r, phIdx);
        if(_others > 0){ wrongChoice(r, d, _others, function(k){ finish(OUTCOMES.filter(function(z){return z.k===k;})[0], true); }); return; }
      }
      finish(o, false);
      }catch(err){
        _reen();
        logErr(err, 'outcome:'+(b.dataset.oc||''));
        toast('Error logging that — buttons re-enabled, try again');
      }
    };
  });
  /* chosen = he already picked "only this number" on the wrong-number chooser, which is the
     deliberate second tap the badnum confirm exists to force. */
  function finish(o, chosen){
      /* 2026-09-04: the voicemail script moved to the sheet ("IF NO ANSWER", renderSheet) so it is on
         screen DURING the call, when he reads it into the machine, not gated behind a post-call
         "Done reading" wall. "Left voicemail" now logs and advances exactly like No answer: no wall,
         no limbo of disabled buttons waiting on a second tap. */
      var go;
      if(o.k==='dnc' && !confirm('They asked to stop. This closes every channel, permanently, on every device. Continue?')){
        Array.prototype.forEach.call(document.querySelectorAll('.oc button'),function(x){x.disabled=false;}); return;
      }
      /* CONFIRM, BECAUSE THIS IS DESTRUCTIVE AND SITS IN THE TAP PATH. The worker's version of this
         control had no confirmation and fired 61 times in one day -- 20 inside a single minute --
         killing a live number whose owner texted in that evening asking to sell (badnum_audit.py).
         Nobody establishes a number is dead in three seconds, so make the tap deliberate. */
      if(o.k==='badnum' && !chosen && !confirm('Mark ' + fmt(d) + ' as a dead number?\n\nIt stops being dialled on this phone and on the board. Their other numbers are unaffected.')){
        Array.prototype.forEach.call(document.querySelectorAll('.oc button'),function(x){x.disabled=false;}); return;
      }
      var _fresh = logOutcome(r,o,d);
      _ocPendClear();
      var _ch = cheer(o);
      var _okmsg = (_fresh ? ('✓ '+o.t+' — logged') : ('✓ dial counted — '+o.t+' already logged today')) + ' · ' + _ch.msg;
      /* The shield arms INSIDE go() — at the actual screen swap — not at outcome-tap time. On the
         voicemail path the swap happens seconds later (the Done-reading button), and arming early
         both missed that swap and ate legitimate taps on the just-painted voicemail block. */
      var _shield = function(){ window._tapShieldUntil = Date.now() + 400; };
      if(o.k==='dnc'||o.k==='wrong'||o.k==='notint'){
        /* An outcome that ENDS the relationship gets no follow-up offer — showing a Text button
           after someone says do-not-contact is how a compliance breach happens by muscle memory. */
        go = function(){ _shield(); toast(_okmsg, {ms:_ch.big?3200:1800}); advance(r.c,nextC); };
      } else {
        /* EVERY other outcome — including NO ANSWER and VOICEMAIL — lands on the after-call panel,
           which is where the follow-up text lives.
           THE BUG THIS FIXES (2026-08-18, reported from the field): no-answer/voicemail used to
           jump straight to the lead's NEXT number and skip afterCall entirely. Skiptrace returns
           3-4 numbers on most leads and no-answer is far and away the most common outcome, so the
           follow-up text was effectively unreachable — the one moment a text matters most (they
           just saw a missed call from you) was the one moment the button never appeared.
           Cycling numbers is not lost: afterCall now carries a "try the next number" button. */
        go = function(){ _shield(); toast(_okmsg, {ms:_ch.big?3200:1800}); afterCall(r,o,nextC); };
      }
      // 2026-09-04: voicemail no longer gates behind a post-call "Done reading" wall. The script now
      // lives in the sheet ("IF NO ANSWER"), on screen DURING the call, so "Left voicemail" advances
      // straight to the after-call panel like No answer -- same follow-up-text moment, no extra tap.
      go();
      /* go() runs IMMEDIATELY now. The 650ms hold showed a screen of disabled buttons between every
         outcome and the next action — pure dead time, times a hundred dials a day. The toast (now
         z-60, above the sheet) is the confirmation, and it overlaps the next screen harmlessly. */
  }
  wireLang($('app'));
}
/* An EARLIER live number not dialled today, or -1. The wrap only reaches numbers he skipped past,
   never one already rung this session (no answer on 1 and 2 must not loop back to 1). */
function untriedEarlierPh(r, ix){
  var p = r.p||[], bad = badSet(r), t = today(), rung = {};
  (((notes[r.c]||{}).dials)||[]).forEach(function(x){ if(x && x.d === t) rung[String(x.ph4||'')] = 1; });
  for(var k = 0; k < ix && k < p.length; k++){
    var dg = String(p[k]).replace(/\D/g,'');
    if(!bad[dg] && !rung[dg.slice(-4)]) return k;
  }
  return -1;
}
/* The number the one-tap No answer / Voicemail goes to: the next live number after ix not rung today,
   else an earlier one skipped past (untriedEarlierPh), else -1 = the next lead. */
function _fastNextPh(r, ix){
  var p = (r && r.p) || [], bad = badSet(r), t = today(), rung = {};
  (((notes[r.c]||{}).dials)||[]).forEach(function(x){ if(x && x.d === t) rung[String(x.ph4||'')] = 1; });
  for(var k = ix + 1; k < p.length; k++){
    var dg = String(p[k]).replace(/\D/g,'');
    if(!bad[dg] && !rung[dg.slice(-4)]) return k;
  }
  return untriedEarlierPh(r, ix);
}
function _ocScroll(sel, center){
  try{
    var el = document.querySelector(sel); if(!el) return;
    if(center && el.scrollIntoView) el.scrollIntoView({block:'center'});
    else window.scrollTo(0, Math.max(0, el.getBoundingClientRect().top + (window.scrollY || 0) - 8));
  }catch(e){}
}
/* A CALL IN PROGRESS SURVIVES A RELOAD (2026-11-18). iOS drops the tab while the dialer is open, and
   pull-to-refresh or a new build reloads it. The dial tap's 'pending' row holds the lead out of pool()
   for PENDING_HOLD_H, so after a reload the card could not reopen and the outcome of the call just made
   was never logged (Find a number leads too: "just dialled, so it is cooling down"). The dial tap keeps
   {d, ts, c, pi, ph4, from} on this phone; start() reopens that outcome screen once, if it is the same
   day, under OC_RESUME_MS old, the lead is still on this page and not hard-suppressed, and its last dial
   row is still the open one for that number. Logging, Back to the numbers, or any failed check clears it.
   Nothing is synced, and it decides nothing about who may be called. */
var _OCK = 'fcOcOpen:' + (typeof location !== 'undefined' ? location.pathname.replace(/index\.html?$/i, '') : '');
var OC_RESUME_MS = 2 * 3600000;
function _ocPendSave(r, ix, d){
  try{ localStorage.setItem(_OCK, JSON.stringify({d:today(), ts:Date.now(), c:r.c, pi:ix,
    ph4:String(d).replace(/\D/g,'').slice(-4), from:(LKFROM && LKFROM === r.c) ? r.c : null})); }catch(e){}
}
function _ocPendClear(){ try{ localStorage.removeItem(_OCK); }catch(e){} }
function _ocResume(){
  var s = null;
  try{ s = JSON.parse(localStorage.getItem(_OCK) || 'null'); }catch(e){ s = null; }
  if(!s || typeof s !== 'object' || typeof s.c !== 'string') return false;
  if(s.d !== today() || !(Date.now() - (+s.ts || 0) < OC_RESUME_MS)){ _ocPendClear(); return false; }
  var r = ROWS.filter(function(x){ return x.c === s.c; })[0];
  var ix = +s.pi;
  if(!r || hardSuppressed(r) || !(ix >= 0 && ix < (r.p||[]).length)
     || String(r.p[ix]).replace(/\D/g,'').slice(-4) !== s.ph4){ _ocPendClear(); return false; }
  var dl = (notes[r.c] || {}).dials || [], x = dl[dl.length - 1];
  if(!(x && (x.oc === 'pending' || x.oc === 'redial') && x.d === today() && x.ph4 === s.ph4)){ _ocPendClear(); return false; }
  BLANE = null;
  LKFROM = (s.from && s.from === r.c) ? r.c : null;
  cur = r; phIdx = ix;
  screenOutcome();
  try{ window.scrollTo(0, 0); }catch(e){}
  try{ _lkSaveState(); }catch(e){}
  toast('Back on your call to ' + fmt(r.p[ix]) + '. Log how it went.', {ms:3500});
  return true;
}
/* How many of this lead's numbers, other than the one just dialled, are not marked bad. */
function otherLivePh(r, ix){
  var p = r.p||[], bad = badSet(r), n = 0;
  for(var k = 0; k < p.length; k++){
    if(k !== ix && !bad[String(p[k]).replace(/\D/g,'')]) n++;
  }
  return n;
}
/* The wrong-number chooser. Replaces the outcome buttons in place; Back repaints the outcome screen
   with nothing logged. Each choice calls pick('badnum'|'wrong') exactly once. */
function wrongChoice(r, d, others, pick){
  var box = document.querySelector('.oc'); if(!box) return pick('wrong');
  window._tapShieldUntil = Date.now() + 400;      // the swap lands under his finger
  box.innerHTML = '<div class="nc" style="margin-top:9px">Wrong person on <b>' + fmt(d) + '</b>. This lead has <b>'
    + others + ' other number' + (others===1?'':'s') + '</b> on file.</div>'
    + '<button data-wc="badnum">Only this number is wrong &mdash; try their next one</button>'
    + '<button class="warn" data-wc="wrong">Wrong owner on every number &mdash; drop this lead</button>'
    + '<button data-wc="back">&lsaquo; Back</button>';
  Array.prototype.forEach.call(box.querySelectorAll('button'), function(x){
    x.onclick = function(){
      Array.prototype.forEach.call(box.querySelectorAll('button'), function(y){ y.disabled = true; });
      if(x.dataset.wc === 'back'){ screenOutcome(); return; }
      try{ pick(x.dataset.wc); }
      catch(err){ logErr(err, 'outcome:wrong-choice'); toast('Error logging that, try again'); screenOutcome(); }
    };
  });
}
/* MAKE THE CONFIRM TRUE. The do-not-contact dialog promises "this closes every channel, permanently,
   on every device" — and the code behind it wrote optout+status to ONE case and nothing else.
   The person said stop about THEMSELVES: their second property stayed dialable, their number stayed
   textable, and nothing suppressed a case keyed differently. A promise the code does not keep is
   worse than no promise, because he stops checking.
   Mirrors the board's _stopEverywhere (tracker_template.html:5666-5677): every case for the person,
   a '#digits' person-level key that optPhones()/suppressed() actually read back, and the number on
   the do-not-text list. Never gated on hours, cadence or retire state — "they told me to stop"
   outranks every other condition. */
function stopEverywhere(r, digits){
  var stamp = today(), cases = personCases(r);
  cases.forEach(function(c){
    var n = notes[c] = notes[c] || {status:'',note:''};
    n.optout = n.optout || stamp;
    n.status = 'DO NOT CONTACT';
    n.no = 'hard'; n.noAt = n.noAt || Date.now();
    n.optlog = n.optlog || [];
    n.optlog.push({ts:nowTS(), tsu:Date.now(), act:'set-local', src:'call-mode'});
    // n.dntph is the field _mergeLead carries laptop->phone precisely so a do-not-text survives the
    // device. Union only — a suppression list may only ever grow.
    var d = n.dntph = n.dntph || [];
    (r.p||[]).forEach(function(p){ if(d.indexOf(p) < 0) d.push(p); });
    if(digits && d.indexOf(String(digits)) < 0) d.push(String(digits));
  });
  // Person-level keys, the shape optout_sync.py and the STOP-reply loop write. Without these the
  // opt-out suppresses only cases we happen to know about today.
  (r.p||[]).forEach(function(p){
    var k = '#' + p, n = notes[k] = notes[k] || {status:'',note:''};
    n.optout = n.optout || stamp;
    n.status = 'DO NOT CONTACT';
    n.optlog = n.optlog || [];
    n.optlog.push({ts:nowTS(), tsu:Date.now(), act:'set-local', src:'call-mode'});
  });
  // Mirror onto the device Do-Not-Text set too, so the board sees it without waiting for a sync.
  try{
    var s = JSON.parse(localStorage.getItem('fcDNT')||'[]')||[];
    (r.p||[]).forEach(function(p){ if(s.indexOf(p) < 0) s.push(p); });
    localStorage.setItem('fcDNT', JSON.stringify(s));
  }catch(e){}
  return cases.length;
}

/* The 20 seconds after a call is where the follow-up is either captured or lost forever. This is the
   screen that exists because he dials from the phone, writes the number on paper, and never comes
   back to the laptop to log it. Everything here writes to the SAME notes the board reads. */
/* The after-call Email button: the first pasted address this lead may still be emailed at. Nothing
   when none is saved or every one is refused (the card itself says why). */
/* ═══════════════ EQUITY RE-ROUTE: MAIL A LETTER OR KNOCK (2026-11-05) ═══════════════
   Alex: "for the properties with equity on the call mode section i want a re route section after the
   call to either prep this person up for mailing cards to them or to route them to knocking."
   After an outcome on a "Has equity" lead (isEquity, the strict lane), the after-call panel asks one
   question: Mail a letter / Knock / Neither, plus "They have an attorney". The choice is ONE unit on
   the note, n.route = {k:'mail'|'knock'|'none', d, ts, by[, done, dk]}, and the newer ts wins on every
   merge (board _mergeLead, bridge _merge_note), so both seats see the same lists. n.atty is a sticky
   date, earliest wins, never cleared by a merge: an attorney-represented owner is never routed.
   THE TWO LISTS (screenRoutes, "routes" in the top bar) re-check every exclusion at render time, not
   only at tap time: routeBlock() drops a lead that is opted out / DNC / hard no / wrong owner / Dead
   (hardSuppressed), said no (noState soft), has an attorney, left the equity lane, or is no longer on
   this build's call list at all (a stay, a diligence hold, a do-not-call-only lead or a removed lead
   is never baked into ROWS). Nothing here sends, mails, prints or spends: "Mailed" and "Knocked" write
   one ch:'letter' / ch:'door' touch (src:'route'), the same channels the Complete sheet and the board
   cadence (nextAction) already read, so the ordinary cooldowns apply.
   A sealed letter, not a postcard: a postcard shows the foreclosure to anyone handling the mail. The
   letter copy is bsg_mail_campaign.letter() (MARS lines + EN/ES opt-out); nothing is drafted here.
   Doors follow the repo's door standard, 9 AM to 7 PM and never Sunday (bsg_daily_routes.py). */
var ROUTE_KINDS = {mail:'Mail a letter', knock:'Knock', none:'Neither'};
var ROUTE_MAIL_MIN_DAYS = 7;          /* nextAction's mailOK: ~5 business days of USPS runway */
var ROUTE_CO_ORDER = {MI:0, BR:1, PA:2};
function routeOf(n){
  var x = n && n.route;
  return (x && typeof x === 'object' && ROUTE_KINDS.hasOwnProperty(x.k)) ? x : null;
}
function routeAtty(r){
  var cs = [r.c].concat(r.pcs || []);
  for(var k = 0; k < cs.length; k++){ if((notes[cs[k]] || {}).atty) return true; }
  return false;
}
/* '' = may be routed; otherwise the reason it may not. r null = not on this build's call list. */
function routeBlock(r){
  if(!r) return 'no longer on the call list (hold, stay or removed)';
  var h = hardSuppressed(r);
  if(h) return h;
  if(noState(r).soft) return 'said not interested';
  if(routeAtty(r)) return 'has an attorney';
  if(!isEquity(r)) return 'not in the Has equity lane';
  return '';
}
function setRoute(r, k){
  if(!ROUTE_KINDS.hasOwnProperty(k) || routeBlock(r)) return false;
  if(k === 'knock' && r.ab) return false;   /* absentee: knocking a tenant's door discloses the foreclosure */
  var n = notes[r.c] = notes[r.c] || {status:'', note:''};
  n.route = {k:k, d:today(), ts:Date.now(), by:caller()};
  try{ _FCGEN++; }catch(e){}
  saveNotes(); try{ queueSync(); }catch(e){}
  return true;
}
function setRouteAtty(r){
  var n = notes[r.c] = notes[r.c] || {status:'', note:''};
  n.atty = n.atty || today();
  n.route = {k:'none', d:today(), ts:Date.now(), by:caller(), why:'attorney'};
  try{ _FCGEN++; }catch(e){}
  saveNotes(); try{ queueSync(); }catch(e){}
}
/* kind 'letter' (mailed: leaves the list) | 'door' (knocked, no answer: stays, attempt counted) |
   'doordone' (talked at the door / finished: leaves the list). One touch each, one save. */
function routeMark(r, kind, how){
  var n = notes[r.c] = notes[r.c] || {status:'', note:''}, x = routeOf(n);
  if(!x) return false;
  var ch = kind === 'letter' ? 'letter' : 'door';
  var out = kind === 'letter' ? 'Mailed a letter (route list)'
          : kind === 'door' ? 'Knocked, no answer (route list)' : 'Knocked, done (route list)';
  n.touches = n.touches || [];
  n.touches.push({d:today(), ts:nowTS(), tsu:Date.now(), ch:ch, out:out, src:'route', mk:ch, by:caller()});
  var y = {}; for(var q in x) y[q] = x[q];
  y.ts = Date.now();
  if(kind === 'door') y.kn = (+x.kn || 0) + 1;
  else { y.done = today(); y.dk = kind; }
  if(kind === 'letter'){
    /* 2026-11-11: how it went out (hand-written or printed), who marked it, and a follow-up call date
       mailed + MAIL_FOLLOWUP_DAYS unless an earlier call date is already set. */
    y.how = how === 'lob' ? 'lob' : 'hand'; y.mby = caller();
    var fu = _ymdAdd(today(), MAIL_FOLLOWUP_DAYS);
    if(!(n.next && n.next >= today() && n.next <= fu)){
      n.next = fu;
      var _fm = fu.match(/^(\d{4})-(\d{2})-(\d{2})/); n.nextTs = new Date(+_fm[1], +_fm[2]-1, +_fm[3], 10).getTime();
    }
  }
  n.route = y;
  try{ _FCGEN++; }catch(e){}
  saveNotes(); try{ queueSync(); }catch(e){}
  return true;
}
function routeCity(r){
  var parts = String((r && r.a) || '').split(',').map(function(s){ return s.trim(); }).filter(Boolean);
  var c = parts.length >= 2 ? parts[1].replace(/\bFL\b\.?/i, '').replace(/\d{5}(-\d{4})?/, '').trim() : '';
  if(!c) return (r && r.z) ? 'ZIP ' + r.z : 'City unknown';
  return c.toLowerCase().replace(/\b[a-z]/g, function(m){ return m.toUpperCase(); });
}
/* -> {mail:[{r,x,city,days}], knock:[{city, co, items:[...]}], blocked:[{c,why}]}. Open routes only. */
function routeLists(){
  var byC = _rowsByC();
  var mail = [], kn = [], blocked = [];
  Object.keys(notes || {}).forEach(function(c){
    var x = routeOf(notes[c]);
    if(!x || x.k === 'none' || x.done) return;
    var r = byC[c] || null, why = routeBlock(r) || routeLeftWhy(notes[c], x) || (x.k === 'knock' && r && r.ab ? 'absentee owner: never knocked' : '');
    if(why){ blocked.push({c:c, k:x.k, why:why}); return; }
    var it = {r:r, x:x, city:routeCity(r), days:liveDays(r)};
    (x.k === 'mail' ? mail : kn).push(it);
  });
  var dk = function(it){ return (typeof it.days === 'number') ? it.days : 99999; };
  mail.sort(function(a, b){ return dk(a) - dk(b); });
  var g = {};
  kn.forEach(function(it){
    var co = String(it.r.ct || 'MI').toUpperCase(), key = co + '|' + it.city;
    (g[key] = g[key] || {city:it.city, co:co, items:[]}).items.push(it);
  });
  var knock = Object.keys(g).map(function(k){ return g[k]; });
  knock.forEach(function(G){ G.items.sort(function(a, b){ return dk(a) - dk(b); }); });
  knock.sort(function(a, b){
    var ca = ROUTE_CO_ORDER.hasOwnProperty(a.co) ? ROUTE_CO_ORDER[a.co] : 9;
    var cb = ROUTE_CO_ORDER.hasOwnProperty(b.co) ? ROUTE_CO_ORDER[b.co] : 9;
    if(ca !== cb) return ca - cb;
    var ma = a.city === 'Miami' ? 0 : 1, mb = b.city === 'Miami' ? 0 : 1;   /* Miami first, then A-Z */
    if(ma !== mb) return ma - mb;
    return a.city < b.city ? -1 : a.city > b.city ? 1 : 0;
  });
  return {mail:mail, knock:knock, blocked:blocked};
}
function routeOpenN(){ var L = routeLists(); return L.mail.length + L.knock.reduce(function(s, G){ return s + G.items.length; }, 0); }
/* Doors: 9 AM to 7 PM Eastern, never Sunday. */
function doorClock(){
  try{
    var d = new Date();
    var h = +new Intl.DateTimeFormat('en-US', {timeZone:'America/New_York', hour:'numeric', hour12:false}).format(d);
    var wd = new Intl.DateTimeFormat('en-US', {timeZone:'America/New_York', weekday:'short'}).format(d);
    return {ok: wd !== 'Sun' && h >= 9 && h < 19, sun: wd === 'Sun'};
  }catch(e){ return {ok:true, sun:false}; }
}
/* The after-call question. '' when the lead is not an equity lead or may not be routed. */
function routePanelHtml(r){
  if(!r || !isEquity(r) || hardSuppressed(r)) return '';
  var why = routeBlock(r), x = routeOf(notes[r.c] || {});
  var h = '<div class="afterlab">Next step for this equity lead</div><div id="rtbox">';
  if(why){ return h + '<div class="nc">Not routed: ' + esc(why) + '.</div></div>'; }
  var d = liveDays(r), late = (typeof d === 'number' && d < ROUTE_MAIL_MIN_DAYS);
  if(x) h += '<div class="mut" style="font-size:12px;margin-bottom:6px">Now: <b>' + esc(ROUTE_KINDS[x.k]) + '</b>'
           + (x.done ? ' (done ' + esc(x.done) + ')' : '') + ' &middot; ' + esc(x.d || '') + (x.by ? ' by ' + esc(x.by) : '')
           + (x.auto === 'na' ? ' &middot; added automatically after the no answer' : '') + '</div>';
  h += '<div class="cbrow">'
     + '<button class="cb rt' + (x && x.k === 'mail' ? ' on' : '') + '" data-rt="mail"' + (late ? ' disabled' : '') + '>&#9993; Mail a letter</button>'
     + (r.ab ? '' : '<button class="cb rt' + (x && x.k === 'knock' ? ' on' : '') + '" data-rt="knock">&#128682; Knock</button>')
     + '<button class="cb rt' + (x && x.k === 'none' ? ' on' : '') + '" data-rt="none">Neither</button>'
     + '</div>'
     + (late ? '<div class="mut" style="font-size:12px;margin-top:6px">Sale in ' + d + ' day' + (d === 1 ? '' : 's') + ': a letter will not land in time. ' + (r.ab ? 'Absentee owner: keep calling.' : 'Knock instead.') + '</div>' : '')
     + (r.ab ? '<div class="mut" style="font-size:12px;margin-top:6px">Absentee owner: letters go to the mailing address, never a knock.</div>' : '')
     + '<button class="rtatty" data-rt="atty">They have an attorney &mdash; do not route</button>';
  return h + '</div>';
}
function routeWire(r, repaint){
  Array.prototype.forEach.call(document.querySelectorAll('[data-rt]'), function(b){
    b.onclick = function(){
      var k = b.getAttribute('data-rt');
      if(k === 'atty'){
        if(!confirm('Mark that they have an attorney? This lead will not be routed to mail or knocking on any phone.')) return;
        setRouteAtty(r); toast('Marked: has an attorney, not routed');
      } else if(setRoute(r, k)){
        toast(k === 'none' ? 'No mail or knock for this lead' : '✓ Added to the ' + (k === 'mail' ? 'mail queue' : 'knock route'));
      } else { toast('Not routed: ' + (routeBlock(r) || 'try again'), {bad:true, ms:3500}); }
      var box = $('rtbox'); if(box && box.parentNode){
        var tmp = document.createElement('div'); tmp.innerHTML = routePanelHtml(r);
        var nb = tmp.querySelector('#rtbox'); if(nb){ box.parentNode.replaceChild(nb, box); routeWire(r, repaint); }
      } else if(repaint) repaint();
    };
  });
}
function _routeItemHtml(it, kind){
  var r = it.r, x = it.x;
  var sale = (typeof it.days === 'number') ? ('sale in ' + it.days + 'd') : (r.lp ? 'no sale date' : '');
  return '<div class="regrow"><div class="regtop"><b>' + esc(r.a || r.c) + '</b><span class="regago">' + esc(sale) + '</span></div>'
    + '<div class="regsub">' + esc(r.on || r.o || '') + ' &middot; ' + esc(r.c)
    + ' &middot; routed ' + esc(x.d || '') + (x.by ? ' by ' + esc(x.by) : '')
    + (+x.kn ? ' &middot; knocked ' + (+x.kn) + 'x, no answer' : '') + '</div>'
    + ((kind === 'mail' && typeof it.days === 'number' && it.days < ROUTE_MAIL_MIN_DAYS)
        ? '<div class="nc">Too late for a letter. Move it to Knock.</div>' : '')
    + '<div class="cbrow" style="margin-top:6px">'
    + (kind === 'mail'
        ? '<button class="cb" data-rm="letter" data-c="' + esc(r.c) + '">Mailed &#10003;</button>'
          + '<button class="cb" data-rs="knock" data-c="' + esc(r.c) + '">Move to Knock</button>'
        : '<button class="cb" data-rm="door" data-c="' + esc(r.c) + '">No answer</button>'
          + '<button class="cb" data-rm="doordone" data-c="' + esc(r.c) + '">Done &#10003;</button>'
          + '<a class="cb" style="display:flex;align-items:center;justify-content:center;text-decoration:none;color:inherit" target="_blank" rel="noopener" href="https://www.google.com/maps/search/?api=1&query=' + encodeURIComponent(r.a || '') + '">Map</a>')
    + '</div></div>';
}
/* ═══════════════ NO-ANSWER TO MAIL PIPELINE (2026-11-11) ═══════════════
   Alex: "if we press no answer, like it sends that prospect directly towards a pipeline where we mail
   ... a whole page like specifically for mailing ... keep everything organized ... mark it up as a
   prompt so we can send it to you or any other agentic model. So it could dispute it with us."
   His decisions the same day: the FIRST No answer or voicemail on a verified-equity lead routes it;
   letters go out hand-written AND Lob printed; absentee owners are mailed at the owner's mailing
   address (r.ma); one letter per lead; the board Mail batch is verified equity only.
   - noAnswerRoute() runs inside logOutcome's save. It writes the same n.route unit the after-call
     buttons write (newest ts wins on every merge), tagged auto:'na' with the miss count and the number's
     source. It never overrides a route a person chose, never routes a lead that already got a letter,
     never counts a miss on a relative / not-sure line, and never routes past routeBlock().
   - Inside 7 days of the sale an owner-occupied lead goes to Knock; an absentee one is never knocked.
   - "Mailed" sets a follow-up call date (mailed + 6 days) unless an earlier one is set. Ten days after
     mailing, a still-unreached owner-occupied lead moves to Knock (routeAdvance, on opening the page).
   - prospectRecord() is computed, not stored: every phone, the laptop and the board build the same one.
     The AI copy leaves out full phone numbers, email addresses, the owner's last name and any equity
     figure that may not be quoted.
   Nothing here sends, mails, prints or spends. Letters print on the laptop:
   python bsg_mail_campaign.py --from-route, which re-checks opt-out, stay and diligence at print time. */
var MAIL_AFTER_MISSES = 1;
var MAIL_FOLLOWUP_DAYS = 6;
var MAIL_KNOCK_AFTER_DAYS = 10;
var MAIL_LEFT_DAYS = 14;
var MAIL_POSTAGE = 0.88;
/* Alex's weekly targets for his seat (2026-11-11). Every seat sees these until a seat has its own. */
var WEEK_TARGETS = {dials:625, doors:10, letters:10};
var SX_WORD = {t:'skip-trace number', w:'Whitepages owner number', h:'Whitepages household number',
               n:'Whitepages name-match number', p:'pasted Whitepages number'};
var REACHED_OC = {talked:1, callback:1, appt:1};
var _LAST_AUTO = null, _RTAB = 'mail', _MAILCK = {}, _GK_CB = null;
function _ymd(t){ var d = new Date(t); return d.getFullYear() + '-' + String(d.getMonth()+1).padStart(2,'0') + '-' + String(d.getDate()).padStart(2,'0'); }
function _ymdAdd(ymd, k){
  var m = String(ymd || '').match(/^(\d{4})-(\d{2})-(\d{2})/); if(!m) return '';
  return _ymd(new Date(+m[1], +m[2]-1, +m[3] + k, 12).getTime());
}
function _ymdDiff(a, b){   /* b minus a, in whole days */
  var x = String(a || '').match(/^(\d{4})-(\d{2})-(\d{2})/), y = String(b || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  if(!x || !y) return null;
  return Math.round((new Date(+y[1], +y[2]-1, +y[3], 12) - new Date(+x[1], +x[2]-1, +x[3], 12)) / 864e5);
}
function _md(ymd){ var m = String(ymd || '').match(/^\d{4}-(\d{2})-(\d{2})/); return m ? m[1] + '-' + m[2] : ''; }
function _hm(t){ if(!t) return ''; var d = new Date(+t); return String(d.getHours()).padStart(2,'0') + ':' + String(d.getMinutes()).padStart(2,'0'); }
/* Which source a dialed number came from: 't' skip trace, 'w' / 'h' / 'n' Whitepages, 'p' pasted. */
function numSrc(r, digits){
  var d = _lkDigits(digits); if(!d || !r) return '';
  var p = r.p || [];
  for(var k = 0; k < p.length; k++){
    if(_lkDigits(p[k]) !== d) continue;
    var tag = (r.ps || [])[k];
    if(tag === 'wpm' || tag === 'wpr') return 'p';
    var ch = String(r.sx || '').charAt(k);
    if(ch) return ch;
    break;
  }
  if(wpmNums(r.c).indexOf(d) >= 0 || r.nl) return 'p';
  return 't';
}
function ownerMisses(n){
  var k = 0;
  ((n && n.dials) || []).forEach(function(d){ if(d && !d.rel && (d.oc === 'noanswer' || d.oc === 'voicemail')) k++; });
  return k;
}
/* When the owner was last reached (talked, callback, appointment on the owner's line). 0 = never. */
function reachedAt(n){
  var t = 0;
  ((n && n.dials) || []).forEach(function(d){ if(d && !d.rel && !d.gk && REACHED_OC[d.oc]) t = Math.max(t, +d.tsu || 1); });
  return t;
}
/* The SMS booking design's state (n.book), read only. */
function bookOpen(n){ var b = n && n.book; return !!(b && typeof b === 'object' && (b.state === 'proposed' || b.state === 'booked')); }
function letterSent(n){ return ((n && n.touches) || []).some(function(t){ return t && t.ch === 'letter'; }); }
function _rowsByC(){
  var byC = {};
  (ROWS || []).forEach(function(r){ if(r && r.c && !byC[r.c]) byC[r.c] = r; });
  try{ (COV || []).forEach(function(r){ if(r && r.lk && r.c && !byC[r.c]) byC[r.c] = lkAsDial(r, ''); }); }catch(e){}
  return byC;
}
/* -> 'mail' | 'knock' | '' . Writes n.route; the caller (logOutcome) saves. */
function noAnswerRoute(r, ok, digits){
  if(ok !== 'noanswer' && ok !== 'voicemail') return '';
  if(!r || !r.c) return '';
  var n = notes[r.c] = notes[r.c] || {status:'', note:''};
  if(routeOf(n) || letterSent(n)) return '';          /* a person's choice stands; one letter per lead */
  if(relKindNum(r.c, digits)) return '';              /* not the owner's line */
  if(routeBlock(r)) return '';                        /* equity lane, opt-out, DNC, no, attorney */
  if(reachedAt(n) || bookOpen(n)) return '';          /* reached: the booking flow owns it */
  var mc = ownerMisses(n);
  if(mc < MAIL_AFTER_MISSES) return '';
  var days = liveDays(r), k = '';
  if(typeof days !== 'number' || days >= ROUTE_MAIL_MIN_DAYS) k = 'mail';
  else if(days >= 0 && !r.ab) k = 'knock';            /* absentee: the owner does not live there */
  if(!k) return '';
  var x = {k:k, d:today(), ts:Date.now(), by:caller(), auto:'na', mc:mc};
  var sx = numSrc(r, digits); if(sx) x.sx = sx;
  n.route = x;
  return k;
}
/* Why a routed lead has left the pipeline even though routeBlock() still allows it. */
function routeLeftWhy(n, x){
  if(!x) return '';
  if(reachedAt(n) > (+x.ts || 0)) return 'reached on the phone';
  if(bookOpen(n)) return 'booking open';
  return '';
}
/* Where the letter goes: the property for an owner who lives there, the mailing address for an absentee
   owner (Alex's decision 3). {to, why}; why '' = mailable. */
function mailTo(r){
  if(!r) return {to:'', why:'not on the call list'};
  if(r.ab){
    if(r.ma && /\d/.test(r.ma)) return {to:r.ma, why:'', abs:1};
    return {to:'', why:'absentee owner, no mailing address on file'};
  }
  if(r.a && /^\s*\d+\s+\S/.test(r.a)) return {to:r.a, why:''};
  return {to:'', why:'no property street on file'};
}
/* Opening the Mail page moves what the calendar moved: a mail lead whose sale came inside 7 days goes to
   Knock (owner-occupied only), and a mailed lead still unreached 10 days later goes to Knock. */
function routeAdvance(){
  var byC = _rowsByC(), t = today(), moved = 0;
  Object.keys(notes || {}).forEach(function(c){
    if(c.charAt(0) === '@' || c.charAt(0) === '#') return;
    var n = notes[c], x = routeOf(n);
    if(!x || x.k !== 'mail') return;
    var r = byC[c] || null;
    if(!r || r.ab || routeBlock(r) || routeLeftWhy(n, x)) return;
    var days = liveDays(r), why = '';
    if(!x.done && typeof days === 'number' && days >= 0 && days < ROUTE_MAIL_MIN_DAYS) why = 'late';
    else if(x.done && x.dk === 'letter' && (typeof days !== 'number' || days >= 0)
            && (_ymdDiff(x.done, t) || 0) >= MAIL_KNOCK_AFTER_DAYS) why = 'unreached';
    if(!why) return;
    n.route = {k:'knock', d:t, ts:Date.now(), by:caller(), auto:why, from:'mail', mailed:x.done || ''};
    moved++;
  });
  if(moved){ try{ _FCGEN++; }catch(e){} saveNotes(); try{ queueSync(); }catch(e){} }
  return moved;
}
function _whyLine(x){
  if(!x) return '';
  if(x.auto === 'na') return 'No answer x' + (+x.mc || 1) + ' on ' + _md(x.d) + (x.sx && SX_WORD[x.sx] ? ', ' + SX_WORD[x.sx] : '');
  if(x.auto === 'late') return 'Moved from mail on ' + _md(x.d) + ': sale inside ' + ROUTE_MAIL_MIN_DAYS + ' days';
  if(x.auto === 'unreached') return 'Mailed ' + _md(x.mailed) + ', still unreached after ' + MAIL_KNOCK_AFTER_DAYS + ' days';
  return 'Routed by ' + (x.by || 'a teammate') + ' on ' + _md(x.d);
}
/* The Mail page's five sections. */
function mailLists(){
  var byC = _rowsByC(), t = today(), now = Date.now();
  var ready = [], blocked = [], mailed = [], left = [];
  Object.keys(notes || {}).forEach(function(c){
    if(c.charAt(0) === '@' || c.charAt(0) === '#') return;
    var n = notes[c], x = routeOf(n);
    if(!x || x.k === 'none') return;
    var r = byC[c] || null, gone = routeBlock(r) || routeLeftWhy(n, x);
    var it = {c:c, r:r, x:x, n:n, days:r ? liveDays(r) : null};
    if(gone){
      var when = Math.max(+x.ts || 0, reachedAt(n));
      if(now - when <= MAIL_LEFT_DAYS * 864e5){ it.why = gone; left.push(it); }
      return;
    }
    if(x.k !== 'mail') return;
    if(x.done){
      if(x.dk !== 'letter') return;
      it.fu = _ymdAdd(x.done, MAIL_FOLLOWUP_DAYS); it.due = it.fu <= t;
      mailed.push(it); return;
    }
    if(typeof it.days === 'number' && it.days < ROUTE_MAIL_MIN_DAYS){
      it.why = 'sale in ' + it.days + ' day' + (it.days === 1 ? '' : 's') + ': too late for a letter'
             + (r.ab ? ' (absentee, keep calling)' : '');
      blocked.push(it); return;
    }
    var m = mailTo(r);
    if(m.why){ it.why = m.why; blocked.push(it); return; }
    it.to = m.to; it.abs = !!m.abs;
    ready.push(it);
  });
  var dk = function(it){ return (typeof it.days === 'number') ? it.days : 99999; };
  [ready, blocked].forEach(function(L){ L.sort(function(a, b){ return dk(a) - dk(b); }); });
  mailed.sort(function(a, b){ return a.fu < b.fu ? -1 : a.fu > b.fu ? 1 : 0; });
  left.sort(function(a, b){ return (+b.x.ts || 0) - (+a.x.ts || 0); });
  var unver = 0;
  (ROWS || []).forEach(function(r){
    if(!r || !r.c || isEquity(r)) return;
    var n = notes[r.c];
    if(n && ownerMisses(n) >= 1 && !reachedAt(n) && !hardSuppressed(r)) unver++;
  });
  return {ready:ready, blocked:blocked, mailed:mailed, left:left, unverified:unver};
}
/* ---------------- the prospect record ---------------- */
function _firstLast(r){
  var w = String((r && (r.on || r.o)) || '').replace(/\s+/g, ' ').trim().split(' ').filter(Boolean);
  if(!w.length) return 'Owner name not on file';
  return w.length === 1 ? w[0] : (w[0] + ' ' + w[w.length - 1].charAt(0).toUpperCase() + '.');
}
function _ocWord(k){ for(var j = 0; j < (OUTCOMES || []).length; j++){ if(OUTCOMES[j].k === k) return OUTCOMES[j].t; } return k || 'called'; }
function _countyWord(ct){ return ct === 'BR' ? 'Broward' : ct === 'PA' ? 'Palm Beach' : 'Miami-Dade'; }
function recTimeline(c, r, ai){
  var n = notes[c] || {}, L = [];
  (n.dials || []).forEach(function(d){
    if(!d || d.oc === 'pending' || d.oc === 'redial') return;
    var num = (d.sx && SX_WORD[d.sx] ? SX_WORD[d.sx] : 'number') + ' ...' + (d.ph4 || '????');
    L.push({t:+d.tsu || 0, d:d.d, who:d.by || '', what:_ocWord(d.oc) + ', ' + num + (d.rel ? ' (relative line)' : '')});
  });
  (n.touches || []).forEach(function(x){
    if(!x || x.ch === 'call' || x.ch === 'worker') return;
    L.push({t:+x.tsu || 0, d:x.d, who:x.by || '', what:(x.ch === 'letter' ? 'Letter' : x.ch === 'door' ? 'Door' : x.ch === 'text' ? 'Text'
            : x.ch === 'email' ? 'Email' : x.ch) + ': ' + String(x.out || '').slice(0, 80)});
  });
  var x = routeOf(n);
  if(x){
    var dd = r ? liveDays(r) : null;
    L.push({t:+x.ts || 0, d:x.d, who:x.auto ? 'auto' : (x.by || ''),
            what:(x.auto ? 'Routed to ' : 'Routed to ') + (x.k === 'mail' ? 'mail' : x.k === 'knock' ? 'knock' : 'neither')
              + ' (' + _whyLine(x) + (typeof dd === 'number' && x.auto === 'na' ? ', sale in ' + dd + ' days' : '') + ')'
              + (x.why ? ': ' + x.why : '')});
  }
  if(n.atty) L.push({t:0, d:n.atty, who:'', what:'Marked: has an attorney'});
  if(n.next) L.push({t:+n.nextTs || 0, d:n.next, who:'', what:'Next call date set: ' + n.next});
  if(n.book && typeof n.book === 'object' && n.book.state) L.push({t:+n.book.ts || 0, d:n.book.d || '', who:'', what:'Booking: ' + n.book.state});
  Object.keys(n.stageAt || {}).forEach(function(s){ L.push({t:0, d:n.stageAt[s], who:'', what:'Stage: ' + s}); });
  L.sort(function(a, b){
    var ka = (a.d || '') + (a.t ? _hm(a.t) : '00:00'), kb = (b.d || '') + (b.t ? _hm(b.t) : '00:00');
    return ka < kb ? -1 : ka > kb ? 1 : (a.t - b.t);
  });
  return L.map(function(e){ return _md(e.d) + ' ' + (e.t ? _hm(e.t) : '     ') + ' ' + (e.who || '-') + '  ' + e.what; });
}
function recHolds(r, n){
  var H = [];
  if(!r){ H.push('Not on this build\'s call list (a hold, a stay or removed)'); return H; }
  var h = hardSuppressed(r); if(h) H.push('Do not contact: ' + h);
  if(noState(r).soft) H.push('Said not interested (soft no)');
  if(routeAtty(r)) H.push('Has an attorney: no mail, no knock');
  if(r.bq) H.push('Bankruptcy not checked: ask first');
  if(r.ab) H.push('Absentee owner: call and mail, do not knock');
  var tc = 0; try{ tc = _tele24n(n || {}); }catch(e){}
  if(tc) H.push(tc + ' call or text touch' + (tc === 1 ? '' : 'es') + ' in the last 24 hours');
  return H;
}
/* {s, why, s2, why2}: CLOSED | URGENT | MAIL | KNOCK | CALL | WAIT. */
function nextAct(r, n){
  n = n || {};
  if(!r) return {s:'CLOSED', why:'no longer on the call list (hold, stay or removed)'};
  var b = routeBlock(r);
  if(b && b !== 'not in the Has equity lane') return {s:'CLOSED', why:b};
  if(String(n.status || '') === 'Dead') return {s:'CLOSED', why:'marked Dead'};
  var days = liveDays(r);
  if(typeof days === 'number' && days < 0) return {s:'CLOSED', why:'sale date passed or held'};
  var t = today(), now = Date.now(), reached = reachedAt(n), x = routeOf(n), C = [];
  if(n.next && n.next <= t) C.push({s:'URGENT', why:(n.next < t ? 'call date overdue since ' : 'call due today, ') + _md(n.next)});
  else if(n.status === 'Appointment' && n.nextStep && n.nextStep.date && (_ymdDiff(t, n.nextStep.date) || 0) <= 2)
    C.push({s:'URGENT', why:'appointment step ' + _md(n.nextStep.date) + ': ' + (n.nextStep.what || 'next step')});
  else if(typeof days === 'number' && days <= 7 && !reached) C.push({s:'URGENT', why:'Sale in ' + days + ' day' + (days === 1 ? '' : 's') + ', not reached'});
  var open = x && !x.done && !routeLeftWhy(n, x) && !b;
  if(open && x.k === 'mail'){
    var m = mailTo(r);
    if(!(typeof days === 'number' && days < ROUTE_MAIL_MIN_DAYS) && !m.why)
      C.push({s:'MAIL', why:_whyLine(x) + (typeof days === 'number' ? ', sale in ' + days + ' days' : '') + (m.abs ? ', to the mailing address' : '')});
  }
  if(open && x.k === 'knock' && !r.ab) C.push({s:'KNOCK', why:_whyLine(x)});
  var dl = (n.dials || []).filter(function(d){ return d && d.oc !== 'pending' && d.oc !== 'redial'; });
  var last = dl[dl.length - 1], cool = last ? (+last.tsu || 0) + (+n.cooldownH || 24) * 3600e3 : 0;
  if(!last) C.push({s:'CALL', why:'not dialed yet'});
  else if(cool <= now) C.push({s:'CALL', why:'Last ' + _ocWord(last.oc).toLowerCase() + ' ' + Math.round((now - (+last.tsu || now)) / 3600e3) + ' h ago'});
  if(x && x.done && x.dk === 'letter'){
    var fu = _ymdAdd(x.done, MAIL_FOLLOWUP_DAYS);
    if(fu > t) C.push({s:'WAIT', why:'Letter mailed ' + _md(x.done) + ', follow-up call ' + _md(fu)});
  }
  if(last && cool > now) C.push({s:'WAIT', why:_ocWord(last.oc) + ' ' + Math.round((now - (+last.tsu || now)) / 3600e3) + ' h ago, next call after the cooldown'});
  var ord = {URGENT:0, MAIL:1, KNOCK:2, CALL:3, WAIT:4};
  C.sort(function(a, b){ return ord[a.s] - ord[b.s]; });
  if(!C.length) return {s:'WAIT', why:'nothing due'};
  var out = {s:C[0].s, why:C[0].why};
  for(var k = 1; k < C.length; k++){ if(C[k].s !== C[0].s){ out.s2 = C[k].s; out.why2 = C[k].why; break; } }
  return out;
}
function prospectFacts(c, r){
  var n = notes[c] || {}, d = r ? liveDays(r) : null, L = [];
  L.push('Case ' + c + (r ? ', ' + _countyWord(r.ct) : '') + (r && r.a ? ', ' + r.a : ''));
  L.push('Owner: ' + _firstLast(r) + (r ? (r.ab ? ', absentee (does not live there)' : ', lives there') : ''));
  L.push('Sale: ' + (typeof d === 'number' ? (r.x || '') + ' (' + d + ' days)' : (r && r.lp ? 'none set (lis pendens)' : 'not known'))
         + (r && r.dk && r.dk.s ? ', docket status ' + r.dk.s : ''));
  var e = r && r.eqc;
  L.push('Equity: ' + (r && isEquity(r) ? 'verified' : 'not verified') + (e && e.lb ? ' (' + e.lb + ')' : '')
         + (e && e.q && e.n ? ', net about ' + _eqUsd(e.n) + ' (internal only, never said or written to the homeowner)' : ''));
  return L;
}
function prospectPrompt(c){
  var byC = _rowsByC(), r = byC[c] || null, n = notes[c] || {}, a = nextAct(r, n);
  var H = recHolds(r, n), T = recTimeline(c, r, true);
  return 'You are reviewing one foreclosure prospect for a small Miami real-estate team (BSG). Challenge our plan.\n\n'
    + 'Rules we follow (do not suggest breaking them):\n'
    + '- Mail and door knocks go only to verified-equity leads. No equity number or dollar figure is ever said or written to the homeowner.\n'
    + '- Anyone who says stop, no, or wrong number is never contacted again on any channel.\n'
    + '- Letters carry the required MARS disclosures and our opt-out line. Doors 9 AM to 7 PM, never Sunday.\n'
    + '- Texts and calls: at most 3 per person in 24 hours; texts only after a call reached them.\n\n'
    + 'Facts (from our records, as of ' + today() + ' ' + _hm(Date.now()) + '):\n'
    + prospectFacts(c, r).join('\n') + '\n'
    + 'Timeline:\n' + (T.length ? T.join('\n') : '(nothing logged yet)') + '\n'
    + 'Holds: ' + (H.length ? H.join('; ') : 'none') + '\n\n'
    + 'Our next action: ' + a.s + ' because ' + a.why + (a.s2 ? '. Then ' + a.s2 + ': ' + a.why2 : '') + '.\n\n'
    + 'Questions:\n1. Is that the right next action? If not, what and why?\n2. What are we missing or assuming?\n'
    + '3. What is the biggest risk with this prospect right now?\n'
    + 'Say which of your points are facts from above and which are your guesses.\n';
}
/* Every open prospect in Mail, Knock and URGENT, most urgent first, at most 25. */
function pipelineItems(){
  var byC = _rowsByC(), out = [];
  Object.keys(byC).forEach(function(c){
    var r = byC[c], n = notes[c];
    if(!n) return;
    var a = nextAct(r, n);
    if(a.s !== 'URGENT' && a.s !== 'MAIL' && a.s !== 'KNOCK') return;
    out.push({c:c, r:r, a:a, days:liveDays(r)});
  });
  var ord = {URGENT:0, KNOCK:1, MAIL:2};
  out.sort(function(x, y){
    if(ord[x.a.s] !== ord[y.a.s]) return ord[x.a.s] - ord[y.a.s];
    return ((typeof x.days === 'number') ? x.days : 99999) - ((typeof y.days === 'number') ? y.days : 99999);
  });
  return out.slice(0, 25);
}
function pipelinePrompt(){
  var P = pipelineItems();
  var blocks = P.map(function(it, i){
    var T = recTimeline(it.c, it.r, true);
    return (i + 1) + '. ' + prospectFacts(it.c, it.r).join(' | ') + '\n'
      + '   Last steps: ' + (T.length ? T.slice(-4).join(' / ') : 'nothing logged') + '\n'
      + '   Holds: ' + (recHolds(it.r, notes[it.c]).join('; ') || 'none') + '\n'
      + '   Our next action: ' + it.a.s + ' because ' + it.a.why;
  });
  return 'You are reviewing the open foreclosure pipeline of a small Miami real-estate team (BSG). Challenge our plan.\n\n'
    + 'Rules we follow (do not suggest breaking them):\n'
    + '- Mail and door knocks go only to verified-equity leads. No equity number or dollar figure is ever said or written to the homeowner.\n'
    + '- Anyone who says stop, no, or wrong number is never contacted again on any channel.\n'
    + '- Letters carry the required MARS disclosures and our opt-out line. Doors 9 AM to 7 PM, never Sunday.\n'
    + '- Texts and calls: at most 3 per person in 24 hours; texts only after a call reached them.\n\n'
    + 'Open prospects (from our records, as of ' + today() + ' ' + _hm(Date.now()) + '), most urgent first:\n'
    + (blocks.length ? blocks.join('\n') : '(none open)') + '\n\n'
    + 'Questions:\n1. Which of these next actions would you change, and why?\n2. Who should we work first today?\n'
    + '3. What are we missing or assuming?\nSay which of your points are facts from above and which are your guesses.\n';
}
function _copyOut(text, msg){
  var done = function(){ toast(msg || 'Copied'); };
  try{
    if(navigator.clipboard && navigator.clipboard.writeText){ navigator.clipboard.writeText(text).then(done, function(){
      try{ if(navigator.share){ navigator.share({text:text}); return; } }catch(e){} prompt('Copy this:', text); }); }
    else if(navigator.share) navigator.share({text:text});
    else prompt('Copy this:', text);
  }catch(e){ prompt('Copy this:', text); }
}
/* ---------------- weekly scorecard (the podcast's Friday KPI review) ---------------- */
function _weekStart(ymd){
  var m = String(ymd).match(/^(\d{4})-(\d{2})-(\d{2})/), d = new Date(+m[1], +m[2]-1, +m[3], 12);
  var back = (d.getDay() + 6) % 7;                 /* Monday = 0 */
  return _ymd(d.getTime() - back * 864e5);
}
function weekStats(nts, nowMs){
  var t = _ymd(nowMs || Date.now()), w0 = _weekStart(t), w1 = _ymdAdd(w0, -7), wEnd = _ymdAdd(w0, 7);
  var blank = function(){ return {dials:0, conversations:0, appointments:0, letters:0, doors:0, offers:0, contracts:0, closed:0}; };
  var S = {}, cell = function(seat, wk){ var s = S[seat] = S[seat] || {cur:blank(), prev:blank()}; return s[wk]; };
  var wkOf = function(d){ return (!d || d < w1 || d >= wEnd) ? '' : (d >= w0 ? 'cur' : 'prev'); };
  Object.keys(nts || {}).forEach(function(k){
    if(k.charAt(0) === '@' || k.charAt(0) === '#') return;
    var n = nts[k]; if(!n || typeof n !== 'object') return;
    var dl = n.dials || [];
    for(var i = 0; i < dl.length; i++){
      var d = dl[i]; if(!d || typeof d !== 'object' || !d.d) continue;
      var wk = wkOf(d.d); if(!wk) continue;
      var r = cell(d.by || '', wk), oc = d.oc || '';
      if(oc === 'pending' || oc === 'redial'){
        var resolved = false;
        for(var j = i + 1; j < dl.length; j++){ if(dl[j] && dl[j].d === d.d && dl[j].oc !== 'pending' && dl[j].oc !== 'redial'){ resolved = true; break; } }
        if(!resolved) r.dials++;
        continue;
      }
      r.dials++;
      if(REACHED_OC[oc] && !d.gk && !d.rel) r.conversations++;
      if(oc === 'appt') r.appointments++;
    }
    (n.touches || []).forEach(function(x){
      if(!x || (x.ch !== 'letter' && x.ch !== 'door')) return;
      var wk = wkOf(x.d); if(!wk) return;
      cell(x.by || '', wk)[x.ch === 'letter' ? 'letters' : 'doors']++;
    });
    var sa = n.stageAt || {};
    [['Offer made', 'offers'], ['Under contract', 'contracts'], ['CLOSED', 'closed']].forEach(function(p){
      var wk = wkOf(sa[p[0]]); if(wk) cell('', wk)[p[1]]++;
    });
  });
  var tot = {cur:blank(), prev:blank()};
  Object.keys(S).forEach(function(s){ ['cur', 'prev'].forEach(function(wk){ for(var f in tot[wk]) tot[wk][f] += S[s][wk][f]; }); });
  return {week:w0, last:w1, seats:S, total:tot, friday:new Date(nowMs || Date.now()).getDay() === 5};
}
var WEEK_COLS = ['dials', 'conversations', 'appointments', 'letters', 'doors', 'offers', 'contracts', 'closed'];
var WEEK_NOTE = 'DealFlow weekly scorecard, Monday to Sunday, counts only. dials = logged outcomes plus dials with no outcome tapped. '
  + 'conversations = talked, callback or appointment on the owner\'s line (not a gatekeeper\'s callback). letters / doors = letters marked mailed and doors knocked. '
  + 'offers / contracts / closed = leads that reached that stage this week (team total, no seat). '
  + 'Ratios are shown only when the lower number is at least 10.';
function weekText(W){
  var line = function(lab, s){ return lab + ': ' + WEEK_COLS.map(function(f){ return f + ' ' + s.cur[f] + ' (last week ' + s.prev[f] + ')'; }).join(', '); };
  var L = [WEEK_NOTE, '', 'Week of ' + W.week + '. Targets per seat: dials ' + WEEK_TARGETS.dials + ', doors ' + WEEK_TARGETS.doors + ', letters ' + WEEK_TARGETS.letters + '.'];
  Object.keys(W.seats).sort().forEach(function(s){ if(s) L.push(line('Seat ' + s, W.seats[s])); });
  L.push(line('Team', W.total));
  var c = W.total.cur, R = [];
  if(c.conversations >= 10) R.push('dials per conversation ' + (c.dials / c.conversations).toFixed(1));
  if(c.appointments >= 10) R.push('conversations per appointment ' + (c.conversations / c.appointments).toFixed(1));
  if(c.contracts >= 10) R.push('appointments per contract ' + (c.appointments / c.contracts).toFixed(1));
  if(R.length) L.push('Ratios: ' + R.join(', '));
  L.push('', 'Question: what is the one activity number we let slip, and what should we do about it next week? '
    + 'Say which of your points are facts from above and which are your guesses.');
  return L.join('\n');
}
/* ---------------- screens ---------------- */
function _mailRowHtml(it, sect){
  var r = it.r, x = it.x, nm = r ? esc(r.on || r.o || '') : '';
  var sale = (typeof it.days === 'number') ? ('sale in ' + it.days + 'd') : (r && r.lp ? 'no sale date' : '');
  var h = '<div class="regrow"><div class="regtop">'
    + (sect === 'ready' ? '<label style="display:flex;gap:8px;align-items:center"><input type="checkbox" data-ck="' + esc(it.c) + '"' + (_MAILCK[it.c] === false ? '' : ' checked') + '>' : '')
    + '<b>' + esc((r && r.a) || it.c) + '</b>' + (sect === 'ready' ? '</label>' : '')
    + '<span class="regago">' + esc(sale) + '</span></div>'
    + '<div class="regsub">' + nm + (nm ? ' &middot; ' : '') + esc(it.c) + '</div>';
  if(sect === 'ready'){
    h += '<div class="regsub">' + esc(_whyLine(x)) + '</div>'
       + (it.abs ? '<div class="regsub">Absentee: mail to ' + esc(it.to) + '</div>' : '')
       + '<div class="cbrow" style="margin-top:6px">'
       + '<button class="cb" data-rm="letter" data-c="' + esc(it.c) + '">Mailed &#10003;</button>'
       + (r && !r.ab ? '<button class="cb" data-rs="knock" data-c="' + esc(it.c) + '">Move to Knock</button>' : '')
       + '<button class="cb" data-rn="1" data-c="' + esc(it.c) + '">Not mailing</button>'
       + '<button class="cb" data-rec="' + esc(it.c) + '">Record</button></div>';
  } else if(sect === 'blocked'){
    h += '<div class="nc">' + esc(it.why) + '</div><div class="cbrow" style="margin-top:6px">'
       + (r && !r.ab && typeof it.days === 'number' && it.days >= 0 ? '<button class="cb" data-rs="knock" data-c="' + esc(it.c) + '">Move to Knock</button>' : '')
       + '<button class="cb" data-rec="' + esc(it.c) + '">Record</button></div>';
  } else if(sect === 'mailed'){
    h += '<div class="regsub"' + (it.due ? ' style="color:var(--gold)"' : '') + '>Mailed ' + esc(_md(x.done)) + (x.how === 'lob' ? ' (printed)' : ' (hand-written)')
       + (x.mby ? ' by ' + esc(x.mby) : '') + ' &middot; follow-up call ' + esc(_md(it.fu)) + (it.due ? ', due now' : '') + '</div>'
       + '<div class="cbrow" style="margin-top:6px"><button class="cb" data-rec="' + esc(it.c) + '">Record</button></div>';
  } else {
    h += '<div class="regsub">Left: ' + esc(it.why) + ' &middot; routed ' + esc(_md(x.d)) + '</div>';
  }
  return h + '</div>';
}
function screenRoutes(){
  _sideEnter();
  SCREEN = 'routes';
  try{ routeAdvance(); }catch(e){}
  var dc = doorClock();
  var tabs = '<div class="cbrow" style="margin-bottom:10px">'
    + '<button class="cb' + (_RTAB === 'mail' ? ' on' : '') + '" data-tab="mail">&#9993; Mail</button>'
    + '<button class="cb' + (_RTAB === 'knock' ? ' on' : '') + '" data-tab="knock">&#128682; Knock</button></div>';
  var W = weekStats(notes, Date.now()), me = caller(), mine = (W.seats[me || ''] || {cur:{letters:0, doors:0}}).cur;
  var body = '';
  if(_RTAB === 'mail'){
    var M = mailLists(), nck = M.ready.filter(function(it){ return _MAILCK[it.c] !== false; }).length;
    var sect = function(title, L, kind, empty){
      return '<div class="band" style="margin-top:12px"><div class="bl">' + title + ' &middot; ' + L.length + '</div></div>'
        + '<div class="reglist">' + (L.length ? L.map(function(it){ return _mailRowHtml(it, kind); }).join('')
          : '<div class="regsub" style="padding:8px 2px">' + empty + '</div>') + '</div>';
    };
    body = '<div class="band"><div class="bl">MAIL</div>'
      + '<div class="regsub">Sealed letter, never a postcard. The first No answer or voicemail on a verified-equity lead lands here. '
      + 'Letters print on the laptop and every check runs again at print time.</div>'
      + '<div class="regsub" style="margin-top:6px">This week' + (me ? ' (' + esc(me) + ')' : '') + ': letters ' + mine.letters + ' of ' + WEEK_TARGETS.letters
      + ' &middot; doors ' + mine.doors + ' of ' + WEEK_TARGETS.doors + '</div></div>'
      + '<button class="ghost" id="mlai" style="margin-top:8px">Copy pipeline for AI</button>'
      + '<button class="ghost" id="mlprint" style="margin-top:8px">Print on the laptop</button>'
      + '<div id="mlcmd"></div>'
      + sect('READY TO MAIL', M.ready, 'ready', 'Nothing to mail. A No answer on a verified-equity lead lands here.')
      + (M.ready.length ? '<div class="regsub">' + nck + ' checked &middot; postage about $' + (nck * MAIL_POSTAGE).toFixed(2) + '</div>'
         + '<button class="big" id="mlall" style="margin-top:8px">Mark checked as mailed (hand-written)</button>'
         + '<button class="ghost" id="mlallp" style="margin-top:8px">Mark checked as mailed (printed)</button>' : '')
      + sect('BLOCKED', M.blocked, 'blocked', 'Nothing blocked.')
      + sect('MAILED, WAITING', M.mailed, 'mailed', 'No letters out.')
      + sect('LEFT THE PIPELINE (' + MAIL_LEFT_DAYS + ' DAYS)', M.left, 'left', 'Nobody left in the last ' + MAIL_LEFT_DAYS + ' days.')
      + '<div class="regsub" style="margin-top:12px">Unreachable, equity not verified: ' + M.unverified + '. These are not mailed or knocked.</div>';
  } else {
    var L = routeLists(), nK = L.knock.reduce(function(s, G){ return s + G.items.length; }, 0);
    var knockH = L.knock.length ? L.knock.map(function(G){
        var stops = G.items.slice(0, 10).map(function(it){ return it.r.a || ''; }).filter(Boolean);
        var mapU = stops.length ? ('https://www.google.com/maps/dir/?api=1&travelmode=driving&destination=' + encodeURIComponent(stops[stops.length - 1])
          + (stops.length > 1 ? '&waypoints=' + encodeURIComponent(stops.slice(0, -1).join('|')) : '')) : '';
        return '<div class="afterlab">' + esc(G.city) + ' &middot; ' + G.items.length + (G.co === 'MI' ? '' : ' &middot; ' + esc(G.co === 'BR' ? 'Broward' : G.co === 'PA' ? 'Palm Beach' : G.co)) + '</div>'
          + (mapU ? '<a class="rtmap" target="_blank" rel="noopener" href="' + mapU + '">Open ' + esc(G.city) + ' route in Maps (' + stops.length + ' stop' + (stops.length === 1 ? '' : 's') + ')</a>' : '')
          + G.items.map(function(it){ return _routeItemHtml(it, 'knock'); }).join('');
      }).join('')
      : '<div class="regsub" style="padding:10px 2px">Nothing to knock. Equity leads you route to Knock land here.</div>';
    body = '<div class="band"><div class="bl">KNOCK ROUTE &middot; ' + nK + '</div>'
      + '<div class="regsub">Doors 9 AM to 7 PM, never Sunday. Skip any house with a No Soliciting sign and any gated community. Absentee owners are never knocked.</div>'
      + '<div class="regsub" style="margin-top:6px">Doors this week' + (me ? ' (' + esc(me) + ')' : '') + ': ' + mine.doors + ' of ' + WEEK_TARGETS.doors + '</div>'
      + (dc.ok ? '' : '<div class="nc" style="margin-top:6px">' + (dc.sun ? 'Sunday: no doors today.' : 'Outside door hours right now.') + '</div>')
      + '</div><div class="reglist">' + knockH + '</div>'
      + (L.blocked.length ? '<div class="regsub" style="margin-top:10px">' + L.blocked.length + ' routed lead' + (L.blocked.length === 1 ? '' : 's') + ' dropped: reached, opted out, said no, has an attorney, on hold or off the list.</div>' : '');
  }
  $('app').innerHTML = head() + '<div class="card">' + tabs + body
    + '<button class="big" id="rtback" style="margin-top:14px">&larr; Back to the queue</button>'
    + '</div><div class="sheetpad"></div>';
  var byC = _rowsByC();
  Array.prototype.forEach.call(document.querySelectorAll('[data-tab]'), function(b){
    b.onclick = function(){ _RTAB = b.getAttribute('data-tab'); screenRoutes(); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('[data-ck]'), function(b){
    b.onchange = function(){ _MAILCK[b.getAttribute('data-ck')] = !!b.checked; screenRoutes(); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('[data-rm]'), function(b){
    b.onclick = function(){
      var r = byC[b.getAttribute('data-c')];
      if(!r || routeBlock(r)){ toast('Not on the route any more', {bad:true}); screenRoutes(); return; }
      var k = b.getAttribute('data-rm');
      if(k !== 'letter' && !doorClock().ok && !confirm('It is outside door hours (9 AM to 7 PM, never Sunday). Log this knock anyway?')) return;
      routeMark(r, k); toast(k === 'letter' ? '✓ Mailed, follow-up call in ' + MAIL_FOLLOWUP_DAYS + ' days' : k === 'door' ? 'Knock logged, stays on the route' : '✓ Done'); screenRoutes();
    };
  });
  Array.prototype.forEach.call(document.querySelectorAll('[data-rs]'), function(b){
    b.onclick = function(){ var r = byC[b.getAttribute('data-c')]; if(r && !r.ab && setRoute(r, 'knock')) toast('Moved to Knock'); screenRoutes(); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('[data-rn]'), function(b){
    b.onclick = function(){
      var r = byC[b.getAttribute('data-c')], why = prompt('Why not mail this one? (one line, kept on the lead)', '');
      if(why === null) return;
      if(r && setRoute(r, 'none')){ notes[r.c].route.why = String(why || 'not mailing').slice(0, 80); saveNotes(); try{ queueSync(); }catch(e){} toast('Off the mail list'); }
      screenRoutes();
    };
  });
  Array.prototype.forEach.call(document.querySelectorAll('[data-rec]'), function(b){
    b.onclick = function(){ screenRecord(b.getAttribute('data-rec'), 'routes'); };
  });
  var markAll = function(how){
    var M = mailLists(), L = M.ready.filter(function(it){ return _MAILCK[it.c] !== false; });
    if(!L.length){ toast('Nothing checked'); return; }
    if(!confirm('Mark ' + L.length + ' letter' + (L.length === 1 ? '' : 's') + ' as mailed (' + (how === 'lob' ? 'printed' : 'hand-written') + ')? Only do this once they are in the mailbox.')) return;
    L.forEach(function(it){ if(it.r && !routeBlock(it.r)) routeMark(it.r, 'letter', how); });
    toast('✓ ' + L.length + ' marked mailed'); screenRoutes();
  };
  if($('mlall')) $('mlall').onclick = function(){ markAll('hand'); };
  if($('mlallp')) $('mlallp').onclick = function(){ markAll('lob'); };
  if($('mlai')) $('mlai').onclick = function(){ _copyOut(pipelinePrompt(), 'Pipeline copied: paste it into Claude or another AI'); };
  if($('mlprint')) $('mlprint').onclick = function(){
    $('mlcmd').innerHTML = '<div class="refbox" style="margin-top:8px"><div class="regsub">On the laptop, after the notes sync:</div>'
      + '<pre style="white-space:pre-wrap;font-size:12px">python bsg_mail_campaign.py --from-route\npython bsg_mail_campaign.py --from-route --printed</pre>'
      + '<div class="regsub">The first prints the hand-write letters. The second prints letterhead sheets and writes the Lob queue file for '
      + 'outreach_mail.py --queue (needs the re-issued Lob key). Both re-check opt-outs, stays and diligence first.</div></div>';
  };
  $('rtback').onclick = _sideBack;
}
var _RECBACK = 'lead', _RECC = null;
function screenRecord(c, back){
  _sideEnter();
  SCREEN = 'record'; _RECC = c; _RECBACK = back || _RECBACK || 'lead';
  var byC = _rowsByC(), r = byC[c] || null, n = notes[c] || {}, a = nextAct(r, n);
  var T = recTimeline(c, r, false), H = recHolds(r, n);
  $('app').innerHTML = head() + '<div class="card">'
    + '<div class="band"><div class="bl">PROSPECT RECORD</div>'
    + '<div class="regsub">' + prospectFacts(c, r).map(esc).join('<br>') + '</div></div>'
    + '<div class="band" style="margin-top:10px"><div class="bl">NEXT: ' + esc(a.s) + '</div><div class="regsub">' + esc(a.why)
    + (a.s2 ? '<br>Then ' + esc(a.s2) + ': ' + esc(a.why2) : '') + '</div></div>'
    + '<div class="afterlab">Holds</div><div class="regsub">' + (H.length ? H.map(esc).join('<br>') : 'None') + '</div>'
    + '<div class="afterlab">Timeline</div><pre style="white-space:pre-wrap;font-size:12px;line-height:1.5">' + (T.length ? T.map(esc).join('\n') : 'Nothing logged yet.') + '</pre>'
    + '<div class="regsub"><b>No equity figure is ever said or written to the homeowner.</b></div>'
    + '<button class="big" id="recai" style="margin-top:12px">Copy for AI</button>'
    + '<button class="ghost" id="recback" style="margin-top:8px">&larr; Back</button>'
    + '</div><div class="sheetpad"></div>';
  $('recai').onclick = function(){ _copyOut(prospectPrompt(c), 'Copied: paste it into Claude or another AI'); };
  $('recback').onclick = function(){ if(_RECBACK === 'routes') screenRoutes(); else if(_RECBACK === 'reg') screenRegistry(); else _sideBack(); };
}
function _afterMail(r){
  if(!MAIL_OK) return '';
  var A = wpeAddrs(r.c);
  for(var k=0;k<A.length;k++){
    var v = mailCheck(r, A[k]);
    if(!v.why) return '<div class="afterlab">Email them</div>'
      + '<button type="button" id="aem" class="ghost" data-em="' + esc(A[k]) + '">&#9993; ' + esc(A[k]) + ' &middot; ' + esc(_stageWord(v.stage)) + '</button>';
  }
  return '';
}
/* EQUITY IS A FACT ONLY WHEN THE BAKE SAYS SO (2026-10-29). eqc.fact is equity_state's clear / priced;
   unpriced is a CEILING and none / unchecked a GUESS, neither of which may be spoken as a number. Rows
   baked before eqc existed fall back to eqv, which is the same clear/priced test. */
function eqFact(r){ return !!(r && (r.eqc ? r.eqc.f : r.eqv)); }
function eqMay(r){ return !!(r && r.eqc && r.eqc.q); }   /* a dollar equity figure may be spoken */
function _eqUsd(v){ return '$' + Math.round(+v || 0).toLocaleString(); }
/* THE EQUITY CARD, from the baked eqc (state label, judgment + source, each recorded lien, net). A GUESS
   or a CEILING gets plain warning words and no figure. Recorded amounts are never called a payoff. */
function eqCardHtml(r){
  var c = r && r.eqc, h = '<div class="refbox" id="eqcard"><div class="ltag" style="margin:0 0 6px">EQUITY</div>';
  if(!c){
    h += eqFact(r) ? '<div><b style="color:#7ad48f">Verified</b> <span class="mut">(older bake, no detail)</span></div>'
                   : '<div class="nc"><b>Equity not verified -- do not quote a number</b></div>';
    return h + '</div>';
  }
  var st = c.st || '';
  h += '<div>' + (c.f ? '<b style="color:#7ad48f">' : '<b style="color:#ff8a80">') + esc(c.lb || st) + '</b>'
     + ' <span class="mut">[' + esc(st.toUpperCase()) + ']</span></div>';
  if(!c.f) h += '<div class="nc"><b>Equity not verified -- do not quote a number</b>'
     + (st === 'unpriced' ? ' <span class="mut">(a ceiling, not a figure)</span>' : ' <span class="mut">(a guess)</span>') + '</div>';
  h += '<div class="mut" style="margin-top:4px">Judgment: ' + (c.j != null ? '<b>' + _eqUsd(c.j) + '</b> ' + (c.js === 'court copy' ? 'from court copy' : c.js === 'docket' ? 'per docket'
       : c.js === 'opening bid' ? '<span class="nc">tax deed opening bid, not a judgment</span>'
       : '<span class="nc">per ' + esc(c.js || 'unknown source') + ', not court-verified</span>')
     : '<b>not posted</b>') + '</div>';
  (c.li || []).forEach(function(x){
    h += '<div class="mut">Recorded ' + esc(x[0] || 'lien') + ': ' + (x[1] != null ? _eqUsd(x[1]) : 'amount not read')
       + (x[2] ? ' &middot; ' + esc(x[2]) : '') + (x[3] ? ' &middot; ' + esc(x[3]) : '') + ' <span class="nc">recorded amount, not a payoff</span></div>';
  });
  if(c.q && c.n != null){
    h += '<div style="margin-top:4px">Net equity: <b style="color:' + (c.n >= 0 ? '#7ad48f' : '#ff8a80') + '">'
       + (c.n < 0 ? 'UNDERWATER ' + _eqUsd(-c.n) : _eqUsd(c.n)) + '</b> <span class="mut">'
       + (c.b != null ? 'on ' + _eqUsd(c.b) + (c.bs ? ' (' + esc(c.bs) + ')' : '') + ' value, ' : '')
       + 'less the judgment and recorded liens above</span></div>';
  } else if(isRecordedEquity(r)){
    h += '<div class="nc" style="margin-top:4px">No judgment yet. Value less the recorded debt is about <b>'
       + _eqUsd(c.rn) + '</b>' + (c.b != null ? ' on ' + _eqUsd(c.b) + (c.bs ? ' (' + esc(c.bs) + ')' : '') + ' value' : '')
       + ': RECORDED debt only, not a payoff (arrears, interest and fees are not in it). It is why this lead is'
       + ' worth a call. Do not quote a number.</div>';
  } else if(!c.f && typeof c.je === 'number'){
    h += '<div class="nc" style="margin-top:4px">Judgment-based estimate: value less the posted judgment is about <b>'
       + c.je + '%</b> of the value' + (c.jn != null ? ' (~' + _eqUsd(c.jn) + ')' : '')
       + '. The lien chain is NOT verified: other loans, liens, arrears and fees are not in it. A reason to call, not a number to say.'
       + ' Do not quote a number.</div>';
  } else if(c.f){
    h += '<div class="nc" style="margin-top:4px">Judgment not posted: no net figure yet. Do not quote a number.</div>';
  }
  return h + '</div>';
}
/* AFTER THE YES (2026-10-29). Once a lead is at Appointment or later the job is not "log the call", it
   is "get this one to a signed, assigned, paid contract". This panel (on the after-call screen whenever
   the lead's stage is Appointment..CLOSED) records the stage, a REQUIRED dated next step, whether equity
   is verified and from what source, and keep-or-sell. It writes ONLY onto the case note (n.status = the
   stage, n.stageAt, n.nextStep {date, what}, n.next, n.equityVerified {ok, source, d}, n.keepOrSell,
   n.afterYesAt) and rides the same /notes path as every other note field. Nothing is sent to anyone.
   AY_STAGES must equal the board's stage list (_afteryestest.py pins it). */
var AY_STAGES = ['Appointment','Offer made','Under contract','Assigned','CLOSED'];
function ayIsStage(s){ return AY_STAGES.indexOf(s) > -1; }
function ayDateOk(d){
  if(!/^\d{4}-\d{2}-\d{2}$/.test(String(d||''))) return false;
  var p = String(d).split('-'), t = new Date(+p[0], +p[1]-1, +p[2]);
  return t.getFullYear() === +p[0] && t.getMonth() === +p[1]-1 && t.getDate() === +p[2];
}
function ayTomorrow(nowMs){
  var d = new Date(nowMs || Date.now()); d.setDate(d.getDate() + 1);
  return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');
}
/* Validate-and-write. Returns '' on success, else the reason nothing was saved. f = {stage, date, what,
   eqOk, eqSource, keepOrSell, fact}. `fact` is eqFact(r): Offer made and everything after it are
   refused unless the BAKED equity is a fact; ticking "equity verified" by hand does not unlock them. */
function ayApply(n, f, todayStr, nowMs){
  if(!n) return 'No lead note';
  if(n.status === 'DO NOT CONTACT' || n.status === 'Dead') return 'This lead is closed out (' + n.status + ')';
  if(!ayIsStage(f.stage)) return 'Pick a stage';
  if(AY_STAGES.indexOf(f.stage) > 0 && !f.fact && n.status !== f.stage)
    return 'Equity is not verified on this lead. No offer until it is. Stay at Appointment and verify equity first';
  var date = String(f.date||'').trim();
  if(f.stage !== 'CLOSED'){
    if(!date) return 'A next-step date is required before this stage can be saved';
    if(!ayDateOk(date)) return 'Next-step date must be a real date (YYYY-MM-DD)';
    if(date < todayStr) return 'Next-step date is in the past';
  }
  var src = String(f.eqSource||'').trim();
  if(f.eqOk && !src) return 'Say where the equity number came from (source) or untick equity verified';
  var ks = (f.keepOrSell === 'keep' || f.keepOrSell === 'sell' || f.keepOrSell === 'undecided') ? f.keepOrSell : '';
  n.status = f.stage;
  n.stageAt = n.stageAt || {};
  if(!n.stageAt[f.stage]) n.stageAt[f.stage] = todayStr;
  if(f.stage !== 'CLOSED'){
    n.nextStep = {date: date, what: String(f.what||'').trim().slice(0,120)};
    n.next = date;
  } else {
    delete n.nextStep;
  }
  n.equityVerified = {ok: !!f.eqOk, source: f.eqOk ? src.slice(0,120) : '', d: todayStr};
  if(ks) n.keepOrSell = ks; else delete n.keepOrSell;
  if(f.fact) delete n.apptUnverified;
  n.afterYesAt = nowMs;
  return '';
}
/* Appointment booked on a lead whose equity is not a fact: it still saves, but the next step is forced
   to "Verify equity" tomorrow and the note says so. Never walks a later stage back. */
function ayBookedUnverified(n, todayStr, nowMs){
  if(!n) return;
  if(AY_STAGES.indexOf(n.status) < 1) n.status = 'Appointment';
  n.stageAt = n.stageAt || {};
  if(!n.stageAt.Appointment) n.stageAt.Appointment = todayStr;
  var t = ayTomorrow(nowMs);
  n.nextStep = {date: t, what: 'Verify equity'};
  n.next = t;
  n.apptUnverified = todayStr;
  n.equityVerified = {ok: false, source: '', d: todayStr};
  n.afterYesAt = nowMs;
}
/* The panel only needs a next step while the deal is still open and has none. */
function ayNeedsDate(n){
  return !!(n && ayIsStage(n.status) && n.status !== 'CLOSED' && !(n.nextStep && ayDateOk(n.nextStep.date)));
}
function ayPanelHtml(r){
  var n = notes[r.c] || {};
  if(!ayIsStage(n.status)) return '';
  var ns = n.nextStep || {}, eq = n.equityVerified || {}, ks = n.keepOrSell || '', fact = eqFact(r);
  var h = '<div class="afterlab">After the yes</div><div id="ay" class="card" style="margin:0 0 10px;padding:10px">'
    + (n.apptUnverified && !fact ? '<div class="nc" id="ay_unv">Booked on unverified equity. Next step: verify equity.</div>' : '')
    + '<div class="mut" style="font-size:12px;margin-bottom:6px">Stage, then the next dated step. A stage past Appointment cannot be saved without a date'
    + (fact ? '.' : ', and Offer made / Under contract wait until equity is verified.') + '</div>'
    + '<label class="mut" style="font-size:12px">Stage</label><select id="ay_st" style="width:100%;margin:2px 0 8px">'
    + AY_STAGES.map(function(x){ return '<option' + (n.status===x?' selected':'') + '>' + esc(x) + '</option>'; }).join('')
    + '</select>'
    + '<label class="mut" style="font-size:12px">Next step date (required)</label>'
    + '<input id="ay_dt" type="date" value="' + esc(ns.date||'') + '" style="width:100%;margin:2px 0 8px">'
    + '<label class="mut" style="font-size:12px">Next step</label>'
    + '<input id="ay_wh" type="text" maxlength="120" placeholder="e.g. meet at the house 3pm" value="' + esc(ns.what||'') + '" style="width:100%;margin:2px 0 8px">'
    + '<label style="display:block;font-size:13px;margin:4px 0"><input id="ay_eq" type="checkbox"' + (eq.ok?' checked':'') + '> Equity verified</label>'
    + '<input id="ay_es" type="text" maxlength="120" placeholder="source (title search, county records, payoff letter...)" value="' + esc(eq.source||'') + '" style="width:100%;margin:2px 0 8px">'
    + '<label class="mut" style="font-size:12px">Keep or sell</label><select id="ay_ks" style="width:100%;margin:2px 0 8px">'
    + [['','Not asked yet'],['keep','Wants to keep the house'],['sell','Wants to sell'],['undecided','Undecided']].map(function(x){
        return '<option value="' + x[0] + '"' + (ks===x[0]?' selected':'') + '>' + esc(x[1]) + '</option>'; }).join('')
    + '</select>'
    + '<button id="ay_sv" class="big" style="margin-top:4px">Save the next step</button>'
    + '<div id="ay_ok" class="mut" style="font-size:12px;margin-top:6px">'
    + (ns.date ? ('Saved: ' + esc(n.status) + ', next ' + esc(ns.date)) : (n.status==='CLOSED' ? '' : 'No next step saved yet')) + '</div>'
    + '</div>';
  return h;
}
function ayWire(r){
  var b = $('ay_sv'); if(!b) return;
  b.onclick = function(){
    var n = notes[r.c] = notes[r.c] || {status:'',note:''};
    var err = ayApply(n, {stage: $('ay_st').value, date: $('ay_dt').value, what: $('ay_wh').value,
                          eqOk: $('ay_eq').checked, eqSource: $('ay_es').value, keepOrSell: $('ay_ks').value,
                          fact: eqFact(r)},
                      today(), Date.now());
    if(err){ toast(err, {bad:true, ms:4000}); return; }
    saveNotes(); queueSync();
    var ok = $('ay_ok'); if(ok) ok.textContent = 'Saved: ' + n.status + (n.nextStep ? ', next ' + n.nextStep.date : '');
    toast('Next step saved');
  };
}
/* "CALL THE NEXT NUMBER FOR THIS PROSPECT?" (2026-11-02). Replaces the after-call panel with one
   question. Yes puts number k on the dial button of the SAME lead (screenLead, no auto-dial: the
   dial tap is still the one handler that logs the attempt and checks the FTSA window). No runs
   whatever leaving would have done (the Complete sheet, then the next lead). At the FTSA cap
   (3 telephonic touches to this person in 24h) Yes is not offered: screenLead would refuse the
   lead anyway, and the number is already saved for tomorrow. */
function nextNumPrompt(r, k, onNo){
  var p = r.p||[];
  if(k < 0 || k >= p.length) return onNo();
  SCREEN = 'after';
  var cap = false;   /* FTSA cap removed 2026-11-17 (Alejandro) */
  $('app').innerHTML = '<div class="card"><div class="nxq">'
    + '<div class="addr" style="font-size:17px">Call another number for ' + esc(wpContactFirst(r,k) || firstName(r) || 'this owner') + '?</div>'
    + '<div class="own" style="margin-top:6px">' + fmt(String(p[k]).replace(/\D/g,'')) + ' &middot; number ' + (k + 1) + ' of ' + p.length + '</div>'
    + _numChecks(r, k).replace('<span class="chip hot">on the button</span>', '')
    + (_phSrcNote(r, k) ? '<div class="nc" style="margin-top:6px">' + _phSrcNote(r, k) + '</div>' : '')
    + '<div class="nxbtns">'
    + (cap ? '' : '<button id="nxyes" class="big">&#128222; Yes, go to that number</button>')
    + '<button id="nxno" class="ghost">' + (cap ? 'OK, move on' : 'No, move on') + '</button>'
    + '</div></div></div><div class="sheetpad"></div>';
  if($('nxyes')) $('nxyes').onclick = function(){
    window._tapShieldUntil = Date.now() + 400;
    phIdx = k; toast('Number ' + (k + 1) + ' of ' + p.length); screenLead();
  };
  $('nxno').onclick = function(){ onNo(); };
}
/* SMART PASTE ON THE AFTER-CALL PANEL (2026-11-02, Alex: "and have a smart like paste in number or
   something as well"). Same checks and same save as the card's box (pasteCheck, notes.wpm), then the
   "call it next?" question with that number. A number already on the lead is not added twice. Not
   line-checked with Twilio and not registry-checked for do-not-call, same as the card's box. */
function _afterPasteHtml(r){
  _pasteKind(r);
  return '<div class="afterlab">Found another number for them? Paste it</div>'
    + '<div class="pastecall" style="margin-top:0">' + _kindHtml('apk') + '<div class="pcrow">'
    + '<input id="apnum" type="text" inputmode="tel" autocomplete="off" spellcheck="false" placeholder="Paste a number" aria-label="Another phone number for this owner">'
    + (navigator.clipboard && navigator.clipboard.readText ? '<button type="button" id="apclip" class="pcclip">Paste</button>' : '')
    + '</div><button type="button" id="apgo" class="pcgo" disabled>Add it and call it next</button>'
    + '<div class="pcnote" id="apwhy">Checked against this lead\'s do-not-call list, numbers marked bad and opt-outs. Not registry-checked or line-checked.</div></div>';
}
function _wireAfterPaste(r, back){
  var inp = $('apnum'), go = $('apgo'), why = $('apwhy'), clip = $('apclip');
  if(!inp || !go) return;
  var base = why ? why.innerHTML : '';
  /* a whole Whitepages page: same capture as the card's box (_wirePaste, 2026-12-08). It lands on the
     card with the first owner number on the dial button. */
  function capItems(){ return _wpCaptureItems(r, _rawOf(inp)); }
  function capSave(items){
    _wpcRemember(r.c, items);
    WPC = {c:r.c, items:items, back:back || null, from:'card', txt:_rawOf(inp)};
    wpcSave(r.c);
  }
  function upd(){
    var _cap = capItems();
    if(_cap){
      var _np = 0, _ne = 0; _cap.forEach(function(it){ if(it.k !== 'x'){ if(it.t === 'e') _ne++; else _np++; } });
      go.disabled = !(_np + _ne);
      go.textContent = 'Save the Whitepages page (' + _np + ' number' + (_np === 1 ? '' : 's') + ', ' + _ne + ' email' + (_ne === 1 ? '' : 's') + ')';
      if(why){ why.innerHTML = 'Whole Whitepages page: owner numbers go on this lead, relatives are kept call only.'; why.className = 'pcnote'; }
      return;
    }
    var v = pasteCheck(r, inp.value), k = -1;
    if(v.num && !v.why){
      for(var j=0;j<(r.p||[]).length;j++) if(String(r.p[j]).replace(/\D/g,'').slice(-10) === v.num) k = j;
    }
    go.disabled = !v.num || !!v.why;
    var _lg = (PASTEKIND === 'r' && !RELDIAL) ? 'log a call to it' : 'call it next';
    go.textContent = !v.num ? 'Add it and ' + _lg
                   : (k >= 0 ? 'Already number ' + (k + 1) + ', ' + _lg : 'Add ' + fmt(v.num) + ' and ' + _lg);
    if(why){ why.innerHTML = (v.num && v.why) ? '<b>' + esc(v.why) + '</b>' : base; why.className = 'pcnote' + (v.num && v.why ? ' bad' : ''); }
  }
  _wireKind('apk', upd);
  inp.addEventListener('input', upd);
  inp.addEventListener('paste', function(){ setTimeout(upd, 0); });
  inp.addEventListener('keydown', function(ev){ if(ev.key === 'Enter' && !go.disabled){ ev.preventDefault(); go.click(); } });
  if(clip) clip.onclick = function(){
    navigator.clipboard.readText().then(function(t){ inp.value = t || ''; _rawSet(inp, t || ''); var _ci = capItems(); if(_ci){ capSave(_ci); return; } upd(); })
      .catch(function(){ inp.focus(); toast('Long-press the box and choose Paste'); });
  };
  go.onclick = function(){
    var _ci = capItems(); if(_ci){ capSave(_ci); return; }
    var s = _savePasted(r, inp.value); if(!s) return;
    if(!s.was) toast('Saved ' + fmt(s.num) + ' on this lead');
    nextNumPrompt(r, s.k, back);
  };
}
var _txPend = null;   /* {c, ph}: a text composer opened here whose "did it send?" is unanswered */
function afterCall(r, o, nextC){
  try{ vmClose(); }catch(e){}   /* never leave the full-screen voicemail over the next screen */
  SCREEN='after';
  _lastAfter=[r, o, nextC];
  document.getElementById('sheet').classList.add('hid');   // same tap-thief reasoning as screenOutcome
  // 'miss' == show the "try their next number" button. badnum (this line is dead) and gate (reached
  // the wrong person on this line) both want the NEXT number; callback/talked/appt do not.
  var st = textStage(r), miss = (o.k==='noanswer'||o.k==='voicemail'||o.k==='badnum'||o.k==='gate');
  // The next LIVE number, computed after logOutcome has recorded any badnum mark — so the number he
  // just declared dead is never the one offered next. -1 = nothing dialable left on this lead.
  var _nextPh = nextLivePh(r, phIdx + 1);
  /* Wrap to an earlier live number when he started mid-list (screenLead lands on the first LIVE
     number, and a resurfaced lead can open on number 3). Never offer the number just dialled. */
  if(_nextPh < 0) _nextPh = untriedEarlierPh(r, phIdx);
  var _nphTop = (o.k==='badnum'||o.k==='gate') && _nextPh >= 0;
  /* ASK BEFORE LEAVING (2026-11-02, Alex: "you put done sent text done finish that screen ask if we
     call next number for the prospect"). Only after an outcome that did not reach the owner on this
     line (no answer, voicemail, bad number, gatekeeper): after a conversation, a callback, an
     appointment, a no or a stop, another number for the same person is not the next step. */
  var _askNext = miss && _nextPh >= 0;
  var num = r.p[phIdx];
  /* QUICK FOLLOW-UP (2026-11-20). No-answer should leave the dial pipeline moving, while putting
     the already-approved email/text drafts one tap away. These are optional and open the existing
     guarded flows; the dial-next buttons remain available without sending anything. */
  /* THREE GATES, all of which were missing. The text button shipped with only the ladder check.
     - Do-Not-Text: dntSet() was written and then never called anywhere, and n.dntph — the field
       _mergeLead carries laptop->phone for exactly this — was never read. So a number marked
       do-not-text on the board was still one tap from an SMS on the device that sends them.
     - FTSA hours: flClock() was consumed in exactly one place, screenLead's banner, which afterCall
       destroys when it replaces #app. Florida's FTSA covers "telephonic sales calls" and the statute
       defines those to include text messages, so the window applies to this button too.
     - Opt-out: belt and braces. suppressed() should already have removed the lead, but this button
       can be reached from a card rendered before a sync landed. */
  var dnt = false;
  try{ dnt = (JSON.parse(localStorage.getItem('fcDNT')||'[]')||[]).indexOf(num) >= 0; }catch(e){}
  if(!dnt) dnt = ((notes[r.c]||{}).dntph||[]).indexOf(num) >= 0;
  var fl = flClock();
  /* SITUATIONAL TEXTS BY OUTCOME (2026-09-05). A person who just booked, asked for a callback, or
     had a real conversation gets a RESPONSIVE message — confirm, booking link, recap — not another
     rung of the cold ladder. The cold ladder stays exactly what it was, for the outcomes where the
     person never engaged (no answer, voicemail, bad number, gatekeeper). Situational texts remain
     available even when the ladder is retired/replied — "they replied, talk to them" is precisely
     what an appointment-confirm text is. Hard gates (opt-out, DNT, FTSA hours) block EVERYTHING. */
  var sitMap = { appt:['apptconfirm','booklink','apptremind','noshow'],
                 callback:['cbtext'],
                 talked:['aftertalk','booklink'],
                 notint:['aftertalk'] };
  /* GATEKEEPER CALLBACK (2026-11-11, Alex: "fix it"). The script's gatekeeper step logs "Got a callback
     time" as a plain callback, tagged gk on the dial row. The owner never asked for it, so the "you asked
     me to reach back out" text is wrong, and a callback from someone else does not confirm whose number
     this is. No text of any kind from this panel after one: call back. */
  var _gkcb = false;
  try{ var _dl = (notes[r.c] || {}).dials || [], _ld = _dl[_dl.length - 1];
       _gkcb = o.k === 'callback' && !!(_ld && _ld.gk && _ld.oc === 'callback'); }catch(e){}
  var sitKeys = _gkcb ? [] : (sitMap[o.k] || []);
  var _txk = sitKeys.length ? sitKeys[0] : 'ladder';
  var _chips = '';
  var txt = '';
  if(hardSuppressed(r))     txt = '<div class="nc">This lead is suppressed ('+esc(hardSuppressed(r))+'). Do not text.</div>';
  else if(textingHeld())    txt = '<div class="nc">'+esc(textHoldWhy() || 'Texting is held — the do-not-contact list is stale.')+'</div>';
  else if(r.tx0)            txt = '<div class="nc">No text: '+esc(r.tx0)+' Call only.</div>';
  else if(o.k==='badnum')   txt = '<div class="nc">Bad number &mdash; nothing to text here. Try their next number below.</div>';
  else if(dnt)              txt = '<div class="nc">This number is on the do-not-text list. Call only.</div>';
  else if(_gkcb)            txt = '<div class="nc">Someone other than the owner asked for this callback. Call back at that time, no text.</div>';
  /* RELATIVE / NOT SURE (2026-11-03): never texted from here, whatever the outcome. A text names the
     property and the case; a relative never asked about this homeowner's foreclosure. */
  /* RELATIVE / NOT SURE text hold REMOVED 2026-12-08 (Alejandro: "make any number textable"). */
  /* WHITEPAGES TEXT GATE REMOVED 2026-11-13 (Alejandro). A Whitepages likely owner (pw 'l') and a
     number pasted off whitepages.com (ps 'wpm') used to be call-only until a call on it reached a
     person. Both are textable now without a prior call. Everything above still holds them when it
     applies (FTSA cap, bad number, do-not-text, a gatekeeper callback, a relative), and the
     household (hh) and name-only (nm) holds below are unchanged. */
  /* NOT THE OWNER'S NUMBER: no text, whatever the call outcome (2026-11-01). The board's
     textablePhones() withholds 'hh' (household member at the address) and 'nm' (name-only match,
     maybe a namesake) because the text names the property and the case, which tells somebody who
     never asked about this homeowner's foreclosure. This panel had no such gate: the number card
     says "do not discuss the case with them" and the panel still offered the ladder text and every
     situational one. A LIKELY owner ('l', also tagged hh) is not held here: it is textable. */
  /* HOUSEHOLD / NAME-ONLY text hold REMOVED 2026-12-08 (Alejandro: "make any number textable"). */
  else if(!fl.ok)          txt = '<div class="nc">It is '+esc(fl.txt)+' in Florida. FTSA texting hours are 8:00 AM to 8:00 PM Eastern — this will be here in the morning.</div>';
  else if(sitKeys.length){
    _chips = '<div>' + sitKeys.map(function(k, ix){
      return '<button class="txch'+(ix===0?' on':'')+'" data-sit="'+k+'">'+esc(TEXT_SIT[k].t)+'</button>';
    }).join('') + '</div>';
    txt = '<button id="tx">'+esc(txLabel(_txk, st))+'</button>';
  }
  else if(st === 'retired') txt = '<div class="nc">Three messages already sent to this person. The ladder is closed — call only.</div>';
  else if(st === 'replied') txt = '<div class="nc">They have replied before. Do not send a cold-ladder text; talk to them.</div>';
  else {
    /* ONE SCRIPT (2026-10-13): the ladder button sends the Morning Worker's message for this lead's
       rung (first, sale is close, just filed, tax deed, follow-up, last), English then Spanish.
       The old "After the call" / "Board script" chips are gone because both now say the same
       thing. Every send writes one ch:'text' touch, so textStage counts it and the 3-message
       lifetime ladder holds. */
    var lbl = txLabel('ladder', st);
    txt = '<button id="tx" class="'+(miss?'':'ghost')+'">'+esc(lbl)+'</button>';
  }
  /* NAME THE NUMBER. The text button targets r.p[phIdx] — whichever number he actually dialled —
     but the panel never said which, so on a 3-number lead he was approving a message to an unnamed
     recipient. If it is going to someone's phone, he gets to see whose. */
  /* BOOK IT WHILE THEY ARE STILL ON THE LINE. Only on APPOINTMENT SET, and first on the screen,
     because this is the one action with an expiry: the moment they agree is the moment to put it
     on a calendar. "I'll email you a link" is where booked calls go to die.
     Prefilled with the name and THE NUMBER HE ACTUALLY DIALLED (r.p[phIdx], not phones[0]) so he is
     not retyping a phone number while someone waits on the other end. attendeePhoneNumber is the
     field slug Cal.com uses for the "Attendee phone number" location, which is how both event types
     are configured -- the owner never joins a video call, we ring them. */
  var book = '';
  if(o.k === 'appt'){
    /* FULL name (r.on is the county roll flipped to FIRST LAST), the number he actually dialled,
       and notes that give the advisor the whole picture in one glance: address, case, sale date. */
    var bq = 'name=' + encodeURIComponent(String(r.on || firstName(r) || r.o || '').trim())
           + '&attendeePhoneNumber=' + encodeURIComponent('+1' + String(num||'').replace(/\D/g,'').slice(-10))
           + '&notes=' + encodeURIComponent((r.a||'') + (r.c ? (' | case ' + r.c) : '')
               + (r.x && r.d != null && r.d < 9000 ? (' | sale ' + r.x) : ''));
    var _cda = coachDoneFor(r);
    if(_cda && _cda.iso) bq += '&date=' + _cda.iso + '&month=' + _cda.iso.slice(0,7);
    book = '<div class="afterlab">Put it on the calendar</div>'
         + (_cda && _cda.when ? '<div class="nc" style="border-color:#4aa3ff;color:#bcdcff">Coach heard: ' + esc(_cda.when)
             + (_cda.iso ? ' (' + esc(_md(_cda.iso)) + (_cda.hm ? ' ' + esc(_cda.hm) : '') + '). The calendar opens on that day.' : '.') + '</div>' : '')
         + '<a class="btn" id="bk" href="' + BOOKURL + '?' + bq + '" target="_blank" rel="noopener">'
         + '&#128197; Book it now &mdash; they are still on the line</a>'
         + '<div class="mut" style="font-size:12px;margin-top:6px">Their name and this number are '
         + 'already filled in. Pick the slot, confirm, done.</div>';
  }
  $('app').innerHTML = '<div class="card">'
    + '<div class="addr" style="font-size:17px">Logged: '+esc(o.t)+'</div>'
    + '<div class="own">'+esc(firstName(r)||r.o||'')+' &middot; '+fmt(num)+'</div>'
    + sessStrip()
    /* A DEAD OR WRONG LINE PUTS THE NEXT NUMBER FIRST (2026-10-21). Measured on the laptop: of 34
       bad/wrong-number leads in 14 days, 30 still had a number never dialled (138 numbers), and on
       0 of them was another number dialled after the bad tap -- the button sat at the bottom,
       under texts and callbacks that do not apply to a dead line, and "Next lead" won every time. */
    + (miss && o.k==='noanswer' ? '<div class="nc" style="margin-top:12px">Quick follow-up for this number</div>' : '')
    + (_nphTop ? '<button id="nph" class="big" style="margin-top:12px">&#128222; Call their next number: '
        + fmt(r.p[_nextPh]) + ' (' + (_nextPh + 1) + ' of ' + r.p.length + ')</button>' : '')
    + book
    + (o.k === 'appt' && !eqFact(r) ? '<div class="nc" id="ay_unv0">Booked on unverified equity. Verify equity before any number is spoken.</div>' : '')
    + ayPanelHtml(r)
    + routePanelHtml(r)
    + (miss && o.k==='noanswer' ? '<div class="quickfollow">' : '')
    + _afterMail(r)
    + '<div class="afterlab">Follow-up text '+langChips()+'</div>' + _chips + txt
    + (miss && o.k==='noanswer' ? '</div>' : '')
    + '<div class="afterlab">Call them back</div>'
    + '<div class="cbrow">'
    +   '<button class="cb" data-h="3">In 3 hours</button>'
    +   '<button class="cb" data-h="20">Tomorrow</button>'
    +   '<button class="cb" data-h="72">In 3 days</button>'
    + '</div>'
    /* THE OTHER NUMBERS. no-answer/voicemail used to auto-jump here; now it is a deliberate tap,
       so the text offer above is never skipped past. Only shown when a number is actually left. */
    /* Skips numbers marked bad (here or on the worker card) rather than counting blindly upward —
       offering a dead line as "their next number" is the whole reason badnum exists. */
    + ((miss && _nextPh >= 0 && !_nphTop)
        ? '<button id="nph" class="ghost" style="margin-top:14px">&#128222; Try their next number ('
          + (_nextPh + 1) + ' of ' + r.p.length + ')</button>'
        : '')
    + (hardSuppressed(r) ? '' : _afterPasteHtml(r))
    + '<button id="nx" style="margin-top:14px">Next lead &rarr;</button>'
    + '</div><div class="sheetpad"></div>';
  /* An open deal with no dated next step does not walk away: that is how an appointment dies. Every
     leave-this-screen path (Next lead, the callback chips) goes through go(). */
  var go = function(){ advance(r.c, nextC); };
  var _go0 = go;
  go = function(){
    if(ayNeedsDate(notes[r.c])){ toast('Set the next step date first', {bad:true, ms:3500}); var d=$('ay_dt'); if(d) d.focus(); return; }
    _go0();
  };
  ayWire(r);
  routeWire(r, function(){ afterCall(r, o, nextC); });
  $('nx').onclick = function(){
    /* the open-deal date guard answers first (its toast and focus), then the Complete sheet, then go() */
    if(ayNeedsDate(notes[r.c])) return go();
    if(_askNext) return nextNumPrompt(r, _nextPh, function(){ completeThen(r, go); });
    completeThen(r, go);
  };
  _wireAfterPaste(r, function(){ afterCall(r, o, nextC); });
  /* EMAIL MID-TEXT (2026-12-08, Alejandro: "as soon as you're done sending the email it sends you right
     back to the prospect card without logging that you texted"). The email composer's send and Back
     returned to screenLead, dropping this panel and its unanswered "Did it actually send?". Both now come
     back here, and the text question is repainted below until he answers it. */
  if($('aem')) $('aem').onclick = function(){ screenMail(r, $('aem').getAttribute('data-em'), function(){ afterCall(r, o, nextC); }); };
  if($('nph')) $('nph').onclick = function(){
    window._tapShieldUntil = Date.now() + 400;
    phIdx = _nextPh; toast('Next number'); screenLead();
  };
  /* ONLY the callback chips (data-h). `.cb` is also the route panel's Mail / Knock / Neither
     buttons, which routeWire() wired a few lines up: selecting on the bare class overwrote their
     onclick with this one, so a route tap set no route and saved a "NaN-NaN-NaN" callback. */
  Array.prototype.forEach.call(document.querySelectorAll('.cb[data-h]'), function(b){
    b.onclick = function(){
      setCallback(r, +b.dataset.h, b.textContent.toLowerCase());
      Array.prototype.forEach.call(document.querySelectorAll('.cb[data-h]'),function(x){x.disabled=true;});
      b.classList.add('on');
      /* Setting a callback IS choosing what happens next — making him also tap "Next lead" was one
         more mandatory tap in a flow he runs a hundred times a day. Brief hold so the chip's
         confirmation state is visible, then advance. EXCEPT while the "did it actually send?"
         confirm is up — auto-advancing there would destroy the unanswered confirm and the text
         send would never be logged. He answers that first; Next lead is still one tap away. */
      /* Only while THIS after-call panel is still up: Next lead inside the 450 ms opens the Complete sheet,
         and a go() fired over it dismissed the sheet with _CMP set and nothing logged (2026-11-01). */
      var _afterTok = _lastAfter;
      if(!$('txy')) setTimeout(function(){ if(SCREEN === 'after' && _lastAfter === _afterTok) go(); }, 450);
    };
  });
  /* Chip taps swap which template the Send button fires. The button is re-labelled in place; the
     body itself is computed at SEND time so a language toggle between tap and send is honoured. */
  Array.prototype.forEach.call(document.querySelectorAll('.txch'), function(b){
    b.onclick = function(){
      _txk = b.dataset.sit;
      Array.prototype.forEach.call(document.querySelectorAll('.txch'), function(x){ x.classList.remove('on'); });
      b.classList.add('on');
      var t = $('tx'); if(t) t.textContent = txLabel(_txk, st);
    };
  });
  wireLang($('app'));
  if($('tx')) $('tx').onclick = function(_ev, _reopen){
    /* _reopen: back from the email composer with the text still unanswered -- repaint the
       "Did it actually send?" panel only. No preflight, no second composer, no second open logged. */
    if(_reopen === true){ _openText(true); return; }
    var _b = $('tx');
    if(_b.dataset.chk) return;
    _b.dataset.chk = '1'; var _l = _b.innerHTML; _b.textContent = 'Checking\u2026';
    textPreflight(r.c, r.p[phIdx], r.pcs).then(function(v){
      delete _b.dataset.chk; _b.innerHTML = _l;
      if(!v.ok){ toast('NOT texted \u2014 ' + v.why, {bad:true, ms:9000}); return; }
      if(!$('tx') || $('tx') !== _b) return;   /* left the lead during the check: open nothing */
      _openText();
    });
    function _openText(_again){
    var body = (_txk==='ladder') ? textBody(r, st) : sitBody(r, _txk);
    if(!_again){
    /* Log the OPEN, not a send. Opening a composer is not a delivery — the board draws this exact
       line (the worker's textopen posts confirmed:false) and blurring it is how the ladder burns a
       touch on a message that was never sent. He confirms below once it is actually gone. */
    var n = notes[r.c] = notes[r.c] || {status:'',note:''};
    var _openPrev = n.textopen;   /* "No, I did not send it" puts this back */
    n.textopen = today(); saveNotes(); queueSync();
    callTextLedger(r, r.p[phIdx], false, _txk, st, body);
    }
    _txPend = {c: r.c, ph: phIdx, had: (_again && _txPend) ? _txPend.had : true,
               prev: (_again && _txPend) ? _txPend.prev : _openPrev};
    var openComposer = function(){
      /* CLIPBOARD FIRST, ALWAYS. On the desktop this sms: link lands in Phone Link, and Phone Link
         honours an activation only while it has NO window open: with its window up on the Messages
         list it swallows the link outright. That is the whole "it locks and Re-open composer does
         nothing" failure -- reproduced on DESKTOP-35NNMFL 2026-09-05 with Start-Process, OUTSIDE the
         browser, so it is an OS-level behaviour this page cannot navigate around. What the page CAN
         do is guarantee the words are never trapped in it: the body goes to the clipboard on every
         open, so a composer that never appears (or appears blank) costs a paste instead of a lost
         message. Fire-and-forget on purpose -- writeText rejects on a denied permission and the
         send must not depend on it. */
      try{
        if(navigator.clipboard && navigator.clipboard.writeText){
          navigator.clipboard.writeText(body).catch(function(){});
        }
      }catch(e){}
      location.href = 'sms:' + r.p[phIdx] + (/iPhone|iPad|Mac/.test(navigator.userAgent) ? '&' : '?')
        + 'body=' + encodeURIComponent(body);
    };
    if(!_again) openComposer();
    /* THE PANEL. Before: "did it send?" with Yes / No — and No just toasted and DEAD-ENDED, so a
       message that failed to send had no way back except leaving the lead. Now it shows the exact
       text that went out (the output) and keeps a RESEND button alive on every path. */
    $('tx').outerHTML = '<div class="txconf" id="txconf0">Composer opened. Did it actually send?</div>'
      + '<div class="txbody" id="txbody"><span class="lbl">what was sent &middot; ' + esc(txKind(_txk, st)) + '</span>'
      + esc(body) + '</div>'
      + '<button id="txy">&#10003; Yes, it sent</button>'
      + '<button id="txr" class="ghost">&#8635; Re-open composer (send again)</button>'
      + '<button id="txn" class="ghost">No, I did not send it</button>'
      + '<div class="mut" style="font-size:12px;margin-top:8px">Text is on the clipboard. If the '
      + 'composer stayed shut or came up blank, <b>close the Phone Link window</b> and tap Re-open '
      + '&mdash; or open the thread and paste.</div>';
    $('txy').onclick = function(){
      _txPend = null;
      var nn = notes[r.c] = notes[r.c] || {status:'',note:''};
      nn.touches = nn.touches || [];
      nn.touches.push({d:today(), ts:nowTS(), tsu:Date.now(), ch:'text',
                       out:'Text sent — ' + txKind(_txk, st), by:caller()});
      saveNotes(); queueSync();
      callTextLedger(r, r.p[phIdx], true, _txk, st, body);
      if(!_ftsaCapToast(nn)) toast('Text logged');
      if(_askNext && !ayNeedsDate(notes[r.c])) return nextNumPrompt(r, _nextPh, go);
      go();
    };
    /* RESEND. Same body, same number — re-fires the composer. Does NOT log anything: a second open
       is still not a delivery, and the Yes button remains the only thing that writes the touch. */
    $('txr').onclick = function(){
      /* a re-open is a second text: it asks the bridge again, same as the first */
      var _rb = $('txr'); if(!_rb || _rb.dataset.chk) return;
      _rb.dataset.chk = '1';
      textPreflight(r.c, r.p[phIdx], r.pcs).then(function(v){
        delete _rb.dataset.chk;
        if(!v.ok){ toast('NOT texted \u2014 ' + v.why, {bad:true, ms:9000}); return; }
        if(!$('txr')) return;
        openComposer();
        toast('Re-opened — text is on the clipboard');
        var c = $('txconf0'); if(c) c.textContent = 'Re-opened. Did it send this time?';
      });
    };
    /* NOT SENT (2026-12-09, Alex: "fix the no i did not send it pipeline"). It used to rewrite only the
       status line ABOVE the message -- off screen on a phone -- so the tap looked dead, the panel stayed
       on "did it send?", and the open stamp stayed on the lead as if a text had gone out. Now: the open
       stamp goes back to what it was, a not-sent row is kept (never a touch, never a ladder step), and
       the after-call screen comes back with the Text button live to try again or pick another text. */
    $('txn').onclick = function(){
      var pend = _txPend; _txPend = null;
      var nn = notes[r.c] = notes[r.c] || {status:'',note:''};
      if(pend && pend.c === r.c && nn.textopen === today()){
        if(pend.prev) nn.textopen = pend.prev; else delete nn.textopen;
      }
      nn.txno = nn.txno || [];
      nn.txno.push({d:today(), ts:nowTS(), tsu:Date.now(), ph4:String(r.p[phIdx]||'').replace(/\D/g,'').slice(-4),
                    tone:String(_txk||''), by:caller()});
      saveNotes(); queueSync();
      toast('Not sent — nothing logged. Text button is back.');
      afterCall(r, o, nextC);
    };
    }
  };
  /* back from the email composer with the text unanswered: repaint the question (see the aem wiring) */
  if(_txPend && _txPend.c === r.c && _txPend.ph === phIdx && $('tx')){
    try{ $('tx').onclick(null, true); }catch(e){ logErr(e, 'tx-reopen'); }
  }
}
/* FTSA caps telephonic (call/text) contact at 3 per lead per 24h. Before this, the only place that
   counted same-day touches was analyst.py's WEEKLY scan reading ALL-TIME touches -- a 4th touch
   surfaced days later, by which point a 5th and 6th could already be sitting in the ledger too. The
   dial or text has already happened by the time either caller below runs, so this cannot un-ring the
   phone; it exists to make the cap-crossing impossible to miss RIGHT NOW and to mark the exact touch
   an audit would need to find, instead of leaving that to a future re-scan of timestamps. */
/* ROLLING 24 HOURS, PERSON-WIDE (2026-09-25). This counted `touches` with d===today(): a calendar
   day, not the statute's 24 hours, and touches are same-day-same-outcome DEDUPED while redials only
   write `dials` -- so five no-answers and two redials counted as ONE. Now: every call touch, text
   touch and dial row inside the last 24h, across every case the person owns, deduped by minute so a
   dial and its own logged outcome are not counted twice. The board's _recentTeleCount is rolling
   too; the two surfaces now agree. */
function _tele24n(n){
  var since = Date.now() - 24*3600000, seen = {}, cnt = 0;
  function add(ts){ var k = Math.floor(ts/60000); if(ts >= since && !seen[k]){ seen[k]=1; cnt++; } }
  ((n && n.touches)||[]).forEach(function(x){ if(x.ch==='call'||x.ch==='text'){ var ts=+x.tsu||+new Date(x.ts||0)||0; if(ts) add(ts); } });
  ((n && n.dials)||[]).forEach(function(x){ var ts=+x.tsu||0; if(ts) add(ts); });
  return cnt;
}
function _tele24(r){
  var cs = (typeof personCases === 'function') ? personCases(r) : [r.c].concat(r.pcs||[]), tot = 0;
  cs.forEach(function(c){ tot += _tele24n(notes[c]||{}); });
  return tot;
}
function _telephonicToday(n){ return _tele24n(n); }
function _ftsaCapToast(n, extra){
  return false;   /* FTSA cap toast removed 2026-11-17 (Alejandro) */
  var cnt = _telephonicToday(n);
  if(cnt <= 3) return false;
  n.touches[n.touches.length-1].capExceeded = true;
  toast('⚠ FTSA cap: touch #' + cnt + ' today for this lead (max 3/24h).' + (extra ? ' ' + extra : '') +
        ' Stop contacting them until tomorrow.', {bad:true, ms:8000});
  return true;
}
/* Mirrors tracker_template.html's `callout` dispatcher so the phone and the laptop write the SAME
   shape. n.dials is additive and never deduped — it is the dial-through count the whole logging
   problem exists to recover; the touch itself stays deduped for cooldown purposes. */
function logOutcome(r,o,digits){
  try{ recAdd(r.c); }catch(e){}
  var n=notes[r.c]=notes[r.c]||{status:'',note:''};
  var _ns = noState(r);                      // read BEFORE this outcome mutates the note
  n.touches=n.touches||[];
  var last=n.touches[n.touches.length-1];
  /* Returns whether a NEW touch was written. The same-day dedupe is correct (cooldown math), but
     silently collapsing the second identical tap while stamping "✓ logged" read as a broken
     button — the caller now tells the truth: "dial counted, already logged today". */
  var fresh = !(last && last.d===today() && last.ch==='call' && last.out===o.t);
  /* WHOSE LINE (2026-11-03): a call on a number tagged relative / not sure is still one dial and one
     touch, tagged rel so it can be counted as a subset. Not the owner: it does not set "Contacted"
     and it does not clear the owner's soft no. A relative's no or stop is still logged on the lead
     as it is today (the conservative direction). */
  var _rel = (typeof relKindNum === 'function') ? relKindNum(r.c, digits) : '';
  // `by` = who made this call (from their access code). It is what lets the other phone say
  // "called 2h ago by Carlos" instead of skipping a lead for no visible reason.
  if(fresh){
    var _tch = {d:today(),ts:nowTS(),tsu:Date.now(),ch:'call',out:o.t,by:caller()};
    if(_rel) _tch.rel = _rel;
    n.touches.push(_tch);
    _ftsaCapToast(n);
  }
  n.dials=n.dials||[];
  /* If this attempt was pre-logged as 'pending' at dial time (screenLead's dial handler), REPLACE
     that marker instead of stacking a second dials row for one call -- keeps the dial count = one
     row per attempt, not doubled. Matched on same number + same day so it never eats a genuinely
     separate earlier attempt. */
  var _lastD = n.dials[n.dials.length-1];
  /* CALLSTATS-TSD-BEGIN  tsd = when the dial/redial tap happened (read BEFORE the pop below), carried
     onto the outcome row so the daily call-stats export can show dial->log minutes (2026-10-15).
     Additive: nothing reads it but the export; a row without it is simply untimed. */
  var _tsd = (_lastD && (_lastD.oc==='pending' || _lastD.oc==='redial') && _lastD.d===today()
              && _lastD.ph4===String(digits).slice(-4) && +_lastD.tsu) || 0;
  /* CALLSTATS-TSD-END */
  /* CALLSTATS-TSA-BEGIN  tsa = the "They picked up" tap on the same open row (2026-11-05). Carried onto
     the outcome row; talk (whole seconds, pickup -> outcome tap) only on an answered outcome and only
     when 0 < talk <= 3600, otherwise omitted. Both additive; old rows are untimed. */
  var _tsa = (_lastD && (_lastD.oc==='pending' || _lastD.oc==='redial') && _lastD.d===today()
              && _lastD.ph4===String(digits).slice(-4) && +_lastD.tsa) || 0;
  /* CALLSTATS-TSA-END */
  if(_lastD && _lastD.oc==='pending' && _lastD.d===today() && _lastD.ph4===String(digits).slice(-4)){
    n.dials.pop();
  }
  var _row = {d:today(),ts:nowTS(),tsu:Date.now(),ph4:String(digits).slice(-4),oc:o.k,by:caller()};
  if(_tsd) _row.tsd = _tsd;
  if(_tsa){
    _row.tsa = _tsa;
    var _talk = Math.round((_row.tsu - _tsa) / 1000);
    if(CS_ANSWERED[o.k] && _talk > 0 && _talk <= 3600) _row.talk = _talk;
  }
  if(_rel) _row.rel = _rel;
  /* sx (2026-11-11): which source the dialed number came from ('t' skip trace, 'w' / 'h' / 'n' Whitepages,
     'p' pasted), so the prospect record can say "no answer on the skip-trace number". */
  var _sx = (typeof numSrc === 'function') ? numSrc(r, digits) : '';
  if(_sx) _row.sx = _sx;
  /* gk (2026-11-11): a callback logged from the script's gatekeeper step ("Got a callback time") was
     promised by someone who is not the owner. The row keeps oc 'callback' (cooldown, stats and the
     text panel read it as before); the mail route and the weekly scorecard do not count it as
     reaching the owner. A callback tapped straight from the card cannot be told apart. */
  if(o.k === 'callback' && _GK_CB === r.c) _row.gk = 1;
  _GK_CB = null;
  n.dials.push(_row);
  n.cooldownH=o.h;
  /* THE NO POLICY (see noState). A soft no that is served on its one resurface is spent by ANY
     outcome logged on that serve; a real conversation (talked / appointment / callback) clears the
     retirement outright -- they re-engaged, so ordinary cadence applies again. */
  if(_ns.soft && _ns.open && n.no !== 'hard') n.resurf = (n.resurf||0) + 1;
  /* The day and time the coach heard, for an appointment or a callback on this lead: a line in the
     note (what the board and the phone both show), the callback date on n.next the way setCallback
     writes it, and for an appointment on VERIFIED equity the next step itself. On unverified equity
     the next step stays "Verify equity" (ayBookedUnverified below): that rule is older than this. */
  /* The coach's call wrap-up, for whatever outcome he tapped: the note he kept goes on the lead, and
     what the owner said they want fills keepOrSell when nothing is recorded there yet. */
  var _cdw = coachDoneFor(r);
  if(_cdw && _cdw.k === o.k){
    if(_cdw.note){
      var _wl = today() + ' coach: ' + _cdw.note + (_cdw.objection ? ' [pushback: ' + _cdw.objection + ']' : '');
      n.note = n.note ? (n.note.indexOf(_wl) >= 0 ? n.note : (n.note + '\n' + _wl)) : _wl;
    }
    if(_cdw.want && !n.keepOrSell) n.keepOrSell = _cdw.want;
  }
  var _cdn = (o.k==='appt' || o.k==='callback') ? coachDoneFor(r) : null;
  if(_cdn && _cdn.when){
    var _cl = today() + (o.k==='appt' ? ' advisor call booked: ' : ' callback asked: ') + _cdn.when + ' (coach)';
    n.note = n.note ? (n.note.indexOf(_cl) >= 0 ? n.note : (n.note + '\n' + _cl)) : _cl;
    if(_cdn.iso && _cdn.iso >= today()){
      n.next = _cdn.iso;
      if(_cdn.hm){ var _p = _cdn.iso.split('-'), _q = _cdn.hm.split(':');
        n.nextTs = new Date(+_p[0], +_p[1]-1, +_p[2], +_q[0], +_q[1]).getTime(); }
      if(o.k==='appt' && eqFact(r) && !(n.nextStep && n.nextStep.date))
        n.nextStep = {date:_cdn.iso, what:('Advisor call ' + _cdn.when).slice(0,120)};
    }
  }
  if(o.k==='appt'){
    if(AY_STAGES.indexOf(n.status) < 1) n.status='Appointment';   /* never walk Offer made / Under contract back */
    if(!eqFact(r)) ayBookedUnverified(n, today(), Date.now());
  }
  else if(o.k==='dnc'){ n.no='hard'; n.noAt=n.noAt||Date.now(); stopEverywhere(r, digits); }
  else if(o.k==='wrong'){ n.wrongown=n.wrongown||today(); n.status=n.status||'Wrong number'; }
  else if(o.k==='talked'){ if(!_rel) n.status=n.status||'Contacted'; }
  else if(o.k==='notint'){
    n.status=n.status||'Not interested';
    if(n.no!=='hard'){
      if(n.no!=='soft'){ n.no='soft'; n.noAt=Date.now(); n.noWasLp=_wasLp(r); n.resurf=n.resurf||0; }
      else if(_ns.open){ n.resurf=Math.max(1, n.resurf||0); }   // second no on the resurface = permanent
    }
  }
  /* A gatekeeper's callback (gk, 2026-11-11) is not the owner re-engaging, so it does not clear a soft no. */
  if(!_rel && !_row.gk && (o.k==='talked'||o.k==='appt'||o.k==='callback') && n.no==='soft'){ delete n.no; delete n.noAt; delete n.noWasLp; delete n.resurf; }
  else if(o.k==='callback') n.status=n.status||'Callback';
  else if(o.k==='gate') n.status=n.status||'Gatekeeper';
  else if(o.k==='badnum'){
    /* THE NUMBER is dead, not the person — no status, no opt-out, and the lead stays callable on
       every other number it has. Written to `badph`, the SAME field the morning worker's bad-number
       control uses, so one mark is honoured by both surfaces and badnum_audit.py can already read,
       quarantine and restore it. Digits only (the worker stores and compares digits) and union only:
       a suppression list may grow, never shrink. */
    var _bd = String(digits||'').replace(/\D/g,'');
    n.badph = n.badph || [];
    if(_bd && n.badph.indexOf(_bd) < 0) n.badph.push(_bd);
  }
  /* NO-ANSWER TO MAIL (2026-11-11): the first No answer or voicemail on a verified-equity lead puts it on
     the mail list (or the knock route inside 7 days of the sale). Same save as the outcome. */
  _LAST_AUTO = null;
  try{ var _ak = noAnswerRoute(r, o.k, digits); if(_ak) _LAST_AUTO = {c:r.c, k:_ak}; }catch(e){}
  // Retire it from the worker's queue on ANY logged outcome — same rule as the board's `callout`
  // dispatcher. Without this a lead worked here reappears in tomorrow's worker queue.
  retireFromWorkerQ(r.c);
  if(_WORKED.indexOf(r.c) < 0) _WORKED.push(r.c);
  /* THE FLAG freshCheck READS. It was declared `var touched=false`, read as `if(!touched) reload()`,
     and never assigned anywhere — so the guard its own comment promises ("never auto-reload once an
     outcome has been logged, that would lose his position mid-sequence") did the exact opposite.
     iOS returning from the dialer fires the freshness check; if a new build had landed, the page
     reloaded and dropped him back to lead 1 mid-sequence. Set it the moment work exists to lose. */
  touched = true;
  saveNotes();
  queueSync();
  try{ _gPosDrop(r.c); }catch(_e){}   /* the script goes back to the greeting for the next call to them */
  return fresh;
}
/* Write-back rides the board's existing Supabase team sync.
   PUSH IMMEDIATELY — do NOT use the board's 1.5s syncPushSoon debounce. iOS backgrounds this tab the
   instant the dialer opens, and a debounced push scheduled at tap time simply never fires. The cost
   of pushing on every outcome is one small request; the cost of missing one is the logged call.
   If fcTeamKey is absent we still log LOCALLY and say so — never block dialing on sync setup. */
var _pushRetryT=null, _pushRetryN=0;
function queueSync(){
  var k=null; try{k=localStorage.getItem('fcTeamKey');}catch(e){}
  if(!k){ $('sync').textContent='Logged to this phone only — team sync is off'; return; }
  /* RETRY. The push fired right before tel:/sms: navigation dies when iOS backgrounds the tab,
     and a failed push used to be simply gone — the outcome lived on this phone only.
     syncPush() NEVER rejects (it swallows failures internally and stamps fcLastPush only on a
     real 2xx), so a .catch-based retry is dead code — success is detected by the stamp moving. */
  var _before=null; try{ _before=localStorage.getItem('fcLastPush'); }catch(e){}
  var _resched=function(){
    if(_pushRetryN>=4) return;
    clearTimeout(_pushRetryT); _pushRetryN++;
    _pushRetryT=setTimeout(queueSync, 4000*_pushRetryN);
  };
  try{
    syncPush().then(function(){
      var _after=null; try{ _after=localStorage.getItem('fcLastPush'); }catch(e){}
      if(_after && _after!==_before){ clearTimeout(_pushRetryT); _pushRetryT=null; _pushRetryN=0; return; }
      _resched();
    }).catch(_resched);
  }catch(e){ _resched(); }
}
/* One shared dismissal timer, cleared on every show. Without this, back-to-back toasts (the norm
   now that the 650ms screen-holds are gone) let the FIRST toast's 1400ms timer strip the class off
   the SECOND — the confirmation he most needs flashes for a few ms and dies. */
var _toastT=null;
function toast(t,opts){
  var el=$('toast'); el.textContent=t; el.classList.add('on');
  el.classList.toggle('bad', !!(opts && opts.bad));
  clearTimeout(_toastT);
  _toastT=setTimeout(function(){el.classList.remove('on');},(opts && opts.ms) || 1400);
}

/* ON-DEVICE ERROR LOG. I cannot see his phone; "sometimes the buttons do not work" is a symptom
   with no traceback. Every caught error and every uncaught one lands in a small ring buffer
   (fcErrLog, last 20), and when any exist the top bar shows a red chip — tapping it shows the log
   for a screenshot. Field reports become tracebacks. */
function logErr(err, where){
  try{
    var log = JSON.parse(localStorage.getItem('fcErrLog')||'[]');
    log.push({t: nowTS(), d: today(), w: where||'', m: String(err && err.message || err).slice(0,200),
              s: String(err && err.stack || '').slice(0,300)});
    localStorage.setItem('fcErrLog', JSON.stringify(log.slice(-20)));
  }catch(e){}
}
window.addEventListener('error', function(ev){ logErr(ev.error||ev.message, 'window'); });
/* Tap OUTSIDE an open sheet closes it. An open drawer covers most of the card; taps on covered
   buttons hit the drawer body and did nothing visible — one of the shapes behind "sometimes the
   buttons do not work at all". Tap-outside-to-close is the behaviour every sheet UI trains. */
/* Post-swap tap shield (see the outcome handler): a click arriving <400ms after a screen swap is
   the tail of a double-tap aimed at the OLD screen — swallow it before any handler sees it. */
document.addEventListener('click', function(ev){
  if(window._tapShieldUntil && Date.now() < window._tapShieldUntil){
    /* stopImmediatePropagation, not stopPropagation: the sheet-close listener below is on the
       SAME node (document, capture) and would otherwise still run — a shielded ghost tap could
       close the script sheet mid-call. */
    ev.stopImmediatePropagation(); ev.preventDefault();
  }
}, true);
document.addEventListener('click', function(ev){
  var sh = document.getElementById('sheet');
  if(sh && sh.classList.contains('open') && !sh.contains(ev.target)) sh.classList.remove('open');
}, true);
window.addEventListener('unhandledrejection', function(ev){ logErr(ev.reason, 'promise'); });
function wire(){
  /* [data-l] NOT '.lane button'. The board-lane strip reuses the .lane class for its layout and its
     buttons carry data-b, so the bare selector matched them too and set `lane=undefined` — which
     laneDef() silently resolves to 'soon'. Tapping "TRACE" would have quietly switched the DIAL
     queue to Sale-soon and looked like nothing happened. Select on the attribute that means it. */
  Array.prototype.forEach.call(document.querySelectorAll('.lane button[data-v]'), function(b){
    b.onclick=function(){ _QVBACK=null; LKFROM=null; QVIEW=b.dataset.v; BLANE=null; i=0; render(); _lkSaveState(); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('.lane button[data-l]'), function(b){
    /* A lane tap during a one-off puts the SESSION's view back first (2026-10-19). It used to drop
       _QVBACK and keep the one-off's view, which left him in a Reached out session he never chose;
       a reload cured that only while restore refused every view but Untouched. */
    b.onclick=function(){ if(_QVBACK){ QVIEW=_QVBACK.v; _QVBACK=null; } lane=b.dataset.l; LKFROM=null; BLANE=null; i=0; render(); _lkSaveState();
      /* 2026-09-04: switching lanes also pulls fresh team state, so a category he opens does not show
         leads a teammate worked since the last 45s sync -- the "keeps bringing me back to people I've
         done" complaint on the team side. The immediate render() is instant; the pull corrects it. */
      if(localStorage.getItem('fcTeamKey')){ try{ syncPull().then(function(){ loadNotes();
        if(SCREEN==='lead'){ try{ render(); }catch(_e){} } }); }catch(e){} }
    };
  });
  /* BOARD LANES. Tapping the lane you are already in closes the view and hands the dial queue
     back — otherwise the only way out is the "hide" link, which is one more thing to find. */
  Array.prototype.forEach.call(document.querySelectorAll('.lane button[data-b]'), function(b){
    b.onclick=function(){ BLANE = (BLANE === b.dataset.b) ? null : b.dataset.b; i=0; render(); };
  });
  /* A DIALABLE row inside a board lane opens the normal card, in the dial lane that actually holds
     it. Jumping straight to the lead without moving `lane` would leave advance() walking a pool
     this lead is not in, so "next" would land somewhere unrelated. Find its lane first, then seek.
     Rows with no phone carry no data-open at all, so there is nothing here to tap. */
  Array.prototype.forEach.call(document.querySelectorAll('[data-open]'), function(el){
    el.onclick=function(){ _openCase(el.getAttribute('data-open')); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('.lane button[data-lk]'), function(b){
    b.onclick=function(){ if(BLANE === '__lk'){ _lkSaveState(); BLANE = null; i=0; render(); _lkSaveState(); return; }
      BLANE = '__lk'; i=0; render(); _lkScroll(true); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('.lane button[data-bkr]'), function(b){
    b.onclick=function(){ BLANE = (BLANE === '__bk') ? null : '__bk'; i=0; render(); try{ window.scrollTo(0, 0); }catch(e){} };
  });
  Array.prototype.forEach.call(document.querySelectorAll('button.bkdec'), function(b){
    b.onclick = function(ev){ ev.stopPropagation(); bkrSave(b.getAttribute('data-c'), b.getAttribute('data-n'), b.getAttribute('data-d')); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('button.bkskip'), function(b){
    b.onclick = function(ev){ ev.stopPropagation(); bkrSkip(b.getAttribute('data-c'), b.getAttribute('data-n')); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('button.lkf'), function(b){
    b.onclick=function(){ var v = b.getAttribute('data-eq'); LKEQ = v === '1'; LKSALE = v === '2'; LK30 = v === '3'; LKSKIPPED = false; LKVACANT = false; LKSHOW = 200; render(); _lkSaveState(); };
  });
  if($('lkskipped')) $('lkskipped').onclick = function(){
    LKSKIPPED = !LKSKIPPED; LKVACANT = false; LKSHOW = 200; LKFOCUS = null; render(); _lkSaveState();
  };
  if($('lkvacant')) $('lkvacant').onclick = function(){
    LKVACANT = !LKVACANT; LKSKIPPED = false; LKSHOW = 200; LKFOCUS = null; render(); _lkSaveState();
  };
  if($('lkvaccopy')) $('lkvaccopy').onclick = function(){ lkVacantCopy(); };
  Array.prototype.forEach.call(document.querySelectorAll('button.lkvac'), function(b){
    b.onclick = function(ev){ ev.stopPropagation(); lkVacantResult(b.getAttribute('data-c'), b.getAttribute('data-on') === '1'); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('button.lkaddress'), function(b){
    b.onclick = function(ev){ ev.stopPropagation(); lkAddressResult(b.getAttribute('data-c'), b.getAttribute('data-missing') === '1'); };
  });
  var _lkm = $('lkmore');
  if(_lkm) _lkm.onclick = function(){ LKSHOW += 200; var y = window.scrollY; render(); try{ window.scrollTo(0, y); }catch(e){} };
  Array.prototype.forEach.call(document.querySelectorAll('button.wpdial'), function(b){
    b.onclick=function(){ var c = b.getAttribute('data-c'), n = b.getAttribute('data-n'); if(c && n) lkSave(c, n); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('.lkcard button.mlone'), function(b){
    b.onclick = function(){
      var c = b.getAttribute('data-c');
      var lr = (COV || []).filter(function(x){ return x.c === c && x.lk; })[0];
      if(!lr){ toast('This lead is no longer on the lookup list', {bad:true}); return; }
      mailOnFile(lkAsDial(lr, ''), b);
    };
  });
  Array.prototype.forEach.call(document.querySelectorAll('button.lkclip'), function(b){
    b.onclick = function(){ lkClip(b.getAttribute('data-c')); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('button.lkpn'), function(b){
    b.onclick = function(){ lkSave(b.getAttribute('data-c'), b.getAttribute('data-n')); };
  });
  Array.prototype.forEach.call(document.querySelectorAll('button.lkadd'), function(b){
    b.onclick=function(){ var c = b.getAttribute('data-c');
      var inp = document.querySelector('input.lknum[data-c="' + c.replace(/"/g, '') + '"]');
      var v = inp ? _rawOf(inp) : '';
      /* EMAIL FROM THE LOOKUP LIST (2026-10-26, Alex: "enable personalized manual emailing with pre
         template email"). An address goes to the same templated composer and the same mailCheck as a
         dial card (opt-out, hard no, do-not-contact hold, reply on file, three-email ladder, bounce
         pause, investor lane); a number still goes to lkSave. */
      if(/@/.test(v) && !_lkPhones(v).length){
        var lr = (COV || []).filter(function(x){ return x.c === c && x.lk; })[0];
        if(!lr){ toast('This lead is no longer on the lookup list', {bad:true}); return; }
        /* KEEP IT (2026-11-18): the address is saved as the owner's (notes.wpe) the moment it is typed,
           not only after a send, so the Morning Worker emails it on its next run even if he backs out. */
        var _row = lkAsDial(lr, ''), _ck = mailCheck(_row, v);
        if(_ck.addr && !_ck.why){ var _n = notes[c] = notes[c] || {status:'', note:''};
          _n.wpe = _n.wpe || []; if(_n.wpe.indexOf(_ck.addr) < 0){ _n.wpe.push(_ck.addr); saveNotes(); try{ queueSync(); }catch(e){} } }
        screenMail(_row, v, function(){ SCREEN = 'lead'; BLANE = '__lk'; render(); });
        if(SCREEN === 'mail'){ delete LKDRAFT[c]; _lkSaveState(); }
        return;
      }
      lkSave(c, v); };
  });
  wireWpcBtns();
  // "see the call log" on the hidden-count line — the registry of who has been called, by whom
  var rl = $('reglink');
  if(rl) rl.onclick = function(e){ e.preventDefault(); screenRegistry(); };
  var cl = $('cstatslink');
  if(cl) cl.onclick = function(e){ e.preventDefault(); _csDays = 1; screenCallStats(); };
  var rtl = $('routeslink');
  if(rtl) rtl.onclick = function(e){ e.preventDefault(); screenRoutes(); };
  // the session strip: tap to set today's dial goal (dialGoal / setDialGoal)
  var ss = $('sess');
  if(ss) ss.onclick = function(e){ e.preventDefault(); if(e.target && e.target.id === 'bkeybtn'){ setBridgeKey(); render(); return; } setDialGoal(); };
}
/* Open one lead's card in the dial lane that holds it (a board-lane row, or a lead just given a
   number on the Find-a-number list). */
function _openCase(c, num){
  _PKPIN = c; _MOVE = 1;   /* opened on purpose: this case holds its owner's one card, and render() may leave the lead it is on */
  if(LKFROM && c !== LKFROM) LKFROM = null;   /* a different lead opened on purpose: no way back to the list */
  var lane0 = lane;
  for(var q=0;q<LANES.length;q++){
    var L=LANES[q]; var hit=-1;
    if(!ROWS.some(function(r){ return r.c===c && L.pred(r); })) continue;
    lane=L.k; BLANE=null;
    /* Opening a specific lead lands in whichever view holds it, so a retry opened ON PURPOSE
       from a board list or the lookup is not refused by the Untouched default. */
    var _qvWas = QVIEW, _laneWas = lane0, _cardWas = (cur && cur.c) || null;
    try{ var _rw = ROWS.filter(function(r){ return r.c === c; })[0]; if(_rw) QVIEW = _viewOf(_rw); }catch(_e){}
    var P=pool();
    for(var j=0;j<P.length;j++) if(P[j].c===c){ hit=j; break; }
    if(hit>=0){ if(!_QVBACK && (QVIEW !== _qvWas || lane !== _laneWas)) _QVBACK = {v:_qvWas, l:_laneWas, c:_cardWas}; i=hit; render();
      if(num && cur && cur.c === c){ var ix = (cur.p || []).indexOf(num); if(ix >= 0){ phIdx = ix; screenLead(); } }
      return true; }
    QVIEW = _qvWas; lane = _laneWas;
  }
  /* In no dial lane we can open — suppressed, claimed by the other phone, or on the other
     seat. Say which rather than doing nothing when tapped. */
  var held = ROWS.filter(function(r){ return r.c === c; })[0], reason = '';
  if(held){
    if(_clmOwner(c)) reason = 'A teammate is on this lead right now';
    else if(!_seatMine(held)) reason = 'This lead belongs to the other caller';
    else reason = (supReason(held, 'all') || {}).t || '';
  }
  toast((num ? 'Number saved. ' : '') + (reason || 'This prospect is unavailable for a call right now'), {bad:true});
  return false;
}
/* ══════════════ FIND A LEAD (2026-11-19, Alejandro) ══════════════
   "what about all of the leads that aren't on that screen and I'm trying to look up? Something like
   a search bar ... that works and looks up the cases with no issue at all."
   The search button in the top bar opens this screen. It searches every lead this page carries: the
   dial rows (ROWS) and the coverage rows for the rest of the book (COV), one result per case, the
   dial row winning when a case is in both. A case number in any format (CACE-26-018699, 26-018699,
   2026-018699-CA-01), an owner name in any order or part of one, or a piece of the street.
   READ ONLY, AND IT LOOSENS NOTHING. The status on each result is worked out from the same gates the
   lists use: hardSuppressed(), the coverage row's own build-time holds, _clmOwner(), _seatMine(),
   supReason() per dial lane and _lkOk(). A lead in the dial queue opens through _openCase, which runs
   pool() and every gate again; a Find a number lead lands on its own card on that list, where lkSave,
   mailCheck and screenMail still decide. Everything else opens a detail with the reason and no dial,
   text or email button. The last query is kept on this phone only; nothing is synced or sent. */
var FL_KEY = 'fcFindQ', FL_MAX = 25, _FLIX = null, _FLQ = '', _FLT = null, _FLRES = [], _FLSHEET = false;
/* LEADS YOU JUST WORKED (2026-11-19, Alejandro: "I just saved a prospect's information ... I refresh,
   or close Call Mode and open it again ... it doesn't stay on the prospect that I was on"). Saving a
   number or logging a call takes the lead OUT of the list he was on (it becomes a dial row, or cools
   down), so the place-restore had nothing to land on. Every lead he ACTS on (number saved, call
   logged) is remembered here, on this phone only, newest first, 48 hours. The top bar offers the
   last one and Find a lead lists them. Opening one goes through flOpen: every gate still runs, and a
   lead that may not be worked right now opens read-only with the reason. Nothing is synced. */
var _RECK = 'fcRecent:' + (typeof location !== 'undefined' ? location.pathname.replace(/index\.html?$/i, '') : '');
function _recRead(){
  try{
    var a = JSON.parse(localStorage.getItem(_RECK) || '[]'), keep = Date.now() - 48 * 3600000;
    return (Array.isArray(a) ? a : []).filter(function(x){ return x && typeof x.c === 'string' && x.ts > keep; }).slice(0, 8);
  }catch(e){ return []; }
}
function recAdd(c){
  try{
    if(!c) return;
    var a = _recRead().filter(function(x){ return x.c !== c; });
    a.unshift({c: String(c), ts: Date.now()});
    localStorage.setItem(_RECK, JSON.stringify(a.slice(0, 8)));
  }catch(e){}
}
function recentLeads(){
  var by = Object.create(null), out = [];
  try{ _flIndex().forEach(function(e){ by[e.c] = e; }); }catch(e){ return out; }
  _recRead().forEach(function(x){ if(by[x.c]) out.push(by[x.c]); });
  return out;
}
function _flLoadQ(){ try{ var v = localStorage.getItem(FL_KEY); return typeof v === 'string' ? v.slice(0, 80) : ''; }catch(e){ return ''; } }
function _flSaveQ(q){ try{ if(q) localStorage.setItem(FL_KEY, String(q).slice(0, 80)); else localStorage.removeItem(FL_KEY); }catch(e){} }
/* A case number reduced to {yy, seq}: the two digits of the filing year and the sequence number
   without its leading zeros. "CACE-26-018699", "26-018699", "2026-018699-CA-01", "CACE26018699" and
   "50-2026-CA-018699-XXXA-MB" all come out as {yy:'26', seq:'18699'}. pre = the digits as typed
   (four-digit year cut to two) for prefix matching while he is still typing. */
function _flCaseKey(s){
  var runs = String(s || '').match(/\d+/g) || [], yy = '', seq = '', seqRaw = '', k, r;
  for(k = 0; k < runs.length && !yy; k++){
    r = runs[k];
    if(r.length === 4 && /^(19|20)/.test(r)){ yy = r.slice(2); runs.splice(k, 1); break; }
  }
  if(!yy){
    for(k = 0; k < runs.length; k++){
      r = runs[k];
      if(r.length === 2 && runs.length > 1){ yy = r; runs.splice(k, 1); break; }
      if(r.length >= 7 && r.length <= 9){ yy = r.slice(0, 2); runs[k] = r.slice(2); break; }
    }
  }
  for(k = 0; k < runs.length; k++){ if(runs[k].length >= 3 && runs[k].length > seqRaw.length) seqRaw = runs[k]; }
  if(!seqRaw && runs.length) seqRaw = runs[0];
  seq = seqRaw.replace(/^0+/, '');
  return {yy: yy, seq: seq, raw: seqRaw};
}
/* Lower case words between spaces. "44th" and "44" are the same street: the page shows ordinals
   ("NW 44th AVE") but he may type either, so the ordinal ending is dropped on both sides. */
function _flWords(s){
  return ' ' + String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').replace(/\b(\d+)(st|nd|rd|th)\b/g, '$1').trim() + ' ';
}
var _FLCT = {MI:'Miami-Dade', BR:'Broward', PA:'Palm Beach'};
function _flIndex(){
  var R = (typeof ROWS !== 'undefined' && ROWS) || [], C = (typeof COV !== 'undefined' && COV) || [];
  if(_FLIX && _FLIX.r === R && _FLIX.rn === R.length && _FLIX.c === C && _FLIX.cn === C.length) return _FLIX.list;
  var seen = Object.create(null), list = [];
  var add = function(r, dial){
    if(!r || !r.c || seen[r.c]) return;
    seen[r.c] = 1;
    var ck = _flCaseKey(r.c);
    list.push({c: r.c, r: r, dial: dial,
               cn: String(r.c).toUpperCase().replace(/[^A-Z0-9]/g, ''),
               yy: ck.yy, seq: ck.seq, dig: ck.yy + (ck.seq ? ('000000' + ck.seq).slice(-Math.max(6, ck.seq.length)) : ''),
               nm: _flWords([r.o, r.on].join(' ')),
               ad: _flWords([r.a, r.ag].join(' '))});
  };
  R.forEach(function(r){ add(r, true); });
  C.forEach(function(r){ add(r, false); });
  _FLIX = {r: R, rn: R.length, c: C, cn: C.length, list: list};
  return list;
}
/* Best match first: 0 exact case, 1 case prefix, 2 name or street (whole words before partial
   ones), then the soonest sale. */
function flSearch(q){
  q = String(q || '').trim().slice(0, 80);
  if(!q) return [];
  var L = _flIndex(), hits = [];
  /* A PHONE NUMBER (7+ digits, nothing but number characters): the lead that number is on, from the
     baked index or from a number saved on the lead. Case numbers are shorter or carry letters. */
  if(/^[\d\s().+\-]+$/.test(q) && digitsOf(q).length >= 7){
    var _pc = Object.create(null), _ph = [];
    try{ phLookup(q).forEach(function(h){ _pc[h.c] = 1; }); }catch(e){}
    for(var _k = 0; _k < L.length; _k++) if(_pc[L[_k].c]) _ph.push(L[_k]);
    if(_ph.length) return _ph.slice(0, FL_MAX);
  }
  var hasDig = /\d/.test(q);
  var caseLike = hasDig && (/^[\d\s\-\/]+$/.test(q) || !/\s/.test(q));
  var qk = caseLike ? _flCaseKey(q) : null;
  var qcn = q.toUpperCase().replace(/[^A-Z0-9]/g, '');
  var qdig = qk ? (qk.yy + qk.raw) : '';
  var toks = _flWords(q).trim().split(' ').filter(Boolean);
  for(var k = 0; k < L.length; k++){
    var e = L[k], sc = 9, whole = 0;
    if(qk && qk.seq){
      if(e.seq === qk.seq && (!qk.yy || qk.yy === e.yy)) sc = 0;
      else if((qk.yy && qdig.length >= 4 && e.dig.indexOf(qdig) === 0)
              || (!qk.yy && qk.raw.length >= 3 && (e.dig.slice(2).indexOf(qk.raw) === 0 || e.seq.indexOf(qk.raw.replace(/^0+/, '')) === 0))
              || (qcn.length >= 4 && e.cn.indexOf(qcn) === 0)) sc = 1;
    } else if(qcn.length >= 4 && e.cn.indexOf(qcn) === 0) sc = 1;
    if(sc > 2 && toks.length){
      var all = true, hay = e.nm + e.ad;
      for(var t = 0; t < toks.length; t++){
        var tk = toks[t];
        if(hay.indexOf(' ' + tk + ' ') >= 0) whole++;
        else if(hay.indexOf(' ' + tk) < 0){ all = false; break; }
      }
      if(all) sc = 2;
    }
    if(sc < 9) hits.push({e: e, sc: sc, w: whole});
  }
  hits.sort(function(a, b){
    if(a.sc !== b.sc) return a.sc - b.sc;
    if(a.w !== b.w) return b.w - a.w;
    var da = _flDays(a.e.r), db = _flDays(b.e.r);
    return (da - db) || (a.e.c < b.e.c ? -1 : a.e.c > b.e.c ? 1 : 0);
  });
  return hits.slice(0, FL_MAX).map(function(h){ return h.e; });
}
function _flDays(r){
  var v = (typeof r.d === 'number') ? r.d : (typeof r.days === 'number' ? r.days : 99999);
  return v >= 0 ? v : 99999;
}
function _flWhen(r){
  var bv = _bView(r);
  if(bv.auction){
    var t = 'Sale ' + bv.auction;
    if(bv.days != null && bv.days < NO_SALE) t += bv.days < 0 ? ' (date passed)' : bv.days === 0 ? ' (today)' : ' (in ' + bv.days + 'd)';
    return t;
  }
  if(r.lp || r.xf || r.st === 'LP') return 'No sale date' + (r.x ? ' &middot; filed ' + esc(r.x) : '');
  return 'No sale date on file';
}
/* WHERE THIS LEAD IS, worked out now from the same gates the lists use (never cached: a teammate's
   opt-out or claim can land between two searches).
   k: 'queue' | 'lk' | 'seat' | 'claim' | 'held' | 'off'.  Only 'queue' and 'lk' are tappable into a
   card; the rest open a read-only detail. */
function flStatus(e){
  var r = e.r, c = e.c, h, who;
  if(e.dial){
    h = hardSuppressed(r);
    if(h) return {k:'held', t:'Held: ' + h};
    if((r.p || []).length && nextLivePh(r, 0) < 0) return {k:'held', t:'Held: every number marked bad'};
    who = _clmOwner(c);
    if(who) return {k:'claim', t:'A teammate is on it right now', w:who};
    if(!_seatMine(r)) return {k:'seat', t:'On the other caller\'s list'};
    var first = '', ok = false;
    for(var q = 0; q < LANES.length && !ok; q++){
      var L = LANES[q];
      if(!L.pred(r)) continue;
      var sr = supReason(r, L.k);
      if(!sr.k) ok = true; else if(!first) first = sr.t;
    }
    if(ok) return {k:'queue', t:'In your dial queue'};
    return {k:'held', t:'Held: ' + (first || 'not in a dial lane right now')};
  }
  /* coverage row: the build's own holds first, then the person-wide notes */
  if(r.oo) return {k:'held', t:'Held: on the do-not-contact list'};
  if(r.client) return {k:'held', t:'Held: existing client, Alejandro handles it directly'};
  if(r.saleBkAct) return {k:'held', t:'Held: bankruptcy stay on the sale'};
  if(r.lpDismissed) return {k:'held', t:'Held: the lis pendens was dismissed'};
  if(r.sibclaimed) return {k:'held', t:'Held: claimed on a related case'};
  h = hardSuppressed(lkAsDial(r, ''));
  if(h) return {k:'held', t:'Held: ' + h};
  who = _clmOwner(c);
  if(who) return {k:'claim', t:'A teammate is on it right now', w:who};
  if(r.lk){
    if(!_seatMine(r)) return {k:'seat', t:'On the other caller\'s list'};
    if(_lkOk(r)) return {k:'lk', t:'On Find a number'};
    return {k:'held', t:'Held: not on a list right now'};
  }
  var np = r.np || 0;
  if(np && r.kd && r.kd >= np) return {k:'held', t:'Held: do-not-call on every number'};
  return {k:'off', t:'Not on a call list: ' + (np ? 'has a number, not in today\'s dial queue'
                                                  : 'no number on file and not cleared for Find a number')};
}
var _FLCOL = {queue:'#1f8a4c', lk:'#1F6FEB', seat:'#6b5a2a', claim:'#8a5a1f', held:'#8a2a2a', off:'#3a4a6b'};
function _flCard(e, ix){
  var r = e.r, st = flStatus(e), ct = r.ct ? (_FLCT[r.ct] || r.ct) : '';
  return '<div class="card flres" data-fx="' + ix + '" style="cursor:pointer"><b>' + esc(ownerLabel(r)) + '</b>'
       + ' <span class="chip" style="background:' + _FLCOL[st.k] + ';color:#fff">' + esc(st.t) + (st.w ? ' (' + esc(st.w) + ')' : '') + '</span>'
       + '<div class="sub">' + esc(propertyLabel(r)) + '</div>'
       + '<div class="sub">' + esc(r.c) + (ct ? ' &middot; ' + esc(ct) : '') + ' &middot; ' + _flWhen(r) + '</div></div>';
}
function _flResults(q){
  var box = $('flres'); if(!box) return;
  q = String(q || '').trim();
  _FLRES = q ? flSearch(q) : recentLeads();
  if(!q){
    box.innerHTML = '<div class="sub" style="padding:8px 2px">Type a case number, an owner\'s name, part of the street, or a phone number.</div>'
      + (_FLRES.length ? '<div class="ltag" style="margin:8px 2px 4px">LEADS YOU JUST WORKED</div>' + _FLRES.map(_flCard).join('') : '');
    Array.prototype.forEach.call(box.querySelectorAll('.flres'), function(el){
      el.onclick = function(){ var e = _FLRES[+el.getAttribute('data-fx')]; if(e) flOpen(e); };
    });
    return;
  }
  if(!_FLRES.length){ box.innerHTML = '<div class="card"><b>No lead matches &ldquo;' + esc(q) + '&rdquo;.</b><div class="sub">'
    + 'Searched all ' + _flIndex().length + ' leads on this phone. A lead not in this build is not on the phone yet.</div></div>'; return; }
  box.innerHTML = _FLRES.map(_flCard).join('')
    + (_FLRES.length >= FL_MAX ? '<div class="sub" style="padding:6px 2px">Top ' + FL_MAX + ' shown. Type more to narrow it.</div>' : '');
  Array.prototype.forEach.call(box.querySelectorAll('.flres'), function(el){
    el.onclick = function(){ var e = _FLRES[+el.getAttribute('data-fx')]; if(e) flOpen(e); };
  });
}
function screenFind(){
  if(SCREEN !== 'find' && SCREEN !== 'finddetail'){
    _sideEnter();
    try{ _FLSHEET = document.getElementById('sheet').classList.contains('hid'); }catch(e){ _FLSHEET = false; }
  }
  SCREEN = 'find';
  try{ document.getElementById('sheet').classList.add('hid'); }catch(e){}
  if(!_FLQ) _FLQ = _flLoadQ();
  $('app').innerHTML = DFNAV + '<div class="card"><b>&#128270; Find a lead</b>'
    + '<div class="sub">Case number in any format, the owner\'s name in any order, or part of the street. '
    + 'Searches every lead on this phone (' + _flIndex().length + ').</div>'
    + '<input id="flq" type="search" autocomplete="off" autocapitalize="off" spellcheck="false" '
    + 'placeholder="26-018699 &middot; Yang Danny &middot; 4272 SW 124" style="width:100%;margin-top:8px" value="' + esc(_FLQ) + '">'
    + '<button class="ghost" id="flback" style="margin-top:8px">&larr; Back</button></div>'
    + '<div id="flres"></div><div class="sheetpad"></div>';
  var inp = $('flq');
  inp.oninput = function(){
    _FLQ = inp.value; clearTimeout(_FLT);
    _FLT = setTimeout(function(){ _flSaveQ(_FLQ); _flResults(_FLQ); }, 120);
  };
  inp.onkeydown = function(ev){ if(ev.key === 'Enter'){ clearTimeout(_FLT); _FLQ = inp.value; _flSaveQ(_FLQ); _flResults(_FLQ); try{ inp.blur(); }catch(e){} } };
  $('flback').onclick = flClose;
  _flResults(_FLQ);
  try{ window.scrollTo(0, 0); inp.focus(); }catch(e){}
}
function flClose(){
  clearTimeout(_FLT);
  try{ if(!_FLSHEET) document.getElementById('sheet').classList.remove('hid'); }catch(e){}
  _sideBack();
}
/* THE WHOLE CARD FROM THE SEARCH (2026-12-08, Alejandro: "when i search them up i need to be able to go on
   it without issues i want the whole card to appear"). A lead called a minute ago, or resting between
   cadence touches, opened as a read-only "Held: called 1m ago" stub. A dial row held only by those soft
   holds now opens its full card. What still opens the read-only detail: do-not-contact / opt-out / stay /
   dead (hardSuppressed), every number marked bad, a teammate on it right now (claim), the other caller's
   half of the split (seat), and leads with no dial row. screenLead() asks hardSuppressed() again at paint, so this loosens nothing there. */
function _flForceOk(e){
  if(!e || !e.dial || !e.r) return false;
  if(hardSuppressed(e.r)) return false;
  if((e.r.p || []).length && nextLivePh(e.r, 0) < 0) return false;
  if(!(e.r.p || []).length) return false;
  if(_clmOwner(e.c)) return false;
  if(!_seatMine(e.r)) return false;              /* the team split: the other caller's lead stays read-only */
  return true;
}
function _flForceOpen(e){
  var r = e.r;
  try{ document.getElementById('sheet').classList.remove('hid'); }catch(_e){}
  _SIDEUP = null; LKFROM = null; BLANE = null; SCREEN = 'lead';
  _FORCEC = e.c; _PKPIN = e.c;
  cur = r; phIdx = 0; _PHPICK = '';
  var lv = nextLivePh(r, 0); if(lv >= 0) phIdx = lv;
  try{ renderSheet(r); }catch(_e){}
  try{ _clmTake(r.c); }catch(_e){}
  screenLead();
  try{ window.scrollTo(0, 0); }catch(_e){}
}
/* Tap a result. Status is re-read at the tap: a claim or an opt-out may have landed since the list
   was drawn. */
function flOpen(e){
  var st = flStatus(e);
  if(st.k === 'queue'){
    try{ document.getElementById('sheet').classList.remove('hid'); }catch(_e){}
    _SIDEUP = null; LKFROM = null; SCREEN = 'lead';
    _openCase(e.c);
    if(!(cur && cur.c === e.c)){                  /* _openCase refused it (cooling down, the list moved) */
      if(_flForceOk(e)) _flForceOpen(e); else flDetail(e);
    }
    return;
  }
  if(st.k === 'held' && _flForceOk(e)){ _flForceOpen(e); return; }
  if(st.k === 'lk'){
    try{ document.getElementById('sheet').classList.remove('hid'); }catch(_e){}
    _SIDEUP = null; LKFROM = null; LKEQ = false; LKSALE = false; LK30 = false; LKFOCUS = e.c;
    var L = lkSorted(), at = -1;
    for(var k = 0; k < L.length; k++) if(L[k].c === e.c){ at = k; break; }
    if(at < 0){ flDetail(e); return; }
    if(at >= LKSHOW) LKSHOW = Math.min(5000, Math.ceil((at + 1) / 200) * 200);
    SCREEN = 'lead'; BLANE = '__lk';
    render();
    _lkSaveState();
    try{
      var sel = String(e.c).replace(/"/g, '');
      var card = document.querySelector('.lkcard[data-lkc="' + sel + '"]');
      if(card && card.scrollIntoView) card.scrollIntoView({block: 'center'});
      var inp = document.querySelector('input.lknum[data-c="' + sel + '"]');
      if(inp) inp.focus();
    }catch(_e){}
    return;
  }
  flDetail(e);
}
/* READ-ONLY. No dial, text or email control is drawn here, for any status. */
function flDetail(e){
  var r = e.r, st = flStatus(e), ct = r.ct ? (_FLCT[r.ct] || r.ct) : '';
  SCREEN = 'finddetail';
  try{ document.getElementById('sheet').classList.add('hid'); }catch(_e){}
  var why = st.k === 'claim' ? (esc(st.w) + ' opened this lead in the last 90 minutes. It comes back when they log the call or the claim runs out.')
          : st.k === 'seat' ? 'The team split puts this lead on the other phone. It is theirs to call.'
          : st.k === 'queue' ? 'It is in the dial queue but could not be opened right now (cooling down, or the list moved). Try again from the queue.'
          : st.k === 'lk' ? 'It is on Find a number but could not be found on the list right now.'
          : st.k === 'off' ? 'This lead is on the board but not on any call list on this phone.'
          : 'This lead is held. Nothing on this phone may call, text or email it.';
  $('app').innerHTML = DFNAV + '<div class="card fldet"><b>' + esc(ownerLabel(r)) + '</b>'
    + '<div class="sub">' + esc(propertyLabel(r)) + '</div>'
    + '<div class="sub">' + esc(r.c) + (ct ? ' &middot; ' + esc(ct) : '') + ' &middot; ' + _flWhen(r) + '</div>'
    + '<div class="band" style="margin-top:10px"><div class="bl">' + esc(st.t) + '</div>'
    + '<div class="regsub" style="margin-top:4px">' + why + '</div></div>'
    + '<button class="ghost" id="fldback" style="margin-top:10px">&larr; Back to the search</button></div><div class="sheetpad"></div>';
  $('fldback').onclick = function(){ screenFind(); };
  try{ window.scrollTo(0, 0); }catch(_e){}
}
/* One listener for the search button in every top bar, so a screen that never runs wire() still
   opens it. */
if(typeof document !== 'undefined') document.addEventListener('click', function(ev){
  var rb = ev.target && ev.target.closest ? ev.target.closest('[data-reclast]') : null;
  if(rb){
    ev.preventDefault(); ev.stopPropagation();
    var _c = rb.getAttribute('data-reclast'), _e = recentLeads().filter(function(x){ return x.c === _c; })[0];
    if(_e){ if(SCREEN !== 'find' && SCREEN !== 'finddetail'){ try{ _sideEnter(); }catch(x){} } flOpen(_e); }
    return;
  }
  var b = ev.target && ev.target.closest ? ev.target.closest('[data-find]') : null;
  if(!b) return;
  ev.preventDefault(); ev.stopPropagation();
  try{ screenFind(); }catch(e){ logErr(e, 'find'); }
}, true);
/* Stale-cache heal. iPhone Safari is the named worst offender and a phone quietly serving last
   week's list is the failure most likely to go unnoticed. Never auto-reload once an outcome has
   been logged — that would lose his position mid-sequence. Offer the pill instead. */
var touched=false;
async function freshCheck(){
  try{
    /* BOTH URL FORMS. This assumed the path was always a DIRECTORY (/call/ -> /call/index.html),
       so opening the page at its explicit file URL — a bookmark, an iOS Add-to-Home-Screen, a
       pasted link — built /call/index.html/index.html, 404'd, and the catch below swallowed it in
       silence. The whole job of this function is to notice a stale cache ("a phone quietly serving
       last week's list is the failure most likely to go unnoticed", per the comment above it), and
       for anyone on the file URL it had been doing nothing at all. Caught by the first runtime test
       of this page, 2026-08-26. */
    var _p=location.pathname;
    var u=/\.html?$/i.test(_p) ? _p : _p.replace(/\/$/,'')+'/index.html';
    var res=await fetch(u+'?_='+Date.now(),{headers:{'Range':'bytes=0-1200'}});
    var t=await res.text();
    /* [A-Za-z0-9]+, not [a-f0-9]+. The signature is a sha256 hex prefix today, so hex-only works —
       until the day it does not, and then this check silently goes back to never firing. The whole
       job of this function is to notice staleness; it must not be one format change from dead. */
    var m=t.match(/SIG="([A-Za-z0-9]+)"/);
    if(m && m[1]!==SIG){ if(!touched) location.reload(); else $('pill').style.display='block'; }
  }catch(e){}
}
/* ══════ CALL WORKFLOW — work timer + requested callbacks (spec sections 5 and 7) ══════
   Two inert modules (call_workflow.js: events, reducers, callback queue; call_workflow_timer.js: the
   Start/Pause/End controller) are inlined here. Events live ONLY on this phone (localStorage
   fcWfEvents); nothing is synced, uploaded or written into the notes store, the opt-out ledger or any
   suppression path. Reporting zone: America/New_York (proposed default, spec section 7).
   OWNER KEY: events carry owner_id 'pk:'+row.pk, the existing person key, and say so
   (owner_link 'pkey_unverified'). That is NOT a verified identity link; it is only used to make one
   request and its completion refer to the same row. */
__CWJS__
__CWTIMERJS__
var WF_TZ = 'America/New_York', WF_KEY = 'fcWfEvents', WF_TKEY = 'fcWfTimer';
var WF = {store: CW.newStore(), list: [], err: ''};
var WFDIAL = false, WFHID = false, WFREC = null, WFAUTO = '', _CBQ = null, _CBDUE = Object.create(null), _CBFUT = 0, _CBHELD = [];
function wfDevice(){ try{ return _deviceId(); }catch(e){ return 'dev-unknown'; } }
function wfCaller(){ return String(caller() || '').toLowerCase().replace(/[^a-z0-9]+/g, '-'); }
function wfLoad(){
  try{
    var raw = localStorage.getItem(WF_KEY), a = raw ? JSON.parse(raw) : [];
    if(!Array.isArray(a)) throw new Error('not a list');
    var keep = Date.now() - 90 * 86400000;
    a = a.filter(function(e){ var t = Date.parse(e && e.occurred_at_utc); return !(t < keep); }).slice(-5000);
    a.forEach(function(e){ if(CW.validate(e).ok){ CW.add(WF.store, e); WF.list.push(e); } });
  }catch(e){ WF.err = 'Workflow records on this phone could not be read'; }
}
function wfEmit(ev){
  var v = CW.validate(ev);
  if(!v.ok){ WF.err = 'Metrics not saved (' + v.errors.join(', ') + ')'; return false; }
  CW.add(WF.store, ev); WF.list.push(ev);
  try{ localStorage.setItem(WF_KEY, JSON.stringify(WF.list)); WF.err = ''; return true; }
  catch(e){ WF.err = 'Metrics not saved on this phone'; return false; }
}
function wfId(p){ return p + '-' + wfDevice() + '-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8); }
function wfEv(type, payload, r, at){
  var t = new Date(at || Date.now()).toISOString();
  return {schema_version: CW.SCHEMA, event_id: wfId(type), event_type: type, occurred_at_utc: t, recorded_at_utc: t,
          device_id: wfDevice(), caller_id: wfCaller() || null, owner_id: r && r.pk ? 'pk:' + r.pk : null,
          case_refs: r ? [r.c].concat(r.pcs || []) : [], payload: payload};
}
var WFT = CWTimer.create({deviceId: wfDevice(), tz: WF_TZ, now: function(){ return Date.now(); },
  mono: function(){ return (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now(); },
  emit: wfEmit, persist: function(s){ try{ localStorage.setItem(WF_TKEY, JSON.stringify(s)); }catch(e){} }});
function wfBoot(){
  wfLoad();
  try{
    var saved = JSON.parse(localStorage.getItem(WF_TKEY) || 'null');
    WFREC = WFT.recover(saved);
    /* A page reload mid-session (a deploy landing, iOS evicting the tab) used to leave the timer off
       until he noticed and re-tapped Start. If the timer was running within the idle window, start a
       NEW session for the same caller once a lead is on screen; the lost stretch stays unknown. */
    if(saved && saved.status === 'running' && saved.callerId && Date.now() - (+saved.ts || 0) < 5 * 60000) WFAUTO = saved.callerId;
    localStorage.removeItem(WF_TKEY);
  }catch(e){ WFREC = null; }
}
function wfMin(sec){ return Math.round(sec / 60); }
/* CLOCK IN (2026-11-04, Alex: "measure the actual time from where we are now and make it known on
   this clock that you only have X amount of time to work"). The bar used to show only "confirmed
   work", which drops every call, every app switch and every 5 quiet minutes, so a real hour of
   dialing read 4 min. The clock is plain wall time from the tap: it keeps running through calls,
   app switches and reloads, and only Pause and End work stop it. He picks how long he has when he
   clocks in and the bar counts that down. One record per phone (fcClock), for this caller only;
   nothing is synced, and it touches no send, note, ledger or suppression path.
   The confirmed-work events above still run underneath for the callback list. */
var CLK_KEY = 'fcClock', CLK_UPKEY = 'fcClockUpAt', _CLKUP = 0;
function clkGet(){
  try{
    var k = JSON.parse(localStorage.getItem(CLK_KEY) || 'null');
    if(!k || typeof k.start !== 'number' || k.by !== wfCaller()) return null;
    return k;
  }catch(e){ return null; }
}
function clkPut(k){ try{ if(k) localStorage.setItem(CLK_KEY, JSON.stringify(k)); else localStorage.removeItem(CLK_KEY); }catch(e){} }
function clkWorkedMs(k, now){
  if(!k) return 0;
  now = now || Date.now();
  var end = k.pauseAt || now;
  return Math.max(0, end - k.start - (k.pausedMs || 0));
}
function clkLeftMs(k, now){ return k && k.planMin ? k.planMin * 60000 - clkWorkedMs(k, now) : null; }
function clkFmt(ms, up){
  /* worked rounds down and time left rounds up, so the two always add up to the plan */
  var neg = ms < 0, m = (up ? Math.ceil : Math.floor)(Math.abs(ms) / 60000), h = Math.floor(m / 60);
  return (neg ? '-' : '') + h + ':' + ('0' + (m % 60)).slice(-2);
}
function clkWords(ms){
  var m = Math.round(Math.abs(ms) / 60000), h = Math.floor(m / 60);
  return (h ? h + ' h ' : '') + (m % 60) + ' min';
}
function clkClock(t){ try{ return new Date(t).toLocaleTimeString('en-US', {hour: 'numeric', minute: '2-digit'}); }catch(e){ return ''; } }
function clkIn(planMin){
  var c = wfCaller();
  if(!c){ toast('Pick who is calling first (access code), then clock in.'); return; }
  planMin = +planMin || 0;
  clkPut({by: c, start: Date.now(), planMin: planMin > 0 ? Math.round(planMin) : 0, pausedMs: 0, pauseAt: 0, upToast: 0});
  try{ WFT.start({callerId: c, caseId: cur && cur.c}); }catch(e){}
  toast(planMin > 0 ? 'Clocked in. You have ' + clkWords(planMin * 60000) + '.' : 'Clocked in.');
}
function clkPause(){ var k = clkGet(); if(k && !k.pauseAt){ k.pauseAt = Date.now(); clkPut(k); } try{ WFT.pause('manual'); }catch(e){} }
function clkResume(){
  var k = clkGet();
  if(k && k.pauseAt){ k.pausedMs = (k.pausedMs || 0) + Math.max(0, Date.now() - k.pauseAt); k.pauseAt = 0; clkPut(k); }
  try{ WFT.start({callerId: wfCaller(), caseId: cur && cur.c}); }catch(e){}
}
function clkOut(){
  var k = clkGet();
  if(k){
    var w = clkWorkedMs(k);
    try{ localStorage.setItem('fcClockLast', JSON.stringify({by: k.by, start: k.start, end: k.pauseAt || Date.now(), workedMs: w, planMin: k.planMin})); }catch(e){}
    toast('Clocked out. You worked ' + clkWords(w) + '.');
  }
  clkPut(null);
  try{ WFT.stop('manual'); }catch(e){}
}
function clkAdd(min){ var k = clkGet(); if(k){ k.planMin = (k.planMin || Math.ceil(clkWorkedMs(k) / 60000)) + min; k.upToast = 0; clkPut(k); } }
function clkAskOther(){
  var a = prompt('How many hours do you have to work? (for example 1.5)', '');
  var h = a == null ? NaN : parseFloat(a);
  if(isFinite(h) && h > 0 && h <= 16) clkIn(h * 60); else if(a != null) toast('Type the hours as a number, like 2 or 1.5');
}
function clkLine(k, now){
  now = now || Date.now();
  var w = clkWorkedMs(k, now), left = clkLeftMs(k, now);
  return 'Worked ' + clkFmt(w) + (left == null ? '' : (left > 0 ? ' \u00b7 ' + clkFmt(left, true) + ' left of ' + clkFmt(k.planMin * 60000)
                                                          : ' \u00b7 TIME UP (' + clkFmt(k.planMin * 60000) + ' done)'));
}
function clkTick(){
  try{ puTick(); }catch(e){}       /* the "On call mm:ss" readout rides this 1 s loop; runs clocked in or not */
  var k = clkGet(), el = document.getElementById('clk-t');
  if(!k) return;
  if(el) el.textContent = clkLine(k);
  var left = clkLeftMs(k);
  if(left != null && left <= 0 && !k.pauseAt && !k.upToast){
    k.upToast = 1; clkPut(k);
    toast('Time is up: you planned ' + clkWords(k.planMin * 60000) + '. Finish this call, then End work or add time.');
    try{ if(navigator.vibrate) navigator.vibrate([300, 150, 300]); }catch(e){}
    wfPaint();
  }
}
function wfBarHtml(){
  wfSyncCaller();
  var k = clkGet(), h;
  if(!k){
    var last = null; try{ last = JSON.parse(localStorage.getItem('fcClockLast') || 'null'); }catch(e){}
    var lastTxt = (last && last.by === wfCaller() && Date.now() - last.end < 86400000)
      ? '<span>last shift: ' + clkWords(last.workedMs) + ', clocked out ' + esc(clkClock(last.end)) + '</span>' : '';
    h = '<div class="wfbar"><b>Not clocked in</b><span>How long do you have?</span>'
      + '<button class="wfb go" data-wf="in60">1 h</button><button class="wfb go" data-wf="in120">2 h</button>'
      + '<button class="wfb go" data-wf="in180">3 h</button><button class="wfb go" data-wf="in240">4 h</button>'
      + '<button class="wfb" data-wf="inother">Other</button>' + lastTxt + '</div>';
  } else {
    var left = clkLeftMs(k), up = left != null && left <= 0;
    h = '<div class="wfbar"' + (up ? ' style="color:#F6E9C8;background:#5a1d1d;border-radius:8px;padding:4px 8px"' : '') + '>'
      + '<b>' + (k.pauseAt ? 'Paused' : 'Clocked in ' + esc(clkClock(k.start))) + '</b>'
      + '<span id="clk-t" style="font-size:15px;font-weight:800;color:' + (up ? '#F6E9C8' : 'var(--gold)') + ';font-variant-numeric:tabular-nums">' + esc(clkLine(k)) + '</span>'
      + (k.pauseAt ? '<button class="wfb go" data-wf="resume">Resume</button>' : '<button class="wfb" data-wf="pause">Pause</button>')
      + '<button class="wfb" data-wf="add30">+30 min</button><button class="wfb" data-wf="end">End work</button></div>';
  }
  if(WF.err) h += '<div class="supn" style="background:#3d2c08;color:#F6E9C8">' + esc(WF.err) + '</div>';
  return h;
}
function wfBar(){ return '<div id="wfbar">' + wfBarHtml() + '</div>'; }
function wfPaint(){ var el = document.getElementById('wfbar'); if(el) el.innerHTML = wfBarHtml(); }
function wfSyncCaller(){
  try{ var s = WFT.state(); if(s.status !== 'stopped' && s.callerId !== wfCaller()) WFT.stop('caller_switch'); }catch(e){}
}
function wfAct(a){
  wfSyncCaller();
  var m = /^in(\d+)$/.exec(a || '');
  if(m) clkIn(+m[1]);
  else if(a === 'inother') clkAskOther();
  else if(a === 'start') clkIn(0);
  else if(a === 'pause') clkPause();
  else if(a === 'resume') clkResume();
  else if(a === 'add30') clkAdd(30);
  else if(a === 'end') clkOut();
  wfPaint();
}
function wfDialReturn(){
  if(!WFDIAL || !WFHID) return; WFDIAL = false; WFHID = false;
  /* No "how many minutes" question any more (2026-11-04): the clock-in clock counts the call itself,
     and asking after each of 125 dials was the friction. The confirmed-work events record it as unknown. */
  WFT.returnFromDialer({kind: 'unknown'});
  wfResume();
  wfPaint();
}
/* START WORK COVERS THE WHOLE BLOCK (2026-11-02). Every Call tap paused the timer for the dialer and
   nothing ever restarted it, so after the first dial the bar read Paused / Start work again and every
   call after that went uncounted unless he re-tapped Start. A session paused only for the dialer or
   for another app now resumes when he is back; a manual Pause, an idle pause and End work do not. */
function wfResume(){
  try{
    if(document.hidden) return;
    wfSyncCaller();
    var c = wfCaller(), cc = cur && cur.c, k = clkGet();
    var ws = WFT.state();
    if(k && !k.pauseAt && cc && (ws.status === 'stopped' || (ws.status === 'paused' && ws.pauseReason !== 'dialer_launch'))){
      WFAUTO = ''; WFT.start({callerId: c, caseId: cc}); return; }
    if(WFAUTO){
      if(WFAUTO !== c){ WFAUTO = ''; return; }
      if(!cc) return;
      WFAUTO = '';
      if(WFT.state().status === 'stopped') WFT.start({callerId: c, caseId: cc});
      return;
    }
    WFT.resume({callerId: c, caseId: cc});
  }catch(e){}
}
document.addEventListener('click', function(ev){
  var b = ev.target && ev.target.closest ? ev.target.closest('[data-wf]') : null;
  if(b){ wfAct(b.getAttribute('data-wf')); ev.preventDefault(); }
}, false);
['click', 'touchstart', 'keydown', 'input'].forEach(function(n){ document.addEventListener(n, function(){
  /* A dial that never backgrounded the page (laptop, tel: handed to another device): the first touch
     back on the page is the return from that call. */
  if(WFDIAL && !WFHID){ WFHID = true; wfDialReturn(); }
  WFT.interaction();
}, true); });
document.addEventListener('visibilitychange', function(){
  if(document.hidden){ WFHID = true; WFT.hidden(); } else if(WFDIAL){ wfDialReturn(); } else { WFHID = false; wfResume(); }
  wfPaint();
});
setInterval(function(){ WFT.tick(); wfPaint(); }, 5000);
setInterval(clkTick, 1000);
wfBoot();

/* REQUESTED CALLBACKS. Only an owner-asked call with a concrete due time. A reminder after a
   no-answer, next/nextTs and an inbound reply are NOT callbacks and never appear here. The view only
   narrows what the existing gates allow: a due request whose lead is held (cooldown, stay, opt-out,
   other seat) is listed as HELD with the existing reason and cannot be dialled from here. */
function cbRefresh(){
  _CBDUE = Object.create(null); _CBFUT = 0;
  try{
    _CBQ = CW.callbackQueue(WF.store, {asof: Date.now()});
    _CBQ.due.forEach(function(it){ it.case_refs.forEach(function(c){ if(!_CBDUE[c]) _CBDUE[c] = it; }); });
    _CBFUT = _CBQ.future.length;
  }catch(e){ _CBQ = null; }
}
function cbWhen(iso){
  try{ return new Date(iso).toLocaleString('en-US', {timeZone: WF_TZ, weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'}) + ' ET'; }
  catch(e){ return iso; }
}
function cbNote(){
  var o = '';
  if(_CBFUT) o += '<div class="sub">' + _CBFUT + ' more requested callback' + (_CBFUT === 1 ? '' : 's') + ' due later (not shown until due).</div>';
  _CBHELD.forEach(function(h){
    var row = ROWS.filter(function(r){ return r.c === h.c; })[0];
    o += '<div class="supn">HELD &mdash; asked for ' + esc(cbWhen(h.due)) + (row ? ' &middot; ' + esc(ownerLabel(row)) : '')
      + ': ' + esc(h.why || 'on hold') + '. Stays open; no dialling from here.</div>';
  });
  return o;
}
function cbCard(r){
  var it = _CBDUE[r.c], later = null;
  if(!it && _CBQ) _CBQ.future.forEach(function(f){ if(!later && f.case_refs.indexOf(r.c) >= 0) later = f; });
  var h = '<div class="band"><div class="blab">CALLBACK THE OWNER ASKED FOR</div>';
  if(it || later){
    var x = it || later;
    h += '<div class="sub" style="text-align:left">Asked for ' + esc(cbWhen(x.due_utc)) + (x.overdue ? ' &mdash; <b>overdue</b>' : ' &mdash; not due yet')
      + (x.superseded_by_later_request ? ' &middot; a newer request exists for this owner' : '') + '</div>'
      + '<div class="wfbar">' + (it ? '<button class="wfb go" data-cb="done">Callback done: right owner talked</button>' : '')
      + '<button class="wfb" data-cb="resched">Move to the time below</button><button class="wfb" data-cb="cancel">Cancel request</button></div>';
  }
  h += '<div class="sub" style="text-align:left">Only if the owner asked for a call back at a time (Eastern):</div>'
    + '<div class="wfbar"><input type="date" id="cb-date"><input type="time" id="cb-time">'
    + '<label><input type="checkbox" id="cb-ask"> the owner asked for this call</label>'
    + '<button class="wfb" data-cb="save">Save request</button></div></div>';
  return h;
}
function cbSave(r, resched){
  if(!r.pk){ toast('Cannot track a callback on this lead: no owner key. Not saved.'); return; }
  var d = $('cb-date') && $('cb-date').value, t = $('cb-time') && $('cb-time').value;
  if(!d || !t){ toast('Pick the date and time they asked for'); return; }
  if(!resched && !($('cb-ask') && $('cb-ask').checked)){ toast('Tick the box: the owner asked for this call'); return; }
  var res = CW.resolveLocal(d + 'T' + t, WF_TZ);
  if(!res.ok && res.error === 'ambiguous'){
    var off = parseInt(prompt('That hour happens twice (clocks go back). Enter -240 for the first one (EDT) or -300 for the second (EST).', String(res.options[0])), 10);
    res = CW.resolveLocal(d + 'T' + t, WF_TZ, off);
  }
  if(!res.ok){ toast(res.error === 'nonexistent' ? 'That time does not exist (clocks jump forward). Pick another.' : 'Could not read that date and time'); return; }
  var due = new Date(res.utc).toISOString(), open = _CBDUE[r.c] || null;
  if(!open && _CBQ) _CBQ.future.forEach(function(f){ if(!open && f.case_refs.indexOf(r.c) >= 0) open = f; });
  if(resched){
    if(!open){ toast('No open request to move'); return; }
    wfEmit(wfEv('callback_rescheduled', {request_id: open.request_id, due_utc: due}, r));
  } else {
    wfEmit(wfEv('callback_requested', {request_id: wfId('req'), evidence_ref: 'caller_attested_in_call_mode', tz: WF_TZ,
      local_time: d + 'T' + t, due_utc: due, requested_by_owner: true, owner_link: 'pkey_unverified'}, r));
  }
  cbRefresh(); wfPaint(); toast(WF.err || 'Saved'); render();
}
function cbDone(r){
  var it = _CBDUE[r.c]; if(!it) return;
  if(!r.pk){ toast('Cannot confirm: this lead has no owner key. Not recorded.'); return; }
  if(!confirm('Confirm: you spoke with the OWNER (not someone else) and this is the callback they asked for.')) return;
  var lid = wfId('launch'), aid = wfId('att'), cid = wfId('conv');
  wfEmit(wfEv('launch_recorded', {launch_id: lid, attempt_id: aid}, r));
  wfEmit(wfEv('attempt_confirmed', {launch_id: lid, attempt_id: aid, attempted: 'yes', eligibility: 'pass', owner_link: 'pkey_unverified'}, r));
  wfEmit(wfEv('conversation_confirmed', {conversation_id: cid, attempt_id: aid, role: 'owner', role_verification: 'caller_attested', two_way: true}, r));
  wfEmit(wfEv('callback_completed', {request_id: it.request_id, conversation_id: cid}, r));
  cbRefresh(); wfPaint(); toast(WF.err || 'Callback recorded'); render();
}
function cbCancel(r){
  var it = _CBDUE[r.c]; if(!it && _CBQ) _CBQ.future.forEach(function(f){ if(!it && f.case_refs.indexOf(r.c) >= 0) it = f; });
  if(!it) return;
  if(!confirm('Cancel this requested callback? It will not count as completed.')) return;
  wfEmit(wfEv('callback_cancelled', {request_id: it.request_id}, r));
  cbRefresh(); wfPaint(); render();
}
document.addEventListener('click', function(ev){
  var b = ev.target && ev.target.closest ? ev.target.closest('[data-cb]') : null;
  if(!b || !cur) return;
  var a = b.getAttribute('data-cb');
  if(a === 'save') cbSave(cur, false); else if(a === 'resched') cbSave(cur, true);
  else if(a === 'done') cbDone(cur); else if(a === 'cancel') cbCancel(cur);
  ev.preventDefault();
}, false);

/* ══════════════════════ SCRIPT SHEET ══════════════════════
   Collapsed by default: one line of peek. Tap the grip (or the peek) to expand, tap again to close.
   The lead's numbers stay visible behind it — that is the whole point of a sheet rather than an
   overlay. It lives outside #app so advancing a lead never destroys it mid-sentence. */
var SCRIPT=__SCRIPT__, ciocIdx=-1, objIdx=-1;
var SCRIPT_ALL=SCRIPT;   /* the full payload; renderSheet shadows SCRIPT per lane (homeowner vs SCRIPT_ALL.bal) */
function sheetToggle(){
  $('sheet').classList.toggle('open');
  /* the bar's label depends on open / closed ("tap to start" over an open script read as stuck) */
  try{ if(_PEEKA) $('peek').innerHTML = _peekHtml(_PEEKA[0], _PEEKA[1], _PEEKA[2]); }catch(e){}
}
/* THE SCRIPT BAR (2026-11-19). It said "TAP TO START THE CALL" for the whole call: at step 9, and
   with the script open above it. Now it says where the call is. Not started: the opener and the
   start cue, as before. Started: the step number and its name, the same count the guided header
   shows. Open: how to close it. */
var _PEEKA = null;
function _peekHtml(pk, guided, S){
  var open = false; try{ open = $('sheet').classList.contains('open'); }catch(e){}
  var l1 = '<b>' + esc(pk) + '</b>', l2;
  if(!guided){
    l2 = '<span class="mut">&hellip; ' + (open ? 'tap here to close the script' : 'tap for the full script') + '</span>';
  } else {
    var st = String(_g.step || 'greet'), nm = '';
    if(st === 'greet' && !_g.stack.length){
      l2 = open ? '<b style="color:var(--gold)">&#9654; GUIDED CALL</b><span class="mut"> &middot; tap here to close</span>'
                : '<b style="color:var(--gold)">&#9654; TAP TO START THE CALL</b><span class="mut"> &middot; guided, one line at a time</span>';
    } else {
      if(st.indexOf('obj:') === 0) nm = 'THEY PUSHED BACK';
      else if(st.indexOf('end:') === 0) nm = 'CALL OVER, LOG IT';
      else { var sd = _gStep(S, st); nm = String((sd && (sd.k || sd.id)) || st); }
      l1 = '<b style="color:var(--gold)">&#9654; STEP ' + (_g.stack.length + 1) + '</b> &middot; <b>' + esc(nm) + '</b>';
      l2 = '<span class="mut">' + (open ? 'tap here to close the script' : 'tap to pick the call back up here') + '</span>';
    }
  }
  return '<div class="pk1">' + l1 + '</div><div class="pk1">' + l2 + '</div>'
       + '<div class="pk1 mut">Close with: <b>That&rsquo;s fair, right?</b></div>';
}
/* --sheeth = the COLLAPSED sheet's height (grip + peek + border + safe-area), 0 while it is hidden.
   Body padding, the Who-texted-me button and the new-list pill all stand on it, so nothing fixed
   lands on the opener line at any width or zoom. body.shopen hides the button over an open sheet. */
function _sheetPad(){
  try{
    var sh = document.getElementById('sheet'), h = 0;
    if(sh && getComputedStyle(sh).display !== 'none'){
      var g = document.getElementById('grip'), pk = document.getElementById('peek');
      h = Math.ceil((g ? g.offsetHeight : 0) + (pk ? pk.offsetHeight : 0) + 1
                    + (parseFloat(getComputedStyle(sh).paddingBottom) || 0));
    }
    var root = document.documentElement;
    if(root.style.getPropertyValue('--sheeth') !== h + 'px') root.style.setProperty('--sheeth', h + 'px');
    var open = !!(h && sh.classList.contains('open'));
    document.body.classList.toggle('shopen', open);
    /* The team-sync line rides INSIDE the open sheet, under the grip. At z-45 in page flow it
       painted across the open script; below the sheet it would be hidden exactly while he works
       with the script up. Collapsed, it goes back above the pill in normal flow. */
    var sy = document.getElementById('sync');
    if(sy && open && sy.parentNode !== sh) sh.insertBefore(sy, document.getElementById('peek'));
    else if(sy && !open && sy.parentNode === sh) document.body.insertBefore(sy, document.getElementById('pill'));
  }catch(e){}
}
(function(){
  try{
    var sh = document.getElementById('sheet');
    if(window.ResizeObserver){ var ro = new ResizeObserver(_sheetPad); ro.observe(sh); ro.observe(document.getElementById('peek')); }
    if(window.MutationObserver) new MutationObserver(_sheetPad).observe(sh, {attributes:true, attributeFilter:['class']});
    window.addEventListener('resize', _sheetPad);
    _sheetPad();
  }catch(e){}
})();

/* ONE LANGUAGE AT A TIME. Every script block used to render EN and ES stacked — on the call screen
   that stacked the opener twice, the close cue, the drawer peek and (on voicemail) two more blocks:
   his words, "too many transcripts, keep one on the screen." The board's both-languages instinct
   was right for a LIST you scan; on a phone mid-call it is double the reading at the worst moment.
   The chosen language persists (fcLang); the other is ONE tap away on the EN|ES chips. */
function lang(){ try{ return localStorage.getItem('fcLang')==='es' ? 'es' : 'en'; }catch(e){ return 'en'; } }
function setLang(v){
  try{ localStorage.setItem('fcLang', v); }catch(e){}
  // repaint whichever script surfaces are up, without touching flow state.
  if(SCREEN==='outcome' && cur){ screenOutcome(); }
  else if(SCREEN==='lead' && cur){ screenLead(); }
  /* The after-call panel too — its text templates are bilingual now, and a language toggle that
     left the old body on screen would send the wrong language. Rebuilt from its own saved args;
     repainting resets the chip selection to the default, which is the safe direction. */
  else if(SCREEN==='after' && _lastAfter){ afterCall(_lastAfter[0], _lastAfter[1], _lastAfter[2]); }
  else if(SCREEN==='mail' && _MAIL){ screenMail(_MAIL[0], _MAIL[1], _MAIL[2]); }
  else if(SCREEN==='routes'){ screenRoutes(); }
  else if(SCREEN==='record' && _RECC){ screenRecord(_RECC); }
  var _shr = _sheetLead(); if(_shr) renderSheet(_shr);
}
function langChips(){
  var L=lang();
  return '<span class="lchips"><button class="lchip'+(L==='en'?' on':'')+'" data-lang="en">EN</button>'
       + '<button class="lchip'+(L==='es'?' on':'')+'" data-lang="es">ES</button></span>';
}
function wireLang(root){
  Array.prototype.forEach.call((root||document).querySelectorAll('.lchip'), function(b){
    b.onclick=function(ev){ ev.stopPropagation(); setLang(b.dataset.lang); };
  });
}
/* FULL-SCREEN VOICEMAIL. The same words as the sheet's "IF NO ANSWER" block (VMEN/VMES, or the
   investor lane's SCRIPT.vm), big, alone on the screen. Logging goes through the SAME .oc outcome
   button the card uses, so a voicemail logged here is exactly a "Left voicemail" tap: a miss, 24h. */
/* NO VOICEMAIL-SALE SCRIPT ON A NUMBER THAT IS NOT THE OWNER'S (2026-11-01). The voicemail says
   "Public records show a court sale scheduled on your property", so whoever hears it learns about
   the filing; the call script's wrong-person rule is never to say foreclosure to a non-owner, and the
   after-call text is already withheld on these numbers. Held: a household member (hh), a name-only
   match (nm), a pasted number (wpm), a Whitepages likely owner not yet confirmed (l), and a number
   Whitepages gives to someone else (h, w), even when the skip trace tagged it. Everything else keeps
   the script: the owner, a Whitepages-confirmed owner, a skip-trace number with no contradiction.
   Returns the reason, or '' when the script may be shown. Wording of the voicemail is not touched. */
function _vmHold(r, i){
  var s = String(((r && r.ps) || [])[i] || ''), w = String((r && r.pw) || '').charAt(i);
  if(s==='hh' || s==='nm' || s==='wpm' || w==='l' || w==='h' || w==='w')
    return 'Not the owner’s confirmed number: no voicemail script. Do not leave a message about the case.';
  return '';
}
function _vmTexts(r){
  var S = (r && r.st==='BAL' && SCRIPT_ALL.bal) ? SCRIPT_ALL.bal : SCRIPT_ALL;
  return S.vm ? {en:S.vm.en, es:S.vm.es, tone:null} : {en:VMEN, es:VMES, tone:S.vmtone||null};
}
function vmClose(){ var o=document.getElementById('vmfull'); if(o && o.parentNode) o.parentNode.removeChild(o); }
function vmOpen(r){
  vmClose();
  var hold = _vmHold(r, phIdx) || hardSuppressed(r);
  var t=_vmTexts(r), es=(lang()==='es' && t.es);
  var o=document.createElement('div'); o.id='vmfull'; o.className='vmfull';
  o.innerHTML='<div class="vmin"><div class="vmtop"><span>VOICEMAIL &middot; READ IT LIVE</span>'+langChips()+'</div>'
    + _vmWarnHtml()
    + (hold ? '<div class="warnbar">' + esc(hold) + '</div>' : '')
    + (t.tone ? '<div class="mut" style="font-size:12px;margin-top:8px">'+esc(es && t.tone.es ? t.tone.es : t.tone.en)+'</div>' : '')
    /* the callback number never breaks across lines: he reads it aloud, slowly, twice */
    + '<div class="vmsay">'+esc(fillScript(es ? t.es : t.en, r))
        .split(esc(SENDER.phone||'\u0000')).join('<span style="white-space:nowrap">'+esc(SENDER.phone||'')+'</span>')+'</div>'
    + (hold ? '' : '<button class="vmlog" id="vmlog">&#10003;&nbsp; Left voicemail &mdash; log it</button>')
    + '<button class="vmx" id="vmx">Close</button></div>';
  document.body.appendChild(o);
  Array.prototype.forEach.call(o.querySelectorAll('.lchip'), function(b){
    b.onclick=function(ev){ ev.stopPropagation(); setLang(b.dataset.lang); vmOpen(r); };
  });
  o.querySelector('#vmx').onclick=function(){ vmClose(); };
  if(o.querySelector('#vmlog')) o.querySelector('#vmlog').onclick=function(){
    var hold = _vmHold(r, phIdx) || hardSuppressed(r);
    if(hold){ toast(hold, {bad:true}); return; }
    vmClose();
    var b=document.querySelector('.oc button[data-oc="voicemail"]');
    if(b && !b.disabled) b.click(); else toast('Tap "Left voicemail" below to log it');
  };
}
function say(en, es, r, firstOverride){
  if(lang()==='es' && es) return '<div class="say es">'+esc(fillScript(es, r, firstOverride))+'</div>';
  return '<div class="say">'+esc(fillScript(en, r, firstOverride))+'</div>'
       + (lang()==='es' && !es ? '<div class="noes">No Spanish version of this line yet.</div>' : '');
}

/* ══════════════ GUIDED CALL FLOW (2026-09-15) ══════════════
   One line at a time: the line -> TONE -> LISTEN -> tap what they said -> it routes you, opener to
   booked. A second renderer over the SAME payload (SCRIPT.flow references the constants the full
   sheet renders), never a second vocabulary. Additive GUIDED/FULL toggle; objection cards are detours
   with "continue where I was"; end states press the SAME .oc outcome button the card uses. Any throw
   falls back to the full sheet (logErr). Homeowner lane only (the balloon dict carries no `flow`). */
/* GUIDED is THE view (2026-09-15, Alejandro: "make it the main view"). Default ON; only an explicit
   tap on "view full script" (stored '0') turns it off, and that sticks per device. */
var _g = {on:true, step:'greet', stack:[], ret:null, kase:null};
try{ if(localStorage.getItem('fcGuided')==='0') _g.on=false; }catch(e){}
function _gSave(){ try{ localStorage.setItem('fcGuided', _g.on?'1':'0'); }catch(e){} }
/* WHERE HE IS IN THE SCRIPT, PER LEAD, FOR TODAY (2026-11-19). _g lived in memory only and was reset
   whenever the sheet was painted for a different lead, so the walk went back to step 1 on a reload
   (iOS drops the tab during the call) and whenever the card behind the sheet changed and came back.
   Kept on this phone only, keyed by case, dropped at midnight and when the call is logged (the next
   call opens at the greeting). Nothing here is synced and nothing reads it but the sheet. */
var _GPK = 'fcGuidedPos';
function _gPosAll(){
  try{ var s = JSON.parse(localStorage.getItem(_GPK) || 'null');
    if(s && s.d === today() && s.m && typeof s.m === 'object') return s; }catch(e){}
  return {d:today(), m:{}};
}
function _gPosSave(){
  try{
    if(!_g.kase) return;
    var s = _gPosAll();
    if(_g.step === 'greet' && !_g.stack.length) delete s.m[_g.kase];
    else s.m[_g.kase] = {s:String(_g.step), k:_g.stack.slice(-60), r:_g.ret || null, t:Date.now()};
    var ks = Object.keys(s.m);
    if(ks.length > 40){
      ks.sort(function(a, b){ return (s.m[a].t || 0) - (s.m[b].t || 0); });
      ks.slice(0, ks.length - 40).forEach(function(k){ delete s.m[k]; });
    }
    localStorage.setItem(_GPK, JSON.stringify(s));
  }catch(e){}
}
function _gPosLoad(c){
  var p = _gPosAll().m[c];
  if(!p || typeof p.s !== 'string' || !Array.isArray(p.k)) return null;
  return {step:p.s, stack:p.k.filter(function(x){ return typeof x === 'string'; }), ret:(typeof p.r === 'string' ? p.r : null)};
}
/* The call on this lead was logged: the next call to them starts at the greeting. */
function _gPosDrop(c){
  try{ var s = _gPosAll(); if(s.m[c]){ delete s.m[c]; localStorage.setItem(_GPK, JSON.stringify(s)); } }catch(e){}
  if(_g.kase === c){ _g.step = 'greet'; _g.stack = []; _g.ret = null; }
}
function secondName(r){
  /* (p1b) the co-owner on the card. r.o is "OWNER1; OWNER2"; the county roll may be "LAST,FIRST". */
  try{
    var parts=String((r&&r.o)||'').split(';'); if(parts.length<2) return '';
    var s=parts[1]; if(s.indexOf(',')>=0) s=s.split(',').slice(1).join(' ');
    /* one reader for both names: the co-owner is checked for an entity, a pronoun or a fragment too */
    return firstName({o:parts[1], on:s});
  }catch(e){ return ''; }
}
function _gStep(S,id){ for(var k=0;k<S.flow.length;k++){ if(S.flow[k].id===id) return S.flow[k]; } return null; }
function _gObj(S,n){ for(var k=0;k<S.obj.length;k++){ if(S.obj[k].n===n) return S.obj[k]; } return null; }
function _gBtn(label,to){ return '<button data-gto="'+esc(to)+'">'+esc(label)+'</button>'; }
function _gTone(t){ return t ? '<div class="mut" style="font-size:12px;margin-top:6px"><b style="color:#e7c98a">TONE</b> &middot; '+esc(t)+'</div>' : ''; }
function _gListen(t){
  return '<div style="margin:10px 0 4px;padding:8px 10px;border:1px dashed var(--gold);border-radius:8px;color:var(--gold);font-weight:800;font-size:12px;letter-spacing:.06em">&#9679; LISTEN'
       + (t ? ' &mdash; <span style="font-weight:400;letter-spacing:0;color:#e7c98a">'+esc(t)+'</span>' : '') + '</div>';
}
/* The sheet is now for lead c: pick up where he left that lead today, else the greeting. */
function _gKase(c){
  var sv = _gPosLoad(c);
  _g.kase = c; _g.step = sv ? sv.step : 'greet'; _g.stack = sv ? sv.stack : []; _g.ret = sv ? sv.ret : null;
}
function renderGuided(r, S, named, warm, firstOverride){
  var b='', st=_g.step, es=(lang()==='es');
  b+='<div class="ltag">GUIDED '+langChips()+' <span class="mut" style="font-weight:400;letter-spacing:0">&middot; step '+(_g.stack.length+1)+'</span></div>';
  /* ---- objection detour */
  if(st.indexOf('obj:')===0){
    var n=+st.slice(4), o=_gObj(S,n), oe=(es&&o&&o.es)?o.es:o;
    b+='<div class="ltag">THEY PUSHED BACK &mdash; '+(o?esc(o.t):'card '+n)+'</div>';
    if(!o){ b+='<div class="noes">This objection card is not in this build. Cushion, isolate, ONE reframe, then continue.</div>'; }
    else{
      b+='<div class="mut" style="font-size:12px;margin-top:6px">They say: &ldquo;'+esc(oe.say)+'&rdquo;</div>';
      b+=_gTone('Cushion FIRST — agree, normalize ("most people I talk to say the same"). Then ONE reframe. Never argue. Voice down.');
      oe.reb.forEach(function(p){ b+='<div class="say'+(es&&o.es?' es':'')+'">'+esc(p)+'</div>'; });
      if(oe.one) b+='<div class="ltag">IF YOU ONLY GET ONE SENTENCE</div><div class="say'+(es&&o.es?' es':'')+'">'+esc(oe.one)+'</div>';
    }
    b+=_gListen('Let it land. Do not stack a second reframe.');
    b+='<div class="ltag">THEN</div><div class="objs">'+_gBtn('↩ Continue where I was','ret')+_gBtn('Still pushing back → 15-second out','f15')+_gBtn('Stop calling me','end:dnc')+'</div>';
    b+='<div class="objs" style="margin-top:4px">'+_gBtn('◀ Back','back')+'</div>';
    return b;
  }
  /* ---- end state: log it with the SAME button the card uses */
  if(st.indexOf('end:')===0){
    var k=st.slice(4), oc=null; for(var j=0;j<OUTCOMES.length;j++){ if(OUTCOMES[j].k===k) oc=OUTCOMES[j]; }
    b+='<div class="ltag">CALL OVER &mdash; LOG IT</div><div class="say">'+esc(oc?oc.t:k)+'</div>';
    b+='<div class="mut" style="font-size:12px;margin:6px 0">One tap logs it (the same as the outcome button on the card) and moves you to the next lead.</div>';
    b+='<div class="objs">'+_gBtn('✓ Log: '+(oc?oc.t:k),'log:'+k)+_gBtn('◀ Back','back')+'</div>';
    return b;
  }
  var s=_gStep(S,st); if(!s){ _g.step='greet'; s=_gStep(S,'greet'); }
  if(!s) throw new Error('guided: flow has no greet step');
  var en=s.en, esl=s.es, br=s.br, tone=s.tone, listen=s.listen;
  if(s.id==='greet'){
    if(warm){ en=S.op.wen; esl=S.op.wes; tone='Energy UP on the name — you KNOW this person. Then hand it to them and wait.';
              br=[['Glad to hear from me','frame'],['Not a good time','busy'],['Their phone\'s AI answered','screen2'],['Voicemail','vm']]; }
    else if(!named){ en=s.aen||en; esl=s.aes||esl; }
  }
  /* Any other step with an anonymous variant (the screener lines): no name on the row, no {first}. */
  else if(!named && s.aen){ en=s.aen; esl=s.aes||esl; }
  b+='<div class="ltag">'+esc(s.k||s.id)+'</div>';
  if(s.id==='vm') b+=_vmWarnHtml();
  if(s.id==='greet' && named && !warm){ var sn=secondName(r); if(sn) b+='<div class="noes">Co-owner on the card: <b>'+esc(sn)+'</b> &mdash; if that is who picked up, use their name.</div>'; }
  if(s.rail){
    var rl=(es&&s.rail.es)?s.rail.es:s.rail.en;
    rl.forEach(function(p){ b+='<div class="say'+(es&&s.rail.es?' es':'')+'">'+esc(fillScript(p,r))+'</div>'; });
  } else { b+=say(en, esl, r, s.id==='greet' ? firstOverride : ''); }
  b+=_gTone(tone)+_gListen(listen);
  b+='<div class="ltag">THEY SAID&hellip; tap it</div><div class="objs">';
  br.forEach(function(x){ b+=_gBtn(x[0],x[1]); });
  b+='</div><div class="objs" style="margin-top:4px">'+(_g.stack.length?_gBtn('◀ Back','back'):'')+_gBtn('↻ Restart','restart')+'</div>';
  return b;
}
function _gGo(to){
  var _sl=_sheetLead(), S=(_sl && _sl.st==='BAL' && SCRIPT_ALL.bal)?SCRIPT_ALL.bal:SCRIPT_ALL;
  if(to==='back'){ _g.step=_g.stack.pop()||'greet'; }
  else if(to==='restart'){ _g.step='greet'; _g.stack=[]; _g.ret=null; }
  else if(to==='ret'){ _g.stack.push(_g.step); _g.step=_g.ret||'greet'; _g.ret=null; }
  else if(to.indexOf('log:')===0){
    var k=to.slice(4), btn=document.querySelector('.oc button[data-oc="'+k+'"]');
    /* "We already reinstated" is not an outcome of its own (CALL_OUTCOMES is the board's vocabulary
       and drives cooldown and the no policy). It rides the outcome he logs as a line in n.note, the
       free-text field, exactly like setCallback's trace. No status, touch, or suppression field. */
    if(btn && cur && cur.c && _g.stack.indexOf('reinstated')>=0){
      var rn=notes[cur.c]=notes[cur.c]||{status:'',note:''}, rl=today()+' owner says loan reinstated';
      rn.note = rn.note ? (rn.note.indexOf(rl)>=0 ? rn.note : (rn.note+'\n'+rl)) : rl;
    }
    _GK_CB = (btn && cur && cur.c && k === 'callback' && (_g.step === 'gate' || _g.stack.indexOf('gate') >= 0)) ? cur.c : null;
    if(btn){ btn.click(); } else { toast('Tap the phone number to start the call first — outcomes log from the call screen.'); }
    return;
  } else {
    var here=_gStep(S,_g.step);
    _g.stack.push(_g.step);
    if(to.indexOf('obj:')===0) _g.ret=(here&&here.ret)||_g.step;
    _g.step=to;
  }
  _gPosSave();
  renderSheet(_sheetLead());
}
function _gWire(){
  Array.prototype.forEach.call($('sbody').querySelectorAll('[data-gto]'), function(el){ el.onclick=function(){ _gGo(el.dataset.gto); }; });
  Array.prototype.forEach.call($('sbody').querySelectorAll('[data-gmode]'), function(el){ el.onclick=function(){ _g.on=(el.dataset.gmode==='1'); _gSave(); renderSheet(_sheetLead()); }; });
  wireLang($('sbody'));
}

var _SHEETC = null;   /* the case the sheet was last painted for (screenOutcome repaints it when that is not its lead) */
function renderSheet(r){
  _SHEETC = (r && r.c) || null;
  /* BALLOON rows read the investor script (SCRIPT_ALL.bal, from the vault Refi Lane note). Shadowing
     the global with a local of the same name keeps every SCRIPT.* line below untouched — one switch,
     not fourteen edits, and the homeowner script cannot leak onto an investor call. */
  var SCRIPT = (r && r.st==='BAL' && SCRIPT_ALL.bal) ? SCRIPT_ALL.bal : SCRIPT_ALL;
  // Named vs anonymous opener — see firstName(). No usable name means ask for the owner instead of
  // greeting a company, a placeholder, or a name the card just told him not to use.
  var _wpName=wpContactName(r,phIdx), _wpFirst=_wpName ? firstName({o:_wpName,on:_wpName}) : '';
  var _scriptFirst=_wpFirst || firstName(r);
  var named = !!_scriptFirst;
  var warm = !_wpFirst && named && isWarm(r);  // a newly identified number is not a prior warm owner call
  var opEN = warm ? SCRIPT.op.wen : (named ? SCRIPT.op.en : SCRIPT.op.aen);
  var opES = warm ? SCRIPT.op.wes : (named ? SCRIPT.op.es : SCRIPT.op.aes);
  // PEEK — the first thing out of his mouth, plus the close cue, always one glance away.
  var op = fillScript(opEN, r, _scriptFirst);
  // The peek is the doorway. In GUIDED mode it says so in gold — the first line of the opener plus
  // "tap to start" — so the guided call is impossible to miss (the toggle used to hide in the drawer).
  var _guidedOn = !!(SCRIPT.flow && SCRIPT.flow.length && _g.on);
  // First sentence, before any [cue]; keep its own ? or ! ("Hi, Karl? Can you hear me?").
  var _pk = op.split('[')[0].trim().split('. ')[0]; if(!/[.?!]$/.test(_pk)) _pk += '.';
  /* the lead under the sheet first: the bar's label reads the step this lead is on */
  if(SCRIPT.flow && SCRIPT.flow.length && r && r.c!==_g.kase){ _gKase(r.c); }
  _PEEKA = [_pk, _guidedOn, SCRIPT];
  $('peek').innerHTML = _peekHtml(_pk, _guidedOn, SCRIPT);

  var b = '';
  // GUIDED / FULL toggle + the guided renderer. Homeowner lane only (the balloon dict has no `flow`).
  // Reset to the opener whenever the LEAD changes — never mid-call.
  if(SCRIPT.flow && SCRIPT.flow.length){
    if(r && r.c!==_g.kase){ _gKase(r.c); }
    // GUIDED is the main view: a gold header + a small "view full script" escape hatch. In FULL mode
    // the way back is one big gold button — the full sheet is the secondary view now, not a peer.
    if(_g.on){
      b += '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin:0 0 6px">'
         + '<b style="color:var(--gold);font-size:13px;letter-spacing:.06em">&#9654; GUIDED CALL</b>'
         + '<button data-gmode="0" style="min-height:36px;padding:0 12px;border-radius:999px;border:1px solid #2a3f6b;background:#0f1d3a;color:var(--mut);font-size:12px;font-weight:700;touch-action:manipulation">view full script</button>'
         + '</div>';
    } else {
      b += '<div class="cioc" style="grid-template-columns:1fr;margin:0 0 8px">'
         + '<button data-gmode="1" class="on">&#9664; BACK TO GUIDED CALL &mdash; one line at a time</button></div>';
    }
    if(_g.on){
      try{
        b += renderGuided(r, SCRIPT, named, warm, _scriptFirst);
        $('sbody').innerHTML = b;
        _gWire();
        return;
      }catch(e){
        logErr(e,'guided');
        b += '<div class="noes">Guided mode hit an error and fell back to the full script (see the error chip).</div>';
      }
    }
  }
  // TONALITY reference — collapsed by default (one tap), so it trains without pushing the opener down.
  // Homeowner lane only (the balloon dict has no `tone`). Native <details>, no JS state needed.
  if(SCRIPT.tone && SCRIPT.tone.length){
    b += '<details style="margin:0 0 8px;border:1px solid #2a3f6b;border-radius:8px;background:#0f1c38;padding:6px 10px">'
       + '<summary style="cursor:pointer;color:var(--gold);font-weight:700;font-size:12px;letter-spacing:.05em">TONALITY &mdash; how to say all of this (tap)</summary>';
    SCRIPT.tone.forEach(function(t){
      b += '<div style="margin:8px 0;font-size:13px;line-height:1.4"><b style="color:#e7c98a">'
         + esc(t.k) + '</b><br><span class="mut">' + esc(t.v) + '</span></div>';
    });
    b += '</details>';
  }
  b += '<div class="ltag">THE OPENER '+langChips()+'</div>'
        + say(opEN, opES, r, _scriptFirst)
        + (named ? '' : '<div class="noes">No usable first name on this lead &mdash; ask for the owner rather than guessing at one.</div>');

  // STATUS FRAME (NEPQ) — read straight after the opener, before any question. Lowers the "he's about
  // to pitch me" pressure; their "yes, that'd help" is the first micro-commitment. Homeowner lane only.
  if(SCRIPT.frame){
    b += '<div class="ltag">THE FRAME &mdash; set this BEFORE any question</div>'
       + say(SCRIPT.frame.en, SCRIPT.frame.es, r, _scriptFirst);
  }

  // NEPQ question stack -- only after the opener lands. Get them talking; the problem sells itself.
  if(SCRIPT.q && SCRIPT.q.length){
    b += '<div class="ltag">GET THEM TALKING &mdash; '+SCRIPT.q.length+' BEATS, IN ORDER</div>';
    SCRIPT.q.forEach(function(q, ix){
      b += '<div class="ltag" style="margin-top:9px">'+(ix+1)+' &middot; '+esc(q.k||'')+'</div>'
        + (q.w ? '<div class="mut" style="font-size:12px">'+esc(q.w)+'</div>' : '')
        + say(q.en, q.es, r, _scriptFirst);
    });
  }

  // PROBING RAIL (NEPQ) — echo their last words back as a question whenever they go vague. Not a
  // sequence; one-liners he drops in. Homeowner lane only.
  if(SCRIPT.probe && SCRIPT.probe.en && SCRIPT.probe.en.length){
    b += '<div class="ltag">WHEN THEY GET VAGUE &mdash; echo it back, get specific</div>';
    SCRIPT.probe.en.forEach(function(p, ix){
      b += say(p, (SCRIPT.probe.es && SCRIPT.probe.es[ix]) || p, r, _scriptFirst);
    });
  }

  // BRIDGE (NEPQ Transition Formula) — tie their words + emotion together right before the advisor ask.
  if(SCRIPT.bridge){
    b += '<div class="ltag">THE BRIDGE &mdash; then hand off to the advisor</div>'
       + say(SCRIPT.bridge.en, SCRIPT.bridge.es, r, _scriptFirst);
  }

  // CIOC as nav — tap a beat, get its words.
  b += '<div class="cioc">';
  SCRIPT.cioc.forEach(function(c,ix){ b += '<button data-cioc="'+ix+'"'+(ciocIdx===ix?' class="on"':'')+'>'+esc(c.k)+'</button>'; });
  b += '</div>';
  if(ciocIdx>=0){
    var c=SCRIPT.cioc[ciocIdx];
    b += '<div class="mut" style="font-size:12px">'+esc(c.w)+'</div><div class="say">'+esc(c.s)+'</div>';
  }

  b += '<div class="ltag">IF YOU ONLY GET 15 SECONDS</div><div class="say">'+esc(fillScript(SCRIPT.f15, r, _scriptFirst))+'</div>';

  /* VOICEMAIL script, in the sheet so it is one glance away DURING the call (the sheet stays open on
     the outcome screen). Was gated behind a post-call "Done reading" wall; "Left voicemail" now just
     logs and advances. Read live, never a recording (prerecorded/ringless drops need prior express
     written consent under the TCPA). */
  b += '<div class="ltag">IF NO ANSWER &mdash; LEAVE THIS (read it live, no recording)</div>'
     /* Delivery cue (NEPQ tonality) above the words — a voicemail lives on HOW it's said. Muted,
        not spoken; tracks the EN/ES toggle. Homeowner lane only (balloon dict has no vmtone). */
     + (SCRIPT.vmtone ? '<div class="mut" style="font-size:12px;margin:2px 0 7px">'
                        + esc(lang()==='es' && SCRIPT.vmtone.es ? SCRIPT.vmtone.es : SCRIPT.vmtone.en)
                        + '</div>' : '')
     /* the investor lane carries its own voicemail (SCRIPT.vm); the homeowner rescue message is
        the page-level VMEN/VMES and stays exactly what it was for every other row */
     /* WRONG VOICE GUARD (2026-10-12): an unset phone falls back to Alejandro's name and number, so
        on Carlos's page the voicemail would leave Alejandro's callback. Say so above the words. */
     + _vmWarnHtml()
     + (_vmHold(r, phIdx) ? '<div class="nc">'+esc(_vmHold(r, phIdx))+'</div>'
        : (SCRIPT.vm ? say(SCRIPT.vm.en, SCRIPT.vm.es, r, _scriptFirst) : say(VMEN, VMES, r, _scriptFirst)));

  // BUSY / CALL ME BACK (NEPQ Calendar Commitment) — the most common early bail. Flip status: YOUR
  // time is the scarce thing. Its own block so it's one glance away, not buried in the drill pack.
  if(SCRIPT.busy){
    b += '<div class="ltag">&ldquo;I&rsquo;M BUSY / CALL ME BACK&rdquo; &mdash; flip it, don&rsquo;t chase</div>'
       + say(SCRIPT.busy.en, SCRIPT.busy.es, r, _scriptFirst);
  }

  // OBJECTIONS — tap what you are hearing.
  b += '<div class="ltag">THEY PUSHED BACK &mdash; tap what you heard</div>';
  if(!SCRIPT.obj.length){
    b += '<div class="noes">Objection cards unavailable in this build (drill pack not readable at build time).</div>';
  } else {
    b += '<div class="objs">';
    SCRIPT.obj.forEach(function(o,ix){ b += '<button data-obj="'+ix+'"'+(objIdx===ix?' class="on"':'')+'>'+esc(o.t)+'</button>'; });
    b += '</div>';
    if(objIdx>=0){
      var o=SCRIPT.obj[objIdx];
      b += '<div class="mut" style="font-size:12px;margin-top:6px">They say: &ldquo;'+esc(o.say)+'&rdquo;</div>';
      b += '<div class="ltag">EN</div>';
      o.reb.forEach(function(p){ b += '<div class="say">'+esc(p)+'</div>'; });
      if(o.one) b += '<div class="ltag">IF YOU ONLY GET ONE SENTENCE</div><div class="say">'+esc(o.one)+'</div>';
      if(o.es){
        b += '<div class="mut" style="font-size:12px;margin-top:12px">Dicen: &ldquo;'+esc(o.es.say)+'&rdquo;</div>';
        b += '<div class="ltag es">ES</div>';
        o.es.reb.forEach(function(p){ b += '<div class="say es">'+esc(p)+'</div>'; });
        if(o.es.one) b += '<div class="ltag es">SI SOLO LE DA TIEMPO A UNA FRASE</div><div class="say es">'+esc(o.es.one)+'</div>';
      } else {
        // never a blank card — say plainly that the Spanish does not exist for this one
        b += '<div class="noes">No Spanish version of this card yet.</div>';
      }
    }
  }

  b += '<div class="ltag">'+(SCRIPT===SCRIPT_ALL ? 'MARS &mdash; say this at the TOP of any advisor consult'
                                                 : 'THE FRAME &mdash; a business talking to a business about a rate')+'</div>'
     + '<div class="say">'+esc((lang()==='es' && SCRIPT.mars_es) ? SCRIPT.mars_es : SCRIPT.mars)+'</div>';

  b += '<div class="never"><b>NEVER SAY</b><br>';
  SCRIPT.never.forEach(function(n){ b += '&bull; '+esc(n)+'<br>'; });
  b += '</div>';

  $('sbody').innerHTML = b;
  // delegated so the handlers survive every re-render of the body
  Array.prototype.forEach.call($('sbody').querySelectorAll('[data-cioc]'), function(el){
    el.onclick=function(){ ciocIdx = (ciocIdx===+el.dataset.cioc) ? -1 : +el.dataset.cioc; renderSheet(_sheetLead()); };
  });
  Array.prototype.forEach.call($('sbody').querySelectorAll('[data-obj]'), function(el){
    el.onclick=function(){ objIdx = (objIdx===+el.dataset.obj) ? -1 : +el.dataset.obj; renderSheet(_sheetLead()); };
  });
  // GUIDED / FULL toggle is rendered in the full sheet too — wire it here as well.
  Array.prototype.forEach.call($('sbody').querySelectorAll('[data-gmode]'), function(el){
    el.onclick=function(){ _g.on=(el.dataset.gmode==='1'); _gSave(); renderSheet(_sheetLead()); };
  });
  wireLang($('sbody'));
}
$('grip').onclick=sheetToggle;
$('peek').onclick=sheetToggle;

$('pill').onclick=function(){
  /* The pill sits above the sheet grip and used to reload INSTANTLY — mid-call, unconfirmed.
     Off the lead screen (call in progress), reloading needs a deliberate yes. */
  if(SCREEN!=='lead' && !confirm('Load the newer list now? Log this call first. Your logs are saved, and you come back to your place in the list.')) return;
  location.reload();
};
/* Returning to the page means he just finished a call. Pull then (teammate opt-outs matter before
   the next dial) and re-check freshness. Do NOT poll on a 45s timer here — 200k-iteration PBKDF2
   every 45s on a backgrounded phone is pure battery burn for a page used in bursts. */
document.addEventListener('visibilitychange',function(){
  if(document.hidden) return;
  freshCheck();
  /* Pull first (teammate opt-outs before the next dial), then PUSH: the push fired just before
     the dialer opened may have died when the tab backgrounded — returning is the retry moment. */
  try{ if(localStorage.getItem('fcTeamKey')){ syncPull().then(function(){ loadNotes();
    /* THE POINT OF THE PULL. The merge just wrote whatever the other phone did while this one
       was in the dialer — re-check the lead on screen before he dials it. Without this line the
       fresh teammate outcome sits in notes and changes nothing until the next full repaint. */
    try{ teamRecheck(); }catch(e){}
    try{ teamWatch(); }catch(e){}
    try{ workerWatch(); }catch(e){}
    if(touched) return syncPush(); }).catch(function(){}); } }catch(e){}
});
/* THE BACKGROUND TICK. startTeamSync() already pulls every 45s, but nothing consumed the result
   while the page stayed in the foreground — teamRecheck was wired to visibilitychange alone, so
   a teammate's outcome only ever surfaced when he left the app and came back. Reading a card for
   two minutes while Carlos worked that same lead showed him nothing.
   This polls the merged notes instead of the network: no fetch, no extra sync traffic, just a
   diff of what syncPull already wrote. 20s so a fresh outcome lands inside the window between
   reading a card and tapping dial, and teamWatch's case+timestamp dedup means a tick with
   nothing new is silent. */
setInterval(function(){ try{ if(localStorage.getItem('fcTeamKey')) teamWatch(); }catch(e){} }, 20000);
/* MORNING WORKER HAND-OFFS ARRIVE LIVE (2026-10-26). The worker's "Send to Call Mode" button (and its
   auto-run) stamps the synced .wq flag; startTeamSync pulls it within 45s. This tick says so: a banner
   with how many of MY leads just arrived, and one tap to the Worker lane where they sort first. Only
   leads on this page's own dial list that are not hard-suppressed count, so the number is what this
   phone can actually call. Each case announces once per hand-off (keyed by its wq date). */
var _WK_SEEN = 'fcWkSeen:' + location.pathname, _WKT = null;   // per seat page: both share one origin
function workerWatch(){
  /* nothing decrypted yet (both lists empty): writing `keep` now would forget every hand-off seen */
  if(!ROWS || (!ROWS.length && !(COV && COV.length))) return 0;
  _WQSET = null;
  var q = wqSet(), seen = {};
  try{ seen = JSON.parse(localStorage.getItem(_WK_SEEN)||'{}') || {}; }catch(e){}
  /* the same test the Worker lane applies (supReason + teammate claim), so the number on the banner
     is the number in the lane it opens */
  var mine = ROWS.filter(function(r){
    if(!q[r.c] || !_seatMine(r)) return false;
    try{ return !supReason(r, 'worker').k && !_clmOwner(r.c); }catch(e){ return false; } });
  /* no-number leads the worker sent over wait on the Find a number list (lkRows: this seat, unclaimed,
     not hard-suppressed) */
  var lks = [];
  try{ lks = lkRows().filter(function(r){ return q[r.c]; }); }catch(e){}
  var keep = {}, fresh = 0;
  mine.concat(lks).forEach(function(r){ var w = (notes[r.c]||{}).wq || 'q'; keep[r.c] = w; if(seen[r.c] !== w) fresh++; });
  try{ localStorage.setItem(_WK_SEEN, JSON.stringify(keep)); }catch(e){}
  if(!fresh) return 0;
  var b = $('wkban'); if(!b) return fresh;
  b.innerHTML = '<span class="wkn">&#128229;</span><span>' + fresh + ' new from Morning Worker'
    + '<br><span style="font-weight:500;opacity:.85;font-size:12px">' + mine.length + ' to call'
    + (lks.length ? ' &middot; ' + lks.length + ' to look up' : '') + ' on this phone</span></span>'
    + '<button id="wkgo">Open</button><button id="wkx" aria-label="Close" style="margin-left:0;background:transparent;color:inherit;padding:9px 6px">&#10005;</button>';
  b.classList.remove('on'); void b.offsetWidth; b.classList.add('on');
  $('wkx').onclick = function(){ b.classList.remove('on'); };
  $('wkgo').onclick = function(){
    b.classList.remove('on');
    if(SCREEN !== 'lead'){ toast('Log this call first, then open the Worker lane', {ms:3000}); return; }
    if(!mine.length && lks.length){ BLANE = '__lk'; i = 0; render(); return; }
    lane = 'worker'; QVIEW = null; BLANE = null; i = 0; render();
  };
  clearTimeout(_WKT); _WKT = setTimeout(function(){ b.classList.remove('on'); }, 20000);
  return fresh;
}
setInterval(function(){ try{ workerWatch(); }catch(e){ logErr(e, 'workerWatch'); } }, 20000);
setTimeout(function(){ try{ workerWatch(); }catch(e){} }, 3000);
boot();
</script></body></html>
"""


def _print_ledger_audit(audit):
    """One line per category, then the leftover rows. No address, name, number or subject."""
    print('ledger audit: %d case-less send(s) tied to a lead by recipient or property address, %d advisor/test send(s) '
          'reaching no lead, %d marked not on board, %d still unattributed'
          % (audit.get('matched', 0), audit.get('test', 0), audit.get('offboard', 0), audit.get('unattributed', 0)))
    for r in audit.get('rows') or []:
        print('  unattributed: %s %-5s to-domain=%s lane=%s test=%s owner-named=%s addr-named=%s'
              % (r['d'] or '?', r['ch'], r['dom'], r['lane'] or '-', r['test'], r['owner'], r.get('addr', False)))


if __name__ == '__main__' and '--ledger-audit' in __import__('sys').argv[1:]:
    # Laptop diagnostic: reads mail_sent.json / text_sent.json beside this file. Without the build's
    # lead list it cannot tie a case-less send by recipient, so "still unattributed" here can be
    # higher than the nightly build's; the build prints the real figure.
    _a = ledger_audit()
    _print_ledger_audit(_a)
    print(history_coverage(0, 0, _a))
