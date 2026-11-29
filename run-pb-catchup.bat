@echo off
rem =====================================================================
rem  DealFlow Palm Beach LP catch-up - every 2 hours, 06:00-22:00.
rem  pb_lp_catchup.py re-runs ONLY the Palm Beach lis pendens sweep when the nightly one failed
rem  (2026-11-29: the clerk had the records site offline during the refresh's one-minute try).
rem  No-op unless lp_sweep_status.json shows PALM BEACH failed, a refresh is not running, and the
rem  portal is back up. Then: sweep (merge-only) -> resolve -> lp_leads -> quick_publish.
rem  Never stops anything: a failure here only leaves yesterday's Palm Beach rows in place.
rem =====================================================================
cd /d "%~dp0"
echo ==== PB CATCHUP %date% %time% ====>> pb-catchup.log
python -u pb_lp_catchup.py >> pb-catchup.log 2>&1
echo ==== PB CATCHUP ENDED rc=%errorlevel% %date% %time% ====>> pb-catchup.log
exit /b 0
