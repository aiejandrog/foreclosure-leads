"""Morning Worker mark replay: one mark delivered live and also buffered to the bridge = one touch.

The board replayed /marks at boot under a fresh id, so a mark it had already applied live wrote a
second touch. Now the worker sends its own mark id to /mark, send_server keeps it, the replay
re-uses it and the board's applied-id set survives the reload. Runs ci_js/worker_mark_replay.js on
the real template, and calls send_server's real /mark handler into a temp dir. Fake case numbers,
no network, nothing sent.   python _workermarkreplaytest.py
"""
import io, json, os, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault('DEALFLOW_DIR', tempfile.mkdtemp(prefix='dfmark'))
sys.path.insert(0, HERE)
import send_server as S  # noqa: E402

fails = 0
r = subprocess.run(['node', os.path.join(HERE, 'ci_js', 'worker_mark_replay.js'),
                    os.path.join(HERE, 'tracker_template.html')], capture_output=True, text=True)
print(r.stdout.strip() or r.stderr.strip())
fails += bool(r.returncode)

tmp = tempfile.mkdtemp(prefix='dfmarksrv')
S.HERE = tmp


class _H(S.Handler):
    def __init__(self, body):
        raw = json.dumps(body).encode('utf-8')
        self.headers = {'Content-Length': str(len(raw))}
        self.rfile = io.BytesIO(raw)
        self.out = None

    def _json(self, status, obj):
        self.out = (status, obj)


for body in ({'c': 'FAKE-2099-000001', 'k': 'callout', 'extra': {'oc': 'na'}, 'mid': '1-4070908800000'},
             {'c': 'FAKE-2099-000002', 'k': 'done', 'extra': None}):
    h = _H(body)
    h._handle_mark()
    fails += h.out[0] != 200
rows = [json.loads(x) for x in open(os.path.join(tmp, 'worker_marks.jsonl'), encoding='utf-8')]
good = rows[0].get('mid') == '1-4070908800000' and 'mid' not in rows[1]
print(('ok   ' if good else 'FAIL ') + '/mark keeps the worker mark id, and writes none when absent')
fails += not good
print('PASS' if not fails else 'FAIL')
sys.exit(1 if fails else 0)
