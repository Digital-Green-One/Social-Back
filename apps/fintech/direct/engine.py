"""Direct payments: the seller's own phone is the source of truth.

A buyer pays the seller's own bKash/Nagad number. The seller pastes the payment SMS they received; each one becomes a PaymentRecord
(proof that money ARRIVED, unique per seller+provider+trx_id so a re-paste counts once). The matcher (ported from PayMatch, same
frozen evaluation) decides which open order a record pays; only an AUTO decision settles by itself, anything weaker is left for the
seller to confirm by hand. Hubbly never holds this money, so there is no ledger entry: the record IS the evidence.

Places that can be paid this way (orders for a listing, the platform's credit top-ups) are SOURCES: each lists its open items for a
seller as matcher views, and settles one item from a record. The engine knows nothing else about them.
"""
import logging
from dataclasses import dataclass, field
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers

from apps.fintech.models import PaymentRecord

from . import matcher
from .parsing import PARSER_VERSION, parse_message, split_messages

log = logging.getLogger('hubbly.fintech.direct')
CENT = Decimal('0.01')
MAX_MESSAGES = 50
MAX_MESSAGE_LEN = 2000


class Source:
    """One kind of thing a payment record can pay."""
    kind = ''

    def views(self, seller) -> list[matcher.OrderView]:
        raise NotImplementedError

    def settle(self, pk: int, record: PaymentRecord) -> bool:
        """Apply the record to item `pk`, idempotently, under locks. True if THIS call settled it."""
        raise NotImplementedError


SOURCES: dict[str, Source] = {}
FORWARD_HANDLERS: list = []       # callables (user) -> handler(text, sender) | None: who owns an SMS-hook key besides an ordinary seller


def forward_handler(user):
    """The function that should receive messages forwarded with this user's hook key (the platform's, for credit top-ups), or None for a seller."""
    for h in FORWARD_HANDLERS:
        fn = h(user)
        if fn is not None:
            return fn
    return None


def register(source: Source) -> None:
    SOURCES[source.kind] = source


@dataclass
class Summary:
    created: list[int] = field(default_factory=list)
    duplicates: int = 0
    ignored: int = 0
    unparsed: list[str] = field(default_factory=list)      # messages we could not read: shown back, never silently dropped
    auto_applied: int = 0
    needs_review: int = 0

    def as_dict(self) -> dict:
        return {'created': len(self.created), 'duplicates': self.duplicates, 'ignored': self.ignored, 'unparsed': len(self.unparsed),
                'unparsed_messages': self.unparsed[:10], 'auto_applied': self.auto_applied, 'needs_review': self.needs_review}


def record(*, seller, provider: str, trx_id: str, amount, sender_phone: str, received_at, time_inferred: bool, raw_text: str,
           parser: str, source: str = PaymentRecord.SMS) -> PaymentRecord | None:
    """Store one received payment. None if this seller already has it (the same SMS pasted twice, or two pastes racing)."""
    amount = Decimal(str(amount)).quantize(CENT)
    if amount <= 0:
        raise serializers.ValidationError({'detail': 'A payment must be more than zero.'})
    trx_id = trx_id.strip().upper()
    try:
        with transaction.atomic():                       # savepoint: a duplicate rolls back cleanly
            return PaymentRecord.objects.create(seller=seller, provider=provider, trx_id=trx_id, amount=amount, sender_phone=sender_phone,
                                                received_at=received_at, time_inferred=time_inferred, raw_text=raw_text[:MAX_MESSAGE_LEN],
                                                parser=parser, parser_version=PARSER_VERSION, source=source)
    except IntegrityError:
        if PaymentRecord.objects.filter(seller=seller, provider=provider, trx_id=trx_id).exists():
            return None
        raise


def import_messages(seller, text: str, source: str = PaymentRecord.SMS, lenient: bool = False) -> Summary:
    """Record and match payment messages. `lenient` (the phone forwarder, which sends every SMS, OTPs included) treats "nothing here" as a quiet no-op."""
    msgs = [m for m in split_messages(text or '') if m and m.strip()]
    if not msgs and lenient:
        return Summary()
    if not msgs:
        raise serializers.ValidationError({'text': ['Paste at least one payment message.']})
    if len(msgs) > MAX_MESSAGES:
        raise serializers.ValidationError({'text': [f'Paste at most {MAX_MESSAGES} messages at a time.']})
    s = Summary()
    now = timezone.now()
    for raw in msgs:
        raw = raw[:MAX_MESSAGE_LEN]
        out = parse_message(raw)
        if out.kind == 'IGNORED':
            s.ignored += 1
            continue
        if out.kind == 'UNPARSED':
            s.unparsed.append(raw)
            continue
        p = out.payment
        rec = record(seller=seller, provider=p.provider, trx_id=p.trx_id, amount=p.amount, sender_phone=p.sender_phone,
                     received_at=p.received_at or now, time_inferred=p.received_at is None, raw_text=raw, parser=p.parser, source=source)
        if rec is None:
            s.duplicates += 1
            continue
        s.created.append(rec.pk)
    rematch(seller, s)          # after ALL are recorded, so a claim that arrived first can find a payment pasted later
    return s


@dataclass
class Outcome:
    action: str                 # AUTO | SUGGEST | NONE
    kind: str = ''
    candidates: list = field(default_factory=list)
    reason: str = ''
    applied: bool = False


def decide(seller, rec: PaymentRecord) -> Outcome:
    """Ask each source in turn; the first that has a verdict wins (a seller is one kind of payee, so in practice only one has items)."""
    for kind, src in SOURCES.items():
        views = src.views(seller)
        if not views:
            continue
        d = matcher.decide(matcher.PaymentView(rec.pk, rec.trx_id, rec.amount, rec.sender_phone, rec.received_at), views)
        if d.action != 'NONE':
            return Outcome(d.action, kind, d.candidates, d.reason)
    return Outcome('NONE', reason='no open item')


def auto_match(seller, rec: PaymentRecord) -> Outcome:
    if rec.settled_ref:
        return Outcome('NONE', reason='already used')
    out = decide(seller, rec)
    if out.action == 'AUTO' and rec.source == PaymentRecord.FORWARDED_UNVERIFIED:
        # The message did not come from a known provider's sender name: anyone can text "You have received Tk...". A person must look.
        out = Outcome('SUGGEST', out.kind, out.candidates, 'unrecognised sender')
    if out.action == 'AUTO':
        top = out.candidates[0]
        out.applied = settle(out.kind, top.order_id, rec.pk)
    return out


def rematch(seller, summary: Summary | None = None) -> Summary:
    """Try every unused record of this seller against the open items (oldest first). Safe to call any time; settling is idempotent."""
    s = summary or Summary()
    for rec in PaymentRecord.objects.filter(seller=seller, settled_ref='').order_by('received_at', 'id'):
        out = auto_match(seller, rec)
        if out.applied:
            s.auto_applied += 1
        elif out.action in ('AUTO', 'SUGGEST'):
            s.needs_review += 1
    return s


def settle(kind: str, pk: int, record_id: int) -> bool:
    """One record pays one item, once. The record is locked first, then the source locks its item (global order: record, then item)."""
    with transaction.atomic():
        rec = PaymentRecord.objects.select_for_update().get(pk=record_id)
        if rec.settled_ref:
            return False
        return SOURCES[kind].settle(pk, rec)
