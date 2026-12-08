"""Credits: prepaid service credit that pays for boosting a listing (ADR 0019).

Credit is a voucher for Hubbly's own service, not money: it cannot be withdrawn, sent to another person, or used to pay a seller.
A person gets it by paying the *platform's own* bKash or Nagad number; the payments service (PayMatch) proves the money arrived,
exactly as for a sale, and only then do we post credit. Spending is one database transaction (take the credit, create the boost)."""
import re
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.accounts.models import User
from apps.marketplace.models import Listing
from apps.notifications.models import Notification
from apps.payments import client as pay_client
from apps.payments import services as pay
from apps.payments.client import PayError
from apps.core.live import push

from . import ledger
from .models import Boost, CreditEntry, TopUp

PLATFORM = 'platform'                 # the platform's own seller id in the payments service
STALE_AFTER = timedelta(hours=48)     # an unclaimed top-up this old is an abandoned one: hidden from staff, cancelled when its owner next looks
SMS_REFRESH_LIMIT = 50                # most pending top-ups re-read after a paste (the webhook is the main path; this only makes it instant)
REQUEST_ID = re.compile(r'^[A-Za-z0-9_-]{8,40}$')


def enabled() -> bool:
    return bool(settings.CREDITS_ENABLED and pay.enabled())


def require_enabled():
    if not enabled():
        raise serializers.ValidationError({'detail': 'Credits are not set up on this server yet.'})


def prices() -> dict:
    """{days: credits} from BOOST_PRICES="1:50,3:120,7:250"."""
    out = {}
    for part in settings.BOOST_PRICES.split(','):
        days, _, cost = part.strip().partition(':')
        if days.isdigit() and cost.isdigit() and int(days) > 0 and int(cost) > 0:
            out[int(days)] = int(cost)
    return out


def system_user() -> User:
    """The sender of automatic notices ("Hubbly added credit to your account"). Cannot log in, and its name cannot be registered
    (usernames are letters, numbers and underscores)."""
    u = User.objects.filter(username='hubbly.system').first()
    if u is None:
        u = User.objects.create_user(username='hubbly.system', email='system@hubbly.invalid', password=None, first_name='Hubbly', is_active=False)
    return u


def _tell(user, verb):
    Notification.objects.create(recipient=user, actor=system_user(), verb=verb)
    push([user.pk], {'type': 'notification'})


# ---------------------------------------------------------------------------------------------------------------- top-up
def _link_platform():
    try:
        pay_client.get_client().link_seller(PLATFORM, 'Hubbly', settings.PLATFORM_BKASH_NUMBER, settings.PLATFORM_NAGAD_NUMBER)
    except PayError as e:
        raise pay.as_validation(e)


def start_topup(user, amount) -> TopUp:
    require_enabled()
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        raise serializers.ValidationError({'amount': ['Enter a whole number of taka.']})
    lo, hi, cap = settings.CREDITS_TOPUP_MIN, settings.CREDITS_TOPUP_MAX, settings.CREDITS_MAX_BALANCE
    if not lo <= amount <= hi:
        raise serializers.ValidationError({'amount': [f'Top up between {lo} and {hi}.']})
    if ledger.balance(user) + amount > cap:
        raise serializers.ValidationError({'amount': [f'Your balance cannot go above {cap}. Spend some credit first.']})
    _link_platform()
    client = pay_client.get_client()
    with transaction.atomic():
        live = TopUp.objects.select_for_update().filter(user=user, status=TopUp.PENDING).first()
        if live is not None and live.amount != amount:          # a different amount: start over, the old order is not needed
            try:
                client.cancel(PLATFORM, live.ref)
            except PayError:
                pass
            live.status = TopUp.CANCELLED
            live.save(update_fields=['status', 'updated_at'])
            live = None
        if live is None:
            try:
                live = TopUp.objects.create(user=user, amount=amount)
            except IntegrityError:
                live = TopUp.objects.get(user=user, status=TopUp.PENDING)
        try:
            order = client.create_order(PLATFORM, live.ref, user.pk, user.full_name or user.username, f'Hubbly credit {live.amount}', Decimal(live.amount))
        except PayError as e:
            raise pay.as_validation(e)
        return _apply(live, order)


def _apply(topup: TopUp, order: dict, evidence: str = '') -> TopUp:
    topup.trx_id = order.get('claimed_trx_id') or topup.trx_id
    topup.claim_state = order.get('claim_state', '') or ''
    topup.instructions = {'pay_to': order.get('pay_to', {}), 'reference': order.get('reference', '')}
    topup.save(update_fields=['trx_id', 'claim_state', 'instructions', 'updated_at'])
    if order.get('payment_status') == 'PAID':
        mark_paid(topup, order.get('evidence') or evidence)
    return topup


def claim(topup: TopUp, user, trx_id: str, sender_phone: str) -> TopUp:
    require_enabled()
    if topup.user_id != user.pk:
        raise PermissionDenied()
    if topup.status != TopUp.PENDING:
        raise serializers.ValidationError({'detail': f'This top-up is already {topup.status}.'})
    try:
        order = pay_client.get_client().claim(PLATFORM, topup.ref, trx_id.strip(), pay.normalize_phone(sender_phone))
    except PayError as e:
        raise pay.as_validation(e)
    return _apply(topup, order, TopUp.RECORD)


def staff_confirm(topup: TopUp, staff) -> TopUp:
    """A staff member saw the money arrive but there is no payment message to match: their word, labelled as such."""
    require_enabled()
    if topup.status != TopUp.PENDING:
        raise serializers.ValidationError({'detail': f'This top-up is already {topup.status}.'})
    try:
        order = pay_client.get_client().confirm(PLATFORM, topup.ref)
    except PayError as e:
        raise pay.as_validation(e)
    return _apply(topup, order, TopUp.SELLER)


def waiting(include_stale: bool = False):
    """Top-ups staff may need to act on: pending ones the person has claimed (they gave a TrxID) or started recently. Most people who start
    a top-up never pay; those stay out of the way instead of burying the real ones."""
    qs = TopUp.objects.filter(status=TopUp.PENDING)
    if not include_stale:
        qs = qs.filter(Q(trx_id__gt='') | Q(created_at__gte=timezone.now() - STALE_AFTER))
    return qs


def expire_stale(user) -> None:
    """Cancel this person's abandoned top-up (never claimed, older than STALE_AFTER) so it does not wait forever."""
    for t in TopUp.objects.filter(user=user, status=TopUp.PENDING, trx_id='', created_at__lt=timezone.now() - STALE_AFTER):
        if enabled():
            try:
                pay_client.get_client().cancel(PLATFORM, t.ref)
            except PayError:
                pass
        TopUp.objects.filter(pk=t.pk, status=TopUp.PENDING, trx_id='').update(status=TopUp.CANCELLED)


def refresh(topup: TopUp) -> TopUp:
    if topup.status != TopUp.PENDING or not enabled():
        return topup
    try:
        order = pay_client.get_client().order(PLATFORM, topup.ref)
    except PayError as e:
        raise pay.as_validation(e)
    return _apply(topup, order)


def import_sms(text: str) -> dict:
    """Staff paste the payment messages the platform's number received; the service matches them to open top-ups."""
    require_enabled()
    messages = [m.strip() for m in re.split(r'\n\s*\n', text or '') if m.strip()]
    if not messages:
        raise serializers.ValidationError({'text': ['Paste at least one payment message.']})
    if len(messages) > 50:
        raise serializers.ValidationError({'text': ['Paste at most 50 messages at a time.']})
    _link_platform()
    try:
        summary = pay_client.get_client().sms(PLATFORM, messages)
    except PayError as e:
        raise pay.as_validation(e)
    for t in TopUp.objects.filter(status=TopUp.PENDING, trx_id__gt='').order_by('-id')[:SMS_REFRESH_LIMIT]:      # only claimed ones can be matched
        try:
            refresh(t)
        except (PayError, serializers.ValidationError):
            pass
    return summary


def mark_paid(topup: TopUp, evidence: str = '') -> bool:
    """Idempotent: the first call posts the credit, later calls (a webhook replay, a second poll) change nothing."""
    with transaction.atomic():
        t = TopUp.objects.select_for_update().select_related('user').get(pk=topup.pk)
        if t.status == TopUp.PAID:
            if evidence and not t.evidence:
                t.evidence = evidence
                t.save(update_fields=['evidence', 'updated_at'])
            topup.status, topup.evidence = t.status, t.evidence
            return False
        if t.status == TopUp.REVERSED:                  # terminal: the payment was taken back, a new top-up is needed
            return False
        t.status, t.paid_at, t.evidence = TopUp.PAID, timezone.now(), evidence or t.evidence
        t.save(update_fields=['status', 'paid_at', 'evidence', 'updated_at'])
        ledger.post(t.user, t.amount, CreditEntry.TOPUP, f'topup:{t.ref}', note=f'Top-up {t.ref}')
        _tell(t.user, 'credits_added')
    topup.status, topup.evidence, topup.paid_at = t.status, t.evidence, t.paid_at
    return True


def mark_reversed(topup: TopUp) -> bool:
    """The payment was reversed after we credited it. Take the credit back even if some is spent: the balance may go negative, which
    only blocks further spending until it is topped up (or staff adjust it)."""
    with transaction.atomic():
        t = TopUp.objects.select_for_update().select_related('user').get(pk=topup.pk)
        if t.status != TopUp.PAID:
            return False
        t.status = TopUp.REVERSED
        t.save(update_fields=['status', 'updated_at'])
        ledger.post(t.user, -t.amount, CreditEntry.REVERSAL, f'topup-reversal:{t.ref}', floor=False, note=f'Reversed top-up {t.ref}')
        _tell(t.user, 'credits_reversed')
    return True


def handle_event(kind: str, data: dict):
    """A signed event from the payments service about one of our top-up orders. Returns a word for the log, or None when the order
    is not a top-up (the caller then tries other kinds of order)."""
    t = TopUp.objects.filter(ref=data.get('external_ref', '')).first()
    if t is None:
        return None
    if kind == 'order.paid':
        if Decimal(str(data.get('amount', '0'))) != Decimal(t.amount):
            return 'amount_mismatch'
        t.trx_id = data.get('trx_id') or t.trx_id
        t.save(update_fields=['trx_id', 'updated_at'])
        mark_paid(t, data.get('evidence', ''))
        return 'topup_paid' if t.status == TopUp.PAID else 'topup_ignored'
    mark_reversed(t)
    return 'topup_reversed'


# ---------------------------------------------------------------------------------------------------------------- boost
def boost_status(listing: Listing) -> dict:
    now = timezone.now()
    active = listing.boosts.filter(ends_at__gt=now).order_by('-ends_at').first()
    if active is None:
        return {'active': False, 'ends_at': None, 'views_since': 0}
    return {'active': True, 'ends_at': active.ends_at, 'views_since': max(0, listing.view_count - active.views_at_start)}


def buy_boost(user, listing: Listing, days, request_id) -> Boost:
    """Spend credit to feature `listing` for `days`. `request_id` (made by the page) makes a double click or a retry charge once."""
    require_enabled()
    if listing.post.author_id != user.pk:
        raise PermissionDenied('Only the seller can boost this listing.')
    if not isinstance(request_id, str) or not REQUEST_ID.match(request_id):
        raise serializers.ValidationError({'request_id': ['A request id of 8-40 letters, numbers, - or _ is required.']})
    ref = f'boost:{user.pk}:{request_id}'
    done = CreditEntry.objects.filter(ref=ref).first()
    if done is not None:                                            # this exact request already went through
        return done.boost
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 0
    cost = prices().get(days)
    if cost is None:
        raise serializers.ValidationError({'days': [f'Choose one of: {", ".join(str(d) for d in sorted(prices()))} days.']})
    with transaction.atomic():
        li = Listing.objects.select_for_update().get(pk=listing.pk)
        if li.status != Listing.AVAILABLE:
            raise serializers.ValidationError({'detail': 'Only a listing that is still for sale can be boosted.'})
        now = timezone.now()
        active = li.boosts.filter(ends_at__gt=now).order_by('-ends_at').first()
        ends = (active.ends_at if active else now) + timedelta(days=days)
        if ends - now > timedelta(days=settings.BOOST_MAX_AHEAD_DAYS):
            raise serializers.ValidationError({'detail': f'A listing can be boosted at most {settings.BOOST_MAX_AHEAD_DAYS} days ahead.'})
        entry, created = ledger.post(user, -cost, CreditEntry.SPEND, ref, note=f'Boost listing {li.post_id} for {days} day{"s" if days != 1 else ""}')
        if not created:                                             # the same request won a race a moment ago
            return entry.boost
        return Boost.objects.create(listing=li, user=user, days=days, credits=cost, starts_at=now, ends_at=ends, entry=entry,
                                    views_at_start=active.views_at_start if active else li.view_count)
