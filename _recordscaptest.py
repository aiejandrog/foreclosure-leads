"""A Miami-Dade search capped at 500 records returns the 500 OLDEST, so the newest (foreclosed) loan
can be missing. narrow_capped() re-asks once: mortgages only, from the appraiser's latest deed date
minus 30 days, and merges. Invented data only; the search is a fake, no network.
"""
import os
import tempfile
import unittest

os.environ.setdefault('DEALFLOW_DIR', tempfile.mkdtemp(prefix='dealflow-cap-'))
import records_liens as RL


def rec(i, dt='01/02/2001', typ='DEED - DED', bp=None):
    b, p = bp or (str(10000 + i), '1')
    return {'reC_BOOK': b, 'reC_PAGE': p, 'doC_TYPE': typ, 'reC_DATE': dt, 'foliO_NUMBER': ''}


FULL = [rec(i) for i in range(500)]
NEW_MTG = rec(0, '03/04/2021', 'MORTGAGE - MOR', ('32000', '7'))
REFS = [{'b': '20000', 'p': '1', 'd': '2002-01-01'}, {'b': '31900', 'p': '9', 'd': '2021-02-15'}]


class NarrowCappedTests(unittest.TestCase):
    def test_uncapped_search_is_left_alone(self):
        calls = []
        models, done = RL.narrow_capped(FULL[:499], ('DOE', 'JANE'), '0101010101010',
                                        fetch=lambda *a: calls.append(a), refs=REFS)
        self.assertEqual(len(models), 499)
        self.assertFalse(done)
        self.assertEqual(calls, [])

    def test_capped_search_is_narrowed_and_merged(self):
        calls = []

        def fake(owner_lf, date_from, doc_type):
            calls.append((owner_lf, date_from, doc_type))
            return [NEW_MTG, FULL[3]]                    # one new loan + one duplicate

        models, done = RL.narrow_capped(FULL, ('DOE', 'JANE'), '0101010101010', fetch=fake, refs=REFS)
        self.assertEqual(calls, [(('DOE', 'JANE'), '01/16/2021', RL.OR_MTG_DOC_TYPE)])
        self.assertEqual(len(models), 501)               # duplicate dropped, new loan added
        self.assertIn(NEW_MTG, models)
        self.assertTrue(done)                             # the narrowed search was itself under the cap

    def test_narrowed_search_also_capped_is_not_complete(self):
        more = [rec(1000 + i, '05/05/2021', 'MORTGAGE - MOR') for i in range(500)]
        models, done = RL.narrow_capped(FULL, ('DOE', ''), '0101010101010',
                                        fetch=lambda *a: more, refs=REFS)
        self.assertEqual(len(models), 1000)
        self.assertFalse(done)

    def test_no_deed_date_or_failed_search_keeps_first_result(self):
        for refs, fetch in (([], lambda *a: [NEW_MTG]), (None, lambda *a: [NEW_MTG]),
                            (REFS, lambda *a: None), (REFS, lambda *a: [])):
            orig = RL._pa_sale_refs
            RL._pa_sale_refs = lambda folio: None        # an unreadable appraiser, never the network
            try:
                models, done = RL.narrow_capped(FULL, ('DOE', ''), '0101010101010', fetch=fetch, refs=refs)
            finally:
                RL._pa_sale_refs = orig
            self.assertIs(models, FULL)
            self.assertFalse(done)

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
            RL.fetch_via_turnstile(('DOE', ''), tries=1, date_from='01/16/2021', doc_type='MOR')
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


if __name__ == '__main__':
    unittest.main()
