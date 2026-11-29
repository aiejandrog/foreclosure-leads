@echo off
rem =====================================================================
rem  DealFlow Complaint Reader - daily 19:30 (after the refresh day), free.
rem  Reads the foreclosure COMPLAINT off the Miami-Dade court docket for lis pendens leads, chain-empty
rem  leads first (complaint_reader.py chain-first ordering). The complaint names the foreclosed mortgage's
rem  book/page and every junior lienholder the lender sued; complaint_gap.py then stops any chain that
rem  is missing one from standing as a fact. Plain requests, no login, no captcha: $0.
rem  Skips itself while a refresh owns the repo (both write complaints.json). Never stops anything.
rem =====================================================================
cd /d "%~dp0"
echo ==== COMPLAINTS %date% %time% ====>> complaints-run.log
python -u -c "import sys,pipeline_alerts as P; w=P.git_blocked('.'); print('skip: '+w if w else 'free'); sys.exit(3 if w else 0)" >> complaints-run.log 2>&1
if errorlevel 3 goto :done
python -u complaint_reader.py --county miami --limit 300 --max-minutes 240 >> complaints-run.log 2>&1
:done
echo ==== COMPLAINTS ENDED rc=%errorlevel% %date% %time% ====>> complaints-run.log
exit /b 0
