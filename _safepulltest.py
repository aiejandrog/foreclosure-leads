"""safe_pull.py against the two ways the nightly's pulls break, in scratch git repos (invented files).

  A. `pull --ff-only` refuses when upstream touched a tracked cache the run left modified.
  B. `pull --rebase --autostash` pops into a conflict on that cache and leaves an unmerged index,
     so the run's next `git commit` fails.

Run: python _safepulltest.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, 'safe_pull.py')
CACHE = 'geocode_cache.json'
FAIL = []
ENV = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
           GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.com',
           GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.com')


def rec(name, ok, detail=''):
    if not ok:
        FAIL.append(name)
    print(('  ok   ' if ok else '  FAIL ') + name + (('  - ' + str(detail)[:200]) if detail else ''))


def g(cwd, *a):
    return subprocess.run(['git', *a], cwd=cwd, env=ENV, capture_output=True, text=True)


def put(cwd, name, text):
    with open(os.path.join(cwd, name), 'w', newline='\n') as f:
        f.write(text)


def get(cwd, name):
    with open(os.path.join(cwd, name)) as f:
        return f.read()


def helper(cwd, *args):
    return subprocess.run([sys.executable, HELPER, *args], cwd=cwd, env=ENV, capture_output=True, text=True)


def setup(tmp):
    """origin (bare), engine (the nightly's checkout), other (the machine that pushes)."""
    origin, engine, other = (os.path.join(tmp, n) for n in ('origin.git', 'engine', 'other'))
    g(tmp, 'init', '-q', '--bare', '-b', 'main', origin)
    g(tmp, 'clone', '-q', origin, other)
    g(other, 'checkout', '-q', '-b', 'main')
    put(other, CACHE, '{"a": 1}\n')
    put(other, 'code.py', 'x = 1\n')
    os.makedirs(os.path.join(other, 'docs'))
    put(other, 'docs/index.html', 'board v1\n')
    g(other, 'add', '-A')
    g(other, 'commit', '-q', '-m', 'init')
    g(other, 'push', '-q', 'origin', 'main')
    g(tmp, 'clone', '-q', '-b', 'main', origin, engine)
    return engine, other


def upstream_change(other, cache_text, code_text='x = 2\n'):
    put(other, CACHE, cache_text)
    put(other, 'code.py', code_text)
    g(other, 'commit', '-q', '-am', 'upstream')
    g(other, 'push', '-q', 'origin', 'main')


def unmerged(cwd):
    return g(cwd, 'ls-files', '-u').stdout.strip()


def test_ff_refusal(tmp):
    engine, other = setup(tmp)
    put(engine, CACHE, '{"a": "run"}\n')                       # the run rewrote the cache
    upstream_change(other, '{"a": "up"}\n')
    plain = g(engine, 'pull', '--ff-only', 'origin', 'main')
    rec('A: plain ff-only pull refuses (failure mode reproduced)',
        plain.returncode != 0 and get(engine, 'code.py') == 'x = 1\n', plain.stderr.strip()[-80:])
    r = helper(engine, '--ff-only')
    rec('A: safe_pull ff-only exits 0', r.returncode == 0, r.stdout + r.stderr)
    rec('A: new code landed', get(engine, 'code.py') == 'x = 2\n')
    rec('A: run copy of the cache kept', get(engine, CACHE) == '{"a": "run"}\n')
    rec('A: no stash entry, no backup left',
        g(engine, 'stash', 'list').stdout == '' and not os.path.exists(os.path.join(engine, '.git', 'dealflow-pre-pull')))


def autostash_conflict(engine, other, dirty_name, dirty_text, up_cache, up_code):
    """Leave the engine in failure mode B: a conflicted autostash pop."""
    put(engine, dirty_name, dirty_text)
    put(engine, 'docs/index.html', 'board v2\n')
    g(engine, 'commit', '-q', '-m', 'refresh: board', '--', 'docs/index.html')
    upstream_change(other, up_cache, up_code)
    return g(engine, 'pull', '--rebase', '--autostash', '-X', 'theirs', 'origin', 'main')


def test_unmerged_cache(tmp):
    engine, other = setup(tmp)
    p = autostash_conflict(engine, other, CACHE, '{"a": "run"}\n', '{"a": "up"}\n', 'x = 2\n')
    rec('B: autostash pop left an unmerged index (failure mode reproduced)', bool(unmerged(engine)), p.stdout[-120:])
    put(engine, 'docs/index.html', 'board v3\n')
    g(engine, 'add', 'docs/index.html')                        # what the bat does before its commit
    rec('B: git commit fails on it', g(engine, 'commit', '-q', '-m', 'x').returncode != 0)
    r = helper(engine, '--ff-only')
    rec('B: safe_pull recovers and exits 0', r.returncode == 0 and 'unmerged ' + CACHE in r.stdout, r.stdout + r.stderr)
    rec('B: index clean', not unmerged(engine))
    rec('B: run copy of the cache kept', get(engine, CACHE) == '{"a": "run"}\n', get(engine, CACHE))
    g(engine, 'add', 'docs/index.html')
    rec('B: commit works again', g(engine, 'commit', '-q', '-m', 'y').returncode == 0)


def test_unmerged_code(tmp):
    engine, other = setup(tmp)
    autostash_conflict(engine, other, 'code.py', 'x = "local"\n', '{"a": "up"}\n', 'x = 2\n')
    rec('C: non-cache conflict reproduced', bool(unmerged(engine)))
    r = helper(engine, '--ff-only')
    rec('C: recovered, file back to HEAD', r.returncode == 0 and not unmerged(engine)
        and get(engine, 'code.py') == 'x = 2\n', r.stdout + r.stderr)
    rec('C: local edit still in git\'s autostash entry (never dropped)', 'autostash' in g(engine, 'stash', 'list').stdout)


def test_rebase_pull_avoids_conflict(tmp):
    engine, other = setup(tmp)
    put(engine, CACHE, '{"a": "run"}\n')
    put(engine, 'docs/index.html', 'board v2\n')
    g(engine, 'commit', '-q', '-m', 'refresh: board', '--', 'docs/index.html')
    upstream_change(other, '{"a": "up"}\n')
    r = helper(engine, '--rebase', '--autostash', '-X', 'theirs')
    rec('D: pre-push pull exits 0 with no unmerged index', r.returncode == 0 and not unmerged(engine), r.stdout + r.stderr)
    rec('D: our commit rebased onto upstream', get(engine, 'docs/index.html') == 'board v2\n'
        and get(engine, 'code.py') == 'x = 2\n')
    rec('D: run copy of the cache kept', get(engine, CACHE) == '{"a": "run"}\n')
    rec('D: no stash entry', g(engine, 'stash', 'list').stdout == '')


def test_dirty_code_still_refuses(tmp):
    engine, other = setup(tmp)
    put(engine, CACHE, '{"a": "run"}\n')
    put(engine, 'code.py', 'x = "wip"\n')                      # someone's uncommitted edit
    upstream_change(other, '{"a": "up"}\n')
    r = helper(engine, '--ff-only')
    rec('E: ff-only still refuses over an uncommitted code edit', r.returncode == 1, r.stdout)
    rec('E: edit and run cache both untouched', get(engine, 'code.py') == 'x = "wip"\n'
        and get(engine, CACHE) == '{"a": "run"}\n')


def test_leftover_backup(tmp):
    engine, _other = setup(tmp)
    bk = os.path.join(engine, '.git', 'dealflow-pre-pull')
    os.makedirs(bk)
    put(bk, CACHE, '{"a": "crashed run"}\n')
    r = helper(engine, '--ff-only')
    rec('F: a backup left by a crash is restored when the file is still at HEAD',
        get(engine, CACHE) == '{"a": "crashed run"}\n' and not os.path.exists(bk), r.stdout)


def main():
    for t in (test_ff_refusal, test_unmerged_cache, test_unmerged_code, test_rebase_pull_avoids_conflict,
              test_dirty_code_still_refuses, test_leftover_backup):
        tmp = tempfile.mkdtemp(prefix='safepull_')
        try:
            t(tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    print('\n%s: %d failed' % ('FAIL' if FAIL else 'PASS', len(FAIL)))
    return 1 if FAIL else 0


if __name__ == '__main__':
    sys.exit(main())
