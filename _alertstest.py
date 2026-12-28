"""pipeline_alerts.py — each alert's trigger and its clear, fixtures only.

No network, no Tracerfy call, no 2Captcha call, no git push. Ledger rows use reserved
example domains and the assertions check that none of those addresses reach the public text.
"""
import datetime as dt
import json
import os
import shutil
import struct
import subprocess
import tempfile
import time
from zoneinfo import ZoneInfo

import pipeline_alerts as PA
import send_server as S

# Same clock as _bouncesampletest.py: on the #83 gate's calendar day, yesterday is
# before FIRST_TOUCH_GATE_CUTOFF_DATE and a first-touch cohort dated then does not pause.
_gate_day = S.dt.date.fromisoformat(S.FIRST_TOUCH_GATE_CUTOFF_DATE)
_real_today = S.dt.date.today()
_clock_day = _gate_day + S.dt.timedelta(days=1) if _real_today <= _gate_day else _real_today
if _clock_day != _real_today:
    class _ClockDate(S.dt.date):
        @classmethod
        def today(cls):
            return _clock_day

    class _ClockDT:
        date = _ClockDate
        datetime = S.dt.datetime
        timedelta = S.dt.timedelta
        timezone = S.dt.timezone
        time = S.dt.time

    S.dt = _ClockDT()

ET = ZoneInfo('America/New_York')
NOW = dt.datetime(2026, 9, 27, 21, 5, tzinfo=ET)   # ramp has started; evening; after both judge hours
EARLY = dt.datetime(2026, 9, 27, 7, 20, tzinfo=ET)
TH = dict(PA.DEFAULTS)
ok, bad = [], []


def rec(name, cond, detail=''):
    (ok if cond else bad).append(name)
    print(('  PASS ' if cond else '  FAIL ') + name + ((' | ' + str(detail)) if detail and not cond else ''))


def alerts(signals, now=NOW, th=TH):
    return {a['key']: a for a in PA.alerts_from(signals, now, th)}


def one(signals, key, now=NOW, th=TH):
    return alerts(signals, now, th).get(key)


def clean(text):
    return '@' not in text and 'http' not in text and 'example.com' not in text


print('-- tracerfy credits --')
rec('499 warns', (a := one({'tracerfy': {'credits': 499}}, 'tracerfy-credits'))
    and a['severity'] == 'warn' and '499' in a['text'] and '500' in a['text'] and clean(a['text']))
rec('500 is clear', one({'tracerfy': {'credits': 500}}, 'tracerfy-credits') is None)
rec('5 still buys one lookup, so it warns', (a := one({'tracerfy': {'credits': 5}}, 'tracerfy-credits'))
    and a['severity'] == 'warn' and 'Cannot pay' not in a['text'])
rec('4 cannot pay one lookup', (a := one({'tracerfy': {'credits': 4}}, 'tracerfy-credits'))
    and a['severity'] == 'fail' and 'Cannot pay' in a['text'] and clean(a['text']))
rec('0 is exhausted', one({'tracerfy': {'credits': 0}}, 'tracerfy-credits')['severity'] == 'fail')
rec('a missed probe is not an empty account', one({'tracerfy': {'credits': None}}, 'tracerfy-credits') is None)
rec('a missing signal is clear', one({}, 'tracerfy-credits') is None)

print('-- 2captcha balance --')
rec('under $1 warns while a solve still fits',
    (a := one({'captcha': {'usd': 0.40}}, 'captcha-balance')) and a['severity'] == 'warn' and clean(a['text']))
rec('$1.00 is clear', one({'captcha': {'usd': 1.0}}, 'captcha-balance') is None)
rec('below one solve fails', (a := one({'captcha': {'usd': 0.0}}, 'captcha-balance'))
    and a['severity'] == 'fail' and 'Cannot pay' in a['text'])
rec('exactly one solve warns rather than fails',
    one({'captcha': {'usd': TH['captcha_solve']}}, 'captcha-balance')['severity'] == 'warn')
rec('no key / probe down is clear', one({'captcha': {'usd': None}}, 'captcha-balance') is None)

print('-- paid-reads cap --')
rec('80% warns', (a := one({'paid_reads': {'readable': True, 'spent': 40, 'cap': 50}}, 'paid-reads-cap'))
    and a['severity'] == 'warn' and '80%' in a['text'] and clean(a['text']))
rec('79% is clear', one({'paid_reads': {'readable': True, 'spent': 39.5, 'cap': 50}}, 'paid-reads-cap') is None)
rec('100% fails', one({'paid_reads': {'readable': True, 'spent': 50, 'cap': 50}}, 'paid-reads-cap')['severity'] == 'fail')
rec('a $0 cap fails', one({'paid_reads': {'readable': True, 'spent': 0, 'cap': 0}}, 'paid-reads-cap')['severity'] == 'fail')
rec('an unreadable ledger is not an alert', one({'paid_reads': {'readable': False}}, 'paid-reads-cap') is None)

print('-- bounce: the same block, public text only --')


def health_rows(rows, bounced):
    tmp = tempfile.mkdtemp()
    with open(os.path.join(tmp, 'bounced_emails.json'), 'w', encoding='utf-8') as f:
        json.dump(sorted(bounced), f)
    old_here, old_ledger = S.HERE, S._load_ledger
    try:
        S.HERE = tmp
        S._load_ledger = lambda: rows
        return S._bounce_health()
    finally:
        S.HERE, S._load_ledger = old_here, old_ledger
        shutil.rmtree(tmp, ignore_errors=True)


def ft_rows(dead, mailed, day=None):
    day = day or S.dt.date.today().isoformat()
    bad = ['dead%d@example.com' % i for i in range(dead)]
    live = ['live%d@example.com' % i for i in range(mailed - dead)]
    rows = [{'ch': 'email', 'message_id': '<%d>' % i, 'd': day, 'to': addr, 'touch': 'first'}
            for i, addr in enumerate(bad + live)]
    return rows, set(bad)


hot = PA.bounce_signal(health_rows(*ft_rows(2, 20)))
cold = PA.bounce_signal(health_rows(*ft_rows(0, 20)))
# 2026-11-13: first-email gates removed. 2 of 20 no longer BLOCKS anything (day_blocked is False),
# but the measurement still raises the alert, as a warning that says nothing is paused.
rec('2 of 20 first touches blocks nothing and still raises the alert',
    hot['day_blocked'] is False and hot['measured_day_blocked'] is True and hot['trailing_blocked'] is False
    and (a := one({'bounce': hot}, 'bounce-rate')) and a['severity'] == 'fail'
    and '2 of 20' in a['text'] and 'Nothing is paused' in a['text'] and clean(a['text']),
    a['text'] if hot.get('measured_day_blocked') else hot)
rec('0 of 20 clears the alert', one({'bounce': cold}, 'bounce-rate') is None and cold['measured_day_blocked'] is False)
unreadable_list = PA.bounce_signal({'list_unreadable': True, 'blocked': True})
rec('an unreadable bounce list is a fail, not a silent readable:false',
    unreadable_list.get('readable') is True and unreadable_list.get('list_unreadable') is True
    and 'lb' not in unreadable_list
    and (a := one({'bounce': unreadable_list}, 'bounce-rate')) and a['severity'] == 'fail'
    and 'unreadable' in a['text'].lower() and clean(a['text']), a['text'] if a else unreadable_list)
rec('an unreadable opt-out ledger alerts',
    (a := one({'optout_ledger': {'readable': True, 'unreadable': True}}, 'optout-ledger'))
    and a['severity'] == 'fail' and 'unreadable' in a['text'].lower() and clean(a['text']))
rec('a readable opt-out ledger does not alert',
    one({'optout_ledger': {'readable': True, 'unreadable': False}}, 'optout-ledger') is None)
rec('the public bounce signal has no address', clean(json.dumps(hot)) and hot.get('day_date'))
# Prior post-cutoff cohort day (see the clock above). Not date.today()-1, which is
# before the gate when this file runs on FIRST_TOUCH_GATE_CUTOFF_DATE.
yday = (S.dt.date.today() - S.dt.timedelta(days=1)).isoformat()
yhot = PA.bounce_signal(health_rows(*ft_rows(2, 20, day=yday)))
ycold = PA.bounce_signal(health_rows(*ft_rows(1, 20, day=yday)))
rec("yesterday's 2 of 20 is the cohort the alert names",
    yhot['measured_day_blocked'] is True and yhot['day_blocked'] is False and yhot['day_date'] == yday
    and yhot['trailing_blocked'] is False
    and (a := one({'bounce': yhot}, 'bounce-rate')) and yday in a['text'] and '2 of 20' in a['text']
    and clean(a['text']), a['text'] if yhot.get('measured_day_blocked') else yhot)
rec("yesterday's 1 of 20 does not alert",
    ycold['measured_day_blocked'] is False and ycold['day_date'] == yday
    and one({'bounce': ycold}, 'bounce-rate') is None)
rec('the warning names the old rule and the live rule reads clear',
    hot['ft_rule'] == 'clear' and hot['measured_rule'] == 'paused'
    and 'old pause rule would have tripped' in one({'bounce': hot}, 'bounce-rate')['text']
    and 'Post-cutoff' in one({'bounce': hot}, 'bounce-rate')['text']
    and PA.public_ok({'bounce': hot}))

# The 2026-09-19 batch, inside a wide window so the test is not waiting on the 7-day roll-off.
# It is the Wilson reading (31 of 85) and it must not open the first-touch alert.
_old_rows = []
_old_bad = []
for _i in range(85):
    _addr = 'old%d@example.com' % _i
    _old_rows.append({'ch': 'email', 'message_id': '<%d>' % _i, 'd': '2026-09-19',
                      'ts_utc': '2026-09-19T16:04:00+00:00', 'to': _addr})
    if _i < 31:
        _old_bad.append(_addr)
_saved_window = S.BOUNCE_WINDOW_DAYS
S.BOUNCE_WINDOW_DAYS = 400
try:
    old = PA.bounce_signal(health_rows(_old_rows, set(_old_bad)))
finally:
    S.BOUNCE_WINDOW_DAYS = _saved_window
rec('the pre-cutoff batch is reported and does not alert',
    old.get('trailing_blocked') is True and (old.get('pre_dead'), old.get('pre_mailed')) == (31, 85)
    and old.get('ft_sent') == 0 and old.get('ft_rule') == 'clear' and old.get('measured_rule') == 'slow_restart'
    and one({'bounce': old}, 'bounce-rate') is None
    and PA.public_ok({'bounce': old}) and 'example.com' not in json.dumps(old), old)

print('-- opt-out sync --')
ran = {'readable': True, 'date': '2026-09-27', 'state': 'finished', 'run_ok': True, 'past_cutoff': True}
rec('a finished OK run is clear', one({'optout_sync': ran}, 'optout-sync') is None)
failed = dict(ran, run_ok=False, failed_steps=['optout_sync', 'owner@example.com'])
rec('a failed step alerts, and a bad step name is not published',
    (a := one({'optout_sync': failed}, 'optout-sync')) and a['severity'] == 'fail'
    and 'optout_sync' in a['text'] and clean(a['text']))
missed = {'readable': True, 'date': '2026-09-26', 'state': 'finished', 'run_ok': True, 'past_cutoff': True}
rec('no run today, after 08:00, alerts',
    (a := one({'optout_sync': missed}, 'optout-sync')) and 'did not run' in a['text'] and '2026-09-26' in a['text'])
rec('the same gap before the judge hour does not alert',
    one({'optout_sync': dict(missed, past_cutoff=False)}, 'optout-sync', now=EARLY) is None)
running = {'readable': True, 'date': '2026-09-27', 'state': 'running', 'run_ok': False,
           'started_at': NOW.timestamp() - 120, 'past_cutoff': True}
rec('a run that started two minutes ago is still in progress', one({'optout_sync': running}, 'optout-sync') is None)
stuck = dict(running, started_at=NOW.timestamp() - 7200)
rec('a run still marked running after two hours alerts', one({'optout_sync': stuck}, 'optout-sync') is not None)
rec('an unreadable status after the judge hour alerts',
    one({'optout_sync': {'readable': False, 'past_cutoff': True}}, 'optout-sync') is not None)
rec('an unreadable status before the judge hour does not',
    one({'optout_sync': {'readable': False, 'past_cutoff': False}}, 'optout-sync', now=EARLY) is None)

print('-- morning worker: nothing eligible is not nothing sent --')
base_m = {'readable': True, 'date': '2026-09-27', 'scheduled': True, 'sent': 0, 'eligible': 14,
          'addresses': 2, 'caps': [10, 10], 'judged': True}
rec('scheduled, eligible, sent 0 alerts',
    (a := one({'morning_sends': base_m}, 'morning-sends')) and '0 first-touch' in a['text']
    and '14' in a['text'] and clean(a['text']))
rec('sent 0 with nothing eligible is clear',
    PA.morning_kind(dict(base_m, eligible=0), NOW, TH) == 'nothing-eligible'
    and one({'morning_sends': dict(base_m, eligible=0)}, 'morning-sends') is None)
rec('a send clears it', one({'morning_sends': dict(base_m, sent=3)}, 'morning-sends') is None
    and PA.morning_kind(dict(base_m, sent=3), NOW, TH) == 'sent')
rec('not scheduled (before the ramp) is clear',
    PA.morning_kind(dict(base_m, scheduled=False), NOW, TH) == 'not-scheduled'
    and one({'morning_sends': dict(base_m, scheduled=False)}, 'morning-sends') is None)
rec('before the judge hour, a zero is not yet a miss',
    PA.morning_kind(dict(base_m, judged=False), EARLY, TH) == 'too-early')
rec('an uncounted pool is unknown, not empty',
    PA.morning_kind(dict(base_m, eligible=None), NOW, TH) == 'unknown'
    and one({'morning_sends': dict(base_m, eligible=None)}, 'morning-sends') is None)
rec('a first-touch bounce pause is not an unexplained zero',
    PA.morning_kind(dict(base_m, paused=True), NOW, TH) == 'paused'
    and one({'morning_sends': dict(base_m, paused=True)}, 'morning-sends') is None)
rec('no pause, or a pause that could not be read, still alerts',
    one({'morning_sends': dict(base_m, paused=False)}, 'morning-sends') is not None
    and one({'morning_sends': dict(base_m, paused=None)}, 'morning-sends') is not None)
rec('a pause does not hide a send', PA.morning_kind(dict(base_m, paused=True, sent=2), NOW, TH) == 'sent')

print('-- morning worker: the run record names the cause (worker_runs.jsonl) --')
import tempfile
def run_rows(*evs):
    d = tempfile.mkdtemp(); p = os.path.join(d, 'worker_runs.jsonl')
    with open(p, 'w', encoding='utf-8') as f:
        for ev, x in evs:
            f.write(json.dumps({'ts_local': '2026-09-27 08:00:10', 'ev': ev, 'x': x}) + '\n')
        f.write(json.dumps({'ts_local': '2026-09-26 08:00:10', 'ev': 'blocked_not_armed', 'x': {}}) + '\n')
        f.write('torn line\n')
    return PA.read_worker_run('2026-09-27', p)
def why_of(*evs): return PA.worker_run_why(run_rows(*evs))
def alert_with(run):
    return one({'morning_sends': dict(base_m, worker_run=run)}, 'morning-sends')
rec('only today\'s rows count and a torn line is skipped',
    run_rows(('task_open', {'built_age_days': 0}))['rows'] == 1)
rec('no run record leaves the alert text unchanged',
    (a := one({'morning_sends': base_m}, 'morning-sends')) and 'Run record' not in a['text'])
rec('an empty record says nothing was recorded', 'nothing recorded' in why_of() or
    'nothing recorded' in PA.worker_run_why({'readable': True, 'rows': 0, 'ev': {}}))
rec('unarmed profile', 'not the armed runner' in why_of(('task_open', {}), ('blocked_not_armed', {})))
rec('stale board names its age', '3 day(s) old' in why_of(('task_open', {'built_age_days': 3}), ('blocked_stale_board', {'built_age_days': 3})))
rec('already ran today', 'already marked for today' in why_of(('task_open', {}), ('blocked_already_ran_today', {})))
rec('window never loaded is the popup case', 'never loaded' in why_of(('task_open', {}), ('open_requested', {'lane': 'urgent'})))
rec('empty queue is named', 'empty_queue' in why_of(('task_open', {}), ('worker_loaded', {'queued': 0}), ('autostart_skipped', {'why': 'empty_queue'})))
rec('bridge refusals are tallied by code', 'placement x2' in why_of(
    ('task_open', {}), ('worker_loaded', {'queued': 5}), ('autostart_run', {'queued': 5}),
    ('send_answer', {'status': 451, 'ok': False, 'blocked': 'placement'}),
    ('send_answer', {'status': 451, 'ok': False, 'blocked': 'placement'})))
rec('leads without an email card are tallied', 'fth x1' in why_of(
    ('task_open', {}), ('worker_loaded', {'queued': 5}), ('autostart_run', {'queued': 5}), ('no_email', {'why': 'fth'})))
rec('a bridge that was not confirmed names how it failed', 'bridge_not_confirmed_down' in why_of(
    ('task_open', {}), ('worker_loaded', {'queued': 5}),
    ('autostart_skipped', {'why': 'bridge_not_confirmed', 'cause': 'down', 'probes': 6})))
rec('an older not-confirmed row without a cause still reads', 'bridge_not_confirmed' in why_of(
    ('task_open', {}), ('worker_loaded', {'queued': 5}), ('autostart_skipped', {'why': 'bridge_not_confirmed'})))
rec('a started run with no refusal says so', 'no refusal was recorded' in why_of(
    ('task_open', {}), ('worker_loaded', {'queued': 7}), ('autostart_run', {'queued': 7})))
rec('the alert carries the cause and stays clean',
    (a := alert_with(run_rows(('task_open', {}), ('blocked_not_armed', {})))) and 'armed runner' in a['text'] and clean(a['text']))
rec('an unreadable record never invents a cause', PA.worker_run_why({'readable': False}) == '' and PA.worker_run_why(None) == '')
print('-- morning worker: the bridge boot log speaks when the run record cannot --')
def boot_of(*lines):
    d = tempfile.mkdtemp(); p = os.path.join(d, 'send_server.log')
    with open(p, 'w', encoding='utf-8') as f:
        f.write('2026-09-26 07:45:01  [boot] bridge starting, pid 11, credential ok\n')
        for ln in lines:
            f.write('2026-09-27 ' + ln + '\n')
        f.write('2026-09-27 07:50:00  [mail] unrelated line\n')
    return PA.read_bridge_boot('2026-09-27', p)
rec('only today\'s boot lines count, free text is reduced to a code',
    boot_of('07:45:01  [boot] bridge starting, pid 26320, credential ok')['events'] == [('07:45:01', 'start_ok')])
rec('a bridge that stopped before 8 says so', 'stopped at 07:46' in PA.bridge_boot_why(boot_of(
    '07:45:01  [boot] bridge starting, pid 1, credential ok', '07:46:10  [boot] bridge stopped, pid 1')))
rec('a missing mail login is named', 'without its mail login' in PA.bridge_boot_why(boot_of(
    '07:45:01  [boot] bridge starting, pid 1, credential MISSING')))
rec('a port that would not open is named', 'could not open its port' in PA.bridge_boot_why(boot_of(
    '07:45:01  [boot] could not bind 127.0.0.1:8823: [Errno 98] Address already in use')))
rec('a start after 8 says the bridge came up late', 'after the 8 AM run' in PA.bridge_boot_why(boot_of(
    '16:40:00  [boot] bridge starting, pid 1, credential ok')))
rec('a reload hand-over counts as a start, never as proof it was up', 'a start at 07:50' in PA.bridge_boot_why(boot_of(
    '07:45:01  [boot] bridge starting, pid 1, credential ok', '07:50:02  [reload] new bridge serving, pid 2')))
rec('a skipped second launch reads as answering, not as a start', 'already answering' in PA.bridge_boot_why(boot_of(
    '07:45:01  [boot] launch skipped, a healthy bridge already owns 127.0.0.1:8823')))
rec('no boot line today invents nothing (a bridge from yesterday may still be up)', PA.bridge_boot_why(boot_of()) == '')
rec('an unreadable or missing log invents nothing',
    PA.bridge_boot_why({'readable': False}) == '' and PA.bridge_boot_why(None) == ''
    and PA.read_bridge_boot('2026-09-27', os.path.join(tempfile.mkdtemp(), 'nope.log')) == {'readable': True, 'events': []})
rec('the morning alert carries the bridge line and stays clean',
    (a := one({'morning_sends': dict(base_m, worker_run={'readable': True, 'rows': 0, 'ev': {}},
                                     bridge_boot=boot_of('07:45:01  [boot] bridge starting, pid 1, credential ok',
                                                         '07:46:10  [boot] bridge stopped, pid 1'))}, 'morning-sends'))
    and 'nothing recorded' in a['text'] and 'stopped at 07:46' in a['text'] and clean(a['text']) and 'pid' not in a['text'])
rec('a hostile code is dropped, not published', 'x1' not in PA._top({'../etc/passwd': 1}) and PA._top({'ok_code': 2}) == 'ok_code x2')

cfg = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'senders.json'), encoding='utf-8'))
# 2026-11-02, at Alejandro's direction: no first_touch block, first touches follow the lane map.
rec('repo senders.json: no first_touch block, so no warm-up first-touch addresses',
    'first_touch' not in cfg and S._first_touch_senders(cfg) == [])

print('-- laptop readiness --')


def ready(**kw):
    base = {'at': NOW.isoformat(), 'present_check': True, 'power_ok': True, 'battery_present': True,
            'on_ac': True, 'pct': 80, 'port_open': True, 'tasks_ok': True,
            'disabled': 0, 'failed': 0, 'interactive': 0,
            'disabled_names': [], 'failed_names': [], 'interactive_names': []}
    base.update(kw)
    return {'readiness': base}


rec('plugged in, charged, port up, tasks healthy is clear', one(ready(), 'laptop-readiness') is None)
rec('on battery alerts even at a high charge',
    (a := one(ready(on_ac=False, pct=90), 'laptop-readiness')) and 'on battery' in a['text'] and clean(a['text']))
rec('under 50% alerts on AC', 'battery 42%' in one(ready(pct=42), 'laptop-readiness')['text'])
rec('50% is not under 50', one(ready(pct=50), 'laptop-readiness') is None)
rec('a closed send-server port alerts', '8823' in one(ready(port_open=False), 'laptop-readiness')['text'])
# Morning publishes carry the evening block forward unmeasured (2026-10-07: last night's closed port
# was read as that morning's). The text must say when it was measured.
rec('readiness text names when it was checked',
    '(checked ' in one(ready(port_open=False), 'laptop-readiness')['text'])
rec('a disabled task alerts by name',
    'DEALFLOW Refresh' in one(ready(disabled=1, disabled_names=['DEALFLOW Refresh']), 'laptop-readiness')['text'])
rec('a failed last result alerts',
    (a := one(ready(failed=1, failed_names=['DEALFLOW Phones']), 'laptop-readiness'))
    and a['severity'] == 'fail')
rec('Refresh rc=7 is degraded, a warn, and names the code',
    (a := one(ready(degraded=1, degraded_names=['DEALFLOW Refresh'], degraded_codes=[7]), 'laptop-readiness'))
    and a['severity'] == 'warn' and 'degraded' in a['text'] and 'last result 7' in a['text']
    and 'failed' not in a['text'] and clean(a['text']))
rec('a kill beside a degraded night stays a failure and still names the code',
    (a := one(ready(failed=1, failed_names=['DEALFLOW Refresh'],
                   degraded=1, degraded_names=['DEALFLOW Refresh'], degraded_codes=[7]),
              'laptop-readiness'))
    and a['severity'] == 'fail' and 'last result failed' in a['text'] and 'last result 7' in a['text'])
rec('an Interactive-only unattended task alerts',
    one(ready(interactive=1, interactive_names=['DEALFLOW Replies']), 'laptop-readiness') is not None)
rec('a task name that is an email is counted but not printed',
    (a := one(ready(disabled=1, disabled_names=['owner@example.com']), 'laptop-readiness'))
    and 'disabled' in a['text'] and clean(a['text']))
old = (NOW - dt.timedelta(hours=26)).isoformat()
rec('an evening check older than 20h alerts', '26h' in one(ready(at=old), 'laptop-readiness')['text'])
rec('no readiness block means the check is not armed', one({}, 'laptop-readiness') is None)
rec('a desktop with no battery does not alert on power',
    one(ready(battery_present=False, on_ac=None, pct=None), 'laptop-readiness') is None)
def power_bytes(ac, flag, pct):
    return struct.pack('<BBBBII', ac, flag, pct, 0, 0, 0)


power = PA.parse_power_bytes(power_bytes(0, 1, 42))
rec('ctypes power bytes: discharging at 42%', power['on_ac'] is False and power['pct'] == 42 and power['power_ok'] is True)
ac = PA.parse_power_bytes(power_bytes(1, 8, 80))
rec('ctypes power bytes: on AC at 80%', ac['on_ac'] is True and ac['pct'] == 80)
desk = PA.parse_power_bytes(power_bytes(1, 128, 255))
rec('ctypes power bytes: flag 128 is a desktop, not a failed probe',
    desk['battery_present'] is False and desk['power_ok'] is True)
rec('a short buffer is a failed probe', PA.parse_power_bytes(b'')['power_ok'] is False and PA.parse_power_bytes(None)['power_ok'] is False)
unknown = PA.parse_power_bytes(power_bytes(255, 255, 255))
rec('unknown percent is not a charge reading', unknown['pct'] is None and unknown['on_ac'] is None and unknown['battery_present'] is True)
csv_text = (
    '"TaskName","Next Run Time","Status","Logon Mode","Last Run Time","Last Result"\n'
    '"\\DEALFLOW Refresh","N/A","Ready","Interactive only","N/A","0"\n'
    '"\\DEALFLOW Phones","N/A","Disabled","Password","N/A","1"\n'
    '"\\DealFlow Replies","N/A","Ready","Password","N/A","267011"\n'
    '"\\DEALFLOW Evening Readiness","N/A","Ready","Interactive only","N/A","0"\n'
    '"\\Something Else","N/A","Disabled","Interactive only","N/A","1"\n'
)
tasks = PA.parse_tasks(csv_text)
rec('task parse: one disabled, one failed, one interactive unattended',
    (tasks['disabled'], tasks['failed'], tasks['interactive']) == (1, 1, 1), tasks)
rec('the evening task is not flagged just for being interactive',
    'Evening' not in ' '.join(tasks['interactive_names']))
rec('a task outside DEALFLOW is ignored', all('Something' not in n for n in tasks['disabled_names']))
rec('rc=0 on Refresh is not degraded', tasks['degraded'] == 0)
deg = PA.parse_tasks(
    '"TaskName","Status","Logon Mode","Last Result"\n'
    '"\\DEALFLOW Refresh","Ready","Password","7"\n')
rec('Refresh last result 7 is degraded, not a failure',
    deg['degraded'] == 1 and deg['failed'] == 0 and deg['degraded_codes'] == [7]
    and deg['degraded_names'] == ['DEALFLOW Refresh'])
killed = PA.parse_tasks(
    '"TaskName","Status","Logon Mode","Last Result"\n'
    '"\\DEALFLOW Refresh","Ready","Password","0xC000013A"\n')
rec('a killed Refresh (0xC000013A) is a failure, not degraded',
    killed['failed'] == 1 and killed['degraded'] == 0
    and one(ready(failed=killed['failed'], failed_names=killed['failed_names']), 'laptop-readiness')['severity'] == 'fail')
missed = PA.parse_tasks(
    '"TaskName","Status","Logon Mode","Last Result"\n'
    '"\\DEALFLOW Refresh","Ready","Password","267011"\n'
    '"\\DealFlow Replies","Ready","Password","267011"\n'
    '"\\DEALFLOW Refresh","Ready","Password","has not run"\n')
rec('Refresh has-not-run is a failure; another task never-run is not',
    missed['failed_names'] == ['DEALFLOW Refresh', 'DEALFLOW Refresh'] and missed['degraded'] == 0
    and 'Replies' not in ' '.join(missed['failed_names']))
other7 = PA.parse_tasks(
    '"TaskName","Status","Logon Mode","Last Result"\n'
    '"\\DEALFLOW Phones","Ready","Password","7"\n')
rec('rc=7 on a task that is not Refresh stays a failure',
    other7['failed'] == 1 and other7['degraded'] == 0)
built = PA.readiness_from(power, False, tasks, NOW)
rec('the parts combine into one alert',
    (a := one({'readiness': built}, 'laptop-readiness')) and 'on battery' in a['text']
    and '8823' in a['text'] and 'disabled' in a['text'] and clean(a['text']))
clear_parts = PA.readiness_from(ac, True, PA.parse_tasks(
    '"TaskName","Status","Logon Mode","Last Result"\n"\\DEALFLOW Refresh","Ready","Password","0"\n'), NOW)
rec('healthy parts clear', one({'readiness': clear_parts}, 'laptop-readiness') is None)

print('-- healthcheck FAIL lines: stage names only --')
rec('today\'s FAIL stages alert',
    (a := one({'health_fails': {'fresh': True, 'names': ['upstream sources', 'lead count (MD auction pipeline)']}},
              'healthcheck-fail'))
    and a['severity'] == 'fail' and 'upstream sources' in a['text'] and clean(a['text']))
rec('no FAIL lines is clear', one({'health_fails': {'fresh': True, 'names': []}}, 'healthcheck-fail') is None)
rec('yesterday\'s file is not today\'s outage',
    one({'health_fails': {'fresh': False, 'names': ['upstream sources']}}, 'healthcheck-fail') is None)
rec('a stage name that is an address is withheld',
    (a := one({'health_fails': {'fresh': True, 'names': ['owner@example.com']}}, 'healthcheck-fail'))
    and 'withheld' in a['text'] and clean(a['text']))

print('-- the file that gets committed cannot carry the fixture address --')
dirty = {'health_fails': {'fresh': True, 'names': ['owner@example.com', 'upstream sources']}}
doc = PA.build_doc(NOW, dirty, PA.alerts_from(dirty, NOW, TH))
blob = json.dumps(doc)
rec('scrubbed document has the safe stage and not the address',
    'upstream sources' in blob and 'owner@example.com' not in blob and PA.public_ok(doc))
tmp = tempfile.mkdtemp(prefix='alertsfile_')
try:
    leaked = {'version': 1, 'published_at': NOW.isoformat(),
              'alerts': [{'key': 'x', 'severity': 'fail', 'text': 'ping owner@example.com'}], 'signals': {}}
    PA.write_doc(os.path.join(tmp, 'pipeline_alerts.json'), leaked)
    written = open(os.path.join(tmp, 'pipeline_alerts.json'), encoding='utf-8').read()
    rec('write_doc refuses an unsafe document', '@' not in written and 'alerts-redacted' in written)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print('-- git publishes only this file, and only when main matches origin --')


def g_at(repo, args):
    return subprocess.run(args, cwd=repo, capture_output=True, text=True, check=False)


def init_pair():
    root = tempfile.mkdtemp(prefix='alertsgit_')
    origin = os.path.join(root, 'origin.git')
    local = os.path.join(root, 'local')
    subprocess.run(['git', 'init', '--bare', '-b', 'main', origin], check=True, capture_output=True)
    subprocess.run(['git', 'init', '-b', 'main', local], check=True, capture_output=True)
    g_at(local, ['git', 'config', 'user.email', 'dev@example.com'])
    g_at(local, ['git', 'config', 'user.name', 'Alerts Test'])
    with open(os.path.join(local, 'README'), 'w', encoding='utf-8') as f:
        f.write('seed\n')
    g_at(local, ['git', 'add', 'README'])
    g_at(local, ['git', 'commit', '-m', 'seed'])
    g_at(local, ['git', 'remote', 'add', 'origin', origin])
    g_at(local, ['git', 'push', '-u', 'origin', 'main'])
    return root, local


def write_alert(local, credits=400):
    doc = PA.build_doc(NOW, {'tracerfy': {'credits': credits}},
                       PA.alerts_from({'tracerfy': {'credits': credits}}, NOW, TH))
    PA.write_doc(os.path.join(local, PA.REL), doc)


def head_sha(local):
    return g_at(local, ['git', 'rev-parse', 'HEAD']).stdout.strip()


def head_msg(local):
    return g_at(local, ['git', 'log', '-1', '--format=%s']).stdout.strip()


root, local = init_pair()
try:
    with open(os.path.join(local, 'notes.txt'), 'w', encoding='utf-8') as f:
        f.write('do not commit this\n')
    g_at(local, ['git', 'add', 'notes.txt'])
    write_alert(local)
    before = head_sha(local)
    rec('a dirty index touching another file skips git commit',
        PA.git_publish(local, push=False) == 'dirty-index' and head_sha(local) == before)
    staged = g_at(local, ['git', 'diff', '--cached', '--name-only']).stdout
    rec('the other staged file is still staged and uncommitted',
        'notes.txt' in staged and PA.REL not in staged.split())
    g_at(local, ['git', 'reset', '-q', 'HEAD', '--', 'notes.txt'])
    how = PA.git_publish(local, push=False)
    rec('commit happens without a push once the index is otherwise clean', how == 'committed', how)
    shown = g_at(local, ['git', 'show', '--name-only', '--pretty=format:%s', 'HEAD'])
    rec('the commit is the alerts message and only that file',
        [ln for ln in shown.stdout.splitlines() if ln.strip()] == [PA.MSG, PA.REL], shown.stdout)
    blob = g_at(local, ['git', 'show', 'HEAD:' + PA.REL]).stdout
    rec('the committed text is the warn, with no address', '400' in blob and '@' not in blob)
    rec('an unstaged unrelated file stayed out of the commit', 'notes.txt' not in shown.stdout)
    g_at(local, ['git', 'checkout', '-b', 'elsewhere'])
    with open(os.path.join(local, PA.REL), 'a', encoding='utf-8') as f:
        f.write('\n')
    rec('off main does not commit', PA.git_publish(local, push=False) == 'not-on-main')
finally:
    shutil.rmtree(root, ignore_errors=True)

print('-- git runner: do not leave local main ahead of origin --')
calls = []


def counting_run(args, repo):
    calls.append(list(args))
    return {'code': 0, 'out': 'main\n', 'err': ''}


flag_root = tempfile.mkdtemp(prefix='alertflag_')
try:
    with open(os.path.join(flag_root, 'refresh-running.flag'), 'w', encoding='utf-8') as f:
        f.write('running\n')
    calls.clear()
    rec('refresh-running.flag means zero git calls',
        PA.git_publish(flag_root, push=True, run=counting_run) == 'refresh-running' and calls == [])
    rec('a fresh flag is not reported as stale',
        PA.refresh_flag_signal(flag_root).get('stale') is False
        and one({'refresh_flag': PA.refresh_flag_signal(flag_root)}, 'stale-refresh-flag') is None)
    old = time.time() - 7 * 3600
    os.utime(os.path.join(flag_root, 'refresh-running.flag'), (old, old))
    calls.clear()
    sig = PA.refresh_flag_signal(flag_root)
    # The progress file is the heartbeat (2026-11-29): isolate it so this machine's live run cannot
    # decide the result, then prove both directions.
    _alive0 = PA._progress_alive
    PA._progress_alive = lambda *a, **k: False
    rec('a 7h-old refresh flag does not block',
        PA.git_blocked(flag_root) == '' and PA.git_publish(flag_root, push=True, run=counting_run) != 'refresh-running'
        and calls)
    PA._progress_alive = lambda *a, **k: True
    rec('...but a 7h-old flag beside a LIVE heartbeat still blocks (runs outlive the 6h flag now)',
        PA.git_blocked(flag_root) == 'refresh-running')
    PA._progress_alive = _alive0
    _pd = os.path.join(flag_root, 'dealflow_dir'); os.makedirs(_pd, exist_ok=True)
    import paths as _paths
    import refresh_progress as _RP
    _old_dir, _paths.DEALFLOW_DIR = _paths.DEALFLOW_DIR, _pd
    # _progress_alive reads the progress window's own verdict (refresh_progress.view), which looks at
    # RP.FLAG and RP.LOG, not at flag_root: point both at the temp folder.
    _old_rp = (_RP.FLAG, _RP.LOG)
    _RP.FLAG = os.path.join(flag_root, 'refresh-running.flag')
    _RP.LOG = os.path.join(_pd, 'leads-run.log')
    try:
        _now = time.time()
        _st = _now - 7 * 3600
        os.utime(_RP.FLAG, (_st, _st))
        _pf = os.path.join(_pd, 'refresh_progress.json')
        def _prog(**kw):
            d = {'started': _st, 'updated': _now - 120, 'ended': None, 'steps': []}
            d.update(kw); json.dump(d, open(_pf, 'w'))
        _prog()
        rec('heartbeat 2 minutes old, run not ended: alive', PA._progress_alive() is True)
        _prog(updated=_now - 7200)
        rec('heartbeat 2 hours old and a silent log: dead run, does not block', PA._progress_alive() is False)
        # The 2026-11-29 hole: `updated` moves only at step boundaries, so a step that runs for hours
        # leaves it frozen while leads-run.log keeps moving. That is a LIVE run.
        open(_RP.LOG, 'w').write('x')
        os.utime(_RP.LOG, (_now - 60, _now - 60))
        rec('step marker 2h old but run log written 60s ago: alive', PA._progress_alive() is True)
        rec('...so a stale flag mid-step still blocks git', PA.git_blocked(flag_root) == 'refresh-running')
        os.utime(_RP.LOG, (_now - 1900, _now - 1900))
        rec('step marker and run log both past 30 min: does not block', PA._progress_alive() is False
            and PA.git_blocked(flag_root) == '')
        os.utime(_RP.LOG, (_now - 60, _now - 60))
        _prog(updated=_now - 7200, started=_st - 3600)
        rec('a progress file from an older run (start != flag) is not this run', PA._progress_alive() is False)
        _prog(updated=_now - 60, ended=_now)
        rec('a run that has ended never blocks', PA._progress_alive() is False)
        os.remove(_pf)
        rec('no progress file, stale flag present: not alive', PA._progress_alive() is False
            and PA.git_blocked(flag_root) == '')
        os.remove(_RP.FLAG)
        rec('no progress file and no flag: not alive', PA._progress_alive() is False)
        open(_RP.FLAG, 'w').write('x'); os.utime(_RP.FLAG, (_st, _st))
    finally:
        _RP.FLAG, _RP.LOG = _old_rp
        _paths.DEALFLOW_DIR = _old_dir
    PA._progress_alive = lambda *a, **k: False
    calls.clear(); PA.git_publish(flag_root, push=True, run=counting_run)
    rec('a 7h-old refresh flag is reported',
        sig.get('stale') is True and sig.get('age_h', 0) >= 7
        and (a := one({'refresh_flag': sig}, 'stale-refresh-flag'))
        and a['severity'] == 'warn' and '7.0h' in a['text'] and 'ignored' in a['text'] and clean(a['text']))
    old_here, old_gather = PA.HERE, PA.gather
    try:
        PA.HERE = flag_root
        PA.gather = lambda now, th, measure=False: {}
        doc = PA.make_doc(NOW, measure=False, th=TH)
    finally:
        PA.HERE, PA.gather = old_here, old_gather
    rec('the published file carries the stale-refresh-flag alert',
        any(a.get('key') == 'stale-refresh-flag' for a in doc.get('alerts') or []) and PA.public_ok(doc))
finally:
    shutil.rmtree(flag_root, ignore_errors=True)

lease_dir = tempfile.mkdtemp(prefix='alertlease_')
old_gitdir = os.environ.get('DEALFLOW_LOCK_GITDIR')
try:
    os.environ['DEALFLOW_LOCK_GITDIR'] = lease_dir
    with open(os.path.join(lease_dir, 'dealflow-mine.json'), 'w', encoding='utf-8') as f:
        json.dump({'expires_at': time.time() + 3600, 'runner': 'refresh-dealflow.bat'}, f)
    calls.clear()
    rec('a live lease means zero git calls',
        PA.git_publish(tempfile.mkdtemp(prefix='alertlease2_'), push=True, run=counting_run) == 'lease-held'
        and calls == [])
    with open(os.path.join(lease_dir, 'dealflow-mine.json'), 'w', encoding='utf-8') as f:
        json.dump({'expires_at': time.time() - 10000, 'runner': 'refresh-dealflow.bat'}, f)
    rec('an expired lease is not held', PA.lease_held() is False)
finally:
    if old_gitdir is None:
        os.environ.pop('DEALFLOW_LOCK_GITDIR', None)
    else:
        os.environ['DEALFLOW_LOCK_GITDIR'] = old_gitdir
    shutil.rmtree(lease_dir, ignore_errors=True)


def reject_push(args, repo):
    if len(args) >= 2 and args[1] == 'push':
        return {'code': 1, 'out': '', 'err': 'rejected'}
    return PA._git(args, repo)


root, local = init_pair()
try:
    origin_sha = g_at(local, ['git', 'rev-parse', 'origin/main']).stdout.strip()
    write_alert(local)
    how = PA.git_publish(local, push=True, run=reject_push)
    rec('a rejected push is undone', how == 'push-undone', how)
    rec('local main is back at origin and the file is uncommitted',
        head_sha(local) == origin_sha
        and head_msg(local) != PA.MSG
        and PA.REL not in g_at(local, ['git', 'diff', '--cached', '--name-only']).stdout
        and os.path.isfile(os.path.join(local, PA.REL)))
finally:
    shutil.rmtree(root, ignore_errors=True)

root, local = init_pair()
try:
    with open(os.path.join(local, 'README'), 'a', encoding='utf-8') as f:
        f.write('local only\n')
    g_at(local, ['git', 'add', 'README'])
    g_at(local, ['git', 'commit', '-m', 'local only'])
    ahead = head_sha(local)
    write_alert(local)
    how = PA.git_publish(local, push=True)
    rec('local commits ahead of origin skip the publish', how == 'local-ahead', how)
    rec('an ahead main is not moved and the alert file is not committed',
        head_sha(local) == ahead and head_msg(local) == 'local only')
finally:
    shutil.rmtree(root, ignore_errors=True)

root, local = init_pair()
try:
    with open(os.path.join(local, 'README'), 'a', encoding='utf-8') as f:
        f.write('on origin\n')
    g_at(local, ['git', 'add', 'README'])
    g_at(local, ['git', 'commit', '-m', 'origin moved'])
    g_at(local, ['git', 'push', 'origin', 'main'])
    g_at(local, ['git', 'reset', '--hard', 'HEAD~1'])
    write_alert(local)
    how = PA.git_publish(local, push=True)
    rec('strictly behind fast-forwards, then commits and pushes', how == 'pushed', how)
    rec('the alerts commit sits on the origin commit it fast-forwarded to',
        head_msg(local) == PA.MSG
        and 'origin moved' in g_at(local, ['git', 'log', '-2', '--format=%s']).stdout
        and head_sha(local) == g_at(local, ['git', 'rev-parse', 'origin/main']).stdout.strip())
finally:
    shutil.rmtree(root, ignore_errors=True)

print('-- thresholds follow the env knobs --')
os.environ['TRACERFY_LOW_CREDITS'] = '50'
os.environ['CAPTCHA_LOW_USD'] = '2'
os.environ['PAID_READS_WARN_FRACTION'] = '0.5'
try:
    th = PA.thresholds()
    rec('TRACERFY_LOW_CREDITS=50', th['tracerfy_low'] == 50)
    rec('CAPTCHA_LOW_USD=2', th['captcha_low'] == 2)
    rec('PAID_READS_WARN_FRACTION=0.5', th['paid_warn'] == 0.5)
    rec('50-credit knob warns at 40 and not at 80',
        one({'tracerfy': {'credits': 40}}, 'tracerfy-credits', th=th) is not None
        and one({'tracerfy': {'credits': 80}}, 'tracerfy-credits', th=th) is None)
finally:
    os.environ.pop('TRACERFY_LOW_CREDITS', None)
    os.environ.pop('CAPTCHA_LOW_USD', None)
    os.environ.pop('PAID_READS_WARN_FRACTION', None)

hint = PA.install_hint()
xml_path = os.path.join(os.path.dirname(PA.__file__), 'desktop-setup', 'tasks', 'DEALFLOW_Evening_Readiness.xml')
raw_xml = open(xml_path, 'rb').read()
xml = raw_xml.decode('utf-16')
rec('the task XML starts with the UTF-16 BOM and declares UTF-16',
    raw_xml.startswith(b'\xff\xfe') and xml.startswith('<?xml version="1.0" encoding="UTF-16"?>'))
rec('install hint is schtasks /Create /XML and not a shell',
    hint.startswith('schtasks /Create /TN "DEALFLOW Evening Readiness" /XML ') and hint.endswith(' /F')
    and 'powershell' not in hint.lower())
rec('the task XML is least privilege and starts on battery at 21:00',
    '<RunLevel>LeastPrivilege</RunLevel>' in xml
    and '<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>' in xml
    and '<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>' in xml
    and '<StartWhenAvailable>true</StartWhenAvailable>' in xml
    and 'T21:00:00' in xml)
rec('install hint and the task XML have no token URL',
    'http' not in hint and '@' not in hint and '@' not in xml and 'hc-ping' not in xml)
src = open(PA.__file__, encoding='utf-8').read().lower()
rec('the publisher has no child powershell', 'powershell' not in src)

print('-- refresh-dealflow.bat order --')
bat_body = '\n'.join(
    line for line in open(os.path.join(os.path.dirname(PA.__file__), 'refresh-dealflow.bat'),
                           encoding='utf-8', errors='replace')
    if not line.strip().lower().startswith('rem'))
i_checkout = bat_body.find('git checkout -q HEAD -- pipeline_alerts.json')
i_pull = bat_body.find('python -u safe_pull.py --ff-only')
i_flag = bat_body.find('if exist refresh-running.flag del refresh-running.flag')
i_pub = bat_body.find('python -u pipeline_alerts.py publish')
i_exit = bat_body.find('endlocal & exit /b %RUNEXIT%')
rec('05:30 pull restores pipeline_alerts.json from HEAD first', 0 <= i_checkout < i_pull)
rec('nightly publish runs after the refresh flag is deleted and before the exit',
    0 <= i_flag < i_pub < i_exit)
rec('the nightly has one alerts publish', bat_body.count('python -u pipeline_alerts.py publish') == 1)

print()
print('%d/%d passed' % (len(ok), len(ok) + len(bad)))
raise SystemExit(0 if not bad else 1)
