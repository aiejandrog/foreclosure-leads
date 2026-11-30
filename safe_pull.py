"""git pull for refresh-dealflow.bat that tracked run caches cannot break.

    python -u safe_pull.py --ff-only                        ([0/4])
    python -u safe_pull.py --rebase --autostash -X theirs   (before each push)

The run rewrites tracked caches (CACHES) and never commits them, so they sit modified all night.
Two ways that bites:
  1. `pull --ff-only` refuses the whole pull whenever an incoming commit touches one of them,
     and the run builds with yesterday's code.
  2. `pull --rebase --autostash` re-applies them at the end; if upstream changed the same file the
     pop conflicts, git leaves an UNMERGED index, and every later `git commit` in the run fails.

So: set the dirty caches aside under <git-dir>/dealflow-pre-pull, pull, put the run's copies back
(the run's copy always wins, the same outcome -X theirs aimed for). No `git stash` at all: the stash
stack is shared with every other checkout and session. Before and after the pull, a leftover unmerged
index is resolved: a cache keeps the stashed (run) side, anything else goes back to HEAD - git keeps
its autostash entry when the pop conflicts, so nothing is lost and nothing of ours is dropped.

Exit: the pull's own status (0 ok, 1 refused/offline), or 3 when the rebase stopped half-done and
was aborted here (before the caches go back, because --abort resets the tree).
"""
import os
import shutil
import subprocess
import sys

CACHES = (
    'comps_miss.json', 'fl_lp/broward_doctypes.json', 'geocode_cache.json', 'judgment_dates.json',
    'lp_meta.json', 'lp_sweep_status.json', 'property_types_cache.json',
    'publish_guard_lastgood.json', 'redfin_cache.json', 'sale_history_cache.json',
    'sibling_cases.json', 'stub_folios.json',
)
BK = 'dealflow-pre-pull'


def git(*a):
    return subprocess.run(['git', *a], capture_output=True, text=True, encoding='utf-8', errors='replace')


def log(m):
    print('[safe_pull] ' + m, flush=True)


def gitpath(name):
    return os.path.abspath(git('rev-parse', '--git-path', name).stdout.strip())


def rebase_in_progress():
    return os.path.isdir(gitpath('rebase-merge')) or os.path.isdir(gitpath('rebase-apply'))


def at_head(p):
    return git('diff', '--quiet', 'HEAD', '--', p).returncode == 0


def recover():
    """Resolve an unmerged index left by a conflicted autostash pop."""
    if os.path.exists(gitpath('MERGE_HEAD')) or rebase_in_progress():
        log('merge/rebase in progress - unmerged index left alone')
        return
    stages = {}
    for row in git('ls-files', '-u', '-z').stdout.split('\0'):
        if row:
            meta, path = row.split('\t', 1)
            stages.setdefault(path, set()).add(meta.split()[2])
    for path, st in stages.items():
        if path in CACHES and '3' in st:
            git('checkout', '-q', '--theirs', '--', path)   # stage 3 = the stash = the run's copy
            git('reset', '-q', '--', path)
            how = 'kept the run copy'
        else:
            git('reset', '-q', '--', path)
            if git('cat-file', '-e', 'HEAD:' + path).returncode == 0:
                git('checkout', '-q', 'HEAD', '--', path)
            elif os.path.exists(path):
                os.remove(path)
            how = 'back to HEAD (local edit stays in git\'s autostash entry)'
        log('unmerged %s: %s' % (path, how))


def restore_leftover():
    """A previous call died between aside and restore: put a backup back only if nothing wrote since."""
    bk = gitpath(BK)
    if not os.path.isdir(bk):
        return
    for root, _d, files in os.walk(bk):
        for f in files:
            src = os.path.join(root, f)
            p = os.path.relpath(src, bk).replace(os.sep, '/')
            if at_head(p):
                shutil.copy2(src, p)
                log('leftover backup restored: ' + p)
            else:
                log('leftover backup dropped (file rewritten since): ' + p)
    shutil.rmtree(bk, ignore_errors=True)


def aside():
    bk = gitpath(BK)
    out = git('diff', '--name-only', '-z', 'HEAD', '--', *CACHES).stdout
    saved = [p for p in out.split('\0') if p and os.path.isfile(p)]
    for p in saved:
        dst = os.path.join(bk, p)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(p, dst)
        git('checkout', '-q', 'HEAD', '--', p)
    return saved


def restore(saved):
    bk = gitpath(BK)
    for p in saved:
        shutil.copy2(os.path.join(bk, p), p)
    shutil.rmtree(bk, ignore_errors=True)


def main(args):
    top = git('rev-parse', '--show-toplevel').stdout.strip()
    if not top:
        log('not a git checkout')
        return 1
    os.chdir(top)
    restore_leftover()
    if rebase_in_progress():
        log('rebase left from an earlier run - aborting it')
        git('rebase', '--abort')
    recover()
    saved = aside()
    rc = subprocess.run(['git', 'pull', *args, 'origin', 'main']).returncode
    aborted = rebase_in_progress()
    if aborted:
        git('rebase', '--abort')
    restore(saved)
    recover()
    log('pull rc=%d, caches set aside and restored: %d%s' % (rc, len(saved), ', rebase aborted' if aborted else ''))
    return 3 if aborted else (1 if rc else 0)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
