"""Paying a seller directly with real money.

The buyer sends the agreed price to the seller's OWN bKash/Nagad number, then tells us the transaction id and the number they paid
from (a CLAIM). The seller's payment SMS is the proof (engine.py). When a record settles the order the listing is marked sold to
that buyer, which is what makes their review a verified purchase. Hubbly holds nothing and posts nothing to the ledger.

A seller can also confirm by hand ("I got it"): that settles the order too, but it is recorded as the seller's word, not a payment record.
Unlike the wallet's practice money, this has real-world effects (sold, sold-to, verified purchase)."""
import hashlib
import hmac
import re
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.chat import services as chat
from apps.friends.services import is_blocked_between
from apps.marketplace import offers as offer_rules
from apps.marketplace.models import Listing, Offer
from apps.notifications.services import notify, notify_many
from apps.posts.models import SavedPost

from apps.fintech.models import FintechProfile, Order, PaymentRecord

from . import claims, engine, matcher, phone

MAX_CLAIM_CHANGES = 3
MAX_CODE_TRIES = 5
EVIDENCE_RECORD, EVIDENCE_SELLER, EVIDENCE_CODE = 'PAYMENT_RECORD', 'SELLER_CONFIRMED', 'HANDOVER_CODE'


CENT = Decimal('0.01')


def q(amount) -> Decimal:
    """Money rounds half up to the cent (not half to even)."""
    return Decimal(str(amount)).quantize(CENT, rounding=ROUND_HALF_UP)


def enabled() -> bool:
    return bool(settings.FINTECH_ENABLED and settings.FINTECH_DIRECT_ENABLED)


def require_enabled():
    if not enabled():
        raise serializers.ValidationError({'detail': 'Paying the seller directly is not set up on this server yet.'})


# ---------------------------------------------------------------------------------------------------------------- seller
def set_numbers(user, bkash: str, nagad: str) -> FintechProfile:
    require_enabled()
    try:
        bkash = phone.normalize(bkash) if bkash else ''
        nagad = phone.normalize(nagad) if nagad else ''
    except ValueError as e:
        raise serializers.ValidationError({'detail': str(e)})
    if not (bkash or nagad):
        raise serializers.ValidationError({'detail': 'Give at least one bKash or Nagad number.'})
    p, _ = FintechProfile.objects.update_or_create(user=user, defaults={'bkash_number': bkash, 'nagad_number': nagad})
    return p


def seller_numbers(seller) -> dict:
    p = FintechProfile.objects.filter(user=seller).first()
    return {'bkash': p.bkash_number if p else '', 'nagad': p.nagad_number if p else ''}


def import_sms(seller, text: str) -> dict:
    """The seller pastes the payment SMS they received; each is recorded once and matched to their open orders."""
    require_enabled()
    nums = seller_numbers(seller)
    if not (nums['bkash'] or nums['nagad']):
        raise serializers.ValidationError({'detail': 'Set your bKash or Nagad number first.'})
    return engine.import_messages(seller, text).as_dict()


def sender_trusted(sender: str) -> bool:
    """Is this SMS sender name one of the providers' (settings.FINTECH_SMS_SENDERS)? Ignores case and punctuation; empty is never trusted."""
    norm = lambda v: ''.join(ch for ch in str(v).lower() if ch.isalnum())
    return bool(norm(sender)) and norm(sender) in {norm(x) for x in settings.FINTECH_SMS_SENDERS}


def import_forwarded(seller, text: str, sender: str) -> dict:
    """A message forwarded by the seller's phone. Never raises for "nothing useful" (OTPs and promotions come through here too). Only a message
    from a known provider sender can settle an order by itself; any other is recorded and left for the seller's own "I received it"."""
    require_enabled()
    nums = seller_numbers(seller)
    if not (nums['bkash'] or nums['nagad']):
        raise serializers.ValidationError({'detail': 'Set your bKash or Nagad number first.'})
    source = PaymentRecord.FORWARDED if sender_trusted(sender) else PaymentRecord.FORWARDED_UNVERIFIED
    s = engine.import_messages(seller, text, source=source, lenient=True)
    return {'recorded': len(s.created), 'duplicates': s.duplicates, 'auto_applied': s.auto_applied, 'needs_review': s.needs_review,
            'ignored': s.ignored, 'unread': len(s.unparsed), 'sender_recognised': source == PaymentRecord.FORWARDED}


# ---------------------------------------------------------------------------------------------------------------- buyer
def refusal(listing: Listing, buyer):
    """Why this person cannot pay this listing directly, or None."""
    seller = listing.post.author
    if not enabled():
        return 'Paying the seller directly is not set up on this server yet.'
    if seller.pk == buyer.pk:
        return 'You cannot pay for your own listing.'
    if is_blocked_between(seller, buyer):
        return 'You cannot pay for this listing.'
    if listing.status != Listing.AVAILABLE:
        return 'This listing has been sold.'
    if listing.currency != settings.FINTECH_CURRENCY:
        return f'Online payment is available for listings priced in {settings.FINTECH_CURRENCY}.'
    return None       # a seller with no bKash/Nagad number can still be paid in cash: the order is closed with the handover code


def _open(listing, buyer):
    return Order.objects.filter(listing=listing, buyer=buyer, funding=Order.DIRECT, status=Order.AWAITING)


def item_name(o: Order) -> str:
    return f'{o.title} × {o.quantity}' if o.quantity > 1 else o.title


def place(listing: Listing, buyer, quantity: int = 1) -> Order:
    """Start (or return) the buyer's open order for this listing: one at a time, and another can follow once it is paid. Idempotent; a
    renegotiated price or another quantity starts a fresh order, unless the buyer already said they paid this one."""
    require_enabled()
    why = refusal(listing, buyer)
    if why:
        if is_blocked_between(listing.post.author, buyer):
            raise PermissionDenied(why)
        raise serializers.ValidationError({'detail': why})
    if quantity > listing.quantity:
        raise serializers.ValidationError({'detail': f'Only {listing.quantity} left.'})
    amount = q(offer_rules.agreed_price(listing, buyer) * quantity)
    if amount <= 0:
        raise serializers.ValidationError({'detail': 'This listing has no price to pay. Ask the seller in the chat.'})
    if amount >= Decimal('1e12'):                              # what the order's amount column holds
        raise serializers.ValidationError({'detail': 'That is too much for one order.'})
    seller = listing.post.author
    with transaction.atomic():
        live = _open(listing, buyer).select_for_update().first()
        if live is not None and not live.claimed_trx_id and (live.amount, live.quantity) != (amount, quantity):
            live.status = Order.CANCELLED
            live.save(update_fields=['status', 'updated_at'])
            live = None
        if live is None:
            order = Order(listing=listing, title=listing.title, buyer=buyer, seller=seller, quantity=quantity, amount=amount, currency=listing.currency,
                          funding=Order.DIRECT, practice=False, status=Order.AWAITING)
            order.request_key = f'direct:{order.ref}'
            try:
                with transaction.atomic():
                    order.save()
            except IntegrityError:
                return _open(listing, buyer).get()
            live = order
    return live


def place_task_order(task, helper, amount) -> Order:
    """The poster chose a helper's bid: the order they will settle (cash, bKash/Nagad, proved by the helper's message, or just the handover code).
    The poster is the buyer, the helper the seller. Called by marketplace.tasks.accept with the task locked."""
    require_enabled()
    if is_blocked_between(task.poster, helper):
        raise PermissionDenied('You cannot work with this person.')
    if task.currency != settings.FINTECH_CURRENCY:
        raise serializers.ValidationError({'detail': f'Tasks are paid in {settings.FINTECH_CURRENCY}.'})
    amount = q(amount)
    if amount <= 0:
        raise serializers.ValidationError({'detail': 'The amount must be more than zero.'})
    order = Order(listing=None, task=task, title=task.title, buyer=task.poster, seller=helper, amount=amount, currency=task.currency,
                  funding=Order.DIRECT, practice=False, status=Order.AWAITING)
    order.request_key = f'direct:{order.ref}'
    order.save()
    return order


MAX_REQUEST = Decimal('500000')


def request_payment(requester, payer, amount, note: str = '') -> Order:
    """`requester` asks `payer` to pay them `amount` (money back for a lunch, a share of a bill). It is a direct order with the requester as the seller:
    the payer pays the requester's own bKash/Nagad number (their message proves it) or in cash (the handover code), exactly like a sale.
    It is not a sale: no listing, no delivery, and it counts for neither trust levels nor reviews. The chat service posts the card."""
    require_enabled()
    if requester.pk == payer.pk:
        raise serializers.ValidationError({'detail': 'You cannot ask yourself to pay.'})
    if is_blocked_between(requester, payer):
        raise PermissionDenied('You cannot ask this person to pay.')
    amount = q(amount)
    if amount <= 0 or amount > MAX_REQUEST:
        raise serializers.ValidationError({'amount': [f'Ask for more than zero and at most {MAX_REQUEST:,.0f}.']})
    order = Order(listing=None, task=None, kind=Order.REQUEST, title=(note or '').strip()[:120] or 'Payment request', buyer=payer, seller=requester,
                  amount=amount, currency=settings.FINTECH_CURRENCY, funding=Order.DIRECT, practice=False, status=Order.AWAITING)
    order.request_key = f'direct:{order.ref}'
    order.save()
    return order


def pay_to(order: Order) -> dict:
    nums = seller_numbers(order.seller)
    return {'bkash': nums['bkash'], 'nagad': nums['nagad'], 'amount': str(order.amount), 'reference': order.ref}


def handover_code(order: Order) -> str:
    """The buyer's six-digit code for this order, worked out from the order and the server secret (nothing extra is stored). The buyer reads it to the
    seller when they meet and the money or the thing changes hands; the seller typing it in is proof the buyer was there and agreed."""
    digest = hmac.new(settings.SECRET_KEY.encode(), f'handover:{order.ref}'.encode(), hashlib.sha256).digest()
    return f'{int.from_bytes(digest[:4], "big") % 1_000_000:06d}'


def confirm_with_code(order: Order, seller, code: str) -> Order:
    """The seller types the code the buyer read out. Settles the order like a payment would, recorded as HANDOVER_CODE: stronger than the seller's
    bare word (the buyer had to take part), weaker than a payment record (no money is checked). Five wrong tries lock the code."""
    require_enabled()
    code = re.sub(r'\D', '', str(code))
    with transaction.atomic():
        o = Order.objects.select_for_update(of=('self',)).select_related('seller', 'buyer', 'listing__post').get(pk=order.pk)
        if o.seller_id != seller.pk:
            raise PermissionDenied('Only the seller can enter the handover code.')
        if o.funding != Order.DIRECT or o.status != Order.AWAITING:
            raise serializers.ValidationError({'detail': f'This order is {o.status}.'})
        if o.code_tries >= MAX_CODE_TRIES:
            raise serializers.ValidationError({'detail': 'Too many wrong codes. Use “I received it” instead, or ask the buyer to cancel and start again.'})
        wrong = not hmac.compare_digest(code, handover_code(o))
        if wrong:
            o.code_tries += 1
            o.save(update_fields=['code_tries', 'updated_at'])
        else:
            _complete(o, EVIDENCE_CODE)
    if wrong:                                       # raised after the block, or the failed try would roll back with it and never count
        left = MAX_CODE_TRIES - o.code_tries
        raise serializers.ValidationError({'detail': f'That code is not right. {left} {"try" if left == 1 else "tries"} left.'})
    return o


def claim(order: Order, buyer, trx_id: str, sender_phone: str) -> Order:
    """The buyer says how they paid. A claim only ever points at a payment; it never settles anything by itself."""
    require_enabled()
    try:
        trx, ph = phone.normalize_trx(trx_id), phone.normalize(sender_phone)
    except ValueError as e:
        raise serializers.ValidationError({'detail': str(e)})
    with transaction.atomic():
        o = Order.objects.select_for_update(of=('self',)).select_related('seller', 'buyer', 'listing__post').get(pk=order.pk)
        if o.buyer_id != buyer.pk:
            raise PermissionDenied()
        if o.funding != Order.DIRECT or o.status != Order.AWAITING:
            raise serializers.ValidationError({'detail': f'This order is {o.status}.'})
        if (o.claimed_trx_id, o.claimed_phone) != (trx, ph):
            if o.claimed_trx_id and o.claim_changes >= MAX_CLAIM_CHANGES:
                raise serializers.ValidationError({'detail': 'You have changed the transaction id too many times. Ask the seller to confirm it.'})
            if o.claimed_trx_id:
                o.claim_changes += 1
            o.claimed_trx_id, o.claimed_phone = trx, ph
            o.save(update_fields=['claimed_trx_id', 'claimed_phone', 'claim_changes', 'updated_at'])
    engine.rematch(o.seller)                       # the payment may already be in the seller's records
    o.refresh_from_db()
    return o


def confirm_by_seller(order: Order, seller) -> Order:
    """The seller says the money arrived. Settles the order, recorded as the seller's word (no payment record behind it)."""
    require_enabled()
    with transaction.atomic():
        o = Order.objects.select_for_update(of=('self',)).select_related('seller', 'buyer', 'listing__post').get(pk=order.pk)
        if o.seller_id != seller.pk:
            raise PermissionDenied('Only the seller can confirm a payment.')
        if o.funding != Order.DIRECT or o.status != Order.AWAITING:
            raise serializers.ValidationError({'detail': f'This order is {o.status}.'})
        _complete(o, EVIDENCE_SELLER)
    return o


def cancel(order: Order, buyer) -> Order:
    with transaction.atomic():
        o = Order.objects.select_for_update().get(pk=order.pk)
        if o.buyer_id != buyer.pk:
            raise PermissionDenied()
        if o.funding != Order.DIRECT or o.status != Order.AWAITING:
            raise serializers.ValidationError({'detail': f'This order is {o.status}.'})
        o.status = Order.CANCELLED
        o.save(update_fields=['status', 'updated_at'])
        if o.task_id:                                  # the poster picked the wrong helper: the task is open again
            from apps.marketplace import tasks as task_rules
            task_rules.reopen(o)
    return o


def refund(order: Order, seller) -> Order:
    """The seller says they paid the buyer back. Hubbly holds no money, so the refund itself happens outside (the seller sends it from their own
    bKash/Nagad); this only records it, as the seller's word, so the deal is undone everywhere: the listing is for sale again, and the buyer is no
    longer its "verified purchase". Idempotent."""
    require_enabled()
    with transaction.atomic():
        o = Order.objects.select_for_update(of=('self',)).select_related('seller', 'buyer', 'listing__post').get(pk=order.pk)
        if o.seller_id != seller.pk:
            raise PermissionDenied('Only the seller can record a refund.')
        if o.funding != Order.DIRECT:
            raise serializers.ValidationError({'detail': 'Only a direct payment can be refunded here.'})
        if o.status == Order.REFUNDED:
            return o
        if o.status != Order.PAID:
            raise serializers.ValidationError({'detail': f'This order is {o.status}: there is nothing to refund.'})
        o.status, o.refunded_at = Order.REFUNDED, timezone.now()
        o.save(update_fields=['status', 'refunded_at', 'updated_at'])
        if o.listing_id is not None:
            listing = Listing.objects.select_for_update().get(pk=o.listing_id)
            if o.took_stock or (listing.status == Listing.SOLD and listing.sold_to_id == o.buyer_id):      # they are back; a listing the seller sold to someone else stays theirs
                listing.quantity += o.quantity
                listing.status, listing.sold_to = Listing.AVAILABLE, None
                listing.save(update_fields=['quantity', 'status', 'sold_to'])
            notify(o.buyer, o.seller, 'payment_refunded', post=listing.post)
        else:
            notify(o.buyer, o.seller, 'payment_refunded')
        chat.direct_notice(o.buyer, o.seller, o.seller, f'The seller says they refunded the payment of {o.currency} {o.amount:,.2f} for “{item_name(o)}”.')
    return o


def remind_unclaimed(hours: int | None = None) -> int:
    """Once per order, nudge a buyer who started paying but has not said they paid (not for a payment request between friends: that one has no listing to open). Only orders that have not been claimed, so nobody who already paid is
    told to pay. Returns how many were nudged."""
    hours = settings.FINTECH_DIRECT_REMIND_HOURS if hours is None else hours
    if hours <= 0:
        return 0
    cutoff = timezone.now() - timedelta(hours=hours)
    n = 0
    for pk in list(Order.objects.filter(funding=Order.DIRECT, status=Order.AWAITING, claimed_trx_id='', reminded_at__isnull=True,
                                        task__isnull=True, created_at__lt=cutoff).exclude(kind=Order.REQUEST).values_list('pk', flat=True)):
        with transaction.atomic():
            o = Order.objects.select_for_update(of=('self',)).select_related('buyer', 'seller', 'listing__post').get(pk=pk)
            if o.status != Order.AWAITING or o.claimed_trx_id or o.reminded_at:
                continue
            o.reminded_at = timezone.now()
            o.save(update_fields=['reminded_at', 'updated_at'])
            notify(o.buyer, o.seller, 'payment_reminder', post=o.listing.post if o.listing_id else None)
            n += 1
    return n


def expire_unclaimed(days: int | None = None) -> int:
    """Close direct orders where the buyer never said they paid (no TrxID) and that are older than `days`, so a listing is not held up by someone
    who wandered off. An order WITH a claim is never closed here: that buyer may have paid, and the seller decides. Returns how many were closed."""
    days = settings.FINTECH_DIRECT_EXPIRE_DAYS if days is None else days
    if days <= 0:
        return 0
    cutoff = timezone.now() - timedelta(days=days)
    closed = 0
    for pk in list(Order.objects.filter(funding=Order.DIRECT, status=Order.AWAITING, claimed_trx_id='', task__isnull=True,
                                        created_at__lt=cutoff).values_list('pk', flat=True)):
        with transaction.atomic():
            o = Order.objects.select_for_update(of=('self',)).select_related('buyer', 'seller', 'listing__post').get(pk=pk)
            if o.status != Order.AWAITING or o.claimed_trx_id:          # it changed since we looked
                continue
            o.status = Order.CANCELLED
            o.save(update_fields=['status', 'updated_at'])
            notify(o.buyer, o.seller, 'payment_expired', post=o.listing.post if o.listing_id else None)
            closed += 1
    return closed


def states(seller, orders) -> dict[int, str]:
    return claims.claim_states(seller.pk, orders)


# ---------------------------------------------------------------------------------------------------------------- the sale
def _evidence_phrase(evidence: str) -> str:
    return {EVIDENCE_RECORD: ' (verified against the seller’s payment message)', EVIDENCE_CODE: ' (the buyer’s handover code was entered)'}.get(evidence, ' (confirmed by the seller)')


def _invite_reviews(o: Order) -> None:
    """A real deal just settled: each person is asked to review the other (the notice opens the other person's Reviews tab)."""
    notify(o.buyer, o.seller, 'review_invite')
    notify(o.seller, o.buyer, 'review_invite')


def _complete(o: Order, evidence: str) -> None:
    """Caller holds the order lock and checked it is AWAITING. Marks it paid, takes what was bought off the listing's stock (the last
    one sells the listing to this buyer), and tells both people."""
    o.status, o.paid_at, o.evidence = Order.PAID, timezone.now(), evidence
    o.save(update_fields=['status', 'paid_at', 'evidence', 'updated_at'])
    seller, buyer = o.seller, o.buyer
    if o.kind == Order.REQUEST:
        notify(seller, buyer, 'payment_request_paid')
        chat.direct_notice(buyer, seller, buyer, f'{buyer.full_name} paid {seller.full_name} {o.currency} {o.amount:,.2f} for “{o.title}”{_evidence_phrase(o.evidence)}.')
        return
    if o.task_id:
        from apps.marketplace import tasks as task_rules
        task_rules.finish(o)
        notify(seller, buyer, 'task_done', task=o.task)
        _invite_reviews(o)
        chat.direct_notice(buyer, seller, buyer, f'The task “{o.title}” was closed as done: {o.currency} {o.amount:,.2f}{_evidence_phrase(o.evidence)}.')
        return
    if o.listing_id is None:
        return
    listing = Listing.objects.select_for_update().get(pk=o.listing_id)
    if listing.status == Listing.AVAILABLE and listing.quantity >= o.quantity:
        o.took_stock = True
        o.save(update_fields=['took_stock'])
        listing.quantity -= o.quantity
        if listing.quantity == 0:
            listing.status, listing.sold_to = Listing.SOLD, buyer
        listing.save(update_fields=['quantity', 'status', 'sold_to'])
    if o.took_stock and listing.status == Listing.SOLD:              # the last one
        listing.offers.filter(status=Offer.PENDING).update(status=Offer.CLOSED)
        notify_many(SavedPost.objects.filter(post=listing.post).exclude(user_id=buyer.pk).values_list('user_id', flat=True),
                    seller, 'listing_sold', post=listing.post)
        notify(buyer, seller, 'sold_to_you', post=listing.post)
    # (a listing already sold to someone else, or with too few left, stays as it is; the seller is still told that money arrived, and must refund it)
    notify(seller, buyer, 'payment_received', post=listing.post)
    notify(buyer, seller, 'payment_confirmed', post=listing.post)
    _invite_reviews(o)
    chat.direct_notice(buyer, seller, seller, f'Payment of {o.currency} {o.amount:,.2f} for “{item_name(o)}” was confirmed{_evidence_phrase(o.evidence)}.')
    # open orders for more than what is left (all of them when none are) are moot
    Order.objects.filter(listing=listing, funding=Order.DIRECT, status=Order.AWAITING, quantity__gt=listing.quantity).exclude(pk=o.pk).update(status=Order.CANCELLED)


class OrderSource(engine.Source):
    kind = 'order'

    def views(self, seller):
        qs = (Order.objects.filter(seller=seller, funding=Order.DIRECT, status=Order.AWAITING).order_by('-created_at')[:500])
        return [matcher.OrderView(o.pk, o.ref, o.claimed_phone, o.claimed_trx_id, o.amount, o.created_at) for o in qs]

    def settle(self, pk: int, rec: PaymentRecord) -> bool:
        o = Order.objects.select_for_update(of=('self',)).select_related('seller', 'buyer', 'listing__post').filter(pk=pk, seller_id=rec.seller_id).first()
        if o is None or o.status != Order.AWAITING or o.funding != Order.DIRECT:
            return False
        if rec.amount != o.amount:                      # never settle for a different amount than we asked for
            return False
        rec.settled_ref = o.ref
        rec.save(update_fields=['settled_ref'])
        _complete(o, EVIDENCE_RECORD)
        return True


engine.register(OrderSource())
