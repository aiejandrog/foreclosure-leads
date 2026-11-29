"""pb_lp_catchup.py - re-run the Palm Beach lis pendens sweep the same day when the nightly one missed.

WHY (2026-11-29). The nightly chain tries the Palm Beach recorder (Landmark) for about a minute, then
gives up and keeps yesterday's rows. On 11-29 the clerk's IT had the records site offline (HTTP 503 on
every path) during that minute, so Palm Beach got no new filings for the day while Miami-Dade and
Broward did. The outage is theirs and usually lasts hours, not days - so the fix is a cheap retry
later the same day, not a longer wait inside the refresh.

WHAT IT DOES, in order, and stops at the first "no":
  1. nothing to do unless lp_sweep_status.json says PALM BEACH failed (or never ran) on its last sweep
  2. never while a refresh owns the repo (pipeline_alerts.git_blocked - the rule quick_publish uses)
  3. never while the portal still answers its maintenance page (palmbeach_liens.portal_state)
  4. lis_pendens.py --county palm-beach   (merge-only: existing rows win, other counties untouched;
                                           ~1 reCAPTCHA solve through the paid-reads cap)
  5. fl_lp/palmbeach_resolve.py + lp_leads.py   (owner/address on the new rows, the LP lane file)
  6. quick_publish.py --no-pull           (standing order 11-26: board + Call Mode live right away)

Exit 0 on every "nothing to do" / "still offline" path: a scheduled no-op is not a failure.
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
STATUS = os.path.join(HERE, 'lp_sweep_status.json')


def say(msg):
    print('[pb-catchup] ' + msg, flush=True)


def pb_needs_sweep(path=STATUS):
    """True when the last sweep record shows Palm Beach failed, or has no Palm Beach entry at all."""
    try:
        d = json.load(open(path, encoding='utf-8'))
    except Exception:
        return True
    st = (d.get('counties') or {}).get('PALM BEACH')
    return st in (None, 'failed')


def run(args):
    say('run: ' + ' '.join(args))
    return subprocess.call([sys.executable, '-u'] + args, cwd=HERE)


def main():
    if not pb_needs_sweep():
        say('last Palm Beach sweep did not fail - nothing to do.')
        return 0
    try:
        import pipeline_alerts
        why = pipeline_alerts.git_blocked(HERE)
    except Exception as e:  # noqa: BLE001 - cannot prove the repo is free, so wait
        why = 'could not read the refresh flag (%s)' % e
    if why:
        say('a refresh owns the repo (%s) - next slot.' % why)
        return 0
    import palmbeach_liens as P
    st, code = P.portal_state()
    if st != 'up':
        say('records site still %s (HTTP %s) - next slot.' % (st, code))
        return 0
    rc = run(['lis_pendens.py', '--days', '30', '--county', 'palm-beach'])
    if rc not in (0, 4):
        say('sweep exited %s - nothing merged; next slot retries.' % rc)
        return 0
    if pb_needs_sweep():
        say('sweep ran but Palm Beach still failed - next slot retries.')
        return 0
    run([os.path.join('fl_lp', 'palmbeach_resolve.py')])
    run(['lp_leads.py'])
    rc = run(['quick_publish.py', '--no-pull'])
    say('done; publish rc=%s' % rc)
    return 0


if __name__ == '__main__':
    sys.exit(main())
