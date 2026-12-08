"""Paying for a listing. The rules in one place; the views only translate HTTP.

Flow: the buyer starts a checkout (the payments service creates an order and says where to pay), pays the seller's own bKash or
Nagad number, then gives us the transaction id and the number they paid from. The seller's payment SMS is what proves it. When the
service says the order is paid (a signed webhook, or the answer to a claim), we mark the listing sold to that buyer, so the
review is a verified purchase backed by a real payment record."""
import re
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.friends.services import is_blocked_between
from apps.marketplace.models import Listing, Offer
from apps.notifications.services import notify, notify_many
from apps.posts.models import SavedPost

from . import client as pay_client
from .client import PayError
from .models import Payment, PaymentProfile, WebhookReceipt

BD_MOBILE = re.compile(r'^01[3-9]\d{8}$')


def enabled():
    return bool(settings.PAYMENTS_ENABLED)


def require_enabled():
    if not enabled():
        raise serializers.ValidationError({'detail': 'Payments are not set up on this server yet.'})


def as_validation(e: PayError):
    """A refusal from the payments service becomes a plain 400/409/503 with its own words; a network problem a 503."""
    from rest_framework.exceptions import APIException

    class Upstream(APIException):
        status_code = e.status if e.status in (400, 404, 409, 429, 503) else 400
        default_detail = e.message
        default_code = e.code.lower()
    return Upstream(e.message)


def normalize_phone(raw: str) -> str:
    s = re.sub(r'[\s\-]', '', str(raw or ''))
    if s.startswith('+88'):
        s = s[3:]
    elif s.startswith('88') and len(s) == 13:
        s = s[2:]
    if not BD_MOBILE.match(s):
        raise serializers.ValidationError('Enter a valid Bangladeshi mobile number (01XXXXXXXXX).')
    return s


# ---------------------------------------------------------------------------------------------------------------- seller
def set_seller_numbers(user, bkash: str, nagad: str) -> PaymentProfile:
    """Save where buyers should send money and link the seller to the payments service (it opens their record book)."""
    require_enabled()
    bkash = normalize_phone(bkash) if bkash else ''
    nagad = normalize_phone(nagad) if nagad else ''
    if not (bkash or nagad):
        raise serializers.ValidationError({'detail': 'Give at least one bKash or Nagad number.'})
    try:
        pay_client.get_client().link_seller(user.pk, user.full_name or user.username, bkash, nagad)
    except PayError as e:
        raise as_validation(e)
    profile, _ = PaymentProfile.objects.update_or_create(user=user, defaults={'bkash_number': bkash, 'nagad_number': nagad,
                                                                               'linked_at': timezone.now()})
    return profile


def import_sms(seller, text: str):
    """The seller pastes the payment SMS they received; the payments service reads, records and matches them to open orders."""
    require_enabled()
    messages = [m.strip() for m in re.split(r'\n\s*\n', text or '') if m.strip()]
    if not messages:
        raise serializers.ValidationError({'text': ['Paste at least one payment message.']})
    if len(messages) > 50:
        raise serializers.ValidationError({'text': ['Paste at most 50 messages at a time.']})
    if not PaymentProfile.objects.filter(user=seller, linked_at__isnull=False).exists():
        raise serializers.ValidationError({'detail': 'Set your bKash or Nagad number first.'})
    try:
        summary = pay_client.get_client().sms(seller.pk, messages)
    except PayError as e:
        raise as_validation(e)
    # Orders paid by these messages are reported by webhook; look at the open ones now too so the seller sees the result at once.
    for p in Payment.objects.filter(listing__post__author=seller, status=Payment.PENDING).select_related('listing__post__author', 'buyer'):
        try:
            refresh(p)
        except (PayError, serializers.ValidationError):
            pass
    return summary


# ---------------------------------------------------------------------------------------------------------------- buyer
def _expected_amount(listing: Listing, buyer) -> Decimal:
    """What this buyer owes: the offer the seller accepted from them, otherwise the asking price."""
    offer = Offer.objects.filter(listing=listing, buyer=buyer, status=Offer.ACCEPTED).order_by('-id').first()
    return offer.amount if offer else listing.price


def checkout(listing: Listing, buyer) -> Payment:
    require_enabled()
    post = listing.post
    seller = post.author
    if seller.pk == buyer.pk:
        raise serializers.ValidationError({'detail': 'You cannot pay for your own listing.'})
    if is_blocked_between(seller, buyer):
        raise PermissionDenied('You cannot pay for this listing.')
    if listing.status != Listing.AVAILABLE:
        raise serializers.ValidationError({'detail': 'This listing has been sold.'})
    if listing.currency != settings.PAY_CURRENCY:
        raise serializers.ValidationError({'detail': f'Online payment is available for listings priced in {settings.PAY_CURRENCY}.'})
    profile = PaymentProfile.objects.filter(user=seller, linked_at__isnull=False).first()
    if profile is None:
        raise serializers.ValidationError({'detail': 'The seller has not set up payments yet. Ask them in the chat.'})
    amount = _expected_amount(listing, buyer)
    if amount <= 0:
        raise serializers.ValidationError({'detail': 'This listing has no price to pay. Ask the seller in the chat.'})
    client = pay_client.get_client()
    with transaction.atomic():
        live = Payment.objects.select_for_update().filter(listing=listing, buyer=buyer, status__in=[Payment.PENDING, Payment.PAID]).first()
        if live is not None and live.status == Payment.PAID:
            return live
        if live is not None and live.amount != amount:      # the price was renegotiated since: start a fresh order
            try:
                client.cancel(seller.pk, live.ref)
            except PayError:
                pass
            live.status = Payment.CANCELLED
            live.save(update_fields=['status', 'updated_at'])
            live = None
        if live is None:
            try:
                live = Payment.objects.create(listing=listing, buyer=buyer, amount=amount, currency=settings.PAY_CURRENCY)
            except IntegrityError:
                live = Payment.objects.get(listing=listing, buyer=buyer, status__in=[Payment.PENDING, Payment.PAID])
        try:
            order = client.create_order(seller.pk, live.ref, buyer.pk, buyer.full_name or buyer.username, listing.title, live.amount)
        except PayError as e:
            raise as_validation(e)
        apply_status(live, order)
        return live


def apply_status(payment: Payment, order: dict, evidence: str = '') -> Payment:
    """Copy what the payments service says about the order onto our row; if it is paid, complete the sale."""
    payment.trx_id = order.get('claimed_trx_id') or payment.trx_id
    payment.claim_state = order.get('claim_state', '') or ''
    payment.instructions = {'pay_to': order.get('pay_to', {}), 'reference': order.get('reference', '')}
    payment.save(update_fields=['trx_id', 'claim_state', 'instructions', 'updated_at'])
    if order.get('payment_status') == 'PAID':
        mark_paid(payment, order.get('evidence') or evidence)       # the service knows what backs it; our guess is only a fallback
    return payment


def claim(payment: Payment, buyer, trx_id: str, sender_phone: str) -> Payment:
    require_enabled()
    if payment.buyer_id != buyer.pk:
        raise PermissionDenied()
    if payment.status != Payment.PENDING:
        raise serializers.ValidationError({'detail': f'This payment is already {payment.status}.'})
    try:
        order = pay_client.get_client().claim(payment.listing.post.author_id, payment.ref, trx_id.strip(), normalize_phone(sender_phone))
    except PayError as e:
        raise as_validation(e)
    # Only a payment record or a gateway can settle a claim by itself; the seller's word goes through confirm().
    return apply_status(payment, order, Payment.RECORD)


def confirm_by_seller(payment: Payment, seller) -> Payment:
    require_enabled()
    if payment.listing.post.author_id != seller.pk:
        raise PermissionDenied('Only the seller can confirm a payment.')
    if payment.status != Payment.PENDING:
        raise serializers.ValidationError({'detail': f'This payment is already {payment.status}.'})
    try:
        order = pay_client.get_client().confirm(seller.pk, payment.ref)
    except PayError as e:
        raise as_validation(e)
    return apply_status(payment, order, Payment.SELLER)


def refresh(payment: Payment) -> Payment:
    """Ask the service where the order stands (a webhook may be late). Only for pending payments."""
    if payment.status != Payment.PENDING or not enabled():
        return payment
    try:
        order = pay_client.get_client().order(payment.listing.post.author_id, payment.ref)
    except PayError as e:
        raise as_validation(e)
    return apply_status(payment, order)


# ---------------------------------------------------------------------------------------------------------------- the sale
def mark_paid(payment: Payment, evidence: str = '') -> bool:
    """Idempotent. Marks the payment paid and the listing sold to this buyer, and tells both people. Returns True the first time."""
    with transaction.atomic():
        p = Payment.objects.select_for_update().select_related('listing__post__author', 'buyer').get(pk=payment.pk)
        if p.status == Payment.PAID:
            if evidence and not p.evidence:
                p.evidence = evidence
                p.save(update_fields=['evidence', 'updated_at'])
            payment.status, payment.evidence = p.status, p.evidence
            return False
        p.status, p.paid_at, p.evidence = Payment.PAID, timezone.now(), evidence or p.evidence
        p.save(update_fields=['status', 'paid_at', 'evidence', 'updated_at'])
        listing, seller, buyer = Listing.objects.select_for_update().get(pk=p.listing_id), p.listing.post.author, p.buyer
        if listing.status == Listing.AVAILABLE:
            listing.status, listing.sold_to = Listing.SOLD, buyer
            listing.save(update_fields=['status', 'sold_to'])
            listing.offers.filter(status=Offer.PENDING).update(status=Offer.CLOSED)
            notify_many(SavedPost.objects.filter(post=listing.post).exclude(user_id=buyer.pk).values_list('user_id', flat=True),
                        seller, 'listing_sold', post=listing.post)
            notify(buyer, seller, 'sold_to_you', post=listing.post)
        # (a listing already sold to someone else keeps its buyer; the seller is still told that money arrived, and must refund it)
        notify(seller, buyer, 'payment_received', post=listing.post)
        notify(buyer, seller, 'payment_confirmed', post=listing.post)
        others = list(Payment.objects.filter(listing=listing, status=Payment.PENDING).exclude(pk=p.pk).select_related('buyer'))
    payment.status, payment.evidence, payment.paid_at = p.status, p.evidence, p.paid_at
    for o in others:                                           # the listing is sold: the other buyers' open orders are not needed any more
        try:
            pay_client.get_client().cancel(seller.pk, o.ref)
        except PayError:
            pass
        Payment.objects.filter(pk=o.pk, status=Payment.PENDING).update(status=Payment.CANCELLED)
    return True


def mark_reversed(payment: Payment) -> bool:
    with transaction.atomic():
        p = Payment.objects.select_for_update().select_related('listing__post__author', 'buyer').get(pk=payment.pk)
        if p.status != Payment.PAID:
            return False
        p.status = Payment.REVERSED
        p.save(update_fields=['status', 'updated_at'])
        notify(p.listing.post.author, p.buyer, 'payment_reversed', post=p.listing.post)
    return True


# ---------------------------------------------------------------------------------------------------------------- webhook
def handle_event(event: dict) -> str:
    """Process one verified event from the payments service. Returns what happened (for the log and the tests).

    Delivery is at-least-once, so the same event can arrive twice. Processing is idempotent; the receipt is written only after it
    succeeded, so an event that crashed halfway is retried instead of being dropped as a duplicate."""
    event_id = str(event.get('id', ''))
    if not event_id:
        return 'ignored'
    if WebhookReceipt.objects.filter(event_id=event_id).exists():
        return 'duplicate'
    result = _process(event)
    WebhookReceipt.objects.get_or_create(event_id=event_id)
    return result


def _process(event: dict) -> str:
    data = event.get('data') or {}
    kind = event.get('type')
    if kind not in ('order.paid', 'order.payment_reversed'):
        return 'ignored'
    payment = Payment.objects.filter(ref=data.get('external_ref', '')).first()
    if payment is None:
        from apps.credits import services as credits       # not a sale: it may be a credit top-up (imported here: credits builds on payments)
        return credits.handle_event(kind, data) or 'unknown'
    if kind == 'order.paid':
        if Decimal(str(data.get('amount', '0'))) != payment.amount:
            return 'amount_mismatch'          # never complete a sale for a different amount than we asked for
        payment.trx_id = data.get('trx_id') or payment.trx_id
        payment.save(update_fields=['trx_id', 'updated_at'])
        mark_paid(payment, data.get('evidence', ''))
        return 'paid'
    mark_reversed(payment)
    return 'reversed'
