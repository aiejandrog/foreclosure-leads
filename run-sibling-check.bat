@echo off
rem =====================================================================
rem  DealFlow Sibling Check - daily 03:45, ahead of the 04:30 refresh.
rem  sibling_cases.py re-reads the clerk for other open cases on the same owner (a "CLAIMED" sibling
rem  means the deal is already taken). --stale-days 14: every new lead plus any entry older than two
rem  weeks, oldest first, capped at 60 a night (cached owner tokens only: no captcha, no spend).
rem  Its own task, not a refresh step: refresh-dealflow.bat cannot be edited while a run is live.
rem  Never stops anything: a failure here only leaves yesterday's verdicts in place.
rem =====================================================================
cd /d "%~dp0"
echo ==== SIBLING CHECK %date% %time% ====>> sibling-run.log
python -u sibling_cases.py --stale-days 14 --limit 60 >> sibling-run.log 2>&1
echo ==== SIBLING CHECK ENDED rc=%errorlevel% %date% %time% ====>> sibling-run.log
exit /b 0
