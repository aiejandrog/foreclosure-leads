"""_recently_emailed_to: maybe-delivered errors hold 72h, pre-connect failures hold nothing (2026-11-29)."""
import sys, os, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import send_server as S
F = []
def ck(n, c):
    print(('  ok   ' if c else '  FAIL ') + n)
    if not c: F.append(n)
def ago(h): return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=h)).isoformat()
rows = [{'ch': 'email', 'to': 'a@x.com', 'ts_utc': ago(40), 'error': 'Connection unexpectedly closed'},
        {'ch': 'email', 'to': 'b@x.com', 'ts_utc': ago(2), 'error': '[Errno 11001] getaddrinfo failed'},
        {'ch': 'email', 'to': 'c@x.com', 'ts_utc': ago(40), 'error': '550 mailbox full'},
        {'ch': 'email', 'to': 'd@x.com', 'ts_utc': ago(2), 'message_id': '<1@x>'}]
S._load_ledger = lambda: rows
ck('dropped mid-send, 40h ago: still held', S._recently_emailed_to('a@x.com'))
ck('DNS failure 2h ago: nothing was sent, not held', not S._recently_emailed_to('b@x.com'))
ck('other error 40h ago: outside 24h, not held', not S._recently_emailed_to('c@x.com'))
ck('a real send 2h ago: held', S._recently_emailed_to('d@x.com'))
print('all passed' if not F else '%d FAILED' % len(F)); sys.exit(1 if F else 0)
