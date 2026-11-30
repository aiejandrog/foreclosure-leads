import records_liens as r


class Locator:
    def __init__(self, page, selector): self.page, self.selector = page, selector
    @property
    def first(self): return self
    def count(self): return 1
    def click(self, **_): pass
    def fill(self, value): self.page.fills[self.selector] = value


class Page:
    def __init__(self): self.fills = {}; self.listeners = {}
    def on(self, event, callback): self.listeners[event] = callback
    def goto(self, *_a, **_k): pass
    def wait_for_load_state(self, **_): pass
    def wait_for_timeout(self, _):
        if 'request' in self.listeners:
            request = type('Request', (), {'url': 'https://x/getStandardRecords?qs=token%2Bvalue&x=1'})()
            self.listeners['request'](request)
    def locator(self, selector): return Locator(self, selector)
    def remove_listener(self, *_): pass
    def close(self): pass


class Browser:
    def __init__(self): self.page = Page()
    def new_page(self): return self.page


def test_camoufox_search_fills_last_and_first_name():
    browser = Browser()
    assert r.camoufox_qs(browser, ('VIGIL', 'MAURICIO'), settle=750) == 'token+value'
    assert next(v for k, v in browser.page.fills.items() if '#lastName' in k) == 'VIGIL'
    assert next(v for k, v in browser.page.fills.items() if '#firstName' in k) == 'MAURICIO'


def test_camoufox_company_search_does_not_fill_first_name():
    browser = Browser()
    assert r.camoufox_qs(browser, ('AMWEST FUNDING CORP', ''), settle=750)
    assert next(v for k, v in browser.page.fills.items() if '#lastName' in k) == 'AMWEST FUNDING CORP'
    assert not any('#firstName' in k for k in browser.page.fills)



def test_camoufox_middle_name_owner_fills_full_given_name():
    browser = Browser()
    assert r.camoufox_qs(browser, ('ZEBULON', 'QUINTUS ALDOUS'), settle=750) == 'token+value'
    assert next(v for k, v in browser.page.fills.items() if '#firstName' in k) == 'QUINTUS ALDOUS'


# free_owner_search: invented names and folios; the clerk is a dict of name -> records
FOLIO = '01-2345-678-9012'


def _rec(folio='99-9999-999-9999'):
    return {'foliO_NUMBER': folio}


class FakeQs:
    """clerk_session.HttpQsSource stand-in: qs_for returns the name it was asked as the token."""
    def __init__(self): self.asked = []
    def qs_for(self, owner_lf):
        self.asked.append(' '.join(x for x in owner_lf if x)); return self.asked[-1]


def _run(monkeypatch, answers, folio=FOLIO):
    src = FakeQs()
    monkeypatch.setattr(r, 'records_by_qs', lambda qs: answers.get(qs))
    qs, models = r.free_owner_search(src, ('ZEBULON', 'QUINTUS ALDOUS'), folio)
    return src.asked, qs, models


def test_full_name_hit_does_not_retry(monkeypatch):
    asked, qs, models = _run(monkeypatch, {'ZEBULON QUINTUS ALDOUS': [_rec(FOLIO)]})
    assert asked == ['ZEBULON QUINTUS ALDOUS'] and qs == 'ZEBULON QUINTUS ALDOUS'


def test_zero_hit_retries_with_first_given_name(monkeypatch):
    asked, qs, models = _run(monkeypatch, {'ZEBULON QUINTUS ALDOUS': [],
                                           'ZEBULON QUINTUS': [_rec(FOLIO), _rec()]})
    assert asked == ['ZEBULON QUINTUS ALDOUS', 'ZEBULON QUINTUS']
    assert qs == 'ZEBULON QUINTUS' and len(models) == 2


def test_parcel_miss_retries_and_keeps_the_parcel_hit(monkeypatch):
    asked, qs, _ = _run(monkeypatch, {'ZEBULON QUINTUS ALDOUS': [_rec()],
                                      'ZEBULON QUINTUS': [_rec(FOLIO)]})
    assert asked == ['ZEBULON QUINTUS ALDOUS', 'ZEBULON QUINTUS'] and qs == 'ZEBULON QUINTUS'


def test_parcel_miss_retry_that_also_misses_keeps_full_form(monkeypatch):
    _, qs, _ = _run(monkeypatch, {'ZEBULON QUINTUS ALDOUS': [_rec()], 'ZEBULON QUINTUS': [_rec(), _rec()]})
    assert qs == 'ZEBULON QUINTUS ALDOUS'


def test_capped_short_form_never_replaces_uncapped_full_form(monkeypatch):
    # even when the capped short form happens to carry the parcel
    _, qs, models = _run(monkeypatch, {'ZEBULON QUINTUS ALDOUS': [_rec()] * 3,
                                       'ZEBULON QUINTUS': [_rec(FOLIO)] + [_rec()] * 499})
    assert qs == 'ZEBULON QUINTUS ALDOUS' and len(models) == 3


def test_single_given_name_and_company_never_retry(monkeypatch):
    src = FakeQs()
    monkeypatch.setattr(r, 'records_by_qs', lambda qs: [])
    r.free_owner_search(src, ('ZEBULON', 'QUINTUS'), FOLIO)
    r.free_owner_search(src, ('ACME WIDGET HOLDINGS LLC', ''), FOLIO)
    assert src.asked == ['ZEBULON QUINTUS', 'ACME WIDGET HOLDINGS LLC']


def test_retry_that_raises_keeps_the_free_full_form(monkeypatch):
    # a network error on the short-form retry must not throw away the free answer (and send it to 2Captcha)
    class Boom(FakeQs):
        def qs_for(self, owner_lf):
            if len(self.asked) == 1:
                raise ConnectionError('clerk dropped')
            return super().qs_for(owner_lf)
    src = Boom()
    monkeypatch.setattr(r, 'records_by_qs', lambda qs: {'ZEBULON QUINTUS ALDOUS': [_rec()]}.get(qs))
    qs, models = r.free_owner_search(src, ('ZEBULON', 'QUINTUS ALDOUS'), FOLIO)
    assert qs == 'ZEBULON QUINTUS ALDOUS' and models == [_rec()]
