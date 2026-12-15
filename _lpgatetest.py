"""The call-list gate: a lead needs a foreclosure case type or a mortgage-lender plaintiff."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lp_leads as L
bad = []
def chk(name, ok):
    print(('ok   ' if ok else 'FAIL ') + name)
    if not ok: bad.append(name)
G = L.call_list_gate
chk('foreclosure case type passes with a person plaintiff', G('RPMF -Homestead', 'SMITH JOHN') == '')
chk('HR FORECLOSURE type passes', G('HR FORECLOSURE > $50K, < $250K', 'ACME LLC') == '')
chk('lender plaintiff passes with no case type', G('', 'LAKEVIEW LOAN SERVICING LLC') == '')
chk('US BANK TRUST passes', G(None, 'U S BANK TRUST NATIONAL ASSOCIATION') == '')
chk('insurer lender passes', G('', 'PACIFIC LIFE INSURANCE COMPANY') == '')
chk('contract and indebtedness is refused', G('Contract and Indebtedness', 'LAKEVIEW LOAN SERVICING LLC') != '')
chk('specific performance is refused', G('Specific Performance', 'NEWREZ LLC') != '')
chk('contract type beats a foreclosure-looking plaintiff', G('COMPLEX BUSINESS - CONTRACT', 'WELLS FARGO BANK NA') != '')
chk('buyer (person) plaintiff, no type, is refused', G('', 'AGREDA HUGO E', 'OTHER/PRIVATE') != '')
chk('company with no mortgage role is refused', G('', 'NWL COMPANY LLC', 'OTHER/PRIVATE') != '')
chk('association with no case type passes by default', G('', 'ARLEN HOUSE EAST CONDO ASSOC', 'HOA/JUNIOR') == '')
os.environ['DEALFLOW_LP_HOA_UNTYPED'] = '0'
chk('association with no case type is refused when switched off', G('', 'ARLEN HOUSE EAST CONDO ASSOC', 'HOA/JUNIOR') != '')
os.environ.pop('DEALFLOW_LP_HOA_UNTYPED')
chk('association with a foreclosure type passes', G('Assn Lien Foreclosure = < $50K', 'ARLEN HOUSE EAST CONDO ASSOC', 'HOA/JUNIOR') == '')
chk('HOA default never lets a contract type through', G('Contract and Indebtedness', 'ARLEN HOUSE EAST CONDO ASSOC', 'HOA/JUNIOR') != '')
chk('HOA default does not rescue a person plaintiff', G('', 'AGREDA HUGO E', 'OTHER/PRIVATE') != '')
print('%d failure(s)' % len(bad)); sys.exit(1 if bad else 0)
