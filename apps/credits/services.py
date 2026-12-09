"""Credits: prepaid service credit that pays for boosting a listing (ADR 0019).

Credit is a voucher for Hubbly's own service, not money: it cannot be withdrawn, sent to another person, or used to pay a seller.
A person gets it by paying the *platform's own* bKash or Nagad number; the platform's own payment SMS (read by the same direct-payment
engine as a sale) proves the money arrived, and only then do we post credit. Spending is one database transaction (take the credit, create the boost)."""
import re
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.marketplace.models import Listing
from apps.notifications.models import Notification
from apps.notifications.services import system_user
from apps.fintech.direct import claims, engine, matcher, phone, sales
from apps.core.live import push

from . import ledger
from .models import Boost, CreditEntry, TopUp

MAX_CLAIM_CHANGES = 3
STALE_AFTER = timedelta(hours=48)     # an unclaimed top-up this old is an abandoned one: hidden from staff, cancelled when its owner next looks
REQUEST_ID = re.compile(r'^[A-Za-z0-9_-]{8,40}$')


def enabled() -> bool:
    return bool(settings.CREDITS_ENABLED and sales.enabled() and (settings.PLATFORM_BKASH_NUMBER or settings.PLATFORM_NAGAD_NUMBER))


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


def _tell(user, verb):
    Notification.objects.create(recipient=user, actor=system_user(), verb=verb)
    push([user.pk], {'type': 'notification'})


# ---------------------------------------------------------------------------------------------------------------- top-up
def platform():
    """The platform's own payee. Its payment records are kept under the system user, exactly like a seller's."""
    return system_user()


def pay_to() -> dict:
    return {'bkash': settings.PLATFORM_BKASH_NUMBER, 'nagad': settings.PLATFORM_NAGAD_NUMBER}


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
    with transaction.atomic():
        live = TopUp.objects.select_for_update().filter(user=user, status=TopUp.PENDING).first()
        if live is not None and live.amount != amount:          # a different amount: start over
            live.status = TopUp.CANCELLED
            live.save(update_fields=['status', 'updated_at'])
            live = None
        if live is None:
            try:
                with transaction.atomic():
                    live = TopUp(user=user, amount=amount)
                    live.instructions = {'pay_to': pay_to(), 'reference': live.ref}
                    live.save()
            except IntegrityError:
                live = TopUp.objects.get(user=user, status=TopUp.PENDING)
        return live


def _states(topups) -> dict:
    items = list(topups)
    ids = {t.claimed_trx_id for t in items if t.claimed_trx_id}
    claimers = defaultdict(set)
    if ids:
        for pk, trx in TopUp.objects.filter(status__in=[TopUp.PENDING, TopUp.PAID], claimed_trx_id__in=ids).values_list('pk', 'claimed_trx_id'):
            claimers[trx].add(pk)
    return claims.compute(items, claims.records_for(platform().pk, items), claimers)


def _sync_state(topup: TopUp) -> TopUp:
    state = _states([topup])[topup.pk]
    if state != topup.claim_state:
        topup.claim_state = state
        TopUp.objects.filter(pk=topup.pk).update(claim_state=state)
    return topup


def claim(topup: TopUp, user, trx_id: str, sender_phone: str) -> TopUp:
    """The person says how they paid. It only points at a payment; the platform's own records settle it."""
    require_enabled()
    if topup.user_id != user.pk:
        raise PermissionDenied()
    try:
        trx, ph = phone.normalize_trx(trx_id), phone.normalize(sender_phone)
    except ValueError as e:
        raise serializers.ValidationError({'detail': str(e)})
    with transaction.atomic():
        t = TopUp.objects.select_for_update().select_related('user').get(pk=topup.pk)
        if t.status != TopUp.PENDING:
            raise serializers.ValidationError({'detail': f'This top-up is already {t.status}.'})
        if (t.claimed_trx_id, t.claimed_phone) != (trx, ph):
            if t.claimed_trx_id and t.claim_changes >= MAX_CLAIM_CHANGES:
                raise serializers.ValidationError({'detail': 'You have changed the transaction id too many times. Ask staff to confirm it.'})
            if t.claimed_trx_id:
                t.claim_changes += 1
            t.claimed_trx_id, t.claimed_phone = trx, ph
            t.save(update_fields=['claimed_trx_id', 'claimed_phone', 'claim_changes', 'updated_at'])
    engine.rematch(platform())
    return refresh(t)


def staff_confirm(topup: TopUp, staff) -> TopUp:
    """A staff member saw the money arrive but there is no payment message to match: their word, labelled as such."""
    require_enabled()
    with transaction.atomic():
        t = TopUp.objects.select_for_update().get(pk=topup.pk)
        if t.status != TopUp.PENDING:
            raise serializers.ValidationError({'detail': f'This top-up is already {t.status}.'})
        mark_paid(t, TopUp.SELLER)
    return refresh(t)


def waiting(include_stale: bool = False):
    """Top-ups staff may need to act on: pending ones the person has claimed (they gave a TrxID) or started recently. Most people who start
    a top-up never pay; those stay out of the way instead of burying the real ones."""
    qs = TopUp.objects.filter(status=TopUp.PENDING)
    if not include_stale:
        qs = qs.filter(Q(claimed_trx_id__gt='') | Q(created_at__gte=timezone.now() - STALE_AFTER))
    return qs


def expire_stale(user) -> None:
    """Cancel this person's abandoned top-up (never claimed, older than STALE_AFTER) so it does not wait forever."""
    TopUp.objects.filter(user=user, status=TopUp.PENDING, claimed_trx_id='', created_at__lt=timezone.now() - STALE_AFTER).update(status=TopUp.CANCELLED)


def refresh(topup: TopUp) -> TopUp:
    """Re-read the stored row and what the platform's records say about its claim."""
    topup.refresh_from_db()
    return _sync_state(topup) if topup.claimed_trx_id else topup


def import_sms(text: str) -> dict:
    """Staff paste the payment messages the platform's number received; each is recorded once and matched to the open top-ups."""
    require_enabled()
    return engine.import_messages(platform(), text).as_dict()


class TopUpSource(engine.Source):
    """Lets the direct-payment engine settle a top-up from a record of the platform's own number."""
    kind = 'topup'

    def views(self, seller):
        if seller.pk != platform().pk:
            return []
        return [matcher.OrderView(t.pk, t.ref, t.claimed_phone, t.claimed_trx_id, Decimal(t.amount), t.created_at)
                for t in TopUp.objects.filter(status=TopUp.PENDING).order_by('-created_at')[:500]]

    def settle(self, pk: int, rec) -> bool:
        t = TopUp.objects.select_for_update().filter(pk=pk).first()
        if t is None or t.status != TopUp.PENDING or rec.amount != Decimal(t.amount):
            return False
        rec.settled_ref = t.ref
        rec.save(update_fields=['settled_ref'])
        return mark_paid(t, TopUp.RECORD)


engine.register(TopUpSource())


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
