# DEALFLOW — repo rules for Claude sessions

**Read [MACHINE-HANDOFF.md](MACHINE-HANDOFF.md) first.** This repo is worked from a laptop, a
desktop (DESKTOP-35NNMFL), and GitHub Actions. Git carries code and the published site; it does
**not** carry data, secrets, or worker state.

## Before doing anything

1. `git pull` — another machine or the cloud runner may have pushed since this checkout.
2. Check which machine is armed (`MACHINE-HANDOFF.md` §1). Only one may run the schedule.
3. Check the ownership claims below before editing anything they cover.

## OWNED SURFACE: suppression — do not edit from another session

**Claimed 2026-08-26 by the DESKTOP-35NNMFL session, at Alejandro's direction. Stands until he
lifts it.** Working parity (§3b) still applies to the whole rest of the repo; this is one surface.

On 2026-08-26 two Claude sessions edited opt-out logic in the same hours from different machines.
Nothing collided in git — the damage was subtler and it happened twice in one day:

- `f5856b0` ("privacy: the public board published 1,449 homeowner email addresses in plaintext",
  cited as `c047f7d` in `95231d8` — that SHA was rebased away, which is its own argument for
  quoting subjects and not just hashes here) dropped the `'@email'` identity keys, which emptied
  `_optedOutIdentities()` and silently removed person-level suppression. Caught and repaired in
  `95231d8`.
- `d53955d` made cadence's detected STOP write the shared ledger and the hard-suppression list —
  correct in itself, but it promoted a verdict produced by a **known-bad detector** into permanent
  cross-channel suppression. `f80f5e6` proved that detector matched "Can you stop the
  foreclosure?" hours later. Repaired in `e79e104`.

Neither is a merge conflict. Both are two correct-looking changes composing into a wrong system,
which is the specific failure mode a shared surface with two owners produces, and the blast radius
here is contacting a homeowner who told us to stop.

**In scope — do not edit without handing the surface back:**

| | |
|---|---|
| the ledger | `optouts.json` shape and every writer of it — `optout_sync.py`, `cadence.py`, `replies.py` |
| stop detection | `replies.is_stop_text()` and anything that decides a reply means stop |
| hard suppression | `bounced_emails.json` and the send-bridge list |
| person-level gates | board `_optedOutIdentities` / `_isOptedOutPerson` / `_textContactBlocked` / `_workerEligible` / `_laneStats` |
| send-time checks | `cadence.py`'s pre-send sweep, `outreach_email._load_optouts()` |
| the tests | `_suppressiontest.py`, `_optouttest.py`, `_dnctest.py` |

Touching adjacent code that merely *reads* a suppression verdict is fine. Changing what produces
one is not.

**If you find a suppression bug from another session:** do not fix it. Write it in the commit
message of whatever you were doing, or add a line here, and say so in your summary to Alejandro.
An unfixed, reported bug on this surface is cheaper than two uncoordinated fixes.

**2026-09-26, at Alejandro's direction (legal side approved that day):** PR #70 edits this surface.
`optout_sync.ledger_add()` stays the only writer of the opt-out ledger. A stale or unreadable
ledger blocks sends. `is_stop_text()` treats "not a good time" / "try next month" / "no es buen
momento" as a permanent opt-out, and strips our own opt-out sentence before matching so quoting it
back is not itself a stop. Every email keeps the EN line and the ES line ("Si ahora no es buen
momento, solo dígamelo y no lo vuelvo a contactar."). Every text keeps "Reply STOP to opt out." /
"Responda STOP para no recibir más mensajes." `quo_sync --messages` runs after every sync; carrier
STOP words plus PARE / BASTA / NO MAS ledger an inbound text. A failed or stale inbound read holds
all texting and Call Mode says so; it does not hold email past the 07:15 opt-out sync gate. The
board Morning Worker follows the 09-02 no policy: a hard no is person-wide and never re-contacted,
and "Not interested" is retired until its one event-driven resurface rather than a 30-day cooldown.
The Quo `/messages` request shape follows the published OpenPhone v1 listing and has not been
exercised against the live API from a machine holding `quo.key`. `ledger_add` refuses to replace
an opt-out ledger it cannot parse (backup copy, original left in place, sends stay blocked), and
it applies that same refusal to `bounced_emails.json`. An empty `ledger_add` does not refresh the
ledger mtime; the 07:15 sweep does that itself after it finishes. A Quo `/messages` response that
is denied, missing, or not a listing holds texting (`ok: false`), and so does a scan that hits
the page cap. The inbound number set is that dial/text list unioned with Quo `GET /v1/conversations`
participants whose thread was active in the same 60 days (live check 2026-09-26: `data`,
`nextPageToken`, `totalItems`; item `participants`, `phoneNumberId`, `lastActivityAt`). A failed
or truncated conversations read holds texting. Message bodies are read from `text`; inbound
direction is `incoming`. The status file records pages read and conversations scanned, counts
only. A 429 is retried a bounded number of times before it counts as an error. An unreadable
`text_sent.json` is skipped and counted, and that holds texting. `ledger_add` writes the opt-out
keys before it refuses a torn `bounced_emails.json`. An unreadable bounce list, and an unreadable
`optouts.json`, each raise a `pipeline_alerts` fail. The message `createdAfter` is the earlier of
`--days` and the last ok scan minus 12 hours, and never further than 60 days; no ok scan, or an
unreadable status, uses that 60-day lookback. The status file records the window as a day count.
`/conversations` asks for 100 per page and stops once a whole page is older than the lookback.
An unreadable `mail_sent.json` is skipped and counted, and that holds texting, same as `text_sent.json`.
The board and Call Mode hold texting until a fresh inbound scan is confirmed; bridge-down is a
hold. `cadence.py` enforces the same 07:15 opt-out sync hold as `cadence-daily.bat`. Review this
as a change to this surface, not as ordinary copy.

**2026-09-26, attorney signed off the same day:** outbound texts no longer say "Reply STOP to opt
out." or "Responda STOP para no recibir más mensajes." Board batch (`stopEN`/`stopES`), Call Mode
(`TEXT_OPTOUT`), and `outreach_copy.sms()` use "If now's not a good time, just let me know and I
won't text you again." and "Si ahora no es buen momento, solo dígamelo y no le vuelvo a escribir."
`is_stop_text()` strips this new sentence before matching, the same way it strips the
email line, so quoting it back is not a stop and a real "not a good time" still is.

**2026-09-27:** that line invites a reply, so `is_sms_stop()` opts out a whole-message `no` / `nope` /
`nah` / `no thanks` / `no thank you` / `not now` / `no gracias` / `ahora no` / `revoke` /
`lose my number`, after the EN/ES text line and punctuation are stripped. Wrong-number phrases
(`wrong number`, `you have the wrong number`, `wrong person`, `wrong #`, `número equivocado`,
`se equivocó de número`) opt out anywhere in the message. `no` and `not now` stay whole-message
only, so "no problem, call me" is not a stop. "not interested" / "no me interesa" are still
undecided. Quoting the line and answering `no` is a stop; the line alone is not. A
`sync_messages(phones=...)` run (`--phone` / `--case`) records counts and does not write `ok: true`
or refresh `ts`. Only a full scan may release the text hold or move the next window.

**2026-10-07, at Alejandro's direction ("remove Quo from operations completely"):** Quo is gone.
`quo_sync.py`, its inbound scan, `quo_inbound_status.json`, `quo_calls.json`, the refresh step
`[3f/5]` and Call Mode's last-call card are deleted, so every sentence above about `quo_sync`,
`/messages`, `/conversations`, pages, windows and `sync_messages` describes code that no longer
exists. Texts go out as plain SMS from the phone (an `sms:` link with the body pre-filled) and
replies come back to the phone. A stop there is marked Do Not Contact in Call Mode or the board,
which ledgers it through `/notes` -> `ledger_from_notes`; nothing reads a text inbox
automatically any more. The text hold is now `text_hold.py`: a missing, unreadable or stale
`optouts.json` (`DEALFLOW_OPTOUT_MAX_AGE_DAYS`, the same age `/send` uses) holds texting; the
bridge also holds texting until today's 07:15 opt-out sync is confirmed, like `/send`; bridge-down
still holds it on the board and on the worker's per-row Text button. `POST /text` refuses with `blocked: text_hold`. The §362
check on a confirmed text, the 8 AM-8 PM window, the cap and the EN/ES let-me-know line are
unchanged. `is_sms_stop()` stays as the rule for what a text reply means.

State as of the claim: cadence calls `replies.is_stop_text()` (no local detector), the ledger write
is add-only with both case and `'@email'` keys plus `bounced_emails.json`, cadence re-reads the
ledger before every send, and identity keys publish hashed via `'@' + _addr_key(email)`.

## Replies and one-off email: `reply_send.py` only

On 2026-10-12 four homeowner replies were sent over SMTP by a script that called
`outreach_email._smtp_send` directly. That function ran `mail_guard` and nothing else, so the stay
gate, the case and same-owner do-not-contact checks, the bounce list and the dedupe never ran, and
the sends never reached `mail_sent.json`. Three of those homeowners had no passing stay check.

- `_smtp_send` (both `outreach_email` and `send_server`) now raises unless the caller is inside
  `mail_guard.gated('<name>')` or the mail goes only to the advisor or the sending login. The gated
  callers are `send_server /send`, `outreach_email.main`, `cadence`, and `reply_send`.
- To email a homeowner who wrote in, or any one-off: `python reply_send.py --case C --to A
  --subject S --body-file F` (dry run, prints the gate verdict), then add `--send`. It checks that
  the case resolves, the opt-out ledger is readable, fresh and synced today, the case, address and
  same-owner cases are not on it, the address has not hard-bounced, `stay_gate.check` is clear and
  `bk_lookup.send_hold` does not hold, and the subject was not sent to that address in 24 hours.
  Then it sends and writes a `mail_sent.json` row with `source` and `machine`. It never spends on a
  lookup; a case that needs a paid search is refused.
- This does not stop a script that opens its own `smtplib` connection. Do not write one. A new
  module that calls `_smtp_send` must wrap it in `gated()`; `_replysendtest.py` fails on one that
  does not.
- Not changed: `cadence.py`'s legacy hand-built SMTP branch (reached only when `import send_server`
  fails) and `warmup.py` (mails owned seed inboxes). Reported, not fixed.

## Send bridge reload

Since 2026-10-07 (#175, Alejandro chose "Self-restart") `send_server.py` restarts itself on new
code: only when git `HEAD` moved to a commit that equals `origin/main`, stayed put one poll, changed
a `.py` file, no tracked `.py` has uncommitted changes, the new code compiles and imports in a
separate python, no request is open, no POST came in the last `DEALFLOW_BRIDGE_RELOAD_IDLE_S`
(300 s), and no first-touch slot is held in memory. Once a send loses its outcome or ledger row, that
process never restarts itself (its in-memory claim is that address's only dedupe): restart it by
hand after checking `mail_sent.json`. It drains open requests with no time limit, closes the port,
starts the new bridge, and exits once the new one answers `/pid`; otherwise the old code takes the
port back. Needs `git` on PATH for the user the bridge runs as; without it `send_server.log` says
`[reload] off`. `DEALFLOW_BRIDGE_RELOAD_POLL_S=0` turns it off. A branch checked out on the laptop
is never loaded.

## Full case research

For requests to review dockets, judgments, parties, attorneys, probate or recorded instruments,
follow [CASE-REVIEW-PROCEDURE.md](CASE-REVIEW-PROCEDURE.md). Create a pending inventory with
`case_review.py` from full raw docket JSON. The compact board docket is not a complete case file.
Document metadata and keyword signals must never be represented as documents read or verified findings.

## The website

Live: https://aiejandrog.github.io/dealflow-board/ (GitHub Pages from `docs/`)

- **Design source of truth is `tracker_template.html`** — the `<style>` blocks + `render()`.
- Preview loop: edit `tracker_template.html` → `python build_preview.py` → open `design-preview.html`
  (fake leads, no gate, no real people).
- **The board's own address lives in `board_url.py` and nowhere else.** `subst_build_facts()` bakes
  it into `__BOARDURL__`, and `check_board_urls()` aborts the build if a page carries any other
  `aiejandrog.github.io` URL. On 2026-09-17 the move to `dealflow-board` was hand-edited into nine
  files; the board that was **already built** kept the old string and stayed live, so on 09-18 the
  Morning Worker's "Call these 30 now" button opened a retired URL that 404s. A hand-edit cannot
  reach a page generated yesterday. Change the address in `board_url.py` and rebuild.
- **NEVER hand-edit `docs/index.html`.** It is generated by `foreclosure_leads.make_tracker()`,
  encrypted against `site.codes`, and line 1 is a `DEALFLOW-COVERAGE` census the publish guard
  reads. Manual edits are destroyed on the next refresh and can freeze the live site.

## Output paths

Anything written outside the repo goes through **`paths.py`** — `P.out(name)`, `P.DEALFLOW_DIR`,
`P.TWIN`, `P.TRANSFER_DIR`. It resolves to `~\DEALFLOW`, **outside OneDrive**.

**Never write homeowner data to `~\OneDrive\Desktop`.** Known Folder Move puts the Desktop inside
OneDrive on this account, so anything landing there is replicated to consumer cloud storage. Twenty
modules did exactly that until 2026-08-22 — the plaintext board with phone numbers, skip-trace CSVs,
call lists, the transfer bundle. `P.DESKTOP` exists for shortcuts and count-only status files; check
`P.DESKTOP_IS_SYNCED` before putting anything else there.

## Disclaimers

All homeowner-facing compliance language comes from **`disclaimer.py`** — `mars()` (12 CFR 1015.4(a)
MARS/Reg O), `identity()` ("I am not your lender / the government / a rescue company / an attorney"),
`sig_tag()`. Every surface imports it: `bsg_letter`, `bsg_flyer`, `outreach_mail`, `outreach_email`.

**Never re-type this text into a new module.** It was hand-copied across four files once already and
drifted into five versions, each weaker than the last in a different way. Add a caller, not a copy.
Changing the wording is a legal decision — raise it, don't just edit it.

**2026-10-15, at Alejandro's direction:** every mailed letter from `bsg_mail_campaign.letter()` now
carries the three federally mandated MARS sentences (`disclaimer.mars_part('govt', 'may_agree',
'may_stop')`) and the approved opt-out line, EN then ES (`outreach_copy.OPTOUT_LINE_EN/ES`). The
module's docstring said both were there; the body had neither. Not yet decided by the attorney in
writing: a no-street letter to the owner's mailing address (`mailAddr`, #235) and mailing Broward /
Palm Beach rows before a bankruptcy search. Neither is built; draft wording is under project files
`letters-mailing-address/`. **2026-11-11:** the mailing-address letter for absentee owners is decided; see
"No answer to mail" below. Broward / Palm Beach before a bankruptcy search is unchanged.

**2026-11-16, at Alejandro's direction:** the three MARS sentences and the opt-out line are OUT of every
mailed letter (`bsg_mail_campaign.letter()` / `letter_followup()`, all three `bsg_mail_variants` pieces).
`check_pieces` now refuses a piece that carries either. Do not add them back to mail. Email, the door
letter, the site and the private mail pages are unchanged and still import from `disclaimer.py`.

**2026-11-16, notice ladder:** `bsg_mail_variants.py --touch 2|3 --from-ledger <ledger>` prints the day 7
SECOND NOTICE and the day 14 FINAL NOTICE (plain typed sheet, boxed file block, copy in `NOTICE`). The file
number is the ledger code and the call-by date is the first print date + 28 days (`--call-by` overrides);
the hours line prints only with `--hours`. `check_notices` refuses court / government / lender wording, an
unfilled field and a call-by date that is not in the future. First-touch pieces still refuse FINAL NOTICE.

**Mail log and reminders (2026-11-16):** `mail_followups.py --mark-mailed --touch N` records the day a touch
went out in `~/DEALFLOW/mail_variants_sent.json` (cases and dates only). From it: SECOND NOTICE due +7, FINAL
NOTICE due +14, file closes +28, and that +28 date is the call-by date the notices print. `three_day.py` and
`deal_desk.py` put a due or overdue mailing at the top of the daily sheets. A bare `EST` in the owner name
is an estate and is dropped from every mail pool.

**Day 0 notice (2026-11-16):** `bsg_mail_variants.py --notice` prints new leads as the plain NOTICE: RESPONSE
REQUESTED sheet instead of the A/B/C variants and keeps the printed call-by date in the ledger so touches 2
and 3 repeat it. A fresh run never re-deals a case that is `in_print_file` or has a mail date. After mailing:
`mail_followups.py --mark-mailed --touch 1 --from <the built .html>`. Follow-ups pick the due batch on their
own; `--batch YYYY-MM-DD` builds one early.

## No answer to mail (Call Mode, 2026-11-11, draft PR, LEGAL REVIEW)

Alex's five decisions (2026-11-11): the first No answer or voicemail on a verified-equity owner line routes the
lead to Mail (sale 7+ days out or no sale date) or Knock (under 7 days, never an absentee owner), written as
`n.route` with `auto: 'na'`. Letters are both hand-written (`python bsg_mail_campaign.py --from-route`) and
Lob printed (`--from-route --printed` writes the `outreach_mail.py --queue` file; the Lob key has to be
re-issued first). One letter per lead (`mail_route_printed.json` under `DEALFLOW_DIR`). The board Mail batch
is verified equity only, same test as Call Mode's `isEquity`. Weekly targets per seat: dials 625, doors 10,
letters 10 (`WEEK_TARGETS`, confirmed by Alex 2026-11-11; `python call_stats.py --week` is the laptop twin of
the phone's THIS WEEK band).

**Absentee owners are mailed at the owner's mailing address (2026-11-11, at Alex's direction, attorney
approved by text).** Alex asked the attorney by text whether we can mail absentee owners at their mailing
addresses; the attorney replied "Yessir you absolutely can" (2026-11-11, 1:53 AM). Alex directed that this
text is the approval on file; the screenshot is under project files
`dealflow-no-answer-pipeline/ATTORNEY-OK-ABSENTEE-MAILING-2026-11-11.png`. It covers mailing absentee owners
at their mailing address. It is not a review of the letter's wording, which stays the existing
`bsg_mail_campaign.letter()` body with the MARS sentences and the EN/ES opt-out line. Withdrawing it is the
attorney's or Alex's call.

Nothing here sends: `--from-route` writes printable files and a queue under `DEALFLOW_DIR`, the Lob send is
still `outreach_mail.py --queue` by hand, and the route reads suppression verdicts without writing any.

## Personal identifiers never ship (`footprint.py`)

The board (`docs/index.html`) and Call Mode (`docs/call/`) are mirrored to a **public** repo. Until
2026-10-25 they carried, in plaintext and outside the encrypted payload: a home address (as a worked
example in a comment), a personal Gmail (inside a regex), the advisor's Gmail (Brief Jesse), a
personal phone number (in a comment) and the operator's name, phone and email (`SENDER_DEFAULTS`).
The one email guard exempted "our own" addresses by name, so the allow-list *was* the leak.

- **No real personal value is ever a literal** in tracked code, a template, a comment, a test, a
  commit message or a PR. Examples in comments use invented values (`100 NW 1st Ave`,
  `you@example.com`). A regex that matches a real address is the same leak as the address.
- Real values live in two untracked files: `sender.json` (operator identity) and
  `footprint.local.json` (advisor address, retired defaults, deny list; start from
  `footprint.local.json.template`).
- They reach a page only **inside the encrypted payload** (`side.sender`, `side.advisor`,
  `side.retired`; Call Mode `p.s`) and are merged on unlock by `_applyPayload()` /
  `_applySealedSender()`. What ships in the clear is blank. The Desktop twin, which is never
  published, gets them written in by `footprint.twin_identity()`.
- `footprint.assert_clean()` runs on the finished board and call pages and refuses to publish a
  page with a consumer mailbox, or any value from `footprint.local.json`, in plain, regex-escaped
  or oddly spaced form. `_OWN_EMAILS` is empty on purpose: do not add an exemption.
- Every allow-list that used to hold the advisor's address (`send_server.ADVISOR_EMAILS`,
  `mail_guard`, `call_mode.ADVISOR_EMAILS`, `deal_desk`) now reads `footprint.advisor_emails()` and
  **fails closed**: no local file, nobody is an advisor, a test send reaches only the sending login.
- Commits into the public site repo are pinned to a GitHub noreply identity (`publish_site.py`).
  The engine repo is private and keeps the machine's own identity.
- Test: `python _footprinttest.py`.

## Never commit

Homeowner PII, `leads_*.json`, `worker_notes.json`, `optouts.json`, `mail_sent.json`,
`footprint.local.json`, and any `*.key` / `*.pass` / `*.codes` / `*.url`. `.gitignore` blocks these by kind — if you add a script
that carries a name or number inline, gitignore it in the same commit.

## Publish gates — never bypass

`healthcheck.py` (exit 2 = compliance hard block, exit 1 = advisory) and `publish_guard.py`
(refuses a board materially poorer than the live one) run before the push in **every path that
publishes the board**. A blocked publish leaving the site on its last good build is correct
behaviour, not a bug to route around.

**Seven paths publish, and all seven are gated (the last three only since 2026-09-17, `access_codes.py` since 2026-10-08, `quick_publish.py` since 2026-11-03):**

| path | when | gates |
|---|---|---|
| `refresh-dealflow.bat` | nightly 5:30 | healthcheck + publish_guard |
| `run-leads.bat` | manual | healthcheck + publish_guard |
| `run-replies-daily.bat` | daily 7:00 | healthcheck + publish_guard |
| `run-phones-nightly.bat` | nightly 6:00 | healthcheck + publish_guard |
| `run-phones.bat` | manual one-click | healthcheck + publish_guard (since 2026-09-19) |
| `access_codes.py` create / revoke | manual | healthcheck + publish_guard (since 2026-10-08) |
| `quick_publish.py` | manual, after a merge | healthcheck + publish_guard; refuses while a refresh owns the repo |

`run-phones.bat` was missing from this table entirely, which is how it stayed an ungated publish
path for a month after the other four were gated. It is the manual twin of `run-phones-nightly.bat`
and does the same rebuild, but it rebases onto `main` with `-X theirs` before pushing, so a poorer
local board wins the merge. The table is the memory; a path absent from it does not get audited.

`run-replies-daily.bat` had **no gates at all** until 2026-09-17, and it is the one that rebuilds and
pushes `docs/index.html` + `docs/call` fastest — so it was the shortest route from a bad local build
to the live site. On 09-15 19:11 it published a 709-phone board over a live 1,148 (commit subject
"replies: morning scan baked into board (auto)"). publish_guard would have refused it. The compounding
part is the part to remember: **that publish became `origin/main`, so it moved the baseline every
later gate compared against**, and subsequent poorer builds then passed legitimately. One ungated
publish does not cost one board, it costs the reference.

If you add another publish path, gate it in the same commit. `grep -l publish_guard *.bat *.py` is the
check — anything that does `git add docs/` and pushes, and is not in that list, is a hole.
`access_codes.py` was that hole from 876a831 (2026-10-08): it ran `publish_site.py` straight after
`make_tracker()` with neither gate, until `publish_gates_pass()` landed the same day.

`quick_publish.py` (2026-11-03) is how merged code reaches the live board and Call Mode without
waiting for the nightly: `--ff-only` pull, `make_tracker()` on the last refresh's
`leads_final.json`, both gates, commit `docs/index.html` + `docs/call`, `publish_site.py`. No scrape,
lookup, spend or send. It refuses while `refresh-running.flag` is fresh or a runner lease is live,
and undoes its local commit when the engine push fails so main is never left ahead of origin.
Test: `python _quickpublishtest.py`.

## Whitepages Pro (owner phones + relatives)

**The paid API was retired 2026-11-13 (Alejandro): there is no `whitepages.key`, `_load_key()` exits,
the bridge's `/wp/lookup` route and Call Mode's paid button are gone. Do not rebuild them.**
What remains: `whitepages_lookup.py` as a module (cache readers, `normalize_prop_id`), the records
already in `whitepages_lookup.json`, and `wp_contacts.py`, which decides whose number is whose for
the `make_tracker` bake. Finding a new number is manual: the Whitepages links on the card and the
paste box.

- **Spend.** $0.22 per request that reaches Whitepages (Essentials plan price, last verified
  2026-08-15), 404 misses included. `--max-spend` caps a run (default `WP_MAX_SPEND`, $2.00) and
  `WP_DAILY_CAP` caps the day ($5.00). Whitepages no longer draws on the BatchData cap; it has
  its own, like Tracerfy. `--relatives` adds one Person call per lead.
- **Owner bar.** A number is the owner's (`wp`) only when the name clears
  `ownership_gate.owner_relation()` as `same` with two shared tokens including a surname. A
  Person-layer record must also place the owner at the property address; name only stays `nm`.
  A record that fails the name bar (a namesake) is dropped.
- **Relatives** go in `r.wpRelatives` and nowhere else. Never `phones`, `emails`, a text batch,
  the worker, the send bridge or Call Mode. The board shows them call-only, and only when the
  owner has no `st`/`wp` number or has missed 3 calls over 2 days with no conversation. Any hold
  (stay, never-contact, opt-out, wrong owner, diligence, dead, claimed) hides them, and the bake
  strips them from held leads. The call script is the attorney's to approve.
- Tests: `python _wpcontactstest.py`.

## Federal bankruptcy check (CourtListener)

Broward and Palm Beach have no Miami-Dade docket stay. They stay held until a federal
bankruptcy check has run for that lead and found no open matching case. The check is
`bk_lookup.py`. CourtListener (Free Law Project) REST API v4 is the provider. The parked
PACER Case Locator client is still `pacer_stay.py` (#76); it is not called from here.
`BankruptcyProvider` is the seam: `CourtListenerProvider` searches, and
`PacerCaseLocatorProvider.available()` stays false until a PCL account exists.
`DEALFLOW_BK_PROVIDER=pacer` selects that stub and holds every lead that needs the check.

**Token.** `COURTLISTENER_TOKEN`, a Windows user env var on the laptop. Sent as
`Authorization: Token <token>`. Never log it, print it, or write it into a status file.
No token means the check is unavailable and the lead stays held.

**Rate budget (free account, rolling, all concurrent):** 5/minute, 50/hour, 125/day.
A full minute or hour window waits until a slot frees. Only the daily cap, or a 429 that
survives the bounded retries, stops the run. `BK_MAX_RUNTIME_S` (default 900) caps one
nightly run so the 5:30 refresh is not held up; the flsb cursor is saved after every page
and the next run resumes that pull instead of restarting the 14 days. `pull_ok` becomes
true once the cursor is caught up, even if that took several runs. The 5:30 run does not
wait out a full hour. `pipeline_alerts.py evening` (the existing 21:00 task) runs a second
pass when `COURTLISTENER_TOKEN` is set, so leftover daily budget is used after that hour
frees, still under 125/day. Request timestamps use the real clock, so time spent waiting
on HTTP counts toward the windows and toward `BK_MAX_RUNTIME_S`. `python bk_lookup.py
--case 2025-000201` resolves a Miami stem to the `-CA-01` lead. A number with no lead
prints `no lead for this case` and does not write the cache. A cut-off run writes
status reason `time_budget` and still exits 0. The nightly pull reserves 10 requests so a
pre-send search can still run. The send bridge's pre-send check sleeps at most a few
seconds (`PRESEND_MAX_WAIT`); a longer wait returns the lead held. `python bk_lookup.py
--case A --case B` paces fully and prints one line per case (flagged, match type,
bankruptcy case number) with no names. An unreadable `bk_budget.json` is treated as a
spent day, not reset.

**Two reads, both cached under `DEALFLOW_DIR` (never the repo):**

- Nightly, step `[3g2/5]` of `refresh-dealflow.bat` (not a new scheduled task): new
  bankruptcy filings in the Southern District of Florida, court id `flsb`, since the last
  successful pull. Search `type=d`, `court` + `filed_after`, paginated. Matched locally.
  The index can hold a lead. It cannot clear one.
- Once per lead: a party-name search of federal bankruptcy courts only (CourtListener
  court ids ending in `b`, including `flsb`, `flmb`, and `flnb`), filed within
  `BK_FILED_AFTER_YEARS` (default 10), newest first. The court list is one `court`
  parameter with the ids separated by spaces. Repeated `court=` keys are not a list —
  CourtListener keeps the last one — so that form searches a single court and must not
  be used. Re-checked every 14 days, and again before a first touch older than that.
  If that search still overflows the page cap, the same name-token query is run again,
  limited to `flsb flmb flnb` and a shorter filed-after window, with more pages. A
  city, ZIP, or exact phrase is not put in `party:` (that field is names, and party
  names are filed in both orders). Hits from both passes are kept. An open exact or
  plausible match from either pass holds the lead. A lead can clear only when the
  full-court, full-window search finishes without overflowing and finds no open match.
  If the narrow pass overflows or cannot be built, the lead stays truncated and held.
  A finished narrow pass also cannot clear, because it does not cover the whole window.
  That count is `truncated` on the status file, not an error. The nightly run and the
  CLI follow more pages on that second pass. The send bridge keeps the short page cap
  and its few-second wait. CLI and leads next to be contacted may follow more pages
  on the first pass too. A finished full-court search with no open match is not, by
  itself, a release for Broward or Palm Beach. While the PACER provider is parked, that
  result is `clear_unconfirmed` and stays held for first-touch email, follow-up, letters,
  text, and Call Mode. `DEALFLOW_BK_ALLOW_CL_CLEAR=1` is the only switch that lets a
  CourtListener clear release those leads, and setting it is a business decision for the
  owner. An exact name match outside `flsb`, `flmb`, and `flnb` with no address or county
  evidence is `possible`, not a hard hold. Florida exact matches stay hard holds. The Miami
  docket date is cross-checked only while that stay is active (`entry_stay_active`): one
  page of FLSB and FLMB filings for that day, inside the same 125/day budget. A miss does
  not add a hold. A lifted or closed docket bankruptcy does not add one either, and the
  Miami stay-check verdict stays the docket's unless CourtListener found an open match.
  Email and letters (`send_hold`) refuse a keyable
  non-stem lead as soon as this module is importable. Text uses that same stay-gate
  verdict in the send bridge, and its pre-send check will not sleep out a rate window.
  Call Mode and the knock planner
  (`federal_hold`) read `bk_lead_cache.json` once per queue build. Before that file
  exists they still honor a baked `saleBkAct`. Once it exists, a Broward or Palm Beach
  lead with no confirmed clear is dropped, and a Miami lead that is not docket-clear
  (including a `stay_unverified` lis pendens) stays callable unless CourtListener flagged
  it. Within the daily budget the nightly search checks leads next to be contacted
  (email, then phone, then a letter address, soonest auction first), Miami included,
  not only after every non-Miami lead. A case number with fewer than five digits is not
  a bankruptcy key and is not held by this check. If the hold cannot be evaluated, the
  dial queue and the knock planner hold anything that is not a Miami-Dade case number.

**Matching.** Names are folded (case, accents, punctuation). Middle initials, Hispanic
double surnames, `LLC` / `TRUST` owners, and joint owners are all read. An exact open-case
match in `flsb`, `flmb`, or `flnb` is a hard hold. The same name in another bankruptcy
court, with no address or county on the hit, is only `possible`. Any weaker plausible
match is a hold whose reason is `possible bankruptcy: <case number>`. A closed case is not a hold.

**Possible-hold resolver (2026-12-06).** `resolve_possible()` runs inside every `bk_lookup.py` nightly
run (no .bat change) and alone as `python bk_lookup.py --resolve-possible [--offline]`. It works one
(lead, case) plausible pair at a time and only on evidence. Domicile (28 USC 1408, no network): a case
in a non-Florida bankruptcy court clears when the lead's single person owner is homesteaded on the
property or the roll mailing address is the property, and the case was filed at least 91 days after
January 1 of the roll year (the roll says nothing about where the owner lived before that). A Florida
mailing address that is not the property does not clear. Debtor address (CourtListener dockets +
parties, inside the same budget, `BK_RESOLVE_MAX_REQ`, nightly share 10): a name-matched debtor at the
property or mailing ZIP upgrades the pair to exact (`up: debtor-address`); a debtor elsewhere clears it
under the same owner and window conditions; no party record leaves it held. Clears are written to
`DEALFLOW_DIR/bk_overrides_auto.json` (reason per pair, rebuilt every run) and merged by
`load_overrides()`; an auto clear stops applying if that row becomes exact. The resolver never writes
`bk_overrides.json`. Debtor city/state/ZIP (no street) is cached in `DEALFLOW_DIR/bk_debtor_addr.json`. `DEALFLOW_DIR/bk_overrides.json` drops one
bankruptcy case number for one lead id after a person has verified the false positive.
Another lead on that case stays held. Dropping the only case still does not release a
Broward or Palm Beach lead unless `DEALFLOW_BK_ALLOW_CL_CLEAR=1`.

**Call Mode "Bankruptcy check" (2026-12-06).** Possible-bankruptcy leads (`bk_review.open_plausible`)
ship inside the encrypted Call Mode payload only (`bk`), never as dial or Find a number rows. Per open
case: number, court, filed, CourtListener link, the resolver's per-pair reason (`held` in
`bk_overrides_auto.json`). "Not them" / "It's them" save `notes[c].bkrev[case] = {d: 'not'|'is'}`;
the send bridge unions it by case ('is' wins). `bk_review.py --from-notes`, also run inside the
nightly `bk_lookup.py` before the resolver, writes 'not' to `bk_overrides.json` (add-only, still-plausible
pairs only, `src: callmode`) and makes 'is' an exact match (stay_active, permanent). Stale taps are
ignored. Test: `python _bkcallreviewtest.py`.

**PACER release (2026-09-28, Alejandro has a PACER account).** A fresh production per-lead
`clear` in `pacer_stay_cache.json` (`stay_gate.pacer_verdict`, 14-day max age, and only from a nationwide 8-year search: a `--region fl`
or short `--lookback-years` clear is `stay_unverified`) with no blocking
new-filer hit releases a Broward or Palm Beach lead: `bk_lookup.pacer_confirmed()`, used by the send
gate (`gate_opinion`), the dial queue (`HoldIndex`) and the board flags (`flags_for_cases`). It only
completes a CourtListener result that failed to confirm (clear_unconfirmed, stale, not run,
truncated, errored). A CourtListener exact or plausible match, an unreadable cache, a QA entry, a
stale PACER clear, and any never-contact case stay held. Login: `DEALFLOW_DIR\pacer.pass` (JSON
username/password, written on the laptop by Alejandro) or the PACER_* env vars. `PACER_BULK=callable`
searches Broward / Palm Beach leads that have a phone on the board twin, inside
`PACER_QUARTER_CAP` (default $25, under the $30 quarterly waiver) and the $50/month paid-reads cap.

**2026-10-16, at Alejandro's direction ("remove pacer completely"): PACER is a by-hand tool.** It is for
checking whether a client's bankruptcy was filed, and filed correctly, not a pipeline step. The nightly
`[3g/5]` step is gone from `refresh-dealflow.bat`, and `pacer_stay.py` does nothing automatic unless
`DEALFLOW_PACER_AUTO=1` (default off): no nightly pull, no `--bulk`, no send-bridge pre-send search
(`presend_check` returns `off` and the refusal stands). `pacer_stay.py --case C`, `--plan`, `--status`
and `--report` still run. Nothing was released: existing clears keep expiring on their 14-day age and are
not renewed, existing active hits and new-filer hits keep holding, and `bk_lookup.pacer_confirmed()` is
unchanged.

Miami-Dade keeps the #72 docket gate. This lookup only adds a hold there. A CourtListener
clear does not lift a docket stay or a PACER active hit.

**Status.** Counts only (`bk_lookup_status.json`: last pull time, filings cached, leads
checked, holds, errors, truncated, requests used) go into `pipeline_alerts` as `bk-lookup`. A failed
pull, a missing status file, or a pull older than 36 hours is a fail alert. Filings carry
debtor names and stay in `DEALFLOW_DIR`. Nothing from this check is committed or published
with a name, a phone, or the token.

**Terms.** CourtListener's terms may restrict revenue-positive commercial use. Alejandro
is asking Free Law Project. Until that is answered, keep the provider swappable and do
not add a second CourtListener client.

**Unchecked-lead waiver (2026-10-13, attorney approved in writing, calls then texts and
emails the same day; screenshots under project files `callmode-carlos/ATTORNEY-OK-UNCHECKED-BK-*.png`).**
`bk_waiver.json` (tracked, `unchecked_contact: true`) or `DEALFLOW_BK_ALLOW_UNCHECKED=1` releases a
Broward or Palm Beach lead whose federal check has **not run, errored, gone stale, or is a
CourtListener `clear_unconfirmed`**: `bk_lookup.unchecked_allowed()` / `_unchecked_release()`, read by
`gate_opinion` (send gate, so email, text and letters), `HoldIndex.hold` (dial queue, Call Mode, knock
planner) and `flags_for_cases` (board bake, `ask: true` -> `bkAsk` -> Call Mode `bq`). It never
releases an open or possible CourtListener match, a PACER active entry or new-filer hit, a torn
PACER file, a never-contact case, a Miami-Dade stem's docket verdict, or an unreadable cache
(`_pacer_flagged` reads the PACER evidence on the dial queue and the board bake, which never did
before). With `DEALFLOW_CLERK_BK=1` the clerk hold still wins on the board. Every released Call Mode
card, the balloon lane included, opens with
"Bankruptcy not checked. Ask first: Have you filed for bankruptcy?"; a yes ends the call and is
marked Do Not Contact, which ledgers it. `DEALFLOW_BK_ALLOW_UNCHECKED=0` wins over the file and is
the off switch; the base-gate suites set it so they keep modelling the held world, and
`_bkuncheckedtest.py` covers the waiver. Withdrawing the waiver is the attorney's or Alejandro's
call: flip the file, do not edit the gate.

## Clerk docket bankruptcy check (Broward / Palm Beach)

`clerk_bk.py` reads the foreclosure case's own docket for a bankruptcy stay. It is off
unless `DEALFLOW_CLERK_BK=1`. With the flag off, sending is unchanged, including
`DEALFLOW_BK_ALLOW_CL_CLEAR`. Miami-Dade is not read here.

With the flag on, a Broward or Palm Beach lead can be contacted only when this source has
fully read the docket and found no active stay, and every other gate still passes. An
active stay holds. A missing read, a stale read, a partial list, a captcha, a bad key, an
unparseable docket, or a check that throws holds. A clerk clear does not override a
CourtListener hold, a PACER active hit, or a Miami docket stay. `DEALFLOW_BK_ALLOW_CL_CLEAR`
is unchanged: a CourtListener clear alone still does not release Broward or Palm Beach.

The county is the one on the lead record (`bk_lookup.load_leads`), memoized on those files'
mtimes. It is not inferred from a missing Miami-Dade stem. A lead recorded as Broward or
Palm Beach stays held while the flag is on unless the number is a Broward civil case and
this source has a fresh full read of none or lifted. A tax deed, a bare number, an FMCE or
PR-C number, a Palm Beach small-claims number, or a CASE label is not a clerk-readable
civil case, so that lead stays held. A Miami-Dade lead with no stem keeps the verdict it
already had. If the lead list cannot be read, every case without a Miami-Dade stem stays
held while the flag is on. The stay gate, the dial queue, and the board flags all apply
that hold. The dial queue judges the clerk read at the queue's own clock.

Broward is read only through the clerk's Commercial Data API (`api.browardclerk.org`),
two GETs per case: `case.json` and `events_and_documents.json`. The key is the Windows
user env var `BROWARD_CLERK_API_KEY`. It is never printed or stored. The public Case
Search site is captcha-gated and its terms forbid commercial use, so this module does not
scrape it and does not solve a captcha. No key means Broward is not read.

Palm Beach eCaseView is captcha-gated and its terms limit the site to non-commercial use.
There is no official docket API. This module does not call it. With the flag on, a Palm
Beach lead stays held.

The 5:30 refresh already runs `bk_lookup.py`, which calls this check only when the flag
is on, and that step still exits 0. `CLERK_BK_MAX_RUNTIME_S` (default 900),
`CLERK_BK_MAX_CASES` (default 25), and `CLERK_BK_MIN_INTERVAL` (default 2.5 seconds)
bound a run. `DEALFLOW_CLERK_BK_MAX_AGE_DAYS` (default 14) is how long a full read keeps
clearing. Cache and status (`clerk_bk_cache.json`, `clerk_bk_status.json`) live in
`DEALFLOW_DIR` and carry counts, verdicts, and dates only.

Acceptance, on the laptop, against real case numbers, one line each and no party names:

```
python clerk_bk_accept.py --case CACE-99-000123
python clerk_bk_accept.py --case 509999CA000123XXXAMB
python clerk_bk_accept.py --entries docket.json --case CACE-99-000123
```

`--entries` classifies a local JSON file (`{"status": "Pending", "entries": [{"date", "text"}]}`).
It is not a live read and it does not clear a lead.

**Broward early-filing dismissal check (2026-10-26, at Alejandro's direction, off by default).**
`lp_status.py` also asks the Broward clerk API (`case.json`, one request per case, the same
`BROWARD_CLERK_API_KEY` and client as `clerk_bk.py`) whether a Broward lis pendens case was dismissed.
It runs only with `DEALFLOW_LP_BROWARD=1` and the key set. A disposition that reads as a dismissal of
the whole action drops the row from the early lane; a partial dismissal ("as to unknown parties", a
count) or any other terminal-looking label is stored as `review`, printed with its text, and drops
nothing. A denied, rate-limited, captcha or unparseable read stores nothing and stops the pass; the
row stays "not checked". Bounded by `LP_BROWARD_MAX_CASES` (400) and `LP_BROWARD_MAX_RUNTIME_S` (600),
TTL 14 days, newest filings first. The disposition vocabulary was NOT validated against live
responses: before leaving the flag on, run one pass and read the `REVIEW` lines. Palm Beach has no
adapter. Test: `python _lpstatusbrowardtest.py`.

## Scheduled tasks

Register/enable/disable only via `pwsh .\desktop-setup\install-tasks.ps1` — **`pwsh`, not
`powershell`** (the file is BOM-less UTF-8; 5.1 misparses the em-dashes in the header).

**Thirteen live tasks (enumerated on the laptop 2026-11-29), fourteen definitions.** Live: DEALFLOW
Refresh 04:30 (net_ready + run-locked), DealFlow Opt-out Sync 07:15, DealFlow Replies 07:45 (net_ready
+ run-locked), DealflowSendServerDaily 07:45 every 30 min, DEALFLOW Morning Worker 08:00, DealFlow
Sheets CRM 08:05 every 3 h, DealFlow Weekly Analyst Sun 06:30, DealFlow Daily Routes Mon-Sat 05:30,
DealFlow PB LP Catchup every 2 h from 06:00, DealFlow Complaint Reader 19:30, DEALFLOW Evening
Readiness 21:00, DealFlow Sibling Check 03:45, and DEALFLOW Phones (registered, **Disabled**). The
fourteenth definition is DealFlow Cadence, which is not registered anywhere. Times drift; the
enumeration command below is the truth, this list is not.

`desktop-setup/task-templates/` is the **tracked** source: one SID-free template per live task,
generated from the live laptop, with `__REPO__` / `__PROFILE__` / `__USER__` placeholders the
installer substitutes. `desktop-setup/tasks/` holds 2026-08 Windows exports and is **gitignored**
(an export embeds the machine's SID and user paths). **Since 2026-11-29 a template wins over an export
of the same task name** — the exports would have rolled Refresh / Replies / Phones back to old times
without their net_ready + run-locked wrappers. `$RETIRED` in `install-tasks.ps1` (`DEALFLOW Daily
Scrape`, the old duplicate refresh) is never registered. A definition whose `<Settings><Enabled>` is
false (Phones, Cadence) stays disabled under a bare `-Enable`; only `-Only <name> -Enable` arms it.
**A new task goes in `task-templates/`, generated from the live one** — put one only in `tasks/` and it
exists only on the box that made it. Change a live task and its template together.

That split exists because of `DealFlow Cadence`. It is the only **unattended** outreach sender in
the project (10:00 daily, `cadence.py` over SMTP, real email to homeowners) and for three weeks it
was registered by hand, outside the installer. `-DisableLocal` caught it — that path enumerates live
tasks by name match — but `-Enable` walked `tasks/*.xml` only, so **disarming was complete and
arming was not**: every handoff done exactly as documented left outreach off, silently. Closed
2026-09-18 by `task-templates/DealFlow_Cadence.xml`.

- The task runs **`cadence-daily.bat`**, never `cadence-run.bat` — that one ends in `pause` and a
  scheduled task cannot answer a prompt.
- `cadence-daily.bat` repo-guards the folder and **refuses to send outside 08:00–20:00**. The task
  is `StartWhenAvailable=true` so a run missed while the laptop slept is caught up rather than lost;
  without the window, that catch-up mails homeowners at whatever hour the machine woke. Do not
  remove one without the other. The window lives in the `.bat` and not in `cadence.py` on purpose —
  `cadence.py` is the reserved suppression surface above.
- `-Only <pattern>` scopes every mode to matching tasks, which is how one task is added or armed on
  a machine whose others are already live:
  `pwsh .\desktop-setup\install-tasks.ps1 -Only Cadence -Enable`.
- **Audit by enumerating, never from a list in a file:**
  `pwsh -c "Get-ScheduledTask | ? TaskName -like '*ealFlow*' | ft TaskName,State"`
