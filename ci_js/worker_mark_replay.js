// Fake-data regression: a Morning Worker mark that reached the board live AND was buffered to the
// bridge must be applied exactly once when the reloaded board replays /marks.
//   node ci_js/worker_mark_replay.js <repo>/tracker_template.html
// Runs the REAL worker _markBuf (from genMorningWorker), the REAL board workerAct listener and
// _midSeen, and the REAL boot replay block. Fake case numbers, fake bridge, fake localStorage.
// The lead is off-board (not in DATA), so each apply is exactly one pushed touch.
const fs = require('fs');
const tplText = fs.readFileSync(process.argv[2], 'utf8').replace(/\r\n/g, '\n');
const lines = tplText.split('\n');
const a = lines.findIndex(l => l.startsWith('function genMorningWorker('));
let b = a + 1; while (b < lines.length && !/^function /.test(lines[b])) b++;
const wsrc = lines.slice(a, b).map(l => { const m = l.match(/^\s*\+\s*('.*')\s*$/); if (!m) return ''; try { return eval(m[1]); } catch (e) { return ''; } }).join('');
function balanced(src, k, close) {
  for (let j = src.indexOf(close, k); j > 0; j = src.indexOf(close, j + 1)) {
    const s = src.slice(k, j + close.length); try { new Function(s); return s; } catch (e) {}
  }
  throw new Error('unbalanced at ' + k);
}
function fn(src, name) { const k = src.indexOf('function ' + name + '('); if (k < 0) throw new Error('missing ' + name); return balanced(src, k, '}'); }
const markBuf = fn(wsrc, '_markBuf');
const midSeen = fn(tplText, '_midSeen');
const lk = tplText.indexOf("window.addEventListener('message', function(ev){\n  if(!_msgTrusted(ev)) return;\n  var d = ev && ev.data && ev.data.workerAct;");
if (lk < 0) throw new Error('workerAct listener missing');
const listener = balanced(tplText, lk, '});');
const rk = tplText.indexOf("fetch('http://127.0.0.1:8823/marks')");
if (rk < 0) throw new Error('replay block missing');
const replay = balanced(tplText, rk, '.catch(function(){});');

let fails = 0;
const ok = (name, c, info) => { console.log((c ? 'ok   ' : 'FAIL ') + name + (c ? '' : '  ' + JSON.stringify(info))); if (!c) fails++; };

function run() {
  const store = {}, bridge = [], timers = [], handlers = [];
  const localStorage = { getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
  const window = {
    addEventListener: (t, f) => { if (t === 'message') handlers.push(f); },
    postMessage: (data) => handlers.forEach(h => h({ data, source: null })),
  };
  const notes = {};
  const DATA = [{ case: 'FAKE-2099-999999' }];
  // bridge: the same record send_server._handle_mark writes (ts_utc, c, k, extra, mid when sent)
  function fetch(url, opts) {
    if (/\/mark$/.test(url)) {
      const d = JSON.parse(opts.body); const rec = { ts_utc: '2099-01-01T00:00:0' + bridge.length + 'Z', c: d.c, k: d.k, extra: d.extra };
      if (d.mid) rec.mid = String(d.mid).slice(0, 80); bridge.push(rec);
      return Promise.resolve({ ok: true });
    }
    if (/\/marks$/.test(url)) return Promise.resolve({ json: () => Promise.resolve({ ok: true, marks: bridge.slice(), offset: 1 }) });
    return Promise.resolve({ ok: true });                 // /marks/consumed: pretend it was lost
  }
  const env = new Function('window', 'localStorage', 'fetch', 'notes', 'DATA', 'setTimeout', `
    var MARKQ=[]; function _markBanner(){}
    function _msgTrusted(){ return true; } function save(){} function _shareToast(){} function _optLog(){}
    function _nowTS(){ return 'NOW'; } function _today(){ return '2099-01-01'; }
    ${markBuf}
    ${midSeen}
    ${listener}
    return { markBuf: _markBuf, replay: function(){ ${replay} }, reload: function(){ window.__seenMids = undefined; } };
  `)(window, localStorage, fetch, notes, DATA, (f) => timers.push(f));
  return { env, window, notes, bridge };
}
const flush = () => new Promise(r => setImmediate(r));

(async () => {
  const t = run();
  const C1 = 'FAKE-2099-000001', C2 = 'FAKE-2099-000002', C3 = 'FAKE-2099-000003';
  const m = { workerAct: { c: C1, k: 'callout', extra: { oc: 'na', label: 'No answer' } }, _mid: '1-4070908800000' };
  t.window.postMessage(m);                                // delivered live
  ok('live delivery writes one touch', ((t.notes[C1] || {}).touches || []).length === 1, t.notes[C1]);
  t.env.markBuf(m); t.env.markBuf(m);                     // ack lost: buffered twice to the bridge
  t.env.markBuf({ workerAct: { c: C2, k: 'callout', extra: { oc: 'na' } }, _mid: '2-4070908800001' });  // never reached the board
  t.bridge.push({ ts_utc: '2099-01-01T00:00:09Z', c: C3, k: 'callout', extra: { oc: 'na' } });           // older bridge record, no mid
  ok('bridge record carries the worker mark id', t.bridge[0].mid === m._mid, t.bridge[0]);
  t.env.reload(); t.env.replay(); await flush(); await flush();
  ok('replay after reload: live mark still exactly one touch', t.notes[C1].touches.length === 1, t.notes[C1]);
  ok('replay applies a bridge-only mark once', (t.notes[C2] && t.notes[C2].touches.length) === 1, t.notes[C2]);
  ok('replay applies an id-less legacy mark', (t.notes[C3] && t.notes[C3].touches.length) === 1, t.notes[C3]);
  t.env.reload(); t.env.replay(); await flush(); await flush();   // /marks/consumed was lost: same feed again
  ok('second replay of the same feed adds nothing for id-carrying marks',
    t.notes[C1].touches.length === 1 && t.notes[C2].touches.length === 1, [t.notes[C1], t.notes[C2]]);
  console.log(fails ? 'FAIL worker_mark_replay' : 'PASS worker_mark_replay');
  process.exit(fails ? 1 : 0);
})().catch(e => { console.log('FAIL ' + e.message); process.exit(1); });
