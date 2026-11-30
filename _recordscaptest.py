"""A Miami-Dade search capped at 500 records returns the 500 OLDEST, so the newest (foreclosed) loan
can be missing. Under --repull a capped chain is asked once more (mortgages since the deed); the answer
is cached per case for 30 days and can only ADD debt. 'capped' is never cleared. Invented data only;
every search is a fake, no network.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from argparse import Namespace

os.environ.setdefault('DEALFLOW_DIR', tempfile.mkdtemp(prefix='dealflow-cap-'))
import records_liens as RL

FOLIO = '0101010101010'
CASE = '2099-000001-CA-01'


def rec(i, dt='01/02/2001', typ='DEED - DED', bp=None, folio='', amt=None):
    b, p = bp or (str(10000 + i), '1')
    r = {'reC_BOOK': b, 'reC_PAGE': p, 'reC_BOOKPAGE': '%s/%s' % (b, p), 'doC_TYPE': typ, 'reC_DATE': dt,
         'foliO_NUMBER': folio, 'subdiV_NAME': 'TEST ESTATES', 'firsT_PARTY': 'DOE JANE', 'seconD_PARTY': 'X'}
    if amt:
        r.update(consideratioN_1=amt, seconD_PARTY='FIRST TEST BANK')
    return r


def full():
    rows = [rec(i) for i in range(498)]
    rows.append(rec(498, '01/02/2002', 'DEED - DED', ('20000', '1'), FOLIO))
    rows.append(rec(499, '01/03/2002', 'MORTGAGE - MOR', ('20000', '2'), FOLIO, amt=100000))
    return rows


NEW_MTG = rec(0, '03/04/2021', 'MORTGAGE - MOR', ('32000', '7'), FOLIO, amt=250000)
NEW_SAT = rec(0, '03/05/2021', 'SATISFACTION - SAT', ('32000', '8'), FOLIO)
NEW_SAT['oriG_REC_BOOK'], NEW_SAT['oriG_REC_PAGE'] = '20000', '2'      # would free the old loan
REFS = [{'b': '20000', 'p': '1', 'd': '2002-01-01'}, {'b': '31900', 'p': '9', 'd': '2021-02-15'}]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='cap-')
        self._saved = {k: getattr(RL, k) for k in ('NARROW_CACHE', '_pa_sale_refs', 'fetch_via_turnstile',
                                                   'LEADS', 'OUT', 'QS_CACHE', 'records_by_qs', 'judgment_for',
                                                   'camoufox_session', '_queue_for_browser')}
        RL.NARROW_CACHE = os.path.join(self.tmp, 'narrowed.json')
        RL._pa_sale_refs = lambda folio, ttl_days=30: REFS
        self.calls = []

        def fake(owner_lf, tries=3, searchtype='', date_from='', doc_type=''):
            self.calls.append((owner_lf, date_from, doc_type))
            return [NEW_MTG, NEW_SAT, full()[3]]
        RL.fetch_via_turnstile = fake

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(RL, k, v)


class UnitTests(Base):
    def test_ask_filters_to_mortgages_and_caches(self):
        ent, asked = RL.narrowed_entry(CASE, ('DOE', 'JANE'), FOLIO, may_ask=True)
        self.assertTrue(asked)
        self.assertEqual(self.calls, [(('DOE', 'JANE'), '01/16/2021', RL.OR_MTG_DOC_TYPE)])
        self.assertEqual(ent['models'], [NEW_MTG])                 # the satisfaction and the deed dropped
        self.assertEqual(json.load(open(RL.NARROW_CACHE))[CASE]['n'], 1)

    def test_ttl_skips_the_reask_but_keeps_the_evidence(self):
        import datetime
        RL.narrowed_entry(CASE, ('DOE', 'JANE'), FOLIO, may_ask=True)
        ent, asked = RL.narrowed_entry(CASE, ('DOE', 'JANE'), FOLIO, may_ask=True,
                                       today=datetime.date.today() + datetime.timedelta(days=29))
        self.assertFalse(asked)
        self.assertEqual(ent['models'], [NEW_MTG])
        self.assertEqual(len(self.calls), 1)
        _, asked = RL.narrowed_entry(CASE, ('DOE', 'JANE'), FOLIO, may_ask=True,
                                     today=datetime.date.today() + datetime.timedelta(days=31))
        self.assertTrue(asked)

    def test_no_ask_without_permission_or_deed_date(self):
        self.assertEqual(RL.narrowed_entry(CASE, ('DOE', 'JANE'), FOLIO, may_ask=False), (None, False))
        RL._pa_sale_refs = lambda folio, ttl_days=30: None
        self.assertEqual(RL.narrowed_entry(CASE, ('DOE', 'JANE'), FOLIO, may_ask=True), (None, False))
        self.assertEqual(self.calls, [])

    def test_failed_search_is_not_cached(self):
        RL.fetch_via_turnstile = lambda *a, **k: None
        ent, asked = RL.narrowed_entry(CASE, ('DOE', 'JANE'), FOLIO, may_ask=True)
        self.assertEqual((ent, asked), (None, True))
        self.assertFalse(os.path.exists(RL.NARROW_CACHE))

    def test_a_reanalysis_that_lowers_debt_is_refused(self):
        models = full()
        res = RL.analyze(models, FOLIO, 90000)
        # an entry that smuggles in a release of the open loan (as an unfiltered clerk answer could)
        out = RL.apply_narrowed(dict(res), {'date': '2026-11-29', 'n': 1, 'models': [NEW_SAT]},
                                models, FOLIO, 90000, {})
        self.assertTrue(out['capped'])
        self.assertEqual(out['capped_narrowed']['added'], 0)
        self.assertEqual(out['surv'], res['surv'])
        self.assertEqual(sum(o['amt'] for o in out['liens'] if o['st'] == 'OPEN'),
                         sum(o['amt'] for o in res['liens'] if o['st'] == 'OPEN'))

    def test_an_older_mortgage_that_moves_the_foreclosing_loan_is_refused(self):
        # skeptic repro: deed 2014, open 300k (2015) + 100k (2020), judgment 110k. The 100k is the
        # foreclosing loan and the 300k survives as a senior. A narrowed 110k dated 12/20/2014 would
        # take over as the foreclosing loan, turn the 300k into a junior and drop the surviving
        # senior 300k -> 0 while surv and junior both rise. It must be rejected.
        models = [rec(1, '06/01/2014', 'DEED - DED', ('25000', '1'), FOLIO),
                  rec(2, '01/15/2015', 'MORTGAGE - MOR', ('25100', '1'), FOLIO, amt=300000),
                  rec(3, '05/05/2020', 'MORTGAGE - MOR', ('31000', '1'), FOLIO, amt=100000)]
        res = RL.analyze(models, FOLIO, 110000)
        self.assertEqual(res['surv'] - res['juniors_post'], 300000)
        older = rec(4, '12/20/2014', 'MORTGAGE - MOR', ('25050', '1'), FOLIO, amt=110000)
        res1 = dict(res, **RL.analyze(models + [older], FOLIO, 110000))
        self.assertEqual(res1['surv'] - res1['juniors_post'], 0)     # the hole the check closes
        self.assertFalse(RL.adds_debt_only(res, res1))
        out = RL.apply_narrowed(dict(res), {'date': '2026-11-29', 'n': 1, 'models': [older]},
                                models, FOLIO, 110000, {})
        self.assertEqual(out['capped_narrowed']['added'], 0)
        self.assertEqual(out['surv'] - out['juniors_post'], 300000)
        self.assertEqual(out['first_bp'], res['first_bp'])

    def test_a_newer_smaller_mortgage_is_kept_even_though_first_est_falls(self):
        # skeptic repro 2: deed 2014, open 150k (2015), judgment 100k. A narrowed 90k dated 2021 is the
        # real foreclosing loan; the 150k then survives. first_est falls 150k -> 90k but surviving debt
        # rises 0 -> 150k (the safe side), so the add must be ACCEPTED.
        models = [rec(1, '06/01/2014', 'DEED - DED', ('25000', '1'), FOLIO),
                  rec(2, '01/15/2015', 'MORTGAGE - MOR', ('25100', '1'), FOLIO, amt=150000)]
        res = RL.analyze(models, FOLIO, 100000)
        newer = rec(5, '03/04/2021', 'MORTGAGE - MOR', ('32000', '1'), FOLIO, amt=90000)
        res1 = dict(res, **RL.analyze(models + [newer], FOLIO, 100000))
        self.assertGreaterEqual(res1['surv'] - res1['juniors_post'], res['surv'] - res['juniors_post'])
        self.assertTrue(RL.adds_debt_only(res, res1))

    def test_keyless_rows_are_deduped(self):
        models = full()
        res = RL.analyze(models, FOLIO, 90000)
        nokey = dict(NEW_MTG, reC_BOOK='', reC_PAGE='')
        out = RL.apply_narrowed(dict(res), {'date': '2026-11-29', 'n': 2, 'models': [nokey, dict(nokey)]},
                                models, FOLIO, 90000, {})
        self.assertLessEqual(out['capped_narrowed']['added'], 1)
        self.assertEqual(sum(1 for o in out['liens'] if o.get('amt') == 250000), 1 if out['capped_narrowed']['added'] else 0)

    def test_turnstile_url_carries_date_and_doc_type(self):
        # the default fetch must put both on the standardsearch URL (blank before this fix)
        seen = {}
        orig = (RL._may_submit, RL.S.post)
        import sys
        import types
        fake_solver = types.ModuleType('captcha_solver')
        fake_solver.solve_turnstile = lambda *a: 'tok'
        fake_paid = types.ModuleType('paid_reads')
        fake_paid.debit = lambda *a: (True, '')
        saved_mods = {k: sys.modules.get(k) for k in ('captcha_solver', 'paid_reads')}
        sys.modules.update(captcha_solver=fake_solver, paid_reads=fake_paid)
        saved_save = RL._ledger_save
        RL._ledger_save = lambda *a, **k: None
        RL._may_submit = lambda: True

        class R:
            def json(self):
                return {}
        RL.S.post = lambda url, **k: (seen.setdefault('url', url), R())[1]
        try:
            self._saved['fetch_via_turnstile'](('DOE', ''), tries=1, date_from='01/16/2021', doc_type='MOR')
        finally:
            RL._may_submit, RL.S.post = orig
            RL._ledger_save = saved_save
            for k, v in saved_mods.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
        self.assertIn('dateRangeFrom=01%2F16%2F2021', seen['url'])
        self.assertIn('documentType=MOR', seen['url'])


class RunIntegration(Base):
    """_run end to end on one capped chain: cached token returns 500 records, fakes everywhere."""

    def setUp(self):
        super().setUp()
        RL.LEADS = os.path.join(self.tmp, 'leads.json')
        RL.OUT = os.path.join(self.tmp, 'out.json')
        RL.QS_CACHE = os.path.join(self.tmp, 'qs.json')
        json.dump([{'Case #': CASE, 'owner_clean': 'JANE DOE', 'Folio': FOLIO, 'judgment': 90000}],
                  open(RL.LEADS, 'w'))
        json.dump({'JANE DOE': 'qs-token'}, open(RL.QS_CACHE, 'w'))
        json.dump({CASE: {'conf': 'low'}}, open(RL.OUT, 'w'))      # a pre-lien chain: --repull picks it
        RL.records_by_qs = lambda qs: full()
        RL.judgment_for = lambda case, j: (j, '')
        RL.camoufox_session = lambda: (None, None)
        RL._queue_for_browser = lambda *a, **k: None
        self._mods = {k: sys.modules.get(k) for k in ('clerk_session', 'code_lien_amounts')}
        sys.modules['clerk_session'] = types.SimpleNamespace(or_qs_source=lambda: None)
        sys.modules['code_lien_amounts'] = types.SimpleNamespace(index_models=lambda m: 0)
        RL._SPEND.update(cap=None, stopped='', submits=0)

    def tearDown(self):
        for k, v in self._mods.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        super().tearDown()

    def run_(self, repull):
        a = Namespace(case=CASE, cases_file='', tier='', all=False, limit=0, retries=40, cached_only=False,
                      reanalyze=repull, repull=repull, max_spend=1.0 if repull else None, spend_ledger='', folio='', models_file='',
                      deadline=0, no_camoufox=True, persist=False, dry_run=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            RL._run(a, None)
        return json.load(open(RL.OUT))[CASE], buf.getvalue()

    @staticmethod
    def open_debt(res):
        return sum(o['amt'] for o in res['liens'] if o['st'] == 'OPEN')

    def test_without_repull_never_asks(self):
        res, _ = self.run_(repull=False)
        self.assertEqual(self.calls, [])
        self.assertTrue(res['capped'])
        self.assertNotIn('capped_narrowed', res)

    def test_repull_adds_debt_keeps_capped_counts_paid_and_ttl_skips(self):
        base, _ = self.run_(repull=False)
        json.dump({CASE: {'conf': 'low'}}, open(RL.OUT, 'w'))
        res, log = self.run_(repull=True)
        self.assertEqual(len(self.calls), 1)
        self.assertIn('1 owner search(es) sent to 2captcha', log)   # the re-ask is a paid search
        self.assertTrue(res['capped'])                              # never cleared
        self.assertEqual(res['capped_narrowed']['added'], 1)
        self.assertGreater(self.open_debt(res), self.open_debt(base))
        self.assertGreaterEqual(res['surv'], base['surv'])
        # a second --repull inside 30 days: no re-ask, no spend, the cached mortgage still counts
        json.dump({CASE: {'conf': 'low'}}, open(RL.OUT, 'w'))
        res2, log2 = self.run_(repull=True)
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn('sent to 2captcha', log2)
        self.assertTrue(res2['capped'])
        self.assertEqual(self.open_debt(res2), self.open_debt(res))


if __name__ == '__main__':
    unittest.main()
