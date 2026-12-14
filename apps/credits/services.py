"""Credits: prepaid service credit that pays for boosting a listing (ADR 0019, 0021).

Credit is a voucher for Hubbly's own service, not money: it cannot be withdrawn, sent to another person, or used to pay a seller.
A person gets it one of two ways: paying the *platform's own* bKash or Nagad number (the platform's own payment SMS, read by the same
direct-payment engine as a sale, proves it), or paying a payment gateway (which we ask server to server). Only then do we post credit. Spending is one database transaction (take the credit, create the boost)."""
import logging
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
from apps.fintech import providers
from apps.fintech.direct import claims, engine, matcher, phone, sales
from apps.fintech.providers import ProviderError
from apps.core.live import push

from . import ledger
from .models import Boost, CreditEntry, TopUp

log = logging.getLogger('apps.credits')
MAX_CLAIM_CHANGES = 3
STALE_AFTER = timedelta(hours=48)     # an unclaimed top-up this old is an abandoned one: hidden from staff, cancelled when its owner next looks
REQUEST_ID = re.compile(r'^[A-Za-z0-9_-]{8,40}$')


def sms_route() -> bool:
    return bool(sales.enabled() and (settings.PLATFORM_BKASH_NUMBER or settings.PLATFORM_NAGAD_NUMBER))


def gateways() -> list:
    """The payment gateways a person can top up through right now: [{'name', 'label'}]."""
    return [{'name': n, 'label': providers.REGISTRY[n].label} for n in providers.checkout()]


def enabled() -> bool:
    return bool(settings.CREDITS_ENABLED and (sms_route() or gateways()))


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


def _checked_amount(user, amount) -> int:
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        raise serializers.ValidationError({'amount': ['Enter a whole number of taka.']})
    lo, hi, cap = settings.CREDITS_TOPUP_MIN, settings.CREDITS_TOPUP_MAX, settings.CREDITS_MAX_BALANCE
    if not lo <= amount <= hi:
        raise serializers.ValidationError({'amount': [f'Top up between {lo} and {hi}.']})
    if ledger.balance(user) + amount > cap:
        raise serializers.ValidationError({'amount': [f'Your balance cannot go above {cap}. Spend some credit first.']})
    return amount


def start_topup(user, amount) -> TopUp:
    """Top up by paying the platform's own bKash/Nagad number."""
    require_enabled()
    if not sms_route():
        raise serializers.ValidationError({'detail': 'Paying by bKash or Nagad number is not set up on this server. Use the payment gateway.'})
    amount = _checked_amount(user, amount)
    with transaction.atomic():
        live = TopUp.objects.select_for_update().filter(user=user, status=TopUp.PENDING).first()
        if live is not None and (live.method == TopUp.VIA_GATEWAY or live.amount != amount):     # a different amount or route: start over
            if live.method == TopUp.VIA_GATEWAY:
                live = _settle_or_cancel(live)
            else:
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


def _settle_or_cancel(t: TopUp):
    """Before dropping an open gateway payment, ask the gateway: the person may have paid and the notice not arrived yet. Returns None
    when it is gone (cancelled) so a fresh one can start."""
    try:
        settle_gateway(t)
    except ProviderError:
        raise serializers.ValidationError({'detail': 'We could not check your earlier payment with the gateway just now. Try again in a moment.'})
    t.refresh_from_db()
    if t.status != TopUp.PENDING:
        return None
    t.status = TopUp.CANCELLED
    t.save(update_fields=['status', 'updated_at'])
    return None


def start_gateway_topup(user, amount, provider_name: str) -> TopUp:
    """Top up through a payment gateway: a new payment (its own `ref` is the gateway's tran_id), and the page sends the person to `redirect_url`."""
    require_enabled()
    if provider_name not in providers.checkout():
        raise serializers.ValidationError({'provider': ['Choose one of the available payment options.']})
    provider = providers.get(provider_name)
    amount = _checked_amount(user, amount)
    with transaction.atomic():
        live = TopUp.objects.select_for_update().filter(user=user, status=TopUp.PENDING).first()
        if live is not None:
            if live.method == TopUp.DIRECT and live.claimed_trx_id:
                raise serializers.ValidationError({'detail': 'You already sent a payment for your current top-up. Wait for it to be confirmed first.'})
            if live.method == TopUp.VIA_GATEWAY:
                _settle_or_cancel(live)
            else:
                live.status = TopUp.CANCELLED
                live.save(update_fields=['status', 'updated_at'])
            _checked_amount(user, amount)           # the balance may have just grown (an earlier payment landed)
        t = TopUp.objects.create(user=user, amount=amount, method=TopUp.VIA_GATEWAY, provider=provider.name)
        try:
            started = provider.start(t)
        except ProviderError as e:
            raise serializers.ValidationError({'detail': e.message})
        t.provider_ref, t.redirect_url = started.provider_ref, started.redirect_url
        t.save(update_fields=['provider_ref', 'redirect_url', 'updated_at'])
        return t


def settle_gateway(topup: TopUp) -> TopUp:
    """Ask the gateway what happened to this payment and act on it. Safe to run any number of times (the browser returning, the IPN, the page
    polling): credit posts once. Credit only for a payment the gateway confirms for exactly this amount in taka, and not one it flags as
    risky (a person looks at those). A payment that lands after we cancelled the top-up is still credited: the person really paid."""
    if topup.method != TopUp.VIA_GATEWAY or topup.status not in (TopUp.PENDING, TopUp.CANCELLED):
        return topup
    result = providers.get(topup.provider).verify(topup)
    if result.state != 'paid':
        return topup
    if result.amount != Decimal(topup.amount) or result.currency != topup.currency:
        _flag(topup, TopUp.RISK_REVIEW)            # paid, but not what we asked for: never credit by machine
        return topup
    if result.bank_ref and result.bank_ref != topup.bank_ref:
        TopUp.objects.filter(pk=topup.pk).update(bank_ref=result.bank_ref)
        topup.bank_ref = result.bank_ref
    if result.risky:
        _flag(topup, TopUp.RISK_REVIEW)
        return topup
    mark_paid(topup, TopUp.GATEWAY)
    return topup


def _flag(topup: TopUp, flag: str):
    if topup.flag != flag:
        TopUp.objects.filter(pk=topup.pk).update(flag=flag)
        topup.flag = flag


def cancel(topup: TopUp, user) -> TopUp:
    """The person gives up on an open top-up. A gateway payment is checked first, so money that already arrived is credited, not lost."""
    if topup.user_id != user.pk:
        raise PermissionDenied()
    if topup.method == TopUp.VIA_GATEWAY and topup.status == TopUp.PENDING:
        try:
            settle_gateway(topup)
        except ProviderError:
            raise serializers.ValidationError({'detail': 'We could not check your payment with the gateway just now. Try again in a moment.'})
    with transaction.atomic():
        t = TopUp.objects.select_for_update().get(pk=topup.pk)
        if t.status == TopUp.PENDING:
            t.status = TopUp.CANCELLED
            t.save(update_fields=['status', 'updated_at'])
    return refresh(t)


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
        if t.method == TopUp.VIA_GATEWAY and t.flag != TopUp.RISK_REVIEW:
            raise serializers.ValidationError({'detail': 'This top-up is paid through the gateway: it is credited when the gateway confirms it.'})
        mark_paid(t, TopUp.SELLER)
    return refresh(t)


def waiting(include_stale: bool = False):
    """Top-ups staff may need to act on: pending ones the person has claimed (they gave a TrxID) or started recently. Most people who start
    a top-up never pay; those stay out of the way instead of burying the real ones. Gateway payments only appear when something needs a
    person (a risky or mismatched payment); the rest settle themselves."""
    qs = TopUp.objects.filter(Q(status=TopUp.PENDING, method=TopUp.DIRECT) | Q(status=TopUp.PENDING, flag__gt='') | Q(status=TopUp.REFUNDING, flag__gt=''))
    if not include_stale:
        qs = qs.filter(Q(claimed_trx_id__gt='') | Q(flag__gt='') | Q(created_at__gte=timezone.now() - STALE_AFTER))
    return qs


def expire_stale(user) -> None:
    """Cancel this person's abandoned top-up (never claimed, older than STALE_AFTER) so it does not wait forever."""
    TopUp.objects.filter(user=user, status=TopUp.PENDING, claimed_trx_id='', flag='', created_at__lt=timezone.now() - STALE_AFTER).update(status=TopUp.CANCELLED)


def refresh(topup: TopUp) -> TopUp:
    """Re-read the stored row; ask the gateway about an open gateway payment or a refund in progress; and re-read what the platform's
    records say about a bKash/Nagad claim. A gateway that cannot be reached leaves the top-up as it was."""
    topup.refresh_from_db()
    if topup.method == TopUp.VIA_GATEWAY:
        try:
            if topup.status == TopUp.PENDING:
                settle_gateway(topup)
            elif topup.status == TopUp.REFUNDING:
                refresh_refund(topup)
        except ProviderError:
            log.info('gateway check failed for top-up %s', topup.pk, exc_info=True)
        topup.refresh_from_db()
        return topup
    return _sync_state(topup) if topup.claimed_trx_id else topup


def import_sms(text: str) -> dict:
    """Staff paste the payment messages the platform's number received; each is recorded once and matched to the open top-ups."""
    require_enabled()
    return engine.import_messages(platform(), text).as_dict()


def import_forwarded(text: str, sender: str) -> dict:
    """A message forwarded by the PLATFORM's phone with the platform's hook key. Same rules as a seller's phone: only a known provider sender can
    credit a top-up by itself; any other is saved and left for staff ("I saw the money")."""
    from apps.fintech.models import PaymentRecord
    require_enabled()
    source = PaymentRecord.FORWARDED if sales.sender_trusted(sender) else PaymentRecord.FORWARDED_UNVERIFIED
    s = engine.import_messages(platform(), text, source=source, lenient=True)
    return {'recorded': len(s.created), 'duplicates': s.duplicates, 'auto_applied': s.auto_applied, 'needs_review': s.needs_review,
            'ignored': s.ignored, 'unread': len(s.unparsed), 'sender_recognised': source == PaymentRecord.FORWARDED}


engine.FORWARD_HANDLERS.append(lambda user: import_forwarded if user.pk == platform().pk else None)


class TopUpSource(engine.Source):
    """Lets the direct-payment engine settle a top-up from a record of the platform's own number."""
    kind = 'topup'

    def views(self, seller):
        if seller.pk != platform().pk:
            return []
        return [matcher.OrderView(t.pk, t.ref, t.claimed_phone, t.claimed_trx_id, Decimal(t.amount), t.created_at)
                for t in TopUp.objects.filter(status=TopUp.PENDING, method=TopUp.DIRECT).order_by('-created_at')[:500]]

    def settle(self, pk: int, rec) -> bool:
        t = TopUp.objects.select_for_update().filter(pk=pk).first()
        if t is None or t.status != TopUp.PENDING or t.method != TopUp.DIRECT or rec.amount != Decimal(t.amount):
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
        if t.status not in (TopUp.PENDING, TopUp.CANCELLED):      # reversed / refunding / refunded are terminal: a new top-up is needed
            return False
        t.status, t.paid_at, t.evidence, t.flag = TopUp.PAID, timezone.now(), evidence or t.evidence, ''
        t.save(update_fields=['status', 'paid_at', 'evidence', 'flag', 'updated_at'])
        ledger.post(t.user, t.amount, CreditEntry.TOPUP, f'topup:{t.ref}', note=f'Top-up {t.ref}')
        _tell(t.user, 'credits_added')
    topup.status, topup.evidence, topup.paid_at = t.status, t.evidence, t.paid_at
    return True


def reverse_topup(topup: TopUp, staff) -> TopUp:
    """Staff record that the money for a paid top-up was taken back (a chargeback, a reversed bKash/Nagad payment). The credit is taken back
    even if some is spent: the balance may go negative, which only blocks further spending. A gateway top-up that staff refunded on purpose
    goes through `refund_topup` instead."""
    require_enabled()
    t = TopUp.objects.get(pk=topup.pk)
    if t.status != TopUp.PAID:
        raise serializers.ValidationError({'detail': f'Only a paid top-up can be reversed; this one is {t.status}.'})
    mark_reversed(t)
    return refresh(t)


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


# ---------------------------------------------------------------------------------------------------------------- refund
def refund_topup(topup: TopUp, staff) -> TopUp:
    """Staff give a gateway top-up back, in full, to the way it was paid. Only while the credit is still unspent: the credit is taken back first
    (so it cannot be spent while the refund is on its way) and the gateway is then asked; if it refuses, none of this happens.
    A bKash/Nagad-number top-up cannot be refunded here: that money went straight to the platform's own wallet, so staff send it back by hand
    and adjust the person's credit in the staff tools."""
    require_enabled()
    with transaction.atomic():
        t = TopUp.objects.select_for_update().select_related('user').get(pk=topup.pk)
        if t.method != TopUp.VIA_GATEWAY or t.status != TopUp.PAID or not t.bank_ref:
            raise serializers.ValidationError({'detail': 'Only a paid gateway top-up can be refunded here.'})
        if ledger.balance(t.user) < t.amount:
            raise serializers.ValidationError({'detail': 'The person has already spent some of this credit, so it cannot be refunded in full.'})
        try:
            result = providers.get(t.provider).refund(t, t.amount, 'rf_' + t.ref, f'Hubbly credit refund {t.ref}')
        except ProviderError as e:
            raise serializers.ValidationError({'detail': e.message})
        if result.state == 'failed':
            raise serializers.ValidationError({'detail': 'The gateway did not accept the refund.'})
        ledger.post(t.user, -t.amount, CreditEntry.REVERSAL, f'topup-refund:{t.ref}', by=staff, note=f'Refunded top-up {t.ref}')
        t.status, t.refund_ref, t.flag = TopUp.REFUNDING, result.ref, ''
        t.save(update_fields=['status', 'refund_ref', 'flag', 'updated_at'])
        _tell(t.user, 'credits_reversed')
    return refresh_refund(t)


def refresh_refund(topup: TopUp) -> TopUp:
    """Ask the gateway how the refund is going. `refunded` finishes it. `cancelled` is ambiguous in the gateway's own documentation, so it is
    flagged for a person to check with the gateway, never treated as done or as failed."""
    if topup.status != TopUp.REFUNDING or not topup.refund_ref:
        return topup
    state = providers.get(topup.provider).refund_status(topup.refund_ref)
    if state == 'refunded':
        TopUp.objects.filter(pk=topup.pk, status=TopUp.REFUNDING).update(status=TopUp.REFUNDED, flag='', updated_at=timezone.now())
    elif state == 'cancelled':
        TopUp.objects.filter(pk=topup.pk, status=TopUp.REFUNDING).update(flag=TopUp.REFUND_REVIEW, updated_at=timezone.now())
    topup.refresh_from_db()
    return topup


# ---------------------------------------------------------------------------------------------------------------- boost
def task_boost_status(task) -> dict:
    live = bool(task.boosted_until and task.boosted_until > timezone.now())
    return {'active': live, 'ends_at': task.boosted_until if live else None}


def buy_task_boost(user, task, days, request_id):
    """Spend credit to show an open task in the Boosted strip for `days` (the same prices as a listing). Same request id, charged once."""
    from apps.marketplace.models import Task
    require_enabled()
    if task.poster_id != user.pk:
        raise PermissionDenied('Only the person who posted this task can boost it.')
    if not isinstance(request_id, str) or not REQUEST_ID.match(request_id):
        raise serializers.ValidationError({'request_id': ['A request id of 8-40 letters, numbers, - or _ is required.']})
    ref = f'taskboost:{user.pk}:{request_id}'
    if CreditEntry.objects.filter(ref=ref).exists():
        return Task.objects.get(pk=task.pk)
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 0
    cost = prices().get(days)
    if cost is None:
        raise serializers.ValidationError({'days': [f'Choose one of: {", ".join(str(d) for d in sorted(prices()))} days.']})
    with transaction.atomic():
        t = Task.objects.select_for_update().get(pk=task.pk)
        if t.status != Task.OPEN:
            raise serializers.ValidationError({'detail': 'Only a task that is still open can be boosted.'})
        now = timezone.now()
        start = t.boosted_until if t.boosted_until and t.boosted_until > now else now
        ends = start + timedelta(days=days)
        if ends - now > timedelta(days=settings.BOOST_MAX_AHEAD_DAYS):
            raise serializers.ValidationError({'detail': f'A task can be boosted at most {settings.BOOST_MAX_AHEAD_DAYS} days ahead.'})
        entry, created = ledger.post(user, -cost, CreditEntry.SPEND, ref, note=f'Boost task {t.pk} for {days} day{"s" if days != 1 else ""}')
        if created:
            t.boosted_until = ends
            t.save(update_fields=['boosted_until'])
        return t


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
