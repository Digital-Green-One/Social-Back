"""
The matching engine. PURE: no database, no clock. Everything it needs is passed in, so it can be unit
tested and evaluated on thousands of synthetic cases (payments/evaluation).

Design: transparent additive evidence, then conservative rules for when a human is NOT needed.
A wrong auto-match is worse than a missed one (the seller reconciles with real money), so AUTO needs
a clear winner, a safe margin and at least two independent strong signals.

The numbers below were tuned on the DEV set only; the frozen HOLD-OUT set was scored once at the end.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

# ---- tunable knobs (see payments/evaluation/README) -------------------------------------------
WEIGHTS = {
    "TRX_CLAIM": 0.55,        # customer's claimed TrxID equals this payment's TrxID (only a claim, so never alone)
    # ...but if the payment came from a DIFFERENT phone than the order's, that is exactly what someone
    # claiming another customer's real TrxID looks like. Weak evidence, and not a "strong" signal.
    "TRX_CLAIM_OTHER_PHONE": 0.15,
    "PHONE": 0.30,            # sender phone == customer phone
    "PHONE_NEAR": 0.12,       # one digit off: typo on the order form
    "AMOUNT_EXACT": 0.25,     # payment == what is still owed
    "AMOUNT_PARTIAL": 0.05,   # payment < owed (advance / delivery-fee deposit)
    "AMOUNT_OVER": 0.0,       # payment > owed: needs a human
    "TIME_24H": 0.10,
    "TIME_72H": 0.05,
    # Sellers often key the order in a few minutes AFTER the customer already paid. That is normal.
    "TIME_JUST_BEFORE": 0.05,
    # Paid long before the order existed is suspicious.
    "PAID_BEFORE_ORDER": -0.30,
}
JUST_BEFORE_WINDOW = timedelta(minutes=30)
STRONG = ("TRX_CLAIM", "PHONE", "AMOUNT_EXACT")
# Tuned on dev.json only. Sweep (dev): MIN 0.65->0.55 raised auto coverage 59.7%->62.0% at 100% precision.
# MARGIN deliberately stays at 0.25: dropping it to 0.20 bought ~6 more points of coverage but left only a
# 0.05 buffer against the 'stolen TrxID' pattern, whose real-payer/attacker score gap is 0.15.
AUTO_MIN_SCORE = 0.55
AUTO_MARGIN = 0.25
SUGGEST_MIN_SCORE = 0.25
MIN_STRONG_FOR_AUTO = 2
MAX_CANDIDATES = 5


@dataclass(frozen=True)
class PaymentView:
    id: int
    trx_id: str
    amount: Decimal            # the still-UNAPPLIED part
    sender_phone: str
    received_at: datetime


@dataclass(frozen=True)
class OrderView:
    id: int
    number: str
    customer_phone: str
    claimed_trx_id: str
    outstanding: Decimal       # what is still owed
    created_at: datetime


@dataclass
class Candidate:
    order_id: int
    number: str
    score: float
    signals: tuple[str, ...]


@dataclass
class Decision:
    action: str                # AUTO | SUGGEST | NONE
    candidates: list[Candidate] = field(default_factory=list)
    reason: str = ""


def _phone_near(a: str, b: str) -> bool:
    if not a or not b or len(a) != len(b) or a == b:
        return False
    return sum(1 for x, y in zip(a, b) if x != y) == 1


def score_pair(p: PaymentView, o: OrderView, *, claim_is_unique: bool) -> Candidate:
    sig: list[str] = []
    phone_sig = None
    if p.sender_phone and o.customer_phone:
        if p.sender_phone == o.customer_phone:
            phone_sig = "PHONE"
        elif _phone_near(p.sender_phone, o.customer_phone):
            phone_sig = "PHONE_NEAR"
    if claim_is_unique and o.claimed_trx_id and o.claimed_trx_id == p.trx_id:
        known_other = bool(p.sender_phone and o.customer_phone) and phone_sig is None
        sig.append("TRX_CLAIM_OTHER_PHONE" if known_other else "TRX_CLAIM")
    if phone_sig:
        sig.append(phone_sig)
    if p.amount == o.outstanding:
        sig.append("AMOUNT_EXACT")
    elif p.amount < o.outstanding:
        sig.append("AMOUNT_PARTIAL")
    else:
        sig.append("AMOUNT_OVER")
    age = p.received_at - o.created_at
    if age < -JUST_BEFORE_WINDOW:
        sig.append("PAID_BEFORE_ORDER")
    elif age < timedelta(0):
        sig.append("TIME_JUST_BEFORE")
    elif age <= timedelta(hours=24):
        sig.append("TIME_24H")
    elif age <= timedelta(hours=72):
        sig.append("TIME_72H")
    return Candidate(o.id, o.number, round(sum(WEIGHTS[s] for s in sig), 4), tuple(sig))


def decide(p: PaymentView, orders: list[OrderView]) -> Decision:
    if not orders:
        return Decision("NONE", reason="no open orders")
    # A TrxID claimed by 2+ open orders is not evidence for any of them.
    claimers = [o for o in orders if o.claimed_trx_id and o.claimed_trx_id == p.trx_id]
    unique_claim = len(claimers) == 1
    cands = [score_pair(p, o, claim_is_unique=unique_claim) for o in orders]
    cands = [c for c in cands if c.score >= SUGGEST_MIN_SCORE]
    created = {o.id: o.created_at for o in orders}
    cands.sort(key=lambda c: (-c.score, created[c.order_id], c.order_id))  # deterministic: older order first
    cands = cands[:MAX_CANDIDATES]
    if not cands:
        return Decision("NONE", reason="no order looks like a match")
    top = cands[0]
    second = cands[1].score if len(cands) > 1 else 0.0
    strong = sum(1 for s in top.signals if s in STRONG)
    notes = []
    if len(claimers) > 1:
        notes.append("several orders claim this TrxID")
    ok = (top.score >= AUTO_MIN_SCORE and (top.score - second) >= AUTO_MARGIN
          and strong >= MIN_STRONG_FOR_AUTO and "AMOUNT_OVER" not in top.signals
          and "PAID_BEFORE_ORDER" not in top.signals and len(claimers) <= 1)
    if ok:
        return Decision("AUTO", cands, "clear winner with independent evidence")
    if top.score - second < AUTO_MARGIN and len(cands) > 1:
        notes.append("more than one plausible order")
    if strong < MIN_STRONG_FOR_AUTO:
        notes.append("not enough independent evidence")
    if "AMOUNT_OVER" in top.signals:
        notes.append("payment is more than owed")
    return Decision("SUGGEST", cands, "; ".join(notes) or "needs a person to confirm")
