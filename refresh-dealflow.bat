@echo off
setlocal
rem =====================================================================
rem  DEALFLOW - one-shot refresh.  Double-click it, or let Task Scheduler
rem  run it. Does the WHOLE chain: pull new auctions -> skip-trace phones
rem  (if a key exists) -> rebuild the site -> push.  Then on the website
rem  you just press refresh (F5) and see the newest leads.
rem
rem  Fail-safes: a thin/blocked scrape never overwrites the live site; a
rem  phone failure never blocks the leads; only pushes when data changed.
rem =====================================================================
cd /d "%~dp0"
rem  CROSS-MACHINE LEASE. runner_lock.py, off unless DEALFLOW_RUNNER_LOCK=1. The child it
rem  starts has DEALFLOW_LOCK_INNER=held-<pid>; anything else (unset, or a value typed by
rem  hand) falls through and takes the lease before any scrape, spend or publish. A refusal
rem  exits here: nothing scraped, nothing spent, live site untouched. See runner_lock.py.
set "LOCKMARK=_%DEALFLOW_LOCK_INNER%"
if "%LOCKMARK:~0,6%"=="_held-" goto :runner_lock_held
python -u runner_lock.py run --runner "%~nx0" -- cmd /c "%~f0" >> "%~dp0runner-lock.log" 2>&1
set "LOCKRC=%errorlevel%"
if not "%LOCKRC%"=="0" echo [%date% %time%] %~nx0 did not start - cross-machine lease exit %LOCKRC%. See runner-lock.log.>> "%~dp0leads-run.log"
echo %~nx0 lease exit %LOCKRC%. See runner-lock.log.
rem  Plain exit /b: the setlocal at the top is scoped to this batch and ends with it, and the
rem  one "endlocal & exit /b" line stays the final exit that _audit12test.py checks.
exit /b %LOCKRC%
:runner_lock_held
set "LOG=leads-run.log"

rem  REPO GUARD FIRST. A publish job is the most destructive command in this project and
rem  until 2026-09-17 none of them checked what they were about to push. See repo_guard.bat.
call repo_guard.bat "%~dp0" "%LOG%"
if errorlevel 1 exit /b 1
echo.>> "%LOG%"
echo ==================== REFRESH %date% %time% ====================>> "%LOG%"

rem  KILLED-RUN MARKER (2026-09-25). On 09-25 the run started 06:53, printed the requests import
rem  warning from foreclosure_leads.py and then nothing: no scrape line, no done marker, no rc line,
rem  and DEALFLOW-STATUS.txt kept the previous morning. A Python failure cannot look like that -
rem  any exit from python, crash or clean, falls through to the next line of THIS file, which
rem  always writes to the log. Silence from both means cmd.exe itself was ended from outside:
rem  the console window closed, a restart, or Task Scheduler stopping the task. Nothing in the log
rem  said so, and the next run could not tell either. This flag is written at start and deleted
rem  only at the final exit, so a run that finds it left over says, in the log, that the previous
rem  one was killed and when it had started. Top-level lines, no if-block: see _batsyntaxtest.py.
set "PREVRUN="
if exist refresh-running.flag set /p PREVRUN=<refresh-running.flag
if defined PREVRUN echo     ^!^! PREVIOUS RUN NEVER FINISHED - it started %PREVRUN% and wrote no ENDED line, so it was killed from outside this file: window closed, restart, or a Task Scheduler stop.>> "%LOG%"
>refresh-running.flag echo %date% %time%
rem  DEAD-MAN'S SWITCH PING (2026-09-26, optional). A no-op unless DEALFLOW_HEALTHCHECK_URL (or a
rem  gitignored healthcheck.url) is set on this machine; then Healthchecks.io-style monitoring alerts
rem  on its own when a started run never reports back - the 09-25 sleep - or no run starts at all.
rem  Always exits 0 and nothing reads its errorlevel: it can never change this run. See hc_ping.py.
python -u hc_ping.py start >> "%LOG%" 2>&1

rem  RUNEXIT carries the run's verdict to :end. Until 2026-09-18 this file exited 0 no matter what
rem  happened - Task Scheduler recorded `rc=0` on 09-17 for a run that scraped nothing, published
rem  nothing and left the board 94 hours stale. An exit code that is 0 whether the night worked or
rem  not is not a signal, it is noise, and it is what made three dead mornings look identical to
rem  three good ones. Codes: 0 clean | 1 scrape failed | 2 healthcheck COMPLIANCE fail | 3 network
rem  never came up | 4 healthcheck says DOWN (advisory) | 5 the board built, gated and committed
rem  here, but the mirror to the public site repo did not publish, so the LIVE SITE still shows the
rem  previous board - a materially different morning from a clean run, and it went unreported from
rem  the 09-17 repo split until 09-18 because nobody read publish_site.py's exit code.
rem  8 = the REBUILD failed (make_tracker exited non-zero). Added 2026-11-15: its exit code was
rem      never read, so a crashed rebuild left the early board up and the log said "current".
rem  7 = the LIS PENDENS chain did not fully refresh (lp_refresh.py returned non-zero). Documented
rem  2026-09-21 because _refreshexittest.py's own "exit code 7 is documented in the header" check
rem  was the one red in its 52, and because the first real 7 on this box reported `LP CHAIN exit 2`
rem  - a code the legend at :220 does not list either (it names only 3 = every source blocked and
rem  4 = PARTIAL). The board still rebuilds on the leads already on file, which is the right
rem  availability call; 7 exists so the night is not reported as clean. An earlier fault wins.
rem  6 = a pre-publish GATE refused the board. Added 2026-09-21: both gate branches below did
rem  `goto :end` without touching RUNEXIT, so a publish_guard block - a content regression, the one
rem  thing healthcheck does not grade - ended the run at rc=0 with "health OK" on the console. Every
rem  other fault in this list was given a code precisely so the morning could not lie; these two
rem  were the hole left in that work.
set "RUNEXIT=0"
rem  2026-12-06 (Alejandro): a fresh federal bankruptcy clear may release Broward / Palm Beach leads.
set "DEALFLOW_BK_ALLOW_CL_CLEAR=1"
set "LPDEG=0"

rem  [0/5] NETWORK FIRST, and this is not defensive padding - it is the 09-14/16/17 post-mortem.
rem  The task fired at 05:30 on all three mornings and was finished in THIRTY SECONDS, because the
rem  laptop could not resolve a hostname at that hour: ERR_NAME_NOT_RESOLVED on realforeclose,
rem  "Could not resolve host: github.com" on the pull below, the same on ledger_sync, and the
rem  healthcheck correctly calling 4 upstream sources down at once. The scrape then exited non-zero
rem  and this file printed "scrape failed or too few leads" - which reads like the county came back
rem  thin, and is the reason that fault survived three days looking like a data problem.
rem  net_ready.py waits ~4 minutes for the network and REFUSES the run if it never arrives. It
rem  cannot fix a box with no DNS at 05:30 - that is a sleep / Wi-Fi power-management problem on the
rem  machine - but it turns a silent thirty-second no-op into a run that says what is wrong.
echo [0/5] Waiting for the network...
python -u net_ready.py >> "%LOG%" 2>&1
if errorlevel 1 (
  echo     ^!^! NETWORK NOT UP - refusing to start. Nothing scraped, live site untouched.>> "%LOG%"
  echo     NETWORK NOT UP - see leads-run.log. Nothing ran.
  set "RUNEXIT=3"
  goto :end
)

rem  [0/4] PULL THE CODE BEFORE BUILDING WITH IT.
rem  Until 2026-09-10 the only pull in this file was the one before the push, at the BOTTOM. So a
rem  run built whatever code the checkout happened to have, committed the result, and only then
rem  rebased the day's new commits into history. The repo therefore looked fully up to date while
rem  the published pages were built from yesterday's code, and nothing anywhere reported a problem.
rem  Measured that morning: two commits pushed from the desktop the night before (the baked seat
rem  split, the duplicate-calendar fix) were ancestors of the nightly commit and present in
rem  origin/main, yet docs/call/index.html shipped with no seat and docs/call/carlos/ - a whole
rem  page - was never created at all. Every push from the other machine landed a DAY LATE.
rem
rem  --ff-only ON PURPOSE, and NOT `--rebase --autostash -X theirs` like the pre-push pull below.
rem  That combination is the one this repo already took an outage from (2026-08-19): the autostash
rem  reapply can write CONFLICT MARKERS straight into docs/index.html, and a board beginning with
rem  "<<<<<<<" renders as a blank site. Here there is nothing of ours to replay - we want the newest
rem  code and nothing else - so a fast-forward is the whole job, and it can neither merge nor
rem  conflict nor stash. If the tree is dirty or has local commits, git refuses and changes nothing.
rem
rem  NON-FATAL. A network blip must never cancel the nightly. On failure we build with the code
rem  already on disk, which is exactly what happened every night before this block existed.
echo [0/4] Updating code before the build...
rem  pipeline_alerts.json is regenerated by every publish. A leftover uncommitted copy (a
rem  push that was undone, a publish that skipped git, a fetch that failed, or a push that
rem  timed out after it landed) makes --ff-only refuse the whole tree. Restore it from HEAD
rem  so the pull can proceed; nothing in that file is kept except what origin already has.
git checkout -q HEAD -- pipeline_alerts.json 2>nul
rem  safe_pull.py (2026-11-29): the tracked caches the run rewrites and never commits sit modified,
rem  so a plain --ff-only refused whenever an incoming commit touched one. It sets them aside, pulls
rem  --ff-only, puts the run copies back, and clears an unmerged index a conflicted autostash left.
rem  Still a fast-forward: an uncommitted CODE edit or a local commit still refuses, as before.
python -u safe_pull.py --ff-only >> "%LOG%" 2>&1
if errorlevel 1 (
  echo     note: code pull skipped ^(offline, dirty tree, or local commits^) - building with the>> "%LOG%"
  echo     code already on disk. Anything pushed from another machine lands on the NEXT run.>> "%LOG%"
)

rem  LIVE PROGRESS WINDOW (2026-10-24). This window prints one line per step; the window opened
rem  here redraws every two seconds with every step, its time, an estimate of time left and the
rem  newest log lines, and closes itself ten minutes after the run ends. It only reads, so closing
rem  it never touches the run, and it will not open a second copy. DEALFLOW_NO_WATCH=1 turns it
rem  off. Opened here, below the [0/4] self-pull, for the byte-offset reason in refresh_progress.py.
if not defined DEALFLOW_NO_WATCH start "DealFlow refresh progress" python -u refresh_progress.py watch --until-done
python -u refresh_progress.py step 1
echo [1/4] Pulling new auction leads (scrape + enrich)...
python -u foreclosure_leads.py >> "%LOG%" 2>&1
if errorlevel 1 (
  rem  This line said "scrape failed OR TOO FEW LEADS" and that ambiguity cost three days: on
  rem  09-14/16/17 it was neither - the scrape never reached the county at all. net_ready.py above
  rem  now rules the network out before we get here, so reaching this point means the scrape itself
  rem  failed. foreclosure_leads.py prints scrape_guard's own ABORT line when the county came back
  rem  thin; if that line is not in the log above, the scraper crashed instead.
  echo     ^!^! scrape failed - see the lines above for whether the county came back thin>> "%LOG%"
  echo        ^(scrape_guard prints "ABORT MIAMI-DADE"^) or the scraper itself died. Nothing pushed.>> "%LOG%"
  echo     SCRAPE FAILED - live site unchanged. See leads-run.log.
  set "RUNEXIT=1"
  goto :end
)

rem  Publish the fresh leads NOW, before the slower cases/records/phones steps -- so even if a
rem  later step is slow or fails, the newest leads are already live on the site.
python -u refresh_progress.py step 1b
echo [1b/5] Publishing fresh leads immediately...
rem  GUARDED 2026-08-19: same corrupt-page + enrichment gate as the final publish. This early push
rem  is the exact block whose autostash pull can write conflict markers into docs/index.html (the
rem  08-19 outage class) - never push a build the guard refuses.
rem  STAY CHECK (2026-11-29 audit): publish_guard leaves bankruptcy stays out on purpose ("already a hard
rem  FAIL in healthcheck"), but healthcheck only guarded the FINAL publish -- and the scrape that feeds this
rem  one is the very step that wipes the stay flags. exit 2 = compliance hard block: do not publish.
python -u healthcheck.py >> "%LOG%" 2>&1
if errorlevel 2 (
  echo     ^!^! GATE: healthcheck COMPLIANCE fail - early publish skipped, enrichment continues unpublished.>> "%LOG%"
  goto :afterearly
)
python -u publish_guard.py >> "%LOG%" 2>&1
if errorlevel 1 (
  echo     ^!^! GATE: publish_guard blocked the early publish - continuing enrichment unpublished.>> "%LOG%"
  goto :afterearly
)
git add docs/index.html docs/call >> "%LOG%" 2>&1
git commit -m "refresh: fresh leads" >> "%LOG%" 2>&1
rem  SAY SO WHEN THERE IS NOTHING TO SAY (2026-09-21). A failing commit here - nothing staged,
rem  because the scrape produced an identical board - skipped the whole push block and wrote not one
rem  line to the log. The [5/5] publish logs "nothing changed - site already current" for exactly the
rem  same case. Two mornings that read identically - no early-publish lines at all - are a commit
rem  that found nothing and a run that never reached this point, and telling those apart from the log
rem  alone is most of a morning. The line goes in an `else`, not in a second `if errorlevel` test:
rem  any command between the commit and the test is one more thing that can move ERRORLEVEL.
if not errorlevel 1 (
  rem  PULL BEFORE PUSH. Without this the push is rejected non-fast-forward the moment GitHub
rem  Actions pushes anything (it publishes the balloon book on its own schedule), and the
rem  "retry" below is the SAME push 6s later, which fails identically. Measured 2026-08-16:
rem  4 commits stacked and the LIVE SITE SAT FROZEN AT 08-14 for two days while every local
rem  run still reported success. -X theirs mirrors .github/workflows/refresh.yml exactly.
rem  safe_pull.py: caches aside so the autostash pop cannot conflict on them; exit 3 = it aborted a
rem  half-done rebase itself (before putting the caches back), same verdict as the check below.
python -u safe_pull.py --rebase --autostash -X theirs >> "%LOG%" 2>&1
if errorlevel 3 (
  echo     ^!^! REBASE LEFT HALF-DONE - safe_pull aborted it so tomorrow's fast-forward pull still works.>> "%LOG%"
  if "%RUNEXIT%"=="0" set "RUNEXIT=5"
)
if exist .git\rebase-merge (
  echo     ^!^! REBASE LEFT HALF-DONE - aborting it so tomorrow's fast-forward pull still works.>> "%LOG%"
  git rebase --abort >> "%LOG%" 2>&1
  if "%RUNEXIT%"=="0" set "RUNEXIT=5"
)
rem  %SystemRoot% path on timeout.exe, not a bare `timeout`: under a git-bash PATH the bare
rem  name resolves to GNU coreutils timeout, which rejects /t and drops the retry backoff
rem  entirely. Same root cause as the `find` note in repo_guard.bat.
git push origin main >> "%LOG%" 2>&1
  if errorlevel 1 ( "%SystemRoot%\System32\timeout.exe" /t 6 /nobreak >nul & git push origin main >> "%LOG%" 2>&1 )
  rem  The site repo first - see the split note at the final publish. A failed push to THIS repo
  rem  must not keep the freshly built board off the public site.
  python -u publish_site.py >> "%LOG%" 2>&1
  rem  READ ITS EXIT CODE (2026-09-18). This call discarded it, and publish_site.py exits 1 the
  rem  moment it cannot find the site clone - which it could not, because it looked for a sibling
  rem  named `foreclosure-site` while the public repo is named `dealflow-board`. From the 09-17
  rem  repo split to 09-18, three boards were built, gated, committed and pushed to THIS repo while
  rem  the live site served the 2026-09-17T06:45 build throughout - and every run reported a
  rem  successful publish. Not fatal: the board is safe here and publish_verify still runs. But
  rem  never again silent.
  if errorlevel 1 (
    echo     ^!^! MIRROR DID NOT PUBLISH - board committed here, LIVE SITE UNCHANGED.>> "%LOG%"
    echo     ^!^! The live board is the dealflow-board repo, not this one. See publish_site above.>> "%LOG%"
    echo     ^!^! MIRROR DID NOT PUBLISH - the live site is unchanged. See the run log.
    rem  ...and carry it to the exit code, exactly as the final publish does at [5/5]. Logging a
    rem  failure the scheduler never sees is half a fix: rc=0-while-broken is the pattern that cost
    rem  three days on the scrape and 31 hours on this mirror. An earlier fault keeps priority.
    if "%RUNEXIT%"=="0" set "RUNEXIT=5"
  )
  rem  Neither push's exit code was read here, so "fresh leads pushed" printed whether or not
  rem  anything reached origin. publish_verify.bat asks the remote instead of assuming, and it
  rem  prints the outcome itself - which is why the unconditional echo that sat here is gone.
  call publish_verify.bat "%LOG%" "-" "fresh leads (early publish)"
) else (
  echo     early publish: nothing staged - the board is unchanged since the last run.>> "%LOG%"
)
:afterearly

rem  Re-scrape the OTHER counties too (Miami-Dade was done above by foreclosure_leads.py). county_leads.py
rem  has its own thin-scrape guard, so a blocked county keeps its last good file. The fresh county leads
rem  land in the final rebuild (step 4) which re-merges every *_leads.json.
python -u refresh_progress.py step 1c
echo [1c/5] Refreshing Broward + Palm Beach auctions (statewide cadastral enrich)...
python -u county_leads.py --county broward >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! Broward scrape thin/failed - kept last good Broward file.>> "%LOG%"
python -u county_leads.py --county "palm beach" >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! Palm Beach scrape thin/failed - kept last good Palm Beach file.>> "%LOG%"

python -u refresh_progress.py step 1d
echo [1d/5] Resolving parcel-less auction stubs (defendant name -^> appraiser roll, corroborated)...
rem  'parcel not linked' rows are auction items that publish NOTHING (no address, no folio). The
rem  court knows the defendant and the appraiser knows what they own; stub_resolve ties the two,
rem  caches case-^>folio in stub_folios.json, and the scrape hooks keep it resolved every night.
rem  --limit caps Broward clerk lookups (2Captcha, ~$0.003/case) per run.
python -u stub_resolve.py --sweep --limit 25 >> "%LOG%" 2>&1

python -u refresh_progress.py step 1e
echo [1e/5] Broward Official Records daily index - off unless DEALFLOW_BROWARD_OR_FEED=1...
rem  Free SFTP on BCFTP.Broward.org as the public user crpublic. The password is
rem  BROWARD_SFTP_PASSWORD, never this file. broward_or_fetch.py saves new daily
rem  index files (doc / nme / lnk / lgl / rng) into DEALFLOW_BROWARD_OR_DIR and
rem  skips the image zips. broward_or_feed.py then builds the held lead list
rem  from that folder. Nothing here is merged into the board or outreach.
rem  FAIL SOFT. A down server, a missing password, or a bad directory logs a
rem  warning and this refresh continues.
python -u broward_or_fetch.py >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! Broward OR fetch errored - refresh continues. See leads-run.log.>> "%LOG%"
python -u broward_or_feed.py >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! Broward OR feed errored - refresh continues. See leads-run.log.>> "%LOG%"

rem  PRIME THE STAY CHECK FOR TODAY'S NEW CASES (2026-11-22). sale_history.py used to run only at
rem  [3b], hours into this run -- so a case scraped at 5:30 AM had no sale_history_cache entry when
rem  the 8:00 Morning Worker asked the bridge to email it, and the bridge (correctly, fail-closed)
rem  refused: "no entry in sale_history_cache.json". Seven leads burned that way on 11-22 alone,
rem  every one a brand-new filing -- the exact leads worth reaching first. sale_history orders
rem  never-read cases first, so a small budget here covers everything new today in a few minutes;
rem  the [3b] --limit 200 pass later still does the re-reads. Free public API, no captcha, and
rem  NEVER a gate: a clerk outage costs the prime, not the run.
python -u refresh_progress.py step 1f
echo [1f/5] Priming sale-history for today's new cases (so the 8 AM worker can email them)...
python -u sale_history.py --limit 80 >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! sale-history prime errored - refresh continues; [3b] retries later. See leads-run.log.>> "%LOG%"

python -u refresh_progress.py step 2
echo [2/5] Generating direct court-case + records links (new owners only; capped so publish is never starved)...
python -u gen_cases_qs.py --limit 40 >> "%LOG%" 2>&1
python -u gen_records_qs.py --limit 40 >> "%LOG%" 2>&1

python -u refresh_progress.py step 2c
echo [2c/5] Deep per-parcel tax links for Broward leads (county-taxes.net account URLs, new only)...
python -u gen_tax_links.py --limit 60 >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! tax links: Algolia returned no results - refresh continues. See leads-run.log.>> "%LOG%"

python -u refresh_progress.py step 2d
echo [2d/5] Radius comps for Broward + Palm Beach leads (cadastral recent sales, new only)...
rem  Letter-bearing Broward parcel ids are queried intact. Digit-stripping them misses the
rem  FDOR centroid (514205AA0390 hits, 5142050390 does not). A miss is remembered 7 days in
rem  comps_miss.json — case, reason, parcel ids only — so this cap is not spent on the same
rem  unjoined rows every night. A repaired folio (new id) is tried again immediately.
python -u comps.py --limit 80 >> "%LOG%" 2>&1

python -u refresh_progress.py step 2a
echo [2a/5] Clerk Official Records daily file - off unless DEALFLOW_OR_DAILY=1...
rem  Paid Miami-Dade Clerk CDS "Records" folder. or_daily_file.py signs in with
rem  CLERKDEV_USERNAME / CLERKDEV_PASSWORD, downloads new dly_records_MMDDYYYY.zip
rem  files, and loads them into %USERPROFILE%\DEALFLOW\or_daily - outside this repo.
rem  REPORT ONLY, and it runs BEFORE records_liens so the log shows what the daily
rem  file already had. Matched liens, judgments, lis pendens, releases and mortgages
rem  are evidence. Nothing here changes send, callable, or hold.
rem  FAIL SOFT. A down site, a bad login, or a lapsed subscription logs a gap and
rem  exits 0; this refresh continues. The units balance is read before and after
rem  every download and a drop aborts the ingest. The script never calls a purchase,
rem  extend, add-units, or basket URL. Five days before the subscription expiry it
rem  warns in the log; healthcheck repeats that warning.
python -u or_daily_file.py >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! OR daily file errored - gap only, refresh continues. See leads-run.log.>> "%LOG%"

rem  ORDER (2026-11-29 audit): this LIS PENDENS chain used to run AFTER [2b], but records_liens.py
rem  folds lp_leads.json in, and only this chain rewrites it -- so every new filing was traced a night
rem  late, and the sweep drew from the monthly paid-reads cap AFTER the lien pull had spent it (the
rem  Miami sweep stopped at "59 plaintiff names not searched"). It now runs first.
python -u refresh_progress.py step 2c-lp
echo [2c-lp/5] Fresh LIS PENDENS front-of-funnel (name-sweep top plaintiffs, ISO dates -> lp_leads.json)...
rem  The docket-wide blank-name sweep is walled, but NAME searches aren't: sweep the ~34 lenders who
rem  file most foreclosures over a rolling window, keep the LIS PENDENS, dedupe -> the owner the DAY
rem  their case is filed. lp_leads.py shapes them into st='LP' board leads (the Fresh-filings lane).
rem  ORDER FIX 2026-08-19: this bat used to run lp_leads.py FIRST and then
rem  lp_resolve/lp_values/lp_status - the exact inversion lp_refresh.py's docstring calls out:
rem  lp_resolve's whole-row merge strips everything lp_values wrote, so every LP lead shipped with
rem  value=0 / hs=False and equity ranking was silently dead for the freshest lane on the board.
rem  It also never ran lp_resolve2 or fl_lp/broward_resolve at all. lp_refresh.py IS the canonical
rem  chain (sweep -> resolve -> resolve2 -> broward_resolve -> values -> status -> leads -> phones),
rem  fail-fast, and stamps lp_meta.json so healthcheck can age it. One line replaces five.
rem  READ THE LP CHAIN'S EXIT CODE (audit 2026-09-21, defect 7). lp_refresh.py is fail-fast and
rem  stops the moment a step returns a code it does not consider benign - and this line threw that
rem  away, so a chain that died at RESOLVE looked identical to one that swept three counties clean.
rem  WHAT LPEXIT ACTUALLY IS, corrected 2026-09-22. This comment used to say "codes from
rem  lis_pendens.py", which reads as though the sweep is the only thing that can speak here. It is
rem  not: lp_refresh.py is a chain of EIGHT scripts and run^(^) propagates the first non-benign code
rem  any of them returns, so LPEXIT is "whichever step stopped the chain", not "how the sweep went".
rem  That mattered on the first real 7 on this box, 09-21: LPEXIT was 2, nobody could find a 2 in
rem  lis_pendens.py, and two readers went hunting a dead sweeper, a missing captcha.key and an empty
rem  2Captcha balance. All three were fine - the 2 came from skiptrace.py at the BOTTOM of the chain
rem  ^(TraceAborted: the phone vendor rejected the call^). The sweep had worked that night.
rem  Read LPEXIT as: 4 = DEGRADED, the chain reached the bottom but not everything ran ^(this is
rem  lp_refresh's own code, and the one a partial sweep or a phone-vendor outage now produces^);
rem  anything else = the chain STOPPED, and lp_refresh printed "CHAIN STOPPED at <step>" naming
rem  which one. Read that line, not this legend - only the log knows which script spoke.
rem  Neither case stops the refresh - the board still rebuilds on the leads already on file, which
rem  is the right availability call - but the night is no longer reported as clean.
rem  RUNEXIT 7 ^(6 is taken by the publish-guard gate^); an earlier fault wins.
set "LPEXIT=0"
if not exist captcha.key echo     ^!^! LP CHAIN SKIPPED - captcha.key is missing; the pre-foreclosure lane did NOT refresh.>> "%LOG%"
if not exist captcha.key set "LPDEG=1"
if exist captcha.key python -u lp_refresh.py --days 30 >> "%LOG%" 2>&1
if exist captcha.key call :lpcode
if not "%LPEXIT%"=="0" echo     ^!^! LP CHAIN exit %LPEXIT% - pre-foreclosure lane did NOT fully refresh.>> "%LOG%"
if not "%LPEXIT%"=="0" echo     ^!^! LP CHAIN exit %LPEXIT% - see leads-run.log. Board still rebuilds on file data.
rem  7 is recorded as a DEGRADE FLAG, not the exit code (2026-11-29): it was set nightly and, because an
rem  earlier fault wins, hid every later 2 / 4 / 5. It is applied just before the verdict is read.
if not "%LPEXIT%"=="0" set "LPDEG=1"



python -u refresh_progress.py step 2b
echo [2b/5] Pulling recorded mortgage chains -> surviving 2nd mortgages (2Captcha solves the Turnstile wall)...
rem  Miami-Dade Official Records sits behind Cloudflare Turnstile. captcha_solver.py -> 2Captcha mints a
rem  valid token (~$0.003/solve) so records_liens.py reads the chain with plain requests, no browser.
rem  --all SKIPS already-traced cases (line 361), so each run only spends on genuinely NEW leads; --limit
rem  60 caps a single run at ~$0.18 so a bad day can never run the 2Captcha balance away.
rem  --retries 80: a cached conf='none' is a FAILURE, not a result. MD cached failures forever,
rem  which froze 259 of 370 leads at "equity unverified" while the tracer reported nothing to do.
rem  stub_resolve (step 1d) backfills the folios these traces need, so yesterday's failure often
rem  succeeds today — retry a real batch every night, not never. Camoufox mints are free.
rem  2026-08-27: this now also covers the LIS PENDENS board. records_liens read only leads_final.json
rem  (370 AUCTION rows, which already have a judgment) and never touched lp_leads.json (1,007 rows
rem  that by definition do NOT). So every fresh filing sat at "debt unknown" forever, and a closer
rem  reading value-with-no-debt reads it as equity - the exact state that put an underwater owner on
rem  a live call. 284 Miami-Dade LP leads folded in; --all picks them up here, 120/night.
rem  --max-spend 0.50 (2026-09-26). This line had NO dollar cap - only --limit 120, which caps LEADS,
rem  and one lead can cost several solves - so it was the one uncapped Miami spender on this box.
rem  $0.50 is ~150 solves at the measured $0.0033, so at most ~$15/month from this line. With a cap
rem  set, a 2Captcha balance that cannot be read means free paths only for the night. Every paid
rem  solve ALSO checks the shared monthly paid-reads cap (paid_reads.py: default $50/month, env
rem  DEALFLOW_PAID_MONTHLY_CAP) and stops paying, logged, once this month's ledger reaches it - as do
rem  gen_records_qs, the lis pendens sweep and the document stage. No --spend-ledger on purpose: that
rem  would make $0.50 a total for all time, not a nightly cap.
rem  DRAIN THE BACKLOG (2026-11-24, Alejandro: "have the nightly scraper do everything that's doable").
rem  The equity queue held 498 Miami-Dade leads the earlier 120-a-night, $0.50 runs never reached. At the
rem  measured ~$0.0033 a solve the whole 498 is ~$1.65, and every solve still passes the shared monthly
rem  paid-reads ledger (paid_reads.json cap = the 2Captcha balance), so this cannot overspend: --limit
rem  120 -> 400 and --max-spend 0.50 -> 2.00. Camoufox tokens stay free and are tried first. --all skips
rem  traced cases, so a lead is paid for once. Wall clock: ~6 s a paid solve, about 40 minutes worst case.
rem  --deadline 3600 (2026-11-29): this step ran 118-374 minutes against the "~40 minutes" above. After an
rem  hour it starts no new lead; whatever is left is untouched and goes first next run.
python -u records_liens.py --all --limit 400 --retries 80 --max-spend 2.00 --deadline 3600 >> "%LOG%" 2>&1
rem  Broward records are captcha-free (AcclaimWeb, curl session) - pull the chain for new Broward leads.
if exist "%TEMP%\dealflow_broward_retry.flag" del "%TEMP%\dealflow_broward_retry.flag"
if exist broward_leads.json python -u broward_liens.py --all >> "%LOG%" 2>&1
rem  Exit 2 = no AcclaimWeb session (a Cloudflare block). It is often over within the hour: on 2026-11-18
rem  the 05:50 run aborted while [3o/5] reached the same site fine at 07:30. Flag it and retry after [3o/5].
if exist broward_leads.json if errorlevel 2 echo retry> "%TEMP%\dealflow_broward_retry.flag"
rem  Palm Beach chains via the county's OWN Landmark portal (2Captcha v2 - slow but first-party).
rem  Replaces the BatchData lien feed (BATCHDATA-EXIT, 2026-08-11): old bd chains keep merging from
rem  the committed batchdata_liens.json cache; only NEW purchases stopped.
rem  --limit 6 -> 60 with --workers 6 --deadline 720 (2026-08-26). The old cap was never about
rem  money (~$0.036 a night); it bounded WALL CLOCK. But --limit caps LEADS, and a lead costs one
rem  or two 2Captcha solves at 60-180s each, so the same --limit is a 6-minute run on a good night
rem  and a 25-minute one on a bad one. It had to be sized for the worst case, which starved every
rem  good night - six leads against a 190-lead backlog is 32 nights.
rem  --deadline bounds the clock directly (12 min, well inside the old worst case), so --limit can
rem  be set to what the BACKLOG needs and the clock decides where the run stops. --workers 6 keeps
rem  6 solves in flight; note this does NOT raise the request rate at the county - the searches are
rem  still strictly serial, only the 2Captcha waiting overlaps. Nothing is lost at the cutoff:
rem  --all skips whatever is already in palmbeach_liens.json, so the next run resumes where this
rem  one stopped. Worst case spend is ~$0.36 on a night that traces the full 60.
rem  THE CLOUD CANNOT DO THIS YET: refresh.yml's PB step skipped in 0s on run #45 because there is
rem  no CAPTCHA_KEY repo secret. Until that secret exists, this laptop line is the ONLY thing
rem  moving Palm Beach coverage.
rem  --workers 6 -> 1, --deadline 720 -> 1500 (2026-11-18, measured with paid solves on): the pool of 6
rem  mints tokens ahead and they go stale before use - two runs stopped after 10 and 11 leads on
rem  refused tokens (13 minted, 3 discarded stale). One solver traced 25 of 25 with 0 refused, about
rem  one solve per 5 leads, in about 20 minutes.
rem  2026-11-24: --limit 60 -> 150 and --deadline 1500 -> 2700. One solver traced 25 of 25 leads in about
rem  20 minutes (11-18), so 45 minutes is ~50-60 leads a night instead of ~25 against a 700-lead Palm
rem  Beach backlog. Still one worker, still serial at the county, still stopped by the paid-reads ledger.
if exist captcha.key if exist palmbeach_leads.json python -u palmbeach_liens.py --all --limit 150 --workers 1 --deadline 2700 >> "%LOG%" 2>&1

python -u refresh_progress.py step 2e
echo [2e/5] Title discovery + owner tokens - off unless DEALFLOW_TITLE=1
rem  F2 (2026-09-26). run_title_chain.py runs miami_title_discovery for up to 3 near-sale Miami cases
rem  a night (FREE: cached tokens, Camoufox mints, local OCR - never vision, never a paid solve) and,
rem  ONLY with DEALFLOW_TITLE_TOKENS=1 as well, run_owner_tokens for up to 10 paid owner-token solves
rem  a night on average (~$0.003 each, $1.50 a month at most, and never past the shared $50/month
rem  paid-reads cap). Without DEALFLOW_TITLE=1 it prints one line and exits. Never fatal. Reports go
rem  to DEALFLOW_DIR\title_discovery, outside the repo.
python -u run_title_chain.py >> "%LOG%" 2>&1

python -u refresh_progress.py step 2f
echo [2f/5] Reading Miami court documents - off unless DEALFLOW_DOCS=1
rem  run_documents.py's documented nightly line. Setting DEALFLOW_DOCS=1 is the decision to spend up to
rem  $1.00 a night on vision reads and up to $1.00 a night on owner-search tokens: at most 10 mints,
rem  about $0.003 each, through PaidCutoffSolver and the shared paid_reads monthly cap. It is off until
rem  someone sets it on purpose. Exit code deliberately unread: a document stage failing must never
rem  stop or mark the board rebuild.
rem  --captcha-state ...-{day}.json: one captcha ledger per night. The cutoff counts the drop in the
rem  whole 2Captcha account balance, and other stages spend from that account too, so a single
rem  lasting ledger would halt for good within days.
rem  A fresh ledger does not clear an earlier night's unknown charge or stop: run_documents holds
rem  minting until someone reconciles it. --optional-tokens: no key, or such a stop, means no tokens
rem  tonight with a warning, and the vision reads still run.
rem  --max-minutes 20: no new case starts after twenty minutes. A case already running finishes, so
rem  one slow case can still overrun; the cap bounds the stage, it does not guarantee it.
rem  --limit 10: the $1.00 vision cap is split evenly across the cases picked, and 10 gives each
rem  $0.10, enough for one three-page judgment at the measured $0.0675. 25 left each $0.04.
if "%DEALFLOW_DOCS%"=="1" python -u run_documents.py --limit 10 --vision --vision-max-spend 1.00 --token-budget 10 --captcha-max-spend 1.00 --captcha-state captcha/run_documents-{day}.json --optional-tokens --max-minutes 20 >> "%LOG%" 2>&1

python -u refresh_progress.py step 2d-geo
echo [2d/5] Geocoding new leads (keyless US Census) -> lat/lng for the origin-anchored door route...
python -u geo_enrich.py >> "%LOG%" 2>&1

python -u refresh_progress.py step 3
echo [3/5] Humans behind LLC owners (Sunbiz officers + agent; FREE) - MUST run before skip-trace...
rem  Resolve the person behind every LLC FIRST, so the skip-trace step below can trace that officer
rem  (skiptrace.py reads llc_officers.json). Free Sunbiz curl - always runs, even with no phone key,
rem  so a company-owned lead still ships with a human name + People/CyberBG links.
python -u llc_officers.py --limit 60 >> "%LOG%" 2>&1

python -u refresh_progress.py step 3b
echo [3b/5] Skip-tracing owner + LLC-officer phones (ALL tiers, capped so a run can't overspend)...
if exist tracerfy.key goto :phones
rem BatchData RETIRED 2026-08-16: the provider was exited 08-11 (see BATCHDATA-EXIT.md) but this
rem gate still treated its key as a reason to enter the phones stage - meaning a Tracerfy key
rem problem would silently fail over to the $0.15/hit provider we left. Tracerfy key only now.
echo     no phone key present - skipping phones ^(names + People links still publish^).>> "%LOG%"
echo     (no phone key - names/People links only)
goto :rebuild

:phones
rem  --all = every human owner + (via the code) every resolved LLC officer, not just Tier A.
rem  --limit caps a single run's spend; already-cached leads are skipped so it stays incremental.
rem
rem  RAISED 6 -> 100 (2026-08-15). The 6 came from a $1/day emergency budget cap and then stayed,
rem  while the comment above it still claimed 120. Measured consequence: ~21 NEW cases land on the
rem  board every day, so tracing only 6 of them meant the DIALABLE pool fell further behind every
rem  single night no matter how many leads arrived - 263 of 696 board leads had no phone at all, and
rem  the in-repo estimate to clear that backlog was ~26 nights. That is a real reason the same names
rem  kept coming back: only 291 leads were ever workable and 82.5% of those had already been worked.
rem  skiptrace.py still enforces its own --max-spend and the shared bd_budget daily dollar cap, so
rem  this raises the throughput ceiling without removing the spend guard.
rem  MIAMI FIRST 2026-09-27: the pilot order is Miami, then Broward, Palm Beach last. --county-first
rem  spends the nightly limit on Miami-Dade leads before any other county, soonest sale first
rem  inside each group. Order only - same leads, same caps, same cost per hit.
rem  CONTACTABLE ONLY 2026-10-18: before --limit and the 40/run and 80/day call caps, skiptrace
rem  drops a §362 stay, an outreach hold (Broward/Palm Beach, broward_or_feed, #206), a closed /
rem  dismissed / disposed / passed / sold case, and a Do Not Contact or opt-out. One log line
rem  has the counts. python skiptrace.py --all --report prints them and does not call Tracerfy.
rem  $0 RULE 2026-11-13 (Alejandro: "I don't want to pay anything else"): this paid step runs only
rem  when DEALFLOW_PAID=1 is set on the machine. Unset = skipped. Numbers come from his manual
rem  Whitepages lookups typed into Call Mode; lien reads stay on the free Camoufox path.
if "%DEALFLOW_PAID%"=="1" python -u skiptrace.py --all --limit 100 --county-first MIAMI-DADE >> "%LOG%" 2>&1
if not "%DEALFLOW_PAID%"=="1" echo     paid skip trace OFF ^($0 rule^) - numbers come from Call Mode lookups.>> "%LOG%"
rem  3-DAY lane (Jesse, 2026-09-16): sales within 3 business days with face equity and a 2024+ case get
rem  their phones FIRST (the tier cap above spent on Tier A while 15 of 18 Tuesday leads had no phone),
rem  and the morning list lands in %USERPROFILE%\DEALFLOW\3DAY-<date>.md for Jesse.
if "%DEALFLOW_PAID%"=="1" python -u three_day.py --trace --max-spend 3 >> "%LOG%" 2>&1
if not "%DEALFLOW_PAID%"=="1" python -u three_day.py >> "%LOG%" 2>&1


:rebuild
rem [3a-2] Whitepages Pro deep search - RE-ENABLED 2026-10-22 at Alejandro's word (plan renewed).
rem  Disabled 08-16 when the plan quota ran out. Now: 4 leads a night that are about to be called
rem  (sale within 60 days, fewest phones first, no contact hold, never Person-searched), each with
rem  Property + the owner's Person record (relatives, more phones): at most 8 calls, about $1.76.
rem  --max-spend 2 caps the run and WP_DAILY_CAP ($5 default) caps the day. Relatives stay call-only
rem  on the board; they never reach Call Mode. No whitepages.key = skipped. A 403 exits 2 and the
rem  refresh carries on with the cached results. Sits after :rebuild so it runs with or
rem  without tracerfy.key, and before the board is built so tonight's numbers bake in. Full-sweep cost: python whitepages_lookup.py --estimate
rem  HELD 2026-10-22 until Alejandro picks nightly-with-relatives / owners-only / manual on the decision
rem  card: recurring spend needs his word. To turn it on, remove "rem " from the next line.
rem  Phone line status - Twilio Lookup, $0.007 a number, TWILIO_VALIDATE_DAILY_CAP default $2 a day.
rem  Disconnected numbers leave the Call Mode queue and unreachable ones are dialled last.
rem  No DEALFLOW\twilio.key = skipped. Exit 2 = Twilio refused the key; the run carries on.
rem  After :rebuild so it runs with or without tracerfy.key.
rem  $0 RULE 2026-11-13: Twilio line checks only with DEALFLOW_PAID=1.
if "%DEALFLOW_PAID%"=="1" python -u phone_validate.py >> "%LOG%" 2>&1
python -u refresh_progress.py step 3b-photos
echo [3b/5] Property photos (Zillow listings all tiers + Street View when keyed + satellite aerials -^> docs/img)...
python -u property_photos.py --zillow >> "%LOG%" 2>&1

python -u refresh_progress.py step 3c
echo [3c/5] Property types (BCPA + PBCPAO use codes, cached per folio)...
python -u property_types.py >> "%LOG%" 2>&1

python -u refresh_progress.py step 3d
echo [3d/5] Zillow listing status (LISTED/PENDING/SOLD/RENTAL/OFF-MKT + Zestimate, 7-day cache)...
python -u listing_status.py --limit 120 --lp-limit 80 >> "%LOG%" 2>&1

python -u refresh_progress.py step 3d2
echo [3d2/5] Redfin Estimate (advisory AVM cross-check, 21-day cache, headless browser)...
python -u redfin_value.py --limit 100 >> "%LOG%" 2>&1

python -u refresh_progress.py step 3e
echo [3e/5] Sale-history survival counts (MD docket, 7-day cache - the STALLER signal)...
rem  --limit 150 -> 200 (2026-09-26). sale_history.py now also reads the ~350 Miami-Dade LIS PENDENS
rem  cases (the board's Fresh-filings lane). Until now not one of them had a stay read, so the send
rem  bridge's stay gate could only refuse them all as stay_unverified. Estimated steady demand with the
rem  LP lane added is ~154 reads a night (7-day TTL, near sales on a 20h TTL), so 150 would fall short.
rem  Never-read cases go first (after near sales), so the ~350 unread LP cases are read within two or
rem  three nights, ahead of re-reads of distant auction cases. Free public clerk reads (OCS JSON API):
rem  two small requests and a 0.25s pause per case, no captcha, no spend.
python -u sale_history.py --limit 200 >> "%LOG%" 2>&1

python -u refresh_progress.py step 3f
echo [3f/5] Ownership flip gate (live appraiser owner vs defendant; budget-capped)...
rem  ADDED 2026-08-19: ownership_scan.py was called by NOTHING - not this bat, not refresh.yml -
rem  so the title-flip truth on the board was only as fresh as the last time a human remembered
rem  to run it (it had been stamped 08-14 for five days). A lead whose title already transferred
rem  is a WRONG-PERSON conversation waiting to happen. Free, and --budget bounds it to 3 minutes.
rem  RAISED 2026-08-27: --max 80 capped to "the 80 SOONEST", so the nightly re-scanned the same
rem  80 leads every night and the other 412 in the window were NEVER checked. The consequence was
rem  not cosmetic: the diligence gate HELD 288 leads out of the call queue for "never had a live
rem  ownership check" — leads with real equity and a phone, held by an unrun check rather than a
rem  defect. The scan is free (county appraiser pages) and runs ~2.5s/lead, so cover the window.
python -u ownership_scan.py --days 45 --max 500 --budget 1500 >> "%LOG%" 2>&1

rem  [moved up to [3/5]] llc_officers now runs BEFORE skip-trace so officer phones can be pulled.

rem  [3g/5] PACER stay lookup REMOVED 2026-10-16 (Alejandro: PACER is a by-hand tool for a client's bankruptcy).
rem  pacer_stay.py --case still works by hand. Existing clears expire and active hits keep holding.

python -u refresh_progress.py step 3g2
echo [3g2/5] Federal bankruptcy check - CourtListener, leads stay held without COURTLISTENER_TOKEN...
rem  ADDED 2026-09-27. Primary provider for the stay gate. PACER is by hand only, see above. Parked until an
rem  account exists. No token: exit 0, no network, a counts-only status, and the pipeline alert
rem  fails. Cache and the override file live in DEALFLOW_DIR, not this repo. A failed pull does
rem  not stop the 5:30 refresh; the next echo clears errorlevel.
python -u bk_lookup.py >> "%LOG%" 2>&1

rem  Harvest hard bounces BEFORE the rebuild so dead addresses are excluded at bake time.
rem  This used to be a manual step a human had to remember after every send day; forgetting it
rem  is how the account ran a 24-33% bounce rate for a week (provider tolerance ~2%) — the
rem  bounce ledger only protects the NEXT send if it is refreshed before the queue bakes.
python -u refresh_progress.py step 3h
echo [3h/5] Harvesting hard bounces from the inbox...
python -u bounces.py >> "%LOG%" 2>&1

rem  Verify addresses BEFORE they can enter a queue (Cuban re-judge 2026-08-09: reacting at the
rem  5% banner still eats avoidable reputation damage on every fresh scrape). Free layers only
rem  catch syntax/role/learned-dead-domain -- they cannot settle yahoo.com/aol.com (47%/49% dead
rem  in this ledger), which is most of the 32%-first-contact-bounce problem analyst.py measured
rem  2026-08-23. --api spends the already-loaded zerobounce.key at ~$0.008/address; --limit 150
rem  caps it near $1.20/night (worst case) while clearing the ~3,900-address backlog in a few weeks.
rem  provider_check() degrades to free-tier-only on any key/credit/network failure -- see its
rem  docstring -- so a dead key never breaks this step, it just stops buying anything.
python -u refresh_progress.py step 3i
echo [3i/5] Verifying fresh addresses before they enter the sendable pool...
rem  $0 RULE 2026-11-13: --api (ZeroBounce, paid) only with DEALFLOW_PAID=1; otherwise the free checks.
if "%DEALFLOW_PAID%"=="1" python -u verify_emails.py --api --limit 150 >> "%LOG%" 2>&1
if not "%DEALFLOW_PAID%"=="1" python -u verify_emails.py --limit 150 >> "%LOG%" 2>&1

rem  ENTITY GATE. Re-verify the company against Sunbiz BEFORE the board is built, so a filing
rem  that has just indexed starts printing its " LLC" on this run instead of the next one --
rem  and so a name that stops being ACTIVE stops being claimed. Exit 1 = "not verified",
rem  which is the guard working, NOT a pipeline failure: never gate the build on it.
python -u refresh_progress.py step 3j
echo [3j/5] Verifying the company entity against Sunbiz...
python -u entity_check.py --quiet >> "%LOG%" 2>&1

rem  ---------------------------------------------------------------------------------------------
rem  ENGINE RECONCILIATION, 2026-08-31. These five ran ONLY in .github/workflows/refresh.yml, and
rem  the cloud writes them into a per-engine cache that this machine never sees -- every one of
rem  these files is gitignored. So the laptop has been BAKING STALE COPIES for weeks:
rem      code_liens.json 07-30 (32d) · cash_buyers.json 08-04 (27d) · broward_mortgages.json 08-12
rem      · county_taxes.json 08-14 (17d) · judgment_dates.json 08-19
rem  Measured by running each here today: code_liens finds 22 RECORDED liens and 9 properties the
rem  county is foreclosing; county_taxes finds $607,998 owed across 37 parcels, which
rem  auction_forecast reads as taxDue -- so board equity has been OVERSTATED by that much.
rem  All five are FREE: no captcha token, no Tracerfy call, no provider key.
rem  ORDER MATTERS: every one of these must sit BEFORE the [4/5] rebuild, because the bake reads
rem  their output. cash_buyers is the exception and sits after auction_archive, below.
rem
rem  Two of them are MOVES, not copies -- they were on the one engine that provably cannot run them:
rem    fl_lp/broward_mortgages.py  AcclaimWeb needs native Windows Schannel curl. In CI sweep()
rem                                returns None and sys.exit(2) is swallowed by `set +e`, which is
rem                                why broward_mortgages.json had not changed since 08-12 despite
rem                                running nightly. Here it returns 3,142 rows and exits 0.
rem    county_plaintiffs.py        Broward path pins C:\Windows\System32\curl.exe; the same
rem                                Cloudflare wall refresh.yml documents elsewhere. Prints "BRO ok"
rem                                here, not "landing failed".
python -u refresh_progress.py step 3k
echo [3k/5] Code-enforcement liens (free county ArcGIS)...
python -u code_liens.py >> "%LOG%" 2>&1
rem  C2 (2026-09-26): what each RECORDED code lien prints -- fine, daily rate, start date -- read
rem  off the recorded document by book/page (CFN from records_index.json, anonymous OR image
rem  endpoint, free local OCR). $0: no search, no captcha, no units. Output is an ESTIMATE, never a
rem  payoff, and it never enters equity. Non-fatal: a failure leaves the board as it was.
python -u code_lien_amounts.py --limit 25 >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! code_lien_amounts failed - code-lien estimates not refreshed ^(board unaffected^).>> "%LOG%"
rem  2026-11-16: the owner searches FIND open liens and judgments but the county index publishes no
rem  amount for most of them. lien_amounts reads the recorded document itself in all three counties
rem  ^(Broward AcclaimWeb image, Miami OR image, Palm Beach direct book/page link^) with free local OCR
rem  and prices the row. $0: no search, no captcha, no paid call. Non-fatal.
python -u lien_amounts.py --limit 250 >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! lien_amounts failed - open liens keep "no amount" ^(board unaffected^).>> "%LOG%"
rem  PALM BEACH MORTGAGES PRICED FROM THEIR OWN DOCUMENTS (2026-11-18). Landmark publishes no amounts, so every
rem  Palm Beach chain stayed a ceiling. pb_mortgage_amounts reads each open mortgage's recording stamp (free,
rem  direct book/page link) and prices it only when two printed figures agree (stamp amount, doc stamp tax,
rem  intangible tax, the note). palmbeach_liens --reanalyze then rebuilds the chains from the kept search rows.
rem  No search, no captcha, no spend.
python -u pb_mortgage_amounts.py --limit 150 >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! pb_mortgage_amounts failed - Palm Beach loans keep "no amount" ^(board unaffected^).>> "%LOG%"
python -u palmbeach_liens.py --reanalyze >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! palmbeach_liens --reanalyze failed - Palm Beach chains keep their earlier state.>> "%LOG%"
rem  2026-11-16: the complaint on each lis pendens lead, every page: principal claimed, default date,
rem  and the lienholders the lender had to name. Miami off the court docket, Broward the recorded
rem  notice, Palm Beach whatever the court tab posted to pb_court_inbox. $0. Non-fatal.
python -u complaint_reader.py --limit 15 >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! complaint_reader failed - complaints not read tonight ^(board unaffected^).>> "%LOG%"

python -u refresh_progress.py step 3l
echo [3l/5] Back taxes + sold certificates (feeds equity and the tax chip)...
python -u county_taxes.py >> "%LOG%" 2>&1

python -u refresh_progress.py step 3l2
echo [3l2/5] Deep equity check - Tier 2 shortlist, every lien summed, OFF unless DEALFLOW_DEEP_EQUITY=1...
rem  ADDED 2026-11-05 deep_equity.py. Sale within 30 days + phone + case, up to 25 leads, soonest first.
rem  Name search of Official Records for the owner and co-borrowers, every mortgage, HUD partial claim and
rem  lien summed; a source that is not OK leaves equity blank. Writes only under DEALFLOW_DIR\deep_equity.
rem  Read-only, no paid reads, no sends, no human-check solving. Runs after [3l] so the tax read is fresh.
rem  Off by default until the acceptance case passes on this laptop. Non-fatal: the next echo clears errorlevel.
if "%DEALFLOW_DEEP_EQUITY%"=="1" python -u deep_equity.py --tier 2 --limit 25 >> "%LOG%" 2>&1

python -u refresh_progress.py step 3m
echo [3m/5] Judgment entry dates (FS 55.03 post-judgment interest accrual)...
python -u judgment_interest.py --all >> "%LOG%" 2>&1

python -u refresh_progress.py step 3n
echo [3n/5] Broward plaintiff resolution (needs native Windows curl)...
python -u county_plaintiffs.py --county broward --near >> "%LOG%" 2>&1

python -u refresh_progress.py step 3o
echo [3o/5] Broward private-lender mortgages (AcclaimWeb, needs Schannel curl)...
python -u fl_lp\broward_mortgages.py >> "%LOG%" 2>&1
if exist "%TEMP%\dealflow_broward_retry.flag" (
    echo [3o2/5] Broward lien chains, second try - the early session was blocked>> "%LOG%"
    python -u broward_liens.py --all >> "%LOG%" 2>&1
    del "%TEMP%\dealflow_broward_retry.flag"
)

python -u refresh_progress.py step 3q
echo [3q/5] Sale results from the Miami-Dade docket - held, cancelled, moved, at risk, amended judgments...
rem  sale_results.py reads the free OCS docket for every Miami case with a sale in the last 7 or next
rem  30 days, including cases the scrape already dropped, and writes sale_results.json - gitignored.
rem  The [4/5] rebuild bakes it as row.sr. Display only, gates nothing; capped at 420s. Never a gate:
rem  a clerk outage costs the chips, never the publish.
python -u sale_results.py >> "%LOG%" 2>&1

python -u refresh_progress.py step 3q2
echo [3q2/5] RealForeclose Closed/Canceled status - cancelled, redeemed, dismissed, bankruptcy - all 3 counties, free...
rem  rf_status.py reads the Closed/Canceled list for every upcoming sale date we hold and writes
rem  rf_status.json - gitignored. The [4/5] rebuild bakes it as row.rf; Call Mode drops redeemed, dismissed
rem  and bankruptcy-cancelled sales. Add-only, never fatal: a failed read costs the stamps, never the publish.
python -u rf_status.py >> "%LOG%" 2>&1

python -u refresh_progress.py step 3p
echo [3p/5] Live dockets (Miami-Dade OCS JSON API) - the FILINGS, shown inline on the board...
rem  A "click Docket, land on the docket" LINK is impossible: MD retired /ocs/Search.aspx and their
rem  SPA refuses to render a case from a URL (the case-number token mints but resolves empty);
rem  Broward/PB publish no case deep-link at all. The OCS JSON API answers plain requests though, so
rem  pull the docket and BAKE it (row.dk) instead of pointing at a search box. Incremental + capped:
rem  --stale 21 re-pulls anything older than three weeks so an active case's new filings show up.
rem  MUST run before the [4/5] rebuild, which reads dockets.json. Never a gate: a clerk outage costs
rem  the inline docket, never the publish.
python -u gen_dockets.py --limit 120 --stale 21 >> "%LOG%" 2>&1

rem  [3w] Whitepages WEB lookup (2026-11-02, Alejandro: "go on and automate it now"). OFF unless
rem  WP_WEB_NIGHTLY=1. Owner phones/emails for new leads from his logged-in whitepages.com
rem  session (wp_web.py, laptop only), cached in whitepages_lookup.json BEFORE the [4/5] rebuild
rem  so tonight's board bakes them. TERMS/BAN RISK: whitepages.com forbids automated access and
rem  commercial use; Alejandro accepted that in writing on 2026-10-22 (see the wp_web.py docstring).
rem  Cap: WP_WEB_NIGHTLY_MAX leads (default 15, hard max 25, read from wp_web.py --nightly-cap);
rem  WP_WEB_MAX_RUNTIME_S (default 900) bounds the run. A login wall, bot check or 403/429 stops
rem  the run and starts a 24 h cooldown (wp_web_status.json in DEALFLOW_DIR; pipeline_alerts
rem  wp-web warns). This step only writes whitepages_lookup.json: it stages and pushes nothing,
rem  and the gates before the final push (healthcheck, publish_guard) run unchanged below.
rem  Fail-soft: a nonzero exit logs one line and the refresh carries on.
python -u refresh_progress.py step 3w
echo [3w/5] Whitepages web lookup - off unless WP_WEB_NIGHTLY=1...
set "WP_WEB_NIGHTLY_N="
if "%WP_WEB_NIGHTLY%"=="1" for /f "delims=" %%N in ('python wp_web.py --nightly-cap 2^>nul') do set "WP_WEB_NIGHTLY_N=%%N"
if "%WP_WEB_NIGHTLY%"=="1" if not defined WP_WEB_NIGHTLY_N set "WP_WEB_NIGHTLY_N=15"
if "%WP_WEB_NIGHTLY%"=="1" set "WP_WEB_MAX_LEADS=%WP_WEB_NIGHTLY_N%"
if "%WP_WEB_NIGHTLY%"=="1" python -u wp_web.py --pick-callable %WP_WEB_NIGHTLY_N% >> "%LOG%" 2>&1
if "%WP_WEB_NIGHTLY%"=="1" if errorlevel 1 echo     WARN: Whitepages web lookup exited nonzero - refresh continues. See leads-run.log.>> "%LOG%"

rem  2026-11-15: leads with a parcel number and no property value (the last build lists them in
rem  value_missing.json). Free county lookup, no login, no captcha. A verified lien chain cannot
rem  show as verified equity without a value. Never fatal.
python -u pa_values.py --missing >> "%LOG%" 2>&1
if errorlevel 1 echo     WARN: missing-value lookup exited nonzero - refresh continues.>> "%LOG%"

python -u refresh_progress.py step 4c-balloon
echo [4c/5] Hard-money balloon book (sweep -^> enrich -^> price -^> publish)...
rem  MOVED BEFORE [4/5] (2026-11-29): the rebuild bakes the balloon lane from hardmoney_enrich / hardmoney_values
rem  output, so running them after it shipped last night's figures every night. Each step now reports its own
rem  failure (only hardmoney_balloon was checked). Never fatal: an additive page must not cost the board.
python -u fl_lp/broward_mortgages.py --months 2 >> "%LOG%" 2>&1
if errorlevel 1 echo     note: balloon sweep ^(broward_mortgages^) failed - continuing.>> "%LOG%"
python -u hardmoney_enrich.py --limit 120 >> "%LOG%" 2>&1
if errorlevel 1 echo     note: balloon enrich failed - continuing.>> "%LOG%"
python -u hardmoney_values.py >> "%LOG%" 2>&1
if errorlevel 1 echo     note: balloon values failed - continuing.>> "%LOG%"
python -u hardmoney_balloon.py --months 30 >> "%LOG%" 2>&1
if errorlevel 1 echo     note: balloon book step failed - board publish continues.>> "%LOG%"

python -u refresh_progress.py step 4
echo [4/5] Rebuilding the site (cases + phones + photos baked in)...
python -c "import json, foreclosure_leads as F; F.make_tracker(json.load(open('leads_final.json',encoding='utf-8')))" >> "%LOG%" 2>&1
rem  2026-11-15: this exit code was never read. A crashed rebuild left the early-morning board up
rem  and the log said "site already current". A failed rebuild now ends the run as exit 8.
if errorlevel 1 (
  echo     ^!^! REBUILD FAILED - nothing new was built or published. Live site left as it was.>> "%LOG%"
  set "RUNEXIT=8"
  goto :end
)

python -u refresh_progress.py step 4b
echo [4b/5] Refreshing the Deals-on-the-Clock auction forecast (reads the freshly-built board)...
python -u auction_forecast.py >> "%LOG%" 2>&1

python -u refresh_progress.py step 4c
echo [4c/5] Archiving today's auction calendar (churn + cash-buyer history)...
rem  ADDED 2026-08-15. This step lives in refresh.yml but was never in this bat, and the cloud
rem  workflow stopped publishing on 07-27 - so auction_archive.json holds 722 records ALL stamped
rem  2026-08-04. It ran exactly once, ever. The consequence is that NOTHING in this repo tracks the
rem  same case across two points in time, so reschedule rate, drop-off rate and "is the board
rem  actually churning" were unanswerable - which is precisely the question that started this
rem  restructure. Each nightly append makes churn measurable from here on.
python -u auction_archive.py >> "%LOG%" 2>&1

rem  CASH BUYERS — who is actually winning these auctions. Cloud-only until 2026-08-31, and its
rem  output is gitignored, so this machine has been reading an 08-04 file.
rem  HARD DEPENDENCY: auction_archive.py immediately above. Without it cash_buyers falls back to
rem  _load_board(), which reads the Desktop plaintext twin and raises an uncaught FileNotFoundError
rem  on any machine that does not have one. That is exactly why it sits HERE and not with the
rem  other four moved enrichers above the rebuild.
python -u refresh_progress.py step 4c2
echo [4c2/5] Cash buyers (who keeps winning the auctions)...
python -u cash_buyers.py --days 120 >> "%LOG%" 2>&1

python -u refresh_progress.py step 4d
echo [4d/5] Morning worker standup (today's meeting agenda + workable lanes)...
rem  ADDED 2026-08-27: morning_planner.py was called by NOTHING — not this bat, not refresh.yml,
rem  not a scheduled task. analyst.py imports it as a LIBRARY, which is why a grep looked like it
rem  ran. So the morning standup only existed when a human remembered to type the command, and
rem  the one surface built to answer "what do I do today" was the one surface that never appeared
rem  on its own. Same defect class as ownership_scan (called by nothing until 08-19). It reads the
rem  freshly-rebuilt leads above and writes the agenda to the Desktop, so it must run AFTER [4/5].
rem  DEALFLOW_SCHEDULED: the planner must not pop a browser from Task Scheduler (2026-09-25).
set DEALFLOW_SCHEDULED=1
python -u morning_planner.py >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! morning worker failed - see leads-run.log ^(board unaffected^).>> "%LOG%"

python -u refresh_progress.py step 4d-crm
echo [4d/5] Team CRM (Desktop CSV always; Google Sheets when sheets_crm_webhook.url exists)...
rem  Reads the Desktop twin's RAW payload, so it MUST run after the [4/5] rebuild above.
python -u sheets_crm.py >> "%LOG%" 2>&1

python -u refresh_progress.py step 4d2
echo [4d2/5] Deal desk — every open YES ranked by how long it has gone stale + how close the sale is...
rem  The 2026-09-16 audit: the business loses deals AFTER the yes, not at the pitch (5 appointments
rem  booked and abandoned, a retainer never chased, an offer that sat until the sale passed). This
rem  surfaces every advanced-stage lead with its ONE next action and days idle -> DEALFLOW\DEAL-DESK-<date>.md.
python -u deal_desk.py >> "%LOG%" 2>&1

python -u refresh_progress.py step 4e
echo [4e/5] Contact trust — do the traced phones/emails belong to the OWNER?
rem  WHY THIS RUNS EVERY NIGHT (2026-08-23). Twice in one week a stranger was one dial away from
rem  being told his home was in foreclosure. 1400 Saint Charles Pl "#107" does not exist on the
rem  county roll (that building is lettered L1-L8; the real unit is #L7), so the address-keyed
rem  trace returned JOHN CARDENAS of #201 onto a card owned by the ESTATE OF BARBARA COONEY. And
rem  1343 Ponce De Leon carried wamlong@gmail.com, an address that has never existed. Skip-trace
rem  data drifts every night, so this is a nightly check, not a one-time cleanup.
rem
rem  Reads the twin (merged owner + phones) so it MUST follow the [4/5] rebuild, same as sheets_crm.
rem  It stamps contact_trust into skiptrace_results.json, which the NEXT build reads — so a lead
rem  flagged tonight shows its warning on tomorrow's board. That one-day lag is deliberate: the
rem  alternative is re-running the whole build, and nothing here is urgent enough to pay for that.
rem
rem  NON-FATAL BY DESIGN. This is an advisory flag. It must never be the reason a publish does not
rem  happen — the board being live matters more than the annotation being current, and `|| true`
rem  semantics here mirror the auction/CRM steps above.
python -u contact_trust.py --write >> "%LOG%" 2>&1
if errorlevel 1 echo    (contact_trust exited non-zero - advisory only, continuing) >> "%LOG%" 2>&1

:publish
rem  GATE BEFORE PUBLISH (2026-08-19). healthcheck used to run only at :end - AFTER the push - so a
rem  FAIL could never stop a bad board from going live from this machine; and publish_guard (the
rem  corrupt-page + enrichment-regression check that stopped the conflict-marker outage in CI) was
rem  never in this bat at all. Same gates as the cloud workflow now: either one failing skips the
rem  push, the board stays on its last good build, and the run still writes its report.
rem  [4c/5] HARD-MONEY BALLOON BOOK (Jesse's refi play). Moved off GitHub Actions 2026-09-17.
rem  It ran in the cloud only because the cloud used to publish; now that this repo is private and
rem  the site is a separate public repo, keeping it there would mean metered Actions minutes AND a
rem  book built from broward_mortgages.json as last COMMITTED (2026-09-06) while this machine
rem  refreshed the real file nightly and never pushed it. Here it reads today's sweep.
rem  Never fatal: this is an additive page and must not cost the board.

python -u refresh_progress.py step gate
echo [gate] healthcheck + publish guard before anything goes live...
rem  ATTRIBUTION CORRECTED 2026-09-18. Commit 7b4d61b escaped the parens on the two GATE echoes
rem  below and its message blamed e310696. That is WRONG: e310696^ already carries them inside
rem  this same multi-line block. git blame puts them at 244121c7 (08-20 10:01) -- the very commit
rem  this TIERED GATE note announces. Corroborated by history: the final [5/5] stage last landed
rem  a commit on 08-18 (b809314, 42 of them before that) and not once in the 31 days after, while
rem  the [1b/5] early publish kept going. So this broke the final publish for a month, and
rem  docs/hm-balloon-q7v3n8 -- staged ONLY here -- went unpublished that whole time.
rem  TIERED GATE (2026-08-20). healthcheck exit 2 = COMPLIANCE/systemic fail (lost §362 stay flags,
rem  or >=2 upstream sources down) -> HARD block. exit 1 = coverage-floor fail only (value/lien %) ->
rem  ADVISORY: a fresh-filing-heavy day dips below the value floor because new MD leads have no folio
rem  to price, and blocking a build publish_guard already proved is RICHER than live just leaves the
rem  board stale. `if errorlevel 2` matches exit>=2, so it must be tested BEFORE `if errorlevel 1`.
python -u healthcheck.py >> "%LOG%" 2>&1
if errorlevel 2 (
  echo     ^!^! GATE: healthcheck COMPLIANCE fail ^(^&sect;362 stays / sources down^) - publish SKIPPED.>> "%LOG%"
  echo     ^!^! GATE: healthcheck COMPLIANCE fail - publish SKIPPED. See leads-run.log.
  rem  CARRY IT TO THE EXIT CODE, 2026-09-21. This branch skipped the publish and then fell into
  rem  :end with RUNEXIT still 0. It survived only because the tail healthcheck runs a SECOND time
  rem  and sets 2 - so a source that came back up during the three-hour enrichment produced rc=0 on
  rem  a morning that published nothing. Set it here, where the decision is made.
  set "RUNEXIT=2"
  goto :end
)
if errorlevel 1 (
  echo     ^!^! GATE: healthcheck coverage below floor - ADVISORY, publish_guard decides.>> "%LOG%"
)
python -u publish_guard.py >> "%LOG%" 2>&1
if errorlevel 1 (
  echo     ^!^! GATE: publish_guard BLOCKED the build ^(regression or corruption^) - publish SKIPPED.>> "%LOG%"
  echo     ^!^! GATE: publish_guard BLOCKED the build - publish SKIPPED. See leads-run.log.
  rem  THE WORST rc=0 LEFT IN THIS FILE, 2026-09-21. publish_guard refuses a board materially
  rem  poorer than the live one - a content regression, which is precisely the fault healthcheck
  rem  does NOT grade. So this branch skipped the publish, fell into :end, the tail healthcheck
  rem  printed "health OK", and the task recorded rc=0. A blocked morning was byte-identical to a
  rem  clean one in Task Scheduler and in DEALFLOW-STATUS.txt, which is the exact signal-is-noise
  rem  pattern the RUNEXIT block at the top of this file was written to end.
  set "RUNEXIT=6"
  goto :end
)
python -u refresh_progress.py step 5
echo [5/5] Publishing to the live site...
git add docs/index.html docs/call docs/hm-balloon-q7v3n8 >> "%LOG%" 2>&1
git commit -m "refresh: auto lead + phone update" >> "%LOG%" 2>&1
if errorlevel 1 (
  echo     nothing changed - site already current.>> "%LOG%"
  echo     Already current - nothing to push.
  goto :end
)
rem  PULL BEFORE PUSH. Without this the push is rejected non-fast-forward the moment GitHub
rem  Actions pushes anything (it publishes the balloon book on its own schedule), and the
rem  "retry" below is the SAME push 6s later, which fails identically. Measured 2026-08-16:
rem  4 commits stacked and the LIVE SITE SAT FROZEN AT 08-14 for two days while every local
rem  run still reported success. -X theirs mirrors .github/workflows/refresh.yml exactly.
rem  safe_pull.py: caches aside so the autostash pop cannot conflict on them; exit 3 = it aborted a
rem  half-done rebase itself (before putting the caches back), same verdict as the check below.
python -u safe_pull.py --rebase --autostash -X theirs >> "%LOG%" 2>&1
if errorlevel 3 (
  echo     ^!^! REBASE LEFT HALF-DONE - safe_pull aborted it so tomorrow's fast-forward pull still works.>> "%LOG%"
  if "%RUNEXIT%"=="0" set "RUNEXIT=5"
)
if exist .git\rebase-merge (
  echo     ^!^! REBASE LEFT HALF-DONE - aborting it so tomorrow's fast-forward pull still works.>> "%LOG%"
  git rebase --abort >> "%LOG%" 2>&1
  if "%RUNEXIT%"=="0" set "RUNEXIT=5"
)
git push origin main >> "%LOG%" 2>&1
if errorlevel 1 (
  "%SystemRoot%\System32\timeout.exe" /t 6 /nobreak >nul
  git push origin main >> "%LOG%" 2>&1
)
rem  THE LIVE SITE IS A SEPARATE PUBLIC REPO (2026-09-17). This repo is private now, so the
rem  lead data and history are no longer world-readable; docs/ still commits here (it is
rem  publish_guard's baseline) and publish_site.py mirrors the pages Pages actually serves.
rem  It runs BEFORE the verify: a failed push to THIS repo must not stop the public site getting
rem  a board that already cleared both gates.
python -u publish_site.py >> "%LOG%" 2>&1
rem  READ ITS EXIT CODE (2026-09-18). See the note at the early publish above: this call discarded
rem  it, publish_site.py exits 1 when it cannot find the site clone, and that is exactly what
rem  happened on every run between the 09-17 repo split and 09-18 - silently, because nothing here
rem  looked. RUNEXIT 5 means the board is good and committed but the LIVE SITE is still the old one,
rem  which is a different morning from a clean run and the task's exit code should say so. An
rem  earlier fault keeps priority, same rule as the health codes below.
if errorlevel 1 (
  echo     ^!^! MIRROR DID NOT PUBLISH - board committed here, LIVE SITE UNCHANGED.>> "%LOG%"
  echo     ^!^! The live board is the dealflow-board repo, not this one. See publish_site above.>> "%LOG%"
  echo     ^!^! MIRROR DID NOT PUBLISH - the live site is unchanged. See the run log.
  if "%RUNEXIT%"=="0" set "RUNEXIT=5"
)
rem  "Pushed - live site updates in ~1-2 min" used to print unconditionally: the retry's exit code
rem  was discarded, so a run whose push never landed ended by announcing a successful publish. That
rem  is how the 2026-08-16 and 2026-09-14 blackouts both stayed invisible for days. Ask the remote.
rem  publish_verify.bat prints the honest line itself, so the two unconditional echoes are gone.
call publish_verify.bat "%LOG%" "-" "nightly board + phones"

rem  STANDING BUY-BOXES. Jose asked for "Miami Gardens, 4+ bed / 2+ bath, for my son" and that got
rem  answered ONCE, by hand, as a dated HTML sheet. Two more matching cases were filed inside the
rem  next week and were on nobody's radar, because a hand-built sheet is a photograph, not a filter.
rem  This re-evaluates the criteria every night against the whole board, so a new 4-bedroom in
rem  Miami Gardens surfaces by itself. Edit BOXES in buybox.py to add a box; nothing else changes.
rem
rem  That last sentence was FALSE until 2026-08-31: this line named `--box mg4` explicitly, so a
rem  second box was defined-but-never-scanned, and it failed silently because a box that matches
rem  nothing looks exactly like a box that never ran. No argument now = every box in BOXES, each
rem  written to its own buybox_<key>.json for the morning digest.
python -u refresh_progress.py step buybox
echo [buybox] Re-scanning standing acquisition criteria...
python -u buybox.py >> "%LOG%" 2>&1

rem  ---------------------------------------------------------------------------------------------
rem  LOCAL ANALYSIS LANE (wired 2026-08-31). Every script below is read-only against files already
rem  produced above: no network call, no captcha token, no provider spend, nothing sent to a human.
rem  They existed and ran only when somebody remembered to type them, which for eleven days meant
rem  never -- this whole tail was being killed by the scheduler's idle setting (see :end).
rem  NONE OF THESE IS A GATE. They sit AFTER the publish on purpose: an analysis script must never
rem  be able to stop the board from shipping.
rem
rem  jose_buybox.py is the deal-math ladder (70% entry / 85% DSCR), and it is where tax deeds
rem  belong now that the homeowner ladder no longer ranks them -- it already lanes TD rows as
rem  "competitive-auction, room = pre-auction negotiation window", which is the honest framing.
python -u refresh_progress.py step jose
echo [jose]   Ranking the acquisition lane - 70pct entry / 85pct DSCR...
python -u jose_buybox.py >> "%LOG%" 2>&1

rem  Jesse's 3-5 minute deep-dive worklist -- which leads must be checked BEFORE anyone is called.
python -u refresh_progress.py step dilig
echo [dilig]  Building the deep-dive worklist...
python -u diligence_list.py >> "%LOG%" 2>&1

rem  The investor / hard-money refi lane (private-lender foreclosures with a reset sale date).
python -u refresh_progress.py step refi
echo [refi]   Refreshing the investor-refi lane...
python -u investor_lane.py >> "%LOG%" 2>&1

rem  Recovers phone numbers the morning worker retired by accident. Local JSON only; it never
rem  deletes a mark, it restores one, and it prints the rebuild command rather than rebuilding.
python -u refresh_progress.py step phones
echo [phones] Auditing numbers retired by mistake...
rem  --date IS LOAD-BEARING, do not drop it. Unpinned, this clears `badph` on EVERY case in
rem  worker_notes.json on every run, so a number Alejandro or Carlos marks bad today is silently
rem  un-marked by tomorrow's 05:30 refresh, forever — the operator's own control, reverted nightly
rem  by a script whose docstring only ever justified the one-off 2026-08-13 burst. Pinned to that
rem  date, it repairs exactly what it was written to repair and touches nothing since.
python -u badnum_audit.py --date 2026-08-13 >> "%LOG%" 2>&1

rem  ADVISORY, NOT A GATE, and the distinction is deliberate. verify_status_coverage.py exits 1
rem  when a lead carries an address and folio but was never classified, and there are real
rem  offenders on the board today (Palm Beach rows). Wiring it as a pre-publish gate -- which is
rem  where it was proposed -- would have blocked every publish starting tonight. It logs instead,
rem  so the count is visible every morning and can be driven to zero before it is ever promoted
rem  to a gate. It is the "populated field, wrong meaning" detector, which is precisely the bug
rem  class that let a tax-deed opening bid rank as owner equity for weeks.
python -u refresh_progress.py step verify
echo [verify] Checking status coverage (advisory)...
python -u verify_status_coverage.py >> "%LOG%" 2>&1

:end
rem  ROOT CAUSE FOUND 2026-08-31, and it was never a time limit. The task carried
rem  IdleSettings.StopOnIdleEnd = True with RestartOnIdle = False, which tells Task Scheduler to
rem  TERMINATE the task the moment the machine stops being idle — i.e. the moment Alejandro sits
rem  down at it. Hence exit code 255 (terminated), at a time of day that tracked when he woke up
rem  rather than any elapsed duration. The date correlation is exact: done markers land every day
rem  through 08/20 and then stop for ELEVEN CONSECUTIVE DAYS — he was fired 08/19, so before that
rem  he was out driving in the mornings and the box stayed idle to completion. Raising
rem  ExecutionTimeLimit to PT6H never helped because the run was never hitting it (it dies ~2h30m
rem  into a 6h budget). StopOnIdleEnd is now False on this task and on every other DEALFLOW task,
rem  all of which carried the same setting and survived only by being short.
rem
rem  REPORT FIRST, HEALTH SECOND (2026-08-27). Measured on this log: the refresh has STARTED on
rem  time every single morning (5:30:02, seven days straight) and had not written a `done` marker
rem  since 08/20 — it reaches the healthcheck ~1h50m in, then the process ended before the two
rem  steps below it ever ran. Keep this ordering anyway: it is the belt to the idle fix's braces. Consequence: DEALFLOW-STATUS.txt on the Desktop, the ONLY unattended
rem  signal that the night worked, sat frozen at 08-20 for a week while the board published fine
rem  every day. run_report.py itself is healthy (runs clean by hand in seconds), so it was never
rem  the failure — it was just last in line behind the slowest step.
rem  The real work (scrape -> enrich -> build -> publish) is all ABOVE this label and completes,
rem  so moving the report ahead of the healthcheck costs nothing and guarantees the morning signal
rem  survives a truncated tail. The `health:` line it prints comes from the PREVIOUS run's
rem  health.json — one run stale, which is worth far more than no report at all.
python -u refresh_progress.py step report
echo [report] Writing run status to Desktop + notification...
python -u run_report.py >> "%LOG%" 2>&1

rem  LEDGER + TWIN SYNC (wired 2026-09-06, desktop session's request). Unions optouts.json and
rem  mail_sent.json through the private ledgers repo and carries the freshly-built board TWIN to the
rem  command center. Without it the desktop's twin only refreshed when someone ran this by hand --
rem  it sat on the 09-05 build while the chain rebuilt the board every morning, and the desk cannot
rem  pull a twin the laptop never pushed.
rem
rem  PLACED BELOW :end ON PURPOSE, and that is the whole point of the placement: line 354 does
rem  `goto :end` whenever the publish finds nothing changed, so anything in the analysis lane above
rem  is SKIPPED on a quiet night. The ledgers do not track the board -- the nightly replies scan
rem  writes opt-outs on nights the site never changes -- so a sync that only runs on publish nights
rem  would silently let the desktop's do-not-contact list drift, which is the exact 14-day-stale
rem  gate this whole ledger channel was built to end.
rem
rem  NOT A GATE. It runs after the publish and after the morning signal; a failure costs one night
rem  of desktop freshness and can never stop the board shipping or delay run_report.
python -u refresh_progress.py step ledger
echo [ledger] Syncing opt-out + mail ledgers and the board twin...
python -u ledger_sync.py >> "%LOG%" 2>&1
if errorlevel 1 echo     ^!^! ledger_sync failed - desktop twin/ledgers stay stale until next run.>> "%LOG%"

rem  DIGEST SITS HERE FOR THE SAME REASON run_report.py DOES — see the :end note above. It is a
rem  MORNING SIGNAL, so putting it last would put it exactly where the 2h scheduler kill lands and
rem  it would be missing on precisely the mornings something went wrong. Everything it reads
rem  (board, buy-boxes, ledgers, skiptrace) is produced above this line.
rem  It answers a different question from its neighbours and does not replace any of them:
rem    run_report.py      did THIS RUN finish
rem    morning_planner.py what do I knock today
rem    healthcheck.py     is the infrastructure sane
rem    morning_digest.py  what CHANGED since yesterday, across every subsystem
rem  Never raises and always exits 0 by construction, so it cannot mask the health gate below.
python -u refresh_progress.py step digest
echo [digest] Building the morning digest...
python -u morning_digest.py >> "%LOG%" 2>&1

rem  ENGINE DRIFT WATCHDOG (2026-09-03). Sits next to the digest for the same reason -- morning
rem  signal, must survive a truncated tail from the 2h scheduler kill. Read-only; ALARMS but does
rem  NOT block a publish (publish_guard handles the content-collapse case; this one names WHICH
rem  engine and WHICH file went silent, which publish_guard cannot).
rem  Exit 0 clean, 2 drift, 3 cannot-evaluate. Fail-loud rule: a case it cannot judge alarms
rem  rather than passing quietly. The `if errorlevel 2` branch reports both drift and cannot-eval
rem  because both should get eyes on the log.
python -u refresh_progress.py step drift
echo [drift]  Watching for two-engine drift...
python -u engine_drift.py >> "%LOG%" 2>&1
if errorlevel 2 (
  echo     ^!^! DRIFT: engine_drift found inconsistency ^(or cannot evaluate^) - see leads-run.log.
) else (
  echo     drift check OK.
)

echo ==================== done %date% %time% ====================>> "%LOG%"

python -u refresh_progress.py step health
echo [health] Checking shipped data + upstream sources...
python -u healthcheck.py >> "%LOG%" 2>&1
rem  errorlevel 2 is the compliance block, 1 the advisory - test 2 first, because batch's
rem  `if errorlevel N` means ">= N". A scrape or network failure already set RUNEXIT and keeps
rem  priority: it is the earlier and more specific fault, and overwriting it with a health code
rem  would hide which end of the run actually broke.
if errorlevel 2 (
  echo     ^!^! HEALTH: COMPLIANCE FAIL - see leads-run.log.
  if "%RUNEXIT%"=="0" set "RUNEXIT=2"
) else if errorlevel 1 (
  echo     ^!^! HEALTH: a source is DOWN or the data looks wrong - see leads-run.log.
  if "%RUNEXIT%"=="0" set "RUNEXIT=4"
) else (
  echo     health OK.
)
rem  (report + done marker moved ABOVE the healthcheck — see the note at :end)
echo     health check complete - see leads-run.log.
rem  ...and the verdict to the dead-man's switch, once RUNEXIT is final. No-op when unconfigured.
if "%RUNEXIT%"=="0" if "%LPDEG%"=="1" set "RUNEXIT=7"
python -u hc_ping.py exit %RUNEXIT% >> "%LOG%" 2>&1

rem  EXIT WITH THE VERDICT. Task Scheduler's "Last Run Result" is the only unattended signal that
rem  survives when nobody opens the log, and until 2026-09-18 it was 0 on every outcome. It is now
rem  the answer to "did the night work", which is what anyone reading it already assumed it was.
rem  Do NOT read this the other way round either: a 0 here means this file finished its work, not
rem  that the data is fresh - 09-17 exited 0 precisely because the run aborted before the
rem  healthcheck ever ran. That is the hole this closes.
rem  ALWAYS WRITE THE ENDED LINE (2026-09-25). It used to be written only for a non-zero rc, so a
rem  clean night and a killed one both ended without it and the log could not tell them apart.
echo ==== REFRESH ENDED rc=%RUNEXIT% %date% %time% ====>> "%LOG%"
rem  LIVE PROGRESS: close the last step and keep this run's step times, which are what the
rem  next run's "about N left" is estimated from. Prints, never fails: see refresh_progress.py.
python -u refresh_progress.py done %RUNEXIT%
if exist refresh-running.flag del refresh-running.flag
rem  PIPELINE ALERTS. Counts only, one file, its own commit. Fail-soft: this script exits 0
rem  even when the push does not land, and the exit below is still RUNEXIT. It does not publish
rem  the board, so it is not behind healthcheck or publish_guard — those gates would swallow the
rem  healthcheck-fail alert, which is one of the things this push exists to carry.
rem  AFTER the flag delete. Publishing while refresh-running.flag still exists returns
rem  refresh-running and never pushes, so this night's healthcheck-fail alert would wait
rem  for the phones publish. The line below must not change RUNEXIT.
python -u pipeline_alerts.py publish >> "%LOG%" 2>&1
endlocal & exit /b %RUNEXIT%

rem  BELOW THE FINAL EXIT ON PURPOSE. A subroutine placed in the body is not inert: control
rem  falls into its label, runs it, and `goto :eof` ends the script - which would have skipped
rem  :end, the healthcheck and the verdict exit code entirely. Only `call` reaches it here.
:lpcode
set "LPEXIT=%errorlevel%"
goto :eof
