"""_runlockrelaytest -- a second runner must start while the refresh runs under run-locked.bat.

2026-11-30: 'DealFlow Replies' (07:45) reported 0 and ran nothing from 11-25. The 04:30 refresh runs
7-14 hours under run-locked.bat, whose cmd holds `>> runner-lock.log` open (write access, read-only
sharing) until runner_lock.py exits. Every other cmd `>> runner-lock.log` then fails, and cmd skips
a command whose redirection fails. runner_lock.py now closes that hold itself; no .bat changed.

In a scratch dir with the real run-locked.bat + runner_lock.py, invented runners, lease OFF:
  1. control: under a plain cmd holder the live task shape never starts its runner
  2. under a run-locked.bat runner (the refresh), the live task shape starts its runner, gets its rc,
     and both runners' output reaches runner-lock.log; the long runner keeps its own rc
  3. make_tracker defers only for run-replies-daily.bat while a refresh owns the repo

    python _runlockrelaytest.py
"""
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
HERE = pathlib.Path(__file__).resolve().parent
ok, bad = [], []


def rec(name, cond, detail=''):
    (ok if cond else bad).append(name)
    print(('  ok   ' if cond else '  FAIL ') + name + ('' if cond else '  -- %s' % (detail,)))


if os.name != 'nt':
    print('skipped: cmd.exe semantics, Windows only')
    sys.exit(0)

T = pathlib.Path(tempfile.mkdtemp(prefix='runlockrelay_'))
# bare names as in the live task action, so the current directory must be searched like it is there
env = {k: v for k, v in os.environ.items()
       if k.upper() not in ('DEALFLOW_RUNNER_LOCK', 'DEALFLOW_LOCK_INNER', 'DEALFLOW_LOCK_RUNNER',
                            'NODEFAULTCURRENTDIRECTORYINEXEPATH')}
TASK = 'python -u -c "print(\'net-ready-stub\')" >> runner-lock.log 2>&1 & run-locked.bat fake-runner.bat'


def kill_tree(p):
    subprocess.run(['taskkill', '/T', '/F', '/PID', str(p.pid)], capture_output=True)
    p.wait()


def wait_for(path, text, secs=20):
    for _ in range(int(secs * 10)):
        if path.exists() and text in path.read_text(encoding='utf-8', errors='replace'):
            return True
        time.sleep(0.1)
    return False


try:
    shutil.copy(HERE / 'run-locked.bat', T)
    shutil.copy(HERE / 'runner_lock.py', T)
    log = T / 'runner-lock.log'
    marker = T / 'ran.txt'
    (T / 'fake-runner.bat').write_text('@echo off\r\necho fake-runner-output\r\n'
                                       'echo ran> "%~dp0ran.txt"\r\nexit /b 4\r\n')
    (T / 'holder.cmd').write_text('@echo off\r\necho holder-up\r\nping -n 30 127.0.0.1 >nul\r\n')
    (T / 'slow-runner.bat').write_text('@echo off\r\necho slow-runner-output\r\n'
                                       'ping -n 10 127.0.0.1 >nul\r\necho slow-runner-tail\r\nexit /b 6\r\n')

    # 1. the bug: an old-style cmd hold (the refresh before this change) skips the task silently
    h = subprocess.Popen('cmd /c "holder.cmd >> runner-lock.log 2>&1"', cwd=T, env=env)
    try:
        held = wait_for(log, 'holder-up')
        r = subprocess.run('cmd /c "%s"' % TASK, cwd=T, env=env, capture_output=True, text=True, timeout=60)
    finally:
        kill_tree(h)
    rec('control: under a cmd `>>` holder the live Replies task shape never starts its runner',
        held and not marker.exists(), (held, r.returncode, r.stderr[-200:]))

    # 2. the fix: the long runner is the refresh, under the real run-locked.bat
    slow = subprocess.Popen('cmd /c "run-locked.bat slow-runner.bat"', cwd=T, env=env)
    try:
        up = wait_for(log, 'slow-runner-output')
        r = subprocess.run('cmd /c "%s"' % TASK, cwd=T, env=env, capture_output=True, text=True, timeout=120)
        alive = slow.poll() is None
        slow.wait(timeout=60)
    except Exception:
        kill_tree(slow)
        raise
    body = log.read_text(encoding='utf-8', errors='replace')
    rec('the live Replies task shape starts its runner while a run-locked runner is still running',
        up and alive and marker.exists(), (up, alive, r.returncode, r.stderr[-200:]))
    rec("...and the task gets that runner's exit code (4)", r.returncode == 4, r.returncode)
    rec('...and the net_ready-style line, both headers and both outputs reach runner-lock.log',
        all(s in body for s in ('net-ready-stub', '==== run-locked slow-runner.bat', 'slow-runner-output',
                                '==== run-locked fake-runner.bat', 'fake-runner-output', 'slow-runner-tail')),
        body[-600:])
    rec("...and the long runner's later output lands after the second runner's",
        0 <= body.find('fake-runner-output') < body.find('slow-runner-tail'), body[-600:])
    rec('...and the long runner still returns its own rc (6)', slow.returncode == 6, slow.returncode)

    # 2b. console runs (no file stdout) are untouched
    marker.unlink(missing_ok=True)
    r = subprocess.run([sys.executable, str(T / 'runner_lock.py'), 'run', '--runner', 'fake-runner.bat',
                        '--', 'cmd', '/c', str(T / 'fake-runner.bat')],
                       cwd=T, env=env, capture_output=True, text=True, timeout=60)
    rec('a run whose stdout is a pipe keeps it: rc and output come back unchanged',
        r.returncode == 4 and 'fake-runner-output' in r.stdout and marker.exists(), (r.returncode, r.stdout[-200:]))
finally:
    shutil.rmtree(T, ignore_errors=True)

# 3. make_tracker's deferral for the reply bake
sys.path.insert(0, str(HERE))
import foreclosure_leads as F  # noqa: E402
import pipeline_alerts  # noqa: E402

real = pipeline_alerts.git_blocked
try:
    for runner, blocked, want in (('run-replies-daily.bat', 'refresh-running', 'refresh-running'),
                                  ('run-replies-daily.bat', '', ''),
                                  ('run-replies-daily.bat', 'lease-held', ''),
                                  ('refresh-dealflow.bat', 'refresh-running', ''),
                                  ('', 'refresh-running', '')):
        os.environ['DEALFLOW_LOCK_RUNNER'] = runner
        pipeline_alerts.git_blocked = lambda repo, now=None, b=blocked: b
        got = F._replies_defers_to_refresh()
        rec('defer(%r, %r) == %r' % (runner, blocked, want), got == want, got)
    os.environ['DEALFLOW_LOCK_RUNNER'] = 'run-replies-daily.bat'
    pipeline_alerts.git_blocked = lambda repo, now=None: 'refresh-running'
    try:
        F.make_tracker([])
        rec('make_tracker exits 1 for the reply bake during a refresh, before writing anything', False)
    except SystemExit as e:
        rec('make_tracker exits 1 for the reply bake during a refresh, before writing anything', e.code == 1, e.code)

    def boom(repo, now=None):
        raise OSError('x')
    pipeline_alerts.git_blocked = boom
    rec('a refresh check that throws defers the reply bake',
        F._replies_defers_to_refresh().startswith('refresh check failed'))
finally:
    pipeline_alerts.git_blocked = real
    os.environ.pop('DEALFLOW_LOCK_RUNNER', None)

# ---- while a refresh owns the checkout only the refresh and replies may start ----
import runner_lock as RLK
try:
    pipeline_alerts.git_blocked = lambda repo, now=None: 'refresh-running'
    rec('run-phones.bat is refused during a refresh', RLK.refresh_owns_repo('run-phones.bat') == 'refresh-running')
    rec('run-leads.bat is refused during a refresh', RLK.refresh_owns_repo('C:\\x\\run-leads.bat') == 'refresh-running')
    rec('run-replies-daily.bat may start during a refresh', RLK.refresh_owns_repo('run-replies-daily.bat') == '')
    rec('refresh-dealflow.bat may start', RLK.refresh_owns_repo('refresh-dealflow.bat') == '')
    rec('run() refuses a blocked runner with NOT_ACQUIRED and spawns nothing',
        RLK.run('run-phones.bat', ['cmd', '/c', 'exit 0']) == RLK.NOT_ACQUIRED)
    pipeline_alerts.git_blocked = lambda repo, now=None: ''
    rec('no refresh: run-phones.bat may start', RLK.refresh_owns_repo('run-phones.bat') == '')

    def boom2(repo, now=None):
        raise OSError('x')
    pipeline_alerts.git_blocked = boom2
    _tmp = tempfile.mkdtemp()
    rec('a throwing check with no flag does not block', RLK.refresh_owns_repo('run-phones.bat', _tmp) == '')
    open(os.path.join(_tmp, 'refresh-running.flag'), 'w').write('x')
    rec('a throwing check with the flag present refuses (fail closed)',
        RLK.refresh_owns_repo('run-phones.bat', _tmp).startswith('refresh check failed'))
finally:
    pipeline_alerts.git_blocked = real

print('\n==== %d/%d run-locked relay checks passed ====' % (len(ok), len(ok) + len(bad)))
sys.exit(1 if bad else 0)
