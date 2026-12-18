"""Find a number: the owner's tax-roll mailing address as a second Whitepages target, and no
malformed Whitepages address link (2026-11-29, audit round 3, item pb-mail).

Pins:
  * call_mode._mail_trace ships lp_leads `mailTrace` only when it is not the property street, and
    never on an owner-mismatch or unanchored row; mark_lookup copies it onto the coverage row as `mw`.
  * fileLinks builds the property reverse-address link only with a house number and a city, adds the
    mailing-address link when it is a well-formed Florida address that differs from the property,
    and keeps the name search when the address link is dropped.
All addresses are invented.
"""
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault('DEALFLOW_DIR', tempfile.mkdtemp(prefix='lkmt_'))
import call_mode as CM


def extract(src, name):
    """`function NAME(...){...}` by balanced-brace scan (same as _wplinktest.extract)."""
    i = src.find('function ' + name + '(')
    if i < 0:
        raise SystemExit('ANCHOR GONE: function %s()' % name)
    j, depth = src.index('{', i), 0
    for k in range(j, len(src)):
        depth += {'{': 1, '}': -1}.get(src[k], 0)
        if depth == 0:
            return src[i:k + 1]
    raise SystemExit('unbalanced braces extracting ' + name)


def node(js):
    with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as f:
        f.write(js)
    try:
        r = subprocess.run(['node', f.name], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise SystemExit('node failed:\n' + (r.stderr or '')[:2000])
        return json.loads(r.stdout)
    finally:
        os.unlink(f.name)


fails = []


def rec(name, ok, extra=''):
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  ' + str(extra)))
    if not ok:
        fails.append(name)


PROP = '100 NW 1ST AVE, BOCA RATON, FL 33432'
MAIL = '55 OTHER RD, LAKE WORTH, FL 33460'
mt = CM._mail_trace
rec('mailTrace that differs from the property ships', mt({'addr': PROP, 'mailTrace': MAIL}) == MAIL)
rec('mailTrace equal to the property street ships nothing',
    mt({'addr': PROP, 'mailTrace': '100 NW 1ST AVE, BOCA RATON, FL 33432'}) is None)
rec('comma-less roll spelling of the same street ships nothing',
    mt({'addr': PROP, 'mailTrace': '100 NW 1ST AVE BOCA RATON FL 33432'}) is None)
rec('no mailTrace ships nothing', mt({'addr': PROP}) is None)
rec('owner mismatch ships nothing', mt({'addr': PROP, 'mailTrace': MAIL, 'ownerMismatch': True}) is None)
rec('unanchored ships nothing', mt({'addr': PROP, 'mailTrace': MAIL, 'unanchored': True}) is None)

cov = [{'c': 'T-1', 'a': PROP}]
n = CM.mark_lookup(cov, [{'c': 'T-1', 'sb': 0, 'pk': 'CT-1', 'mw': MAIL}])
rec('mark_lookup copies mw onto the coverage row', n == 1 and cov[0].get('mw') == MAIL, cov)

src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'call_mode.py'), encoding='utf-8').read()
JS = extract(src, 'wpStreetFmt') + '\n' + extract(src, 'wpSearchFull') + '\n' + extract(src, 'wpSearchAddr') + '\n' + extract(src, 'fileLinks')
CASES = {
    'mail': {'ct': 'PA', 'a': PROP, 'o': 'DOE JANE', 'c': 'T-1', 'mw': MAIL},
    'same': {'ct': 'PA', 'a': PROP, 'o': 'DOE JANE', 'c': 'T-2', 'mw': PROP},
    'oos': {'ct': 'PA', 'a': PROP, 'o': 'DOE JANE', 'c': 'T-3', 'mw': '9 ELM ST, ALBANY, NY 12201'},
    'nocomma': {'ct': 'PA', 'a': PROP, 'o': 'DOE JANE', 'c': 'T-4', 'mw': '9 ELM ST LAKE WORTH FL'},
    'nozip': {'ct': 'PA', 'a': PROP, 'o': 'DOE JANE', 'c': 'T-7', 'mw': '9 ELM ST, ALBANY, NY'},
    'canada': {'ct': 'PA', 'a': PROP, 'o': 'DOE JANE', 'c': 'T-8', 'mw': '5 KING ST, TORONTO, ON M5V 2T6'},
    'foreign': {'ct': 'PA', 'a': PROP, 'o': 'DOE JANE', 'c': 'T-9', 'mw': '12 CALLE 5, BOGOTA, COLOMBIA'},
    'nocity': {'ct': 'PA', 'a': '200 SW 2ND ST, FL 33401', 'o': 'DOE JANE', 'c': 'T-5'},
    'nonum': {'ct': 'PA', 'a': 'SW 2ND ST, WEST PALM BEACH, FL 33401', 'o': 'DOE JANE', 'c': 'T-6'},
}
out = node(JS + '\nconsole.log(JSON.stringify(Object.fromEntries(Object.entries(' + json.dumps(CASES)
           + ').map(([k, r]) => [k, Object.fromEntries(fileLinks(r))]))));')
WP = 'https://www.whitepages.com/reverse-address#'
ML = "Whitepages owner's mailing addr"
rec('mailing address link carries the Whitepages spelling',
    out['mail'].get(ML) == WP + '55%20Other%20Rd', out['mail'])
rec('property link still there next to it', 'Whitepages addr' in out['mail'])
rec('mailing address equal to the property: no second link', ML not in out['same'], out['same'])
rec('out-of-state mailing address: no ", FL" link', ML not in out['oos'], out['oos'])
for k in ('nozip', 'canada', 'foreign'):
    rec('no US ZIP, not Florida (%s): no ", FL" link' % k, ML not in out[k], out[k])
rec('comma-less mailing address with no parseable city: no link', ML not in out['nocomma'], out['nocomma'])
rec('no city: no address link', 'Whitepages addr' not in out['nocity'], out['nocity'])
rec('no city: the name search is the lookup, statewide',
    out['nocity'].get('Whitepages') == 'https://www.whitepages.com/name/DOE-JANE/FL', out['nocity'])
rec('no house number: no address link', 'Whitepages addr' not in out['nonum'], out['nonum'])
rec('no house number: the name search keeps the city',
    out['nonum'].get('Whitepages') == 'https://www.whitepages.com/name/DOE-JANE/WEST-PALM-BEACH-FL', out['nonum'])

print('\nFAILED: ' + (' | '.join(fails) if fails else '(none)'))
sys.exit(1 if fails else 0)
