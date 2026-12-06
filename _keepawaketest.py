"""runner_lock.run holds a system-required power request for the whole wrapped run and drops it after.

2026-12-06 audit: the refresh froze in S0 Modern Standby for 5h27m inside [2d] comps because nothing
asked Windows to stay up. Offline: SetThreadExecutionState is replaced by a recorder; the wrapped
command is a one-line python child. No network, no lease (DEALFLOW_RUNNER_LOCK unset)."""
import os
import sys

os.environ.pop('DEALFLOW_RUNNER_LOCK', None)
os.environ.pop('DEALFLOW_NO_KEEPAWAKE', None)
import runner_lock as rl

bad = []


def check(name, cond, got=None):
    print(('  PASS ' if cond else '  FAIL ') + name + ('' if cond else ' | %r' % (got,)))
    if not cond:
        bad.append(name)


calls = []


def fake(flags):
    calls.append(flags)
    return 0x80000000      # the previous state; non-zero = success


rl._EXEC_STATE = fake
ON = rl.ES_CONTINUOUS | rl.ES_SYSTEM_REQUIRED
OFF = rl.ES_CONTINUOUS

rc = rl.run('refresh-dealflow.bat', [sys.executable, '-c', 'import sys; sys.exit(3)'])
check('child exit code passes through', rc == 3, rc)
check('request held then dropped, in that order', calls == [ON, OFF], calls)

calls.clear()
rc = rl.run('refresh-dealflow.bat', ['this-command-does-not-exist-xyz.exe'])
check('a child that cannot start still drops the request', calls == [ON, OFF] and rc == 1, (calls, rc))

calls.clear()
os.environ['DEALFLOW_NO_KEEPAWAKE'] = '1'
rl.run('refresh-dealflow.bat', [sys.executable, '-c', 'pass'])
check('DEALFLOW_NO_KEEPAWAKE=1 never asks', calls == [], calls)
os.environ.pop('DEALFLOW_NO_KEEPAWAKE')


def broken(flags):
    raise OSError('no power API')


rl._EXEC_STATE = broken
calls.clear()
rc = rl.run('refresh-dealflow.bat', [sys.executable, '-c', 'pass'])
check('a broken power API never stops the run', rc == 0, rc)

rl._EXEC_STATE = lambda flags: 0          # API refused: nothing held, nothing to drop
check('a refused request reports not held', rl._keep_awake(True) is False)

print('\n==== keep-awake: %d failed ====' % len(bad))
sys.exit(1 if bad else 0)
