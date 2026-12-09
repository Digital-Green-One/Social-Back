"""
SMS / statement-line parser.

Ported from PayMatch (the standalone project, now retired; archived outside the repo) so matcher changes stay measured by the same frozen evaluation.

HONESTY NOTE: the templates below are ILLUSTRATIVE. I have not verified the exact wording of real
bKash / Nagad / Rocket / Upay messages. The engine is built so real samples are added as new Template
entries (and the test corpus replaced), and the generic fallback reads the common fields from free text.

Contract:
  * only messages saying money was RECEIVED become payments;
  * messages about money SENT/withdrawn are IGNORED (not an error);
  * anything else is UNPARSED -> goes to the review queue, never dropped;
  * Bangla digits and "1,250.00" style amounts are normalised;
  * the parser name + version are stored with every payment.
"""
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

PARSER_VERSION = "1.0"

# Mobile-money messages carry the time on the phone, i.e. Bangladesh time. Hubbly itself runs in UTC, so a time with no zone is read as
# Asia/Dhaka explicitly (never as "the server's zone"): otherwise every message looks six hours off and the time signal breaks.
DHAKA = ZoneInfo("Asia/Dhaka")

_BANGLA = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
MAX_AMOUNT = Decimal("10000000")

RECEIVED_WORDS = re.compile(r"\b(received|cash\s*in|credited|payment\s+received)\b|পেয়েছেন|প্রাপ্ত", re.I)
SENT_WORDS = re.compile(r"\b(sent|send\s+money|cash\s*out|paid\s+to|payment\s+to|bill\s+pay|recharge|withdraw|transferred\s+to)\b|পাঠিয়েছেন|ক্যাশ\s*আউট", re.I)

AMOUNT_RE = re.compile(r"(?:tk\.?|৳|bdt)\s*([\d,]+(?:\.\d{1,2})?)", re.I)
TRX_RE = re.compile(r"(?:trx\s*id|txn\s*id|transaction\s*id|trxid|txnid|trx)\s*[:\-#]?\s*([A-Z0-9]{6,14})\b", re.I)
PHONE_RE = re.compile(r"(?<!\d)(?:\+?88)?(01[3-9]\d{8})(?!\d)")
TIME_FORMATS = ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M",
                "%d/%m/%y %H:%M", "%d-%b-%Y %H:%M", "%d %b %Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")
TIME_RE = re.compile(r"(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\s+\d{1,2}:\d{2}(?::\d{2})?|\d{1,2}[ -][A-Za-z]{3}[ -]\d{4}\s+\d{1,2}:\d{2}|\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}(?::\d{2})?)")


@dataclass(frozen=True)
class ParsedPayment:
    provider: str
    trx_id: str
    amount: Decimal
    sender_phone: str
    received_at: datetime | None
    parser: str


@dataclass(frozen=True)
class ParseOutcome:
    kind: str  # RECEIVED | IGNORED | UNPARSED
    payment: ParsedPayment | None = None
    reason: str = ""


@dataclass(frozen=True)
class Template:
    provider: str
    name: str
    regex: re.Pattern


def _t(provider, name, pattern):
    return Template(provider, name, re.compile(pattern, re.I | re.S))


# Illustrative shapes. Add real samples here as they are collected.
TEMPLATES = [
    _t("BKASH", "bkash.received.v1",
       r"you have received\s+tk\.?\s*(?P<amount>[\d,]+(?:\.\d{1,2})?)\s+from\s+(?P<sender>(?:\+?88)?01[3-9]\d{8}).*?trx\s*id\s*:?\s*(?P<trx>[A-Z0-9]{6,14})(?:.*?at\s+(?P<time>\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}))?"),
    _t("NAGAD", "nagad.received.v1",
       r"money received.*?amount:?\s*tk\.?\s*(?P<amount>[\d,]+(?:\.\d{1,2})?).*?sender:?\s*(?P<sender>(?:\+?88)?01[3-9]\d{8}).*?txn\s*id:?\s*(?P<trx>[A-Z0-9]{6,14})(?:.*?(?P<time>\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}))?"),
    _t("ROCKET", "rocket.received.v1",
       r"tk\.?\s*(?P<amount>[\d,]+(?:\.\d{1,2})?)\s+received\s+from\s+(?P<sender>(?:\+?88)?01[3-9]\d{8}).*?txn\s*id:?\s*(?P<trx>[A-Z0-9]{6,14})(?:.*?(?P<time>\d{1,2}-\d{1,2}-\d{2,4}\s+\d{1,2}:\d{2}))?"),
]


def normalize(text: str) -> str:
    t = (text or "").translate(_BANGLA)
    t = t.replace("‌", "").replace("​", "").replace("\xa0", " ")
    return re.sub(r"[ \t]+", " ", re.sub(r"\r\n?", "\n", t)).strip()


def _amount(s: str) -> Decimal | None:
    try:
        a = Decimal(s.replace(",", ""))
    except InvalidOperation:
        return None
    return a if 0 < a <= MAX_AMOUNT else None


def _time(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    for f in TIME_FORMATS:
        try:
            return datetime.strptime(s, f).replace(tzinfo=DHAKA)
        except ValueError:
            continue
    return None


def _provider_hint(text: str) -> str:
    low = text.lower()
    for key, p in (("bkash", "BKASH"), ("nagad", "NAGAD"), ("rocket", "ROCKET"), ("upay", "UPAY"), ("bank", "BANK")):
        if key in low:
            return p
    return "OTHER"


def parse_message(raw: str) -> ParseOutcome:
    text = normalize(raw)
    if not text:
        return ParseOutcome("IGNORED", reason="empty")
    is_recv = bool(RECEIVED_WORDS.search(text))
    if not is_recv:
        if SENT_WORDS.search(text):
            return ParseOutcome("IGNORED", reason="money sent or withdrawn, not received")
        return ParseOutcome("UNPARSED", reason="not recognised as a received-money message")
    flat = text.replace("\n", " ")
    for tpl in TEMPLATES:
        m = tpl.regex.search(flat)
        if m:
            amount = _amount(m.group("amount"))
            sender = PHONE_RE.search(m.group("sender"))
            if amount is None:
                continue
            return ParseOutcome("RECEIVED", ParsedPayment(
                tpl.provider, m.group("trx").upper(), amount, sender.group(1) if sender else "",
                _time(m.group("time")), tpl.name))
    # generic fallback: needs at least an amount and a transaction id
    am = AMOUNT_RE.search(flat)
    tx = TRX_RE.search(flat)
    if not am or not tx:
        return ParseOutcome("UNPARSED", reason="could not find " + ("an amount" if not am else "a transaction ID"))
    amount = _amount(am.group(1))
    if amount is None:
        return ParseOutcome("UNPARSED", reason="amount out of range")
    ph = PHONE_RE.search(flat)
    tm = TIME_RE.search(flat)
    return ParseOutcome("RECEIVED", ParsedPayment(
        _provider_hint(flat), tx.group(1).upper(), amount, ph.group(1) if ph else "",
        _time(tm.group(1)) if tm else None, "generic.v1"))


def split_messages(blob: str) -> list[str]:
    """One pasted blob -> individual messages (blank-line separated, or one per line)."""
    text = re.sub(r"\r\n?", "\n", blob or "").strip()
    if not text:
        return []
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    if len(blocks) == 1:
        lines = [l.strip() for l in text.split("\n") if l.strip()]
        if len(lines) > 1 and sum(1 for l in lines if RECEIVED_WORDS.search(normalize(l)) or TRX_RE.search(l)) > 1:
            return lines
    return blocks
