"""Pillar 2 (roadmap to 9) — RESILIENCE. Tell us when DEALFLOW breaks instead of it rotting silently.

Run standalone (`python healthcheck.py`) or from refresh-dealflow.bat after a build. It checks the two
things that fail quietly: (1) the data we shipped is sane, and (2) every upstream source is still alive.
Prints a PASS/WARN/FAIL report, writes health.json (baked into the site header), exits non-zero on any FAIL.
"""
import json, os, re, sys, time
import requests
import skiptrace_health

HERE = os.path.dirname(os.path.abspath(__file__))
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36'
R = []   # (level, name, detail)   level: PASS | WARN | FAIL

def add(level, name, detail=''):
    R.append((level, name, detail))

def load(fn):
    p = os.path.join(HERE, fn)
    if not os.path.exists(p): return None
    try: return json.load(open(p, encoding='utf-8'))
    except Exception: return None

# ---- am I the runner? -------------------------------------------------------------------------
# ADDED 2026-08-26, after this check lied to a reader on the desktop.
#
# Half of what healthcheck measures comes from GITIGNORED worker ledgers -- leads_final.json,
# skiptrace_results.json, worker_notes.json. Git does not carry them (MACHINE-HANDOFF §3), so on any
# box that is not the armed runner they are frozen at whatever snapshot was last hand-copied there,
# while the repo keeps pulling fresh commits from the machine that IS running.
#
# The report did not know the difference. Run on the desktop 2026-08-26 it printed
# "skiptrace freshness FAIL -- the nightly skiptrace is not running", stated as a fact about the
# system. The nightly skiptrace was running fine on the laptop and had exited 0 both preceding
# nights; the desktop's copy was simply 6 days old because the desktop is not the runner. Two of the
# two FAILs in that report were this artifact. A resilience check whose whole job is "tell us when
# it breaks instead of rotting silently" cannot also invent outages -- that is how a reader learns
# to discount the report, which is the exact failure the ping() retry logic above was written to
# prevent.
#
# Levels are deliberately NOT downgraded here. healthcheck is a publish gate; softening a FAIL on a
# heuristic risks masking a real one on the real runner. This only labels.
def _is_runner():
    """(bool, reason). False when this checkout's worker ledgers cannot describe the live system."""
    # 1) The pipeline logs are gitignored, so they exist only where the pipeline has actually run.
    #    None of them present == this box has never run a refresh, full stop.
    if not any(os.path.exists(os.path.join(HERE, f))
               for f in ('leads-run.log', 'phones-run.log', 'cloud-run.log')):
        return False, 'no pipeline log on this machine — it has never run a refresh here'
    # 2) Otherwise compare the published board's last COMMIT against when this box last RAN.
    #
    #    FIXED 2026-09-18 — this measured "last ran" from leads_final.json's mtime, and that is not
    #    when the box ran, it is when the box last SCRAPED SUCCESSFULLY. The two come apart exactly
    #    when something is wrong. On 09-14/16/17 the laptop had no DNS at 05:30, the scrape died in
    #    seconds, leads_final.json stayed frozen at 09-13 — and the later jobs kept rebuilding and
    #    committing the board from that stale file. So the gap grew past 2 days and this printed
    #    "!! NOT THE RUNNER — another machine is the runner" on the machine that was, in fact, the
    #    only runner. A watchdog that accuses the healthy box of being the wrong box during an
    #    outage sends whoever reads it hunting the wrong machine, which is worse than silence.
    #
    #    The pipeline logs are the honest clock: every runner appends to one on EVERY run, whether
    #    the night worked or not, so their mtime says "this box ran" without also asserting "and it
    #    succeeded". A box that genuinely is not the runner still has stale logs and is still
    #    caught. Uses the newest of the three, since not every job writes every log.
    try:
        import subprocess
        out = subprocess.run(['git', 'log', '-1', '--format=%ct', '--', 'docs/index.html'],
                             cwd=HERE, capture_output=True, text=True, timeout=15)
        committed = int((out.stdout or '0').strip() or 0)
        ran = max((os.path.getmtime(os.path.join(HERE, f))
                   for f in ('leads-run.log', 'phones-run.log', 'cloud-run.log')
                   if os.path.exists(os.path.join(HERE, f))), default=0)
        gap_d = (committed - ran) / 86400.0
        if committed and ran and gap_d > 2:
            return False, (f'the published board was committed {gap_d:.0f}d after this box last '
                           f'ran the pipeline — another machine is the runner')
    except Exception:
        pass
    return True, ''


IS_RUNNER, _NOT_RUNNER_WHY = _is_runner()
_STALE_NOTE = '' if IS_RUNNER else '  [stale local copy — this box is not the runner]'

_SRC_DOWN = []          # names of sources that failed every retry — used for the systemic rule below

def ping(name, fn, tries=3):
    """Probe an upstream source. RETRIES before believing it is down, and records a single failure as
    a WARN rather than a FAIL.

    A county website blipping for 400ms at 6am is not a reason to fail the nightly build and email
    the owner — and doing so is precisely what trained the owner to ignore the emails while a real
    week-long outage went unnoticed. One source down is noise; TWO OR MORE down at once is a real
    signal (egress blocked, DNS, a shared CDN) and only that escalates to FAIL, below."""
    t = time.time(); last = ''
    for i in range(tries):
        try:
            ok, note = fn()
            if ok:
                add('PASS', name, f'{note} ({int((time.time()-t)*1000)}ms)')
                return
            last = note
        except Exception as e:
            last = str(e)[:60]
        if i < tries - 1:
            time.sleep(2 * (i + 1))                       # 2s, then 4s — ride out a momentary blip
    _SRC_DOWN.append(name)
    add('WARN', name, f'{last} — unreachable after {tries} tries ({int((time.time()-t)*1000)}ms)')

# ---- 1. the data we shipped -------------------------------------------------------------------
leads = load('leads_final.json')
if not leads:
    add('FAIL', 'leads_final.json', 'missing or unreadable — the site cannot be built')
else:
    n = len(leads)
    # SCOPED LABEL. This file is the Miami-Dade AUCTION pipeline only. The board merges Broward,
    # Palm Beach and lis pendens on top of it and ships ~1,900 -- so a bare "lead count: 367" read
    # like the whole system was five times smaller than it is. Every ledger number below inherits
    # this scope; chk_shipped() reports what actually went out.
    add('FAIL' if n < 20 else 'PASS', 'lead count (MD auction pipeline)', f'{n} leads')
    tiers = {t: sum(1 for r in leads if r.get('tier') == t) for t in ('A', 'B', 'C')}
    add('PASS', 'tier split', f"A={tiers['A']} B={tiers['B']} C={tiers['C']}")
    withval = sum(1 for r in leads if (r.get('market_value') or 0) > 0)
    pct = round(withval / n * 100)
    add('FAIL' if pct < 55 else 'WARN' if pct < 75 else 'PASS', 'enriched (has value)', f'{pct}% ({withval}/{n})')
    fc = [r for r in leads if r.get('sale_type') != 'TD']
    withpl = sum(1 for r in fc if (r.get('plaintiff') or '').strip())
    add('WARN' if fc and withpl / len(fc) < 0.7 else 'PASS', 'FC case data (plaintiff)',
        f'{round(withpl/len(fc)*100) if fc else 0}% of FC')
    soon = sum(1 for r in leads if 0 <= (r.get('days_to_auction') or -1) <= 45)
    add('PASS', 'auctions within 45d', f'{soon} leads')

# ---- 2. lien-chain coverage (the ONE gap the deal desk still hunts by hand) --------------------
# A lead is CHECKED when a source actually read its records (conf ok/low/bd) — NOT when it merely has
# a row (a conf='none' entry means the search failed/was blocked, so it's an UNCHECKED lead the caller
# would still have to pull by hand). Coverage is measured per county across all three feeds:
#   Miami-Dade -> records_liens.py (2Captcha/Turnstile)   Broward -> broward_liens.py (AcclaimWeb)
#   Palm Beach -> palmbeach_liens.py (Landmark, 2Captcha v2) + batchdata_liens.py legacy cache
# (2026-08-11: palmbeach_liens.json was never in this load list, so PB coverage was understated
# and the old "Palm Beach has no free path" FAIL exemption below outlived its truth.)
_md   = load('records_liens.json') or {}
_bro  = load('broward_liens.json') or {}
_pb   = load('palmbeach_liens.json') or {}
_bd   = load('batchdata_liens.json') or {}
def _checked(d):
    # ok/low/bd = priced chains. Since the 2026-08-17 PB restatement, 'unpriced' (mortgages counted,
    # amounts unpublished by Landmark) and RESTATED 'none' (searched, genuinely no mortgage found —
    # carries chain_note/mtg_recorded) are also COMPLETED checks: the records were read and the
    # caller does not need to hand-pull the county. Bare legacy 'none' (no restatement marks) still
    # means failed/blocked and stays unchecked.
    out = set()
    for c, v in d.items():
        conf = v.get('conf')
        if conf in ('ok', 'low', 'bd', 'unpriced'):
            out.add(c)
        elif conf == 'none' and ('chain_note' in v or 'mtg_recorded' in v):
            out.add(c)
    return out
_chk = _checked(_md) | _checked(_bro) | _checked(_pb) | _checked(_bd)
_cty_tot, _cty_cov = {}, {}
for _fn, _ck in (('leads_final.json', 'Case #'), ('broward_leads.json', 'case'), ('palmbeach_leads.json', 'case')):
    for _r in (load(_fn) or []):
        _case = str(_r.get(_ck) or '')
        if not _case:
            continue
        _cy = (_r.get('county') or 'MIAMI-DADE').upper().split()[0]   # MIAMI / BROWARD / PALM
        _cty_tot[_cy] = _cty_tot.get(_cy, 0) + 1
        if _case in _chk:
            _cty_cov[_cy] = _cty_cov.get(_cy, 0) + 1
if _cty_tot:
    # COLD-CACHE GUARD. Every lien cache here is gitignored and lives only in the CI cache, and CI has
    # no 2Captcha key, so it cannot regenerate Miami-Dade chains itself. When the cache misses (evicted
    # after 7 idle days, or orphaned because the actions/cache path list changed and moved the version
    # hash), EVERY county reads 0 — which is an infrastructure condition, not a data regression.
    # Failing there used to fail the job, which SKIPPED the cache save, which guaranteed the next run
    # missed too: a spiral that ran 2026-07-20 -> 07-26 and could not self-heal. Warn loudly, stay
    # green, let the save step re-seed the cache, and let the next run come back clean.
    _cold = (sum(_cty_cov.values()) == 0)
    if _cold:
        add('WARN', 'lien cache', 'COLD — no chains restored (cache miss/evicted). '
                                  'Re-seeds from this run; next run should read normally.')
    for _cy in sorted(_cty_tot):
        _t, _c = _cty_tot[_cy], _cty_cov.get(_cy, 0)
        _pct = round(100 * _c / _t) if _t else 0
        # PALM's old FAIL exemption is retired: palmbeach_liens.py exists, so a low % there is a
        # scraper/coverage problem like any other county, not a funding call.
        _lvl = 'PASS' if _pct >= 60 else ('WARN' if _pct >= 25 or _cold else 'FAIL')
        _tail = ' — run palmbeach_liens.py to lift' if _cy == 'PALM' and _pct < 60 else ''
        if _cold: _tail = ' — cold cache, not a coverage regression'
        add(_lvl, f'lien coverage · {_cy}', f'{_c}/{_t} checked ({_pct}%){_tail}')
    _surv2 = sum(1 for v in list(_md.values()) + list(_bro.values()) if v.get('open_count', 0) >= 2)
    add('PASS', 'surviving-2nd flags', f'{len(_chk)} leads checked total, {_surv2} with a possible surviving 2nd')
else:
    # No lead files at all — nothing was checkable. (This clause sat orphaned on the LP-freshness
    # try/except below for a while, firing a bogus WARN on every CLEAN run instead.)
    add('WARN', 'recorded-lien coverage', 'none yet — run records_liens.py / broward_liens.py')

# ---- 2b. LIS PENDENS FRESHNESS (the alarm that was missing twice) ------------------------------
# The LP sweeper died silently at the Turnstile migration and NOTHING noticed for 33 days — the
# "just filed" lane ran on month-old filings, printed as present-tense fact in door books. New
# filings land every business day in a county this size, so a stale newest-date is never normal:
#   > 7 days  -> FAIL (sweeper is dead or blocked; the pre-foreclosure lane is lying about itself)
#   > 3 days  -> WARN (long weekend tolerance)
# Weekends don't excuse 7 days. If lis_pendens.json is missing entirely that's the same FAIL.
try:
    import datetime as _dt
    _lp = load('lis_pendens.json') or []
    _lpd = []
    for _x in (_lp if isinstance(_lp, list) else []):
        try:
            _m, _d2, _y = str(_x.get('date') or '').split('/')
            _lpd.append(_dt.date(int(_y), int(_m), int(_d2)))
        except Exception:
            pass
    if not _lpd:
        add('FAIL', 'LP freshness', 'lis_pendens.json missing/empty/undated — sweep never ran')
    else:
        _age = (_dt.date.today() - max(_lpd)).days
        _lvl = 'FAIL' if _age > 7 else ('WARN' if _age > 3 else 'PASS')
        add(_lvl, 'LP freshness', f'newest filing {max(_lpd).isoformat()} ({_age}d old, {len(_lp)} records)'
            + (' — run lis_pendens.py, the sweeper is stale' if _lvl != 'PASS' else ''))
except Exception as _e:
    add('WARN', 'LP freshness', f'check errored: {str(_e)[:80]}')

# ---- 2c. SKIPTRACE PIPELINE (caught late on 2026-08-17: the run stopped at 95/100 on the wrong
# budget cap and only the operator noticed, days of "feels stale" later). Two silent failure modes:
# the nightly stops running at all, or it stops EARLY mid-run (budget/wall) while still exiting
# in a way the bat ignores. Both must surface here, not in a 1MB log. --------------------------------
try:
    import datetime as _dt2
    _str = load('skiptrace_results.json') or {}
    _tds = []
    for _v in _str.values():
        try:
            _tds.append(_dt2.date.fromisoformat(str(_v.get('traced') or '')))
        except Exception:
            pass
    # "the nightly skiptrace is not running" is a claim about the SYSTEM. Only the runner is
    # entitled to make it — everywhere else an old trace date just means an old copy. And on the
    # runner a stale date is not, by itself, that claim: 2026-09-18 through 09-24 the nightly ran
    # and Tracerfy refused it for credits, and this line said the job was not running. The latest
    # run slice of the two logs, and the free balance probe, pick the reason. The probe fails soft.
    _st_logs = skiptrace_health.latest_skiptrace_logs(HERE) if IS_RUNNER else ''
    _st_bal = skiptrace_health.probe_tracerfy_balance()
    # PAID SKIP-TRACE RETIRED (2026-11-29, Alejandro: "no tracefy no batch data just whitepages with callmode
    # on find a number"). Phones now come from Whitepages pages pasted into Call Mode, so a stale Tracerfy
    # date is the plan, not a fault: it FAILed every night and set the run's rc=4, hiding real breaks.
    # Re-arms itself if paid tracing is switched back on (DEALFLOW_PAID=1).
    if _tds and os.environ.get('DEALFLOW_PAID', '') != '1':
        add('PASS', 'skiptrace freshness', 'paid skip-trace retired 2026-11-29 (numbers via Whitepages in Call Mode '
            'Find a number); last paid trace %s, %d cached' % (max(_tds).isoformat(), len(_str)))
    elif _tds:
        _sage = (_dt2.date.today() - max(_tds)).days
        skiptrace_health.report_skiptrace_health(
            add, age_days=_sage, when_iso=max(_tds).isoformat(), cached=len(_str),
            is_runner=IS_RUNNER, stale_note=_STALE_NOTE, log_text=_st_logs, balance=_st_bal)
    else:
        add('WARN', 'skiptrace freshness', 'no dated traces in skiptrace_results.json')
        _bw = skiptrace_health.tracerfy_balance_warning(_st_bal)
        if _bw:
            add(*_bw)
    _rl = os.path.join(HERE, 'leads-run.log')
    if os.path.exists(_rl):
        _log = open(_rl, encoding='utf-8', errors='replace').read()
        # the run HEADER, not any 'REFRESH ': the tail's 'REFRESH ENDED rc=' line would cut to nothing
        _cut = _log.rfind('==================== REFRESH ')   # most recent run only — old stops are history
        _tail = _log[_cut:] if _cut >= 0 else _log[-120000:]
        if 'DAILY BUDGET REACHED' in _tail:
            add('WARN', 'skiptrace early stop', 'last run stopped mid-queue on a budget cap — '
                'leads left untraced today. Tracerfy is prepaid; raise TRACERFY_DAILY_CAP if this repeats.')
        if 'WALLED: hit the block twice' in _tail:
            add('WARN', 'TPS free path', 'truepeoplesearch is walled (stale cookies) — tracerfy covers '
                'the gap on its next run, but the free path needs a manual cookie re-export to revive.')
except Exception as _e:
    add('WARN', 'skiptrace pipeline', f'check errored: {str(_e)[:80]}')
# ---- callable-contact coverage: is there a PERSON + a number on every property? -----------------
# Two metrics: an auto-filled PHONE (the ideal), and at minimum a named PERSON to call (a human owner
# always is one; an LLC counts only once llc_officers.py resolves its Sunbiz officer — otherwise the
# row is a company shell with just the free People links). The gap the deal desk feels = shell LLCs.
import re as _re
phones = load('skiptrace_results.json') or {}
_ph_cases = {c for c, v in phones.items() if v.get('phones')}
_off = load('llc_officers.json') or {}
_off_named = {c for c, v in _off.items() if [p for p in (v.get('officers') or []) if p and p.get('n')]}
# strict corporate — a nameless shell. TRUST/ESTATE are excluded on purpose: they name a trustee in
# the owner string (e.g. "WILLIAMS, VIRGINIA TRS"), so they ARE a person to call, not a shell.
_CO = _re.compile(r'\b(LLC|CORP|INC|COMPANY|HOLDINGS|LP|LTD|GROUP|PROPERT|INVEST|REALTY|CAPITAL|VENTURES)\b', _re.I)
_cl = []
for _fn, _ck in (('leads_final.json', 'Case #'), ('broward_leads.json', 'case'), ('palmbeach_leads.json', 'case')):
    for _r in (load(_fn) or []):
        _c = str(_r.get(_ck) or '')
        if _c:
            _cl.append((_c, (_r.get('owners') or _r.get('owner') or '')))
_tot = len(_cl) or 1
_hasphone = sum(1 for _c, _o in _cl if _c in _ph_cases)
_shell = [_c for _c, _o in _cl if _CO.search(_o.split(';')[0]) and _c not in _off_named and _c not in _ph_cases]
_human = len(_cl) - len(_shell)
_pph, _phum = round(100 * _hasphone / _tot), round(100 * _human / _tot)
add('PASS' if _pph >= 60 else 'WARN', 'auto-phone coverage', f'{_hasphone}/{len(_cl)} have a dialable number ({_pph}%)')
add('PASS' if _phum >= 90 else 'WARN', 'human-contact coverage',
    f'{_human}/{len(_cl)} name a person to call ({_phum}%)' + (f'; {len(_shell)} shell LLCs left — run llc_officers.py' if _shell else ''))
# llc_officers.py stops and records `blocked` when Sunbiz answers with a challenge page instead of
# data (2026-09-29). Without this line the shell-LLC count above just stops moving, silently.
_los = load('llc_officers_status.json') or {}
if _los.get('blocked'):
    add('WARN', 'Sunbiz officer lookup',
        f"BLOCKED at {_los.get('ts', '?')} ({str(_los['blocked'])[:80]}) — officer enrichment is not running")
# geocode coverage — lat/lng per lead is what the origin-anchored door route + Near-home filter need;
# a lead with no coordinates silently drops out of both, so watch it like the other coverages.
_geo = load('geocode_cache.json') or {}
_geoc = sum(1 for _c, _o in _cl if (_geo.get(_c) or {}).get('lat'))
_gpct = round(100 * _geoc / _tot)
add('PASS' if _gpct >= 70 else 'WARN', 'geocode coverage', f'{_geoc}/{len(_cl)} have lat/lng for map+route ({_gpct}%); run geo_enrich.py' if _gpct < 100 else f'{_geoc}/{len(_cl)} geocoded')

# ---- 2b. RETROACTIVITY WATCHDOG (2026-07-20) --------------------------------------------------
# Every enrichment "rule" must keep applying to future scrapes, not just today's. If a pipeline
# step silently breaks, its coverage on the merged board crashes toward 0 — this catches that and
# turns the daily workflow RED (which emails the owner) BEFORE the site quietly loses the feature.
# Floors sit well under the achievable rate so normal day-to-day variance never false-alarms; a
# real break (a step that stopped running / a source that changed shape) trips them. Uses the same
# merged board make_tracker publishes, so it measures what actually reaches the site.
def _all_leads():
    out = list(leads or [])
    for fn in ('broward_leads.json', 'palmbeach_leads.json'):
        d = load(fn)
        if isinstance(d, list):
            out += d
    return out

def _pct(hits, tot):
    return round(hits / tot * 100) if tot else 0

def _rule(name, pct, floor, detail):
    # TWO-TIER teeth (the watchdog used to WARN only — the workflow stayed green and NOBODY got
    # emailed, i.e. exactly the silent failure this section exists to catch). Below HALF the floor
    # = the enrichment step died = FAIL -> non-zero exit -> red workflow -> GitHub's failure email.
    # Between half-floor and floor = a dip worth seeing in the log, not worth a 2am page.
    lvl = 'FAIL' if pct < floor / 2 else ('WARN' if pct < floor else 'PASS')
    add(lvl, name, f'{detail} (floor {floor}%, page under {floor // 2}%)')

_ALL = _all_leads()
if _ALL:
    N = len(_ALL)
    # property type (dor_desc) — MD via PA, BW/PB via property_types.py
    dor = _pct(sum(1 for r in _ALL if (r.get('dor_desc') or '').strip()), N)
    _rule('RULE: property-type coverage', dor, 40, f'{dor}% carry dor_desc')
    # listing status (zstatus) — listing_status.py; should be near-total since NO-ADDR counts
    zst = _pct(sum(1 for r in _ALL if (r.get('zstatus') or '').strip()), N)
    _rule('RULE: listing-status coverage', zst, 70, f'{zst}% carry zstatus')
    # ARV comps — comps.py (all 3 counties); comps.json is the source of truth
    comps = load('comps.json') or {}
    arv = _pct(sum(1 for r in _ALL if comps.get(r.get('case') or r.get('Case #'))), N)
    _rule('RULE: ARV-comp coverage', arv, 30, f'{arv}% have comps')
    # Redfin Estimate — redfin_value.py sidecar. rfval never lands in the lead files (it's a
    # build-time post-pass merge), so measure the CACHE against folio-carrying leads. Redfin indexes
    # fewer parcels than Zillow, so the floor is lower; WARN-tier — a blocked cloud run is expected
    # and the local nightly backfills. Denominator is leads with a resolvable folio.
    _rf = load('redfin_cache.json') or {}
    _rf_ok = {k for k, v in _rf.items() if isinstance(v, dict) and int(v.get('v') or 0) > 0}
    _folioed = [re.sub(r'\D', '', str(r.get('folio') or r.get('Folio') or '')) for r in _ALL]
    _folioed = [f for f in _folioed if f]
    rfp = _pct(sum(1 for f in _folioed if f in _rf_ok), len(_folioed))
    _rule('RULE: redfin-estimate coverage', rfp, 20, f'{rfp}% of folio leads carry a Redfin Estimate')
    # sale-history survival count — sale_history.py (Miami-Dade docket). Measured against MD leads only
    # (BW/PB use the filing-year proxy), so a drop toward 0 means the OCS docket enrich stopped running.
    md = [r for r in _ALL if re.match(r'\d{4}-\d+-\w+-\d+', str(r.get('Case #') or r.get('case') or '')) and (r.get('sale_type') or r.get('st')) != 'TD']
    surv = _pct(sum(1 for r in md if r.get('saleSurv') is not None or r.get('sale_survived') is not None), len(md))
    _rule('RULE: sale-history coverage (MD)', surv, 60, f'{surv}% of MD FC leads scored')
    # per-parcel tax deep-link — county_leads.py / foreclosure_leads.py from the folio.
    # MD raw leads carry it as tax_url, county files as tax — check both so the measure is honest.
    def _deep(r):
        t = r.get('tax') or r.get('tax_url') or ''
        return '/parcels/' in t or 'ParcelID' in t
    withfolio = [r for r in _ALL if (r.get('folio') or r.get('Folio'))]
    tax = _pct(sum(1 for r in withfolio if _deep(r)), len(withfolio))
    _rule('RULE: tax deep-link coverage', tax, 55, f'{tax}% of folio leads')
    # COMPLIANCE INTEGRITY (2026-07-21 hole): the cache knew 67 active §362 stays while a published
    # build carried ZERO — every one an outreach-enabled federal landmine. If the cache says stays
    # exist but the merged board carries none, the compliance layer got stripped somewhere between
    # cache and build. That is never a WARN.
    _shraw = load('sale_history_cache.json')
    if not isinstance(_shraw, dict) or not _shraw:
        # The rule below compares against the cache, so a bad cache skipped it with no word at all
        # (and a JSON list crashed on .values()). WARN, not FAIL: the build that just ran holds every
        # Miami-Dade lead on a bad cache (hold_miami_on_bad_stay_cache, bk-bake alert), and blocking
        # the publish would keep yesterday's LESS-held board live. (2026-09-29)
        add('WARN', 'RULE: §362 stay data readable',
            'sale_history_cache.json is missing, unreadable or empty - the board holds every '
            'Miami-Dade lead; restore sale_history_cache.json.bak')
    _shc = _shraw if isinstance(_shraw, dict) else {}
    cache_act = sum(1 for e in _shc.values() if isinstance(e, dict) and e.get('a'))
    lead_act = sum(1 for r in _ALL if r.get('sale_bk_active') or r.get('saleBkAct'))
    # The count above is the LEAD FILES, not the build — this rule was named for an artifact it
    # never opened. Read the published board's own coverage marker so the chain is measured end to
    # end: cache -> lead files -> BOARD. And a partial strip is a hole too: the old test was
    # `lead_act == 0`, so 77 stays collapsing to 3 passed clean.
    board_act = None
    try:
        _p = os.path.join(HERE, 'docs', 'index.html')
        _m = re.search(r'DEALFLOW-COVERAGE (\{.*?\})', open(_p, encoding='utf-8', errors='replace').read(4000))
        if _m:
            board_act = json.loads(_m.group(1)).get('bkstay')
    except Exception:
        board_act = None
    if cache_act:
        _detail = f'cache {cache_act} -> leads {lead_act} -> board {board_act if board_act is not None else "?"}'
        if lead_act == 0 or board_act == 0:
            add('FAIL', 'RULE: §362 stay flags reach the build', _detail + ' — STRIPPED')
        elif board_act is None:
            # An older build has no bkstay key. Do not fail on a missing measurement, but do not
            # report a pass we did not make either.
            add('WARN', 'RULE: §362 stay flags reach the build',
                _detail + ' — board count unavailable (rebuild to publish it)')
        elif board_act < lead_act * 0.5:
            add('FAIL', 'RULE: §362 stay flags reach the build',
                _detail + ' — over half the stays vanished between leads and board')
        else:
            add('PASS', 'RULE: §362 stay flags reach the build', _detail)

# ---- 2b. ENTITY CLAIM ---------------------------------------------------------------------------
# Twice the company name was asserted to homeowners without anyone reading the register, and the
# second time it reached the PUBLIC board. entity.py now gates the suffix on a Sunbiz verdict, but
# this check deliberately does NOT trust that: it scans the BUILT ARTIFACT for the assertion.
# Auditing known code paths is what missed six leaks on 2026-08-23 -- two letterhead fallbacks, the
# quit-claim deed grantee, and a second fictitious entity on the door-step identity card. Checking
# the output cannot be fooled by a path nobody remembered.
def chk_entity():
    try:
        import entity
    except Exception as e:
        add('WARN', 'entity claim', f'entity.py unavailable ({e})')
        return
    raw = (entity.sender().get('llc') or '').strip()
    if not raw:
        add('WARN', 'entity claim', 'no company name set in sender.json')
        return
    st, ok = entity.status(), entity.verified()
    if ok:
        add('PASS', 'entity claim', f"{st.get('matched') or raw} ACTIVE doc={st.get('doc') or '?'}")
    elif st.get('error'):
        # A failed lookup is not an absence. Since 2026-09-29 Sunbiz serves curl a Cloudflare
        # challenge, and this line used to read that as "not verified (never checked)".
        add('WARN', 'entity claim',
            f"{raw} Sunbiz LOOKUP FAILED ({str(st.get('error'))[:80]}) — suffix withheld; "
            f"no daily run lifts this until Sunbiz answers entity_check.py again")
    else:
        add('WARN', 'entity claim',
            f"{raw} not verified ({st.get('status') or 'never checked'}) — suffix withheld; run entity_check.py")

    # The assertion guard. If the published board carries the full entity string while the register
    # cannot substantiate it, something bypassed entity.py — block the publish.
    idx = os.path.join(HERE, 'docs', 'index.html')
    if not ok and os.path.exists(idx):
        # FAIL-CLOSED. The first cut of this used io.open() without importing io; the NameError was
        # swallowed by a bare except and the guard reported PASS over a board that DID carry the
        # claim. A compliance guard that cannot read its artifact must never report clean.
        try:
            with open(idx, encoding='utf-8', errors='replace') as f:
                leaked = f.read().count(raw)
        except Exception as e:
            add('FAIL', 'entity claim in published board',
                f'could not read docs/index.html to check for an unsubstantiated entity claim '
                f'({type(e).__name__}: {e}) — refusing to report clean')
            return
        if leaked:
            add('FAIL', 'entity claim in published board',
                f'{leaked} occurrence(s) of "{raw}" in docs/index.html while UNVERIFIED — '
                'a surface is bypassing entity.py')
        else:
            add('PASS', 'entity claim in published board', 'no unsubstantiated entity claim')

chk_entity()

# ---- 3. upstream sources still alive ----------------------------------------------------------
def chk_shipped():
    """What the PUBLISHED board actually carries, from its own coverage marker.

    Every other ledger number here comes from leads_final.json -- the Miami-Dade auction pipeline,
    367 rows. The board merges Broward, Palm Beach and lis pendens on top and ships ~1,900. So the
    health report described one input file while the business ran on something five times larger,
    and nothing reconciled the two.

    make_tracker bakes DEALFLOW-COVERAGE into docs/index.html as a plaintext, greppable census for
    exactly this reason -- it can be read without decrypting the payload. Nothing was reading it.
    """
    p = os.path.join(HERE, 'docs', 'index.html')
    if not os.path.exists(p):
        add('FAIL', 'shipped board', 'docs/index.html not built')
        return
    try:
        head = open(p, encoding='utf-8', errors='replace').read(4000)
        m = re.search(r'DEALFLOW-COVERAGE (\{.*?\})', head)
        if not m:
            add('WARN', 'shipped board', 'no DEALFLOW-COVERAGE marker — built by an older make_tracker?')
            return
        cov = json.loads(m.group(1))
    except Exception as e:
        add('WARN', 'shipped board', 'coverage marker unreadable (%s)' % e)
        return
    shipped = int(cov.get('leads') or 0)
    add('FAIL' if shipped < 100 else 'PASS', 'shipped board · leads',
        '%d leads published (built %s)' % (shipped, cov.get('built', '?')))
    if shipped:
        ph = int(cov.get('phones') or 0)
        add('WARN' if ph / shipped < 0.35 else 'PASS', 'shipped board · dialable',
            '%d/%d carry a phone (%d%%)' % (ph, shipped, round(ph / shipped * 100)))
        # A lead counts when ANY free value source landed: comps ARV, Redfin, Zestimate,
        # or county just/market. Builds that publish `valued` (the union) are read that way.
        # An older board has only the three single-source counters, and those stay on the
        # max-of-one reading — reporting a union the page never measured would hide a gap.
        import value_join as _vj
        val, _vdetail = _vj.valued_detail(cov, shipped)
        add('WARN' if val / shipped < 0.20 else 'PASS', 'shipped board · valued', _vdetail)


def _index_file_texts(root, paths):
    """Text of each path as git has it in the index (staged, or HEAD when nothing is staged).

    A working-tree edit is not included. The nightly publish runs on a laptop that also holds
    local caches; reading those files from disk let a cache edit fail the committed-secrets
    check and block the publish. `git cat-file --batch` of `:<path>` is the index blob.
    """
    import subprocess
    if not paths:
        return []
    proc = subprocess.Popen(['git', 'cat-file', '--batch'], cwd=root,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    req = ''.join(':%s\n' % p for p in paths).encode()
    out, _err = proc.communicate(req, timeout=60)
    texts, i = [], 0
    while i < len(out):
        nl = out.find(b'\n', i)
        if nl < 0:
            break
        header = out[i:nl].decode('utf-8', 'replace')
        i = nl + 1
        parts = header.split()
        if len(parts) >= 2 and parts[-1] == 'missing':
            texts.append(None)
            continue
        if len(parts) < 3:
            break
        size = int(parts[-1])
        body = out[i:i + size]
        i += size
        if i < len(out) and out[i:i + 1] == b'\n':
            i += 1
        texts.append(body.decode('utf-8', 'ignore'))
    if len(texts) != len(paths):
        raise RuntimeError('index read returned %d bodies for %d paths' % (len(texts), len(paths)))
    return texts


def chk_committed_secrets():
    """No live access code may sit in a file git actually tracks.

    Found 2026-08-26: _eq30test.py and _hangertest.py are tracked (via ! negations in .gitignore)
    and each hardcoded a real DEALFLOW-xxxxxxxx code. This repo is PUBLIC, and that code decrypts
    the published board -- 1,928 leads with names, addresses and phone numbers. The payload
    encryption was working the whole time; the key was committed next to it.

    Reads the codes from the gitignored site.codes and greps the tracked file list for each. It
    cannot see history -- a code already pushed stays pushed and has to be ROTATED, not deleted.
    """
    import subprocess
    codes = []
    p_codes = os.path.join(HERE, 'site.codes')
    have_codes = os.path.exists(p_codes)
    if have_codes:
        try:
            for line in open(p_codes, encoding='utf-8'):
                m = re.search(r'(DEALFLOW-[A-Z0-9]{6,})', line)
                if m:
                    codes.append(m.group(1))
        except Exception as e:
            add('WARN', 'committed secrets', 'site.codes unreadable (%s)' % e)
            have_codes = False
    # SHAPE SCAN, even with no site.codes (2026-09-25): a code that was pasted into a tracked file
    # by another machine is invisible to the exact-match check above when THIS box's site.codes
    # differs or is absent (the 2026-09-03 leak was exactly that -- a code in MACHINE-HANDOFF.md).
    # A live code is DEALFLOW- plus 8 symbols with at least one digit; DEALFLOW-COVERAGE /
    # DEALFLOW-STATUS and friends are all-letter words and do not match.
    _shape = re.compile(r'\bDEALFLOW-(?=[A-Z0-9]{8}\b)(?=[A-Z]*\d)[A-Z0-9]{8}\b')
    # Skip-traced phone numbers next to owner names in a tracked JSON: the other leak class
    # (pre_foreclosure_doors.json, 2026-09-01). Public-record names are one thing; bought phones
    # are not public record.
    _phone_row = re.compile(r'"(?:ph|phone|phones?)"\s*:\s*\[?\s*"\d{10}"')
    try:
        tracked = subprocess.run(['git', 'ls-files'], cwd=HERE, capture_output=True,
                                 text=True, timeout=30).stdout.split()
    except Exception as e:
        add('WARN', 'committed secrets', 'git ls-files failed (%s)' % e)
        return
    files = [f for f in tracked if not f.startswith('docs/') and f != 'healthcheck.py']
    try:
        bodies = _index_file_texts(HERE, files)
    except Exception as e:
        add('WARN', 'committed secrets', 'could not read the index (%s)' % e)
        return
    hits = []
    for f, body in zip(files, bodies):
        if body is None:
            continue        # the encrypted board and this file's own docstring are already filtered
        for c in codes:
            if c in body:
                hits.append('%s carries %s...' % (f, c[:13]))
        for m in _shape.finditer(body):
            if not any(m.group(0) == c for c in codes):
                hits.append('%s carries a code-shaped token %s...' % (f, m.group(0)[:13]))
        if f.endswith('.json') and '"owner"' in body and _phone_row.search(body):
            hits.append('%s pairs owner names with 10-digit phone numbers (skip-trace data in git)' % f)
    hits = sorted(set(hits))
    if hits:
        add('FAIL', 'committed secrets',
            '%d live access code(s) in TRACKED files on a PUBLIC repo — ROTATE them, deleting the '
            'line does not un-publish it: %s' % (len(hits), '; '.join(hits[:4])))
    else:
        add('PASS', 'committed secrets', '%d live code(s), none in a tracked file' % len(codes))


def chk_gis():
    r = requests.get('https://gisweb.miamidade.gov/arcgis/rest/services/MD_ComparableSales/MapServer/5/query',
                     params={'where': "FOLIO='0142060580800'", 'outFields': 'FOLIO', 'returnGeometry': 'false', 'f': 'json'},
                     headers={'User-Agent': UA}, timeout=20)
    j = r.json()
    # Health of the SERVICE, not of one parcel. This pinned a single folio into a comparable-SALES
    # layer, whose rows roll as sales age out — so the probe was destined to start failing on a
    # perfectly healthy service. A valid ArcGIS envelope with no `error` means the endpoint is up;
    # the folio having rows today is incidental.
    if isinstance(j, dict) and j.get('error'):
        return (False, 'ArcGIS error: ' + str(j['error'])[:60])
    ok = isinstance(j, dict) and 'features' in j
    return (ok, 'property lookup live' + ('' if j.get('features') else ' (probe folio has no rows — service fine)'))
def chk_pa():
    r = requests.get('https://apps.miamidadepa.gov/PApublicServiceProxy/PaServicesProxy.ashx',
                     params={'Operation': 'GetPropertySearchByFolio', 'clientAppName': 'PropertySearch', 'folioNumber': '0142060580800'},
                     headers={'User-Agent': UA}, timeout=20)
    return (r.status_code == 200 and 'PropertyInfo' in r.text, 'appraiser API 200')
def chk_clerk():
    r = requests.get('https://www2.miamidadeclerk.gov/ocs/api/CaseInfo/encrypt/2024-023366-CA-01',
                     headers={'User-Agent': UA, 'Referer': 'https://www2.miamidadeclerk.gov/ocs/'}, timeout=20)
    return (r.status_code == 200 and r.json().get('qs'), 'court OCS API live')
def chk_rf():
    r = requests.get('https://www.miamidade.realforeclose.com/index.cfm', headers={'User-Agent': UA}, timeout=20)
    return (r.status_code == 200, f'auction site {r.status_code}')
chk_shipped()
chk_committed_secrets()

ping('source · PA GIS (lookup)', chk_gis)
ping('source · Property Appraiser', chk_pa)
ping('source · Clerk OCS (cases)', chk_clerk)
ping('source · RealForeclose (scrape)', chk_rf)
# SYSTEMIC RULE. One county site down after 3 tries is their problem and it self-heals; the run stays
# green. Two or more down at once means something on OUR side or the whole network path — that is
# worth failing the build and firing the email, because the next scrape will produce garbage.
if len(_SRC_DOWN) >= 2:
    add('FAIL', 'upstream sources', f'{len(_SRC_DOWN)} sources unreachable at once ({", ".join(s.split("·")[-1].strip() for s in _SRC_DOWN)}) — systemic, not a blip')

# ---- 3b. lead data freshness ------------------------------------------------------------------
# (2026-09-30) "site freshness" below is the board file's mtime, and every rebuild resets it: on
# 09-30 DNS was dead at 05:30, the scrape never ran, and the 09:30 phones job rebuilt a board
# stamped that morning over a leads_final.json from the previous morning. The 05:30 refresh writes
# leads_final.json about 05:41 once its scrape succeeds (foreclosure_leads.py, then the refresh-only
# enrichers stub_resolve / listing_status / sale_history rewrite it in the same run; a failed
# scrape skips them all), so its age IS the age of the leads. 25h, not 30: every job that runs
# this check runs after that write on a good day (refresh itself, Replies 08:45, Phones 09:30,
# about 4h at most), and on a missed day Phones at 09:30 sees ~27.8h, which a 28h bar let through.
# FAIL is advisory (exit 1), not a publish block: it reaches pipeline_alerts as a failed stage,
# which is the alarm that was missing. On a box that is not the runner the file is a frozen
# snapshot, so there it only warns. A hand run of listing_status.py resets the mtime; don't.
_lf = os.path.join(HERE, 'leads_final.json')
if os.path.exists(_lf):
    _lf_h = (time.time() - os.path.getmtime(_lf)) / 3600
    _lf_max = float(os.environ.get('HEALTH_LEADS_MAX_AGE_H', '25'))
    if _lf_h > _lf_max:
        add('FAIL' if IS_RUNNER else 'WARN', 'lead data freshness',
            f'leads_final.json is {_lf_h:.0f}h old (over {_lf_max:.0f}h): the nightly scrape has not '
            f'succeeded since, so any board built now carries old leads' + _STALE_NOTE)
    else:
        add('PASS', 'lead data freshness', f'leads scraped {_lf_h:.0f}h ago')

# ---- 4. shipped site freshness ----------------------------------------------------------------
docs = os.path.join(HERE, 'docs', 'index.html')
if os.path.exists(docs):
    age_h = (time.time() - os.path.getmtime(docs)) / 3600
    txt = open(docs, encoding='utf-8', errors='ignore').read(4000)
    enc = 'enc' in txt[:2000] or 'gatepw' in open(docs, encoding='utf-8', errors='ignore').read()[:20000]
    add('WARN' if age_h > 24 * 8 else 'PASS', 'site freshness', f'built {age_h:.0f}h ago')
else:
    add('FAIL', 'docs/index.html', 'not built')

# ---- Official Records daily file (optional, report-only) ---------------------------------------
# Paid Clerk CDS "Records" folder. Off unless DEALFLOW_OR_DAILY=1, and the bytes never
# enter this repo. A machine that has never enabled it has no status file and adds no
# row here. Near expiry, a units drop, or a logged gap warns. None of those is a
# compliance fail, and none of them blocks the publish.
try:
    import or_daily_file as _or_daily
    for _lvl, _name, _detail in _or_daily.health_checks():
        add(_lvl, _name, _detail)
except Exception as _or_e:
    if (os.environ.get('DEALFLOW_OR_DAILY') or '').strip() == '1':
        add('WARN', 'official records daily', 'check errored: %s' % str(_or_e)[:80])

# ---- report + health.json ---------------------------------------------------------------------
fails = [x for x in R if x[0] == 'FAIL']; warns = [x for x in R if x[0] == 'WARN']
icon = {'PASS': 'ok  ', 'WARN': 'WARN', 'FAIL': 'FAIL'}
print(f"\n=== DEALFLOW health · {time.strftime('%Y-%m-%d %H:%M')} ===")
if not IS_RUNNER:
    print("  !! NOT THE RUNNER — " + _NOT_RUNNER_WHY)
    print("     Every ledger-derived number below (lead count, tier split, enrichment, lien and")
    print("     phone coverage, trace freshness) describes THIS BOX'S FROZEN SNAPSHOT, not the live")
    print("     system — those files are gitignored and do not travel. Only the upstream source")
    print("     pings, the entity gate and the published-board checks mean anything here.")
    print("     For real numbers, read health.json from the armed runner. (MACHINE-HANDOFF §1, §3.)")
for lvl, name, detail in R:
    print(f"  [{icon[lvl]}] {name:32} {detail}")
# (the tiered-exit set is explained at the exit below; it is computed here so health.json can
# say which FAILs block the publish, and run_report can grade DOWN without copying the list)
_CRITICAL_FAIL = {'RULE: §362 stay flags reach the build', 'upstream sources',
                  'entity claim in published board',
                  # 2026-09-25: a committed access code was ADVISORY (exit 1) when the 09-03 leak
                  # happened, so the publish went ahead. It blocks now.
                  'committed secrets'}
_crit = [n for l, n, d in R if l == 'FAIL' and n in _CRITICAL_FAIL]
status = 'DOWN' if fails else ('DEGRADED' if warns else 'HEALTHY')
print(f"\n  STATUS: {status}   ({len(R)-len(fails)-len(warns)} ok · {len(warns)} warn · {len(fails)} fail)")
json.dump({'status': status, 'checked': time.strftime('%Y-%m-%d %H:%M'),
           # Anything consuming health.json (the site header bakes it in) must be able to tell a
           # real report from a non-runner's snapshot. Absent this flag they look identical.
           'runner': IS_RUNNER, 'runner_note': _NOT_RUNNER_WHY,
           'checks': [{'level': l, 'name': n, 'detail': d} for l, n, d in R],
           'critical': _crit,
           'sources_ok': sum(1 for l, n, d in R if n.startswith('source') and l == 'PASS'),
           'sources_total': sum(1 for l, n, d in R if n.startswith('source'))},
          open(os.path.join(HERE, 'health.json'), 'w', encoding='utf-8'), indent=1)

# TIERED EXIT (2026-08-20). A FAIL is not one thing. COMPLIANCE/systemic fails must HARD-BLOCK the
# publish — a board that lost its §362 stay flags, or built while ≥2 upstream sources were down, is
# dangerous or unreliable. COVERAGE-floor fails (value/lien/rule %) are quality metrics that a
# fresh-filing-heavy day legitimately dips below (185 of 385 MD leads had no folio on 08-20, so they
# can't be priced) — those should NOT block a build that publish_guard already proved is richer than
# live and not corrupt, or the automatic pipeline goes stale every busy day.
#   exit 2 = compliance/systemic FAIL -> caller MUST skip publish
#   exit 1 = coverage-floor FAIL only -> advisory; caller may publish if publish_guard is clean
#   exit 0 = healthy
if _crit:
    print(f"  !! COMPLIANCE FAIL (blocks publish): {', '.join(_crit)}")
sys.exit(2 if _crit else (1 if fails else 0))
