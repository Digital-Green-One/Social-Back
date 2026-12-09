"""Buying with the wallet: the money is set aside (a hold account per order) until the buyer confirms, a deadline passes, or staff decide a
dispute. One function per state change; each locks the order, checks the state, and posts one journal whose ref makes it happen once.

PRACTICE MONEY NEVER HAS A REAL-WORLD EFFECT. A practice order does not mark the listing sold, does not set sold-to, does not unlock a
verified-purchase review and does not use the payment notifications or badges. It exists between two people who both switched practice on,
and every message about it says it is play money."""
import re
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.friends.services import is_blocked_between
from apps.marketplace import offers as offer_rules
from apps.marketplace.models import Listing
from apps.notifications.services import notify, system_user

from . import ledger, providers
from .models import FintechProfile, Order
from .services import require_enabled

REQUEST_ID = re.compile(r'^[A-Za-z0-9_-]{8,40}$')


def practice_mode() -> bool:
    return settings.FINTECH_MODE == 'practice'


def opted_in(user) -> bool:
    return FintechProfile.objects.filter(user=user, practice=True).exists()


def set_practice(user, on: bool) -> FintechProfile:
    require_enabled()
    p, _ = FintechProfile.objects.update_or_create(user=user, defaults={'practice': bool(on)})
    return p


def fee_for(amount: Decimal) -> Decimal:
    return min(amount, ledger.q(amount * Decimal(settings.FINTECH_FEE_PERCENT) / 100))


def refusal(listing: Listing, buyer):
    """Why this person cannot buy this listing with the wallet, or None. One place, so the page and the purchase agree."""
    seller = listing.post.author
    if not settings.FINTECH_ENABLED:
        return 'Wallet is not set up on this server yet.'
    if not practice_mode() and not providers.custody_available():
        return 'Paying from a wallet needs a licensed provider to hold the money, and none is connected.'
    if seller.pk == buyer.pk:
        return 'You cannot buy your own listing.'
    if is_blocked_between(seller, buyer):
        return 'You cannot buy this listing.'
    if listing.status != Listing.AVAILABLE:
        return 'This listing has been sold.'
    if listing.currency != settings.FINTECH_CURRENCY:
        return f'The wallet works with listings priced in {settings.FINTECH_CURRENCY}.'
    if practice_mode():
        if not opted_in(buyer):
            return 'Switch on practice money in your wallet first. Nothing real is paid.'
        if not opted_in(seller):
            return 'The seller has not switched on practice money.'
    return None


def place(buyer, listing: Listing, request_id) -> Order:
    require_enabled()
    if not isinstance(request_id, str) or not REQUEST_ID.match(request_id):
        raise serializers.ValidationError({'request_id': ['A request id of 8-40 letters, numbers, - or _ is required.']})
    key = f'{buyer.pk}:{request_id}'
    done = Order.objects.filter(request_key=key).first()
    if done is not None:
        return done
    why = refusal(listing, buyer)
    if why:
        if is_blocked_between(listing.post.author, buyer):
            raise PermissionDenied(why)
        raise serializers.ValidationError({'detail': why})
    amount = ledger.q(offer_rules.agreed_price(listing, buyer))
    if amount <= 0:
        raise serializers.ValidationError({'detail': 'This listing has no price to pay.'})
    seller = listing.post.author
    with transaction.atomic():
        li = Listing.objects.select_for_update().get(pk=listing.pk)
        if li.status != Listing.AVAILABLE:
            raise serializers.ValidationError({'detail': 'This listing has been sold.'})
        if Order.objects.filter(listing=li, funding=Order.WALLET, practice=practice_mode(), status__in=Order.LIVE).exists():
            raise serializers.ValidationError({'detail': 'Someone else already has an order in progress for this item.'})
        order = Order.objects.create(listing=li, title=li.title, buyer=buyer, seller=seller, amount=amount, currency=li.currency, practice=practice_mode(),
                                     request_key=key, deadline_at=timezone.now() + timedelta(days=settings.FINTECH_SHIP_DAYS))
        ledger.post(f'order:{order.ref}:fund', 'order_fund', [(ledger.wallet(buyer, order.currency), -amount), (ledger.hold(order.ref, order.currency), amount)],
                    memo=f'Practice order: {order.title}'[:200] if order.practice else f'Order: {order.title}'[:200])
        notify(seller, buyer, 'fin_funded', post=li.post)
    return order


def _lock(order: Order) -> Order:
    return Order.objects.select_for_update().select_related('buyer', 'seller', 'listing__post').get(pk=order.pk)


def _tell(o: Order, to, verb: str, actor=None):
    notify(to, actor or system_user(), verb, post=o.listing.post if o.listing_id else None)


def _release(o: Order, memo: str) -> None:
    fee = fee_for(o.amount)
    ledger.post(f'order:{o.ref}:release', 'order_release',
                [(ledger.hold(o.ref, o.currency), -o.amount), (ledger.wallet(o.seller, o.currency), o.amount - fee), (ledger.fees(o.currency), fee)], memo=memo)
    o.status, o.fee, o.released_at, o.deadline_at = Order.RELEASED, fee, timezone.now(), None


def _refund(o: Order, memo: str) -> None:
    ledger.post(f'order:{o.ref}:refund', 'order_refund', [(ledger.hold(o.ref, o.currency), -o.amount), (ledger.wallet(o.buyer, o.currency), o.amount)], memo=memo)
    o.status, o.released_at, o.deadline_at = Order.REFUNDED, timezone.now(), None


def ship(order: Order, user) -> Order:
    with transaction.atomic():
        o = _lock(order)
        if o.seller_id != user.pk:
            raise PermissionDenied('Only the seller can mark an order as shipped.')
        if o.status != Order.FUNDED:
            raise serializers.ValidationError({'detail': f'This order is {o.status}.'})
        o.status, o.shipped_at = Order.SHIPPED, timezone.now()
        o.deadline_at = o.shipped_at + timedelta(days=settings.FINTECH_RELEASE_DAYS)
        o.save(update_fields=['status', 'shipped_at', 'deadline_at', 'updated_at'])
        _tell(o, o.buyer, 'fin_shipped', o.seller)
    return o


def confirm(order: Order, user) -> Order:
    """The buyer says it arrived: the money is released to the seller (minus the fee)."""
    with transaction.atomic():
        o = _lock(order)
        if o.buyer_id != user.pk:
            raise PermissionDenied('Only the buyer can confirm delivery.')
        if o.status != Order.SHIPPED:
            raise serializers.ValidationError({'detail': 'You can confirm delivery once the seller has marked it shipped.' if o.status == Order.FUNDED else f'This order is {o.status}.'})
        _release(o, f'Released: {o.title}'[:200])
        o.save(update_fields=['status', 'fee', 'released_at', 'deadline_at', 'updated_at'])
        _tell(o, o.seller, 'fin_released', o.buyer)
    return o


def cancel(order: Order, user) -> Order:
    """The buyer cancels before it is shipped, or the seller refunds at any time before release: the money goes back to the buyer."""
    with transaction.atomic():
        o = _lock(order)
        if user.pk not in (o.buyer_id, o.seller_id):
            raise PermissionDenied()
        allowed = [Order.FUNDED] if user.pk == o.buyer_id else [Order.FUNDED, Order.SHIPPED]
        if o.status not in allowed:
            raise serializers.ValidationError({'detail': f'This order is {o.status}.' if o.status != Order.SHIPPED else 'It has been shipped: open a dispute instead.'})
        _refund(o, f'Refunded: {o.title}'[:200])
        o.save(update_fields=['status', 'released_at', 'deadline_at', 'updated_at'])
        _tell(o, o.seller if user.pk == o.buyer_id else o.buyer, 'fin_refunded', user)
    return o


def dispute(order: Order, user, reason: str) -> Order:
    reason = (reason or '').strip()
    if len(reason) < 10:
        raise serializers.ValidationError({'reason': ['Say what went wrong, in at least a sentence.']})
    with transaction.atomic():
        o = _lock(order)
        if o.buyer_id != user.pk:
            raise PermissionDenied('Only the buyer can open a dispute.')
        if o.status != Order.SHIPPED:
            raise serializers.ValidationError({'detail': 'A dispute can be opened once the order is shipped, and before it is released.'})
        o.status, o.dispute_reason, o.deadline_at = Order.DISPUTED, reason[:500], None
        o.save(update_fields=['status', 'dispute_reason', 'deadline_at', 'updated_at'])
        _tell(o, o.seller, 'fin_disputed', o.buyer)
    return o


def resolve(order: Order, staff, outcome: str, note: str) -> Order:
    """Staff decide a dispute: release to the seller or refund the buyer. A reason is always recorded."""
    note = (note or '').strip()
    if outcome not in ('release', 'refund') or len(note) < 5:
        raise serializers.ValidationError({'detail': 'Choose release or refund and write the reason.'})
    with transaction.atomic():
        o = _lock(order)
        if o.status != Order.DISPUTED:
            raise serializers.ValidationError({'detail': f'This order is {o.status}, not in dispute.'})
        (_release if outcome == 'release' else _refund)(o, f'Dispute decided ({outcome}): {o.title}'[:200])
        o.resolution_note, o.resolved_by = note[:500], staff
        o.save(update_fields=['status', 'fee', 'released_at', 'deadline_at', 'resolution_note', 'resolved_by', 'updated_at'])
        _tell(o, o.buyer, 'fin_released' if outcome == 'release' else 'fin_refunded', staff)
        _tell(o, o.seller, 'fin_released' if outcome == 'release' else 'fin_refunded', staff)
    return o


def apply_deadline(order: Order) -> Order:
    """No cron needed: whenever an order is looked at, a missed deadline is acted on. A seller who never shipped: the buyer is refunded.
    A buyer who never confirmed or disputed: the seller is paid. (`release_due_orders` does the same for orders nobody opens.)"""
    if order.status not in (Order.FUNDED, Order.SHIPPED) or order.deadline_at is None or order.deadline_at > timezone.now():
        return order
    with transaction.atomic():
        o = _lock(order)
        if o.status not in (Order.FUNDED, Order.SHIPPED) or o.deadline_at is None or o.deadline_at > timezone.now():
            return o
        if o.status == Order.FUNDED:
            _refund(o, f'Refunded (not shipped in time): {o.title}'[:200])
            verb, who = 'fin_refunded', (o.buyer, o.seller)
        else:
            _release(o, f'Released (no dispute in time): {o.title}'[:200])
            verb, who = 'fin_released', (o.buyer, o.seller)
        o.save(update_fields=['status', 'fee', 'released_at', 'deadline_at', 'updated_at'])
        for person in who:
            _tell(o, person, verb)
    return o


def apply_due(qs=None) -> int:
    qs = qs if qs is not None else Order.objects.all()
    n = 0
    for o in qs.filter(status__in=[Order.FUNDED, Order.SHIPPED], deadline_at__lte=timezone.now()):
        before = o.status
        if apply_deadline(o).status != before:
            n += 1
    return n


def actions(o: Order, user) -> list:
    """What this person can do with this order right now (the page shows exactly these buttons)."""
    out = []
    if user.pk == o.seller_id:
        if o.status == Order.FUNDED:
            out += ['ship', 'cancel']
        if o.status == Order.SHIPPED:
            out += ['cancel']
    if user.pk == o.buyer_id:
        if o.status == Order.FUNDED:
            out += ['cancel']
        if o.status == Order.SHIPPED:
            out += ['confirm', 'dispute']
    return out
