"""The seller's money page: what to do now (payments waiting for their message), what they have been paid, and money they pasted that matched
no order. Read-only; every number comes from the same orders and payment records the sale itself is settled from."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Sum
from django.utils import timezone

from apps.fintech.models import Order, PaymentRecord, SmsKey
from apps.marketplace.models import Listing

from . import sales

RECENT = 20


def _money(v) -> str:
    return f'{Decimal(v):.2f}'          # the database may hand back a sum without its decimals


def _direct(seller):
    return Order.objects.filter(seller=seller, funding=Order.DIRECT, practice=False)


def totals(seller) -> list:
    """Paid so far, per currency (a seller may price in more than one): all time and the last 30 days."""
    paid = _direct(seller).filter(status=Order.PAID)
    month = timezone.now() - timedelta(days=30)
    out = {}
    for row in paid.values('currency').annotate(total=Sum('amount'), n=Count('pk')):
        out[row['currency']] = {'currency': row['currency'], 'total': _money(row['total']), 'count': row['n'], 'last_30_days': '0.00'}
    for row in paid.filter(paid_at__gte=month).values('currency').annotate(total=Sum('amount')):
        out[row['currency']]['last_30_days'] = _money(row['total'])
    return sorted(out.values(), key=lambda r: r['currency'])


def waiting(seller):
    """Orders where a buyer is expected to pay or has said they paid. Those with a claim come first: the seller should paste their message."""
    qs = list(_direct(seller).filter(status=Order.AWAITING).select_related('buyer', 'listing')[:RECENT])
    qs.sort(key=lambda o: (not o.claimed_trx_id, -o.pk))
    return qs


def recent_sales(seller):
    return list(_direct(seller).filter(status=Order.PAID).select_related('buyer', 'listing').order_by('-paid_at', '-id')[:RECENT])


def unmatched(seller) -> dict:
    """Payment messages the seller recorded that paid no order: money that arrived for something Hubbly does not know about."""
    qs = PaymentRecord.objects.filter(seller=seller, settled_ref='')
    rows = [{'id': r.pk, 'provider': r.provider, 'trx_id': r.trx_id, 'amount': str(r.amount), 'sender_phone': r.sender_phone, 'received_at': r.received_at}
            for r in qs.order_by('-received_at')[:10]]
    return {'count': qs.count(), 'recent': rows}


def summary(seller) -> dict:
    nums = sales.seller_numbers(seller)
    has_number = bool(nums['bkash'] or nums['nagad'])
    return {'enabled': sales.enabled(), 'numbers': nums, 'has_number': has_number,
            # The first-time setup, in the order a seller does it. `phone` (automatic capture) is optional: pasting messages works without it.
            'setup': {'number': has_number, 'listing': Listing.objects.filter(post__author=seller).exists(), 'phone': SmsKey.objects.filter(user=seller).exists()},
            'totals': totals(seller), 'unmatched': unmatched(seller)}


def verified_sales(user) -> int:
    """A public trust signal: completed direct sales proved by a payment message or by the buyer's own handover code, to distinct buyers other than
    the seller. A sale the seller only confirmed by hand does not count (it is their word), and a refunded one is no longer paid."""
    return (Order.objects.filter(seller=user, funding=Order.DIRECT, practice=False, status=Order.PAID, evidence__in=['PAYMENT_RECORD', 'HANDOVER_CODE'])
            .exclude(kind=Order.REQUEST).exclude(buyer=user).values('buyer').distinct().count())


CSV_HEADER = ['order', 'paid_at', 'listing', 'buyer', 'amount', 'currency', 'status', 'evidence', 'trx_id', 'refunded_at', 'quantity']


def _safe(v) -> str:
    """A spreadsheet runs a cell that starts with = + - @ as a formula: neutralise anything a buyer or title could smuggle in."""
    v = '' if v is None else str(v)
    return "'" + v if v[:1] in ('=', '+', '-', '@', '\t', '\r') else v


def sales_rows(seller):
    """Every paid or refunded real direct sale of this seller, oldest first, as lists of cells for a CSV."""
    qs = (_direct(seller).filter(status__in=[Order.PAID, Order.REFUNDED]).select_related('buyer').order_by('paid_at', 'id'))
    for o in qs:
        yield [o.pk, o.paid_at.isoformat() if o.paid_at else '', _safe(o.title), _safe(o.buyer.full_name), f'{o.amount:.2f}', o.currency, o.status,
               o.evidence, _safe(o.claimed_trx_id), o.refunded_at.isoformat() if o.refunded_at else '', o.quantity]
