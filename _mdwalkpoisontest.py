"""md_case_walk: one number that hangs the court is skipped; a court that is really down still stops the
walk (2026-11-28). Offline: `pull` is faked, so no request leaves this machine."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import md_case_walk as W  # noqa: E402

FAIL = []


def check(name, cond, extra=''):
    print(('  ok   ' if cond else '  FAIL ') + name + (('  | %s' % extra) if extra and not cond else ''))
    if not cond:
        FAIL.append(name)


class Timeout(Exception):
    pass


def make_pull(poison=(), down=False):
    def pull(case):
        seq = int(case.split('-')[1])
        if down or seq in poison:
            raise Timeout('read timed out')
        return {'caseNumber': case, 'caseType': 'CIVIL', 'caseStyle': 'X v Y'}
    return pull


quiet = lambda *a, **k: None  # noqa: E731

# back-walk meets a poison number: skipped, recorded, walk continues past it
state = {'2026': {'fwd': 100, 'back': 60}}
out, state, rep = W.walk([], state, fwd=0, back=20, pull=make_pull(poison={55}), pause=0, say=quiet)
check('back: poison number recorded', 55 in state['2026'].get('poison', []), state)
check('back: walk did not stop as unreachable', not rep['unreachable'], rep)
check('back: walk continued past it', state['2026']['back'] < 55, state['2026']['back'])
check('back: counted once', rep.get('poisoned') == 1, rep)

# fwd-walk meets a poison number
state = {'2026': {'fwd': 200, 'back': 0}}
out, state, rep = W.walk([], state, fwd=10, back=0, pull=make_pull(poison={203}), pause=0, say=quiet)
check('fwd: poison number recorded', 203 in state['2026'].get('poison', []), state)
check('fwd: walk continued past it', state['2026']['fwd'] > 203 and not rep['unreachable'], (state, rep))

# a recorded poison number is skipped next run without spending a single request on it
calls = []


def counting_pull(case):
    calls.append(case)
    return make_pull()(case)


state = {'2026': {'fwd': 100, 'back': 56, 'poison': [55]}}
W.walk([], state, fwd=0, back=3, pull=counting_pull, pause=0, say=quiet)
check('a known poison number costs no request', not any('-000055-' in c for c in calls), calls)

# the court really down: neighbor fails too -> stops exactly as before, nothing marked poison
state = {'2026': {'fwd': 300, 'back': 0}}
out, state, rep = W.walk([], state, fwd=10, back=0, pull=make_pull(down=True), pause=0, say=quiet)
check('court down: unreachable, walk stops', rep['unreachable'], rep)
check('court down: nothing marked poison', not state['2026'].get('poison'), state)
check('court down: cursor not advanced past the failure', state['2026']['fwd'] == 300, state['2026']['fwd'])

print('\n%s' % ('all passed' if not FAIL else '%d FAILED' % len(FAIL)))
sys.exit(1 if FAIL else 0)
