"""Bangladeshi mobile numbers: one spelling (01XXXXXXXXX) everywhere, so a claim and an SMS compare equal."""
import re

BD_MOBILE = re.compile(r'^01[3-9]\d{8}$')
TRX_ID = re.compile(r'^[A-Z0-9]{6,14}$')


def normalize(raw: str) -> str:
    """'+88 01711-111111' -> '01711111111'. Raises ValueError for anything that is not a Bangladeshi mobile number."""
    s = re.sub(r'[\s\-]', '', str(raw or ''))
    if s.startswith('+88'):
        s = s[3:]
    elif s.startswith('88') and len(s) == 13:
        s = s[2:]
    if not BD_MOBILE.match(s):
        raise ValueError('Enter a valid Bangladeshi mobile number (01XXXXXXXXX).')
    return s


def normalize_trx(raw: str) -> str:
    t = str(raw or '').strip().upper()
    if not TRX_ID.match(t):
        raise ValueError('A transaction id is 6 to 14 letters and digits, as in the payment message.')
    return t
