"""lp_leads.split_codefendants (2026-12-08): a run-on Palm Beach defendant string is cut to the homeowner
the resolver identified; nothing changes without that anchor. Invented names."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lp_leads as L
F = []
def rec(n, ok, x=''):
    print(('ok   ' if ok else 'FAIL ') + n + ((' | ' + repr(x)) if x and not ok else '')); ok or F.append(n)
RUN = 'TESTOWN MARIA ELENA PALM COVE HOMEOWNERS ASSOCIATION INC ACME FOUNDATION'
rec('cut to the appraiser owner, initial matches', L.split_codefendants(RUN, {'paOwner': 'TESTOWN MARIA E'}) == 'TESTOWN MARIA ELENA', L.split_codefendants(RUN, {'paOwner': 'TESTOWN MARIA E'}))
rec('falls back to the parsed lpOwner', L.split_codefendants(RUN, {'lpOwner': 'TESTOWN, MARIA'}) == 'TESTOWN MARIA', L.split_codefendants(RUN, {'lpOwner': 'TESTOWN, MARIA'}))
rec('an appraiser mismatch is not used', L.split_codefendants(RUN, {'paOwner': 'TESTOWN MARIA E', 'ownerMismatch': True}) == RUN)
rec('no anchor: left as filed', L.split_codefendants(RUN, {}) == RUN)
rec('no association/company word: left as filed', L.split_codefendants('TESTOWN MARIA ELENA AND TESTOWN JOSE LUIS', {'paOwner': 'TESTOWN MARIA'}) == 'TESTOWN MARIA ELENA AND TESTOWN JOSE LUIS')
rec('a real company owner is not cut to one word', L.split_codefendants('SUNNY PALMS HOLDINGS LLC AND OCEAN BANK NA', {'paOwner': 'SUNNY PALMS HOLDINGS LLC'}) == 'SUNNY PALMS HOLDINGS LLC')
rec('short strings untouched', L.split_codefendants('ACME INC', {'paOwner': 'ACME'}) == 'ACME INC')
rec('INCOME is not INC', not L._CODEF_ENT.search('TESTOWN INCOME TRUST'))
print('%d failure(s)' % len(F)); sys.exit(1 if F else 0)
