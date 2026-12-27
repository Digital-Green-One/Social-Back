"""Receipts and the seller's monthly statement: records of deals that are settled. Hubbly holds no money; these say what the two people agreed and
how it was verified, for their own records."""
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db.models import Count, Sum
from rest_framework import serializers

from apps.fintech.models import Order

from . import sales

DHAKA = ZoneInfo('Asia/Dhaka')
EVIDENCE_TEXT = {'PAYMENT_RECORD': 'Verified against the seller’s payment message', 'HANDOVER_CODE': 'Confirmed with the buyer’s handover code',
                 'SELLER_CONFIRMED': 'Confirmed by the seller'}


def _person(u):
    return {'id': u.pk, 'username': u.username, 'full_name': u.full_name}


def receipt(order: Order) -> dict:
    if order.funding != Order.DIRECT or order.practice or order.status not in (Order.PAID, Order.REFUNDED):
        raise serializers.ValidationError({'detail': 'There is a receipt once the deal is complete.'})
    return {'number': order.ref, 'issued_at': order.paid_at, 'item': order.title, 'quantity': order.quantity, 'kind': 'request' if order.kind == Order.REQUEST else 'job' if order.task_id else 'sale',
            'listing_id': order.listing.post_id if order.listing_id else None, 'task_id': order.task_id,
            'amount': f'{order.amount:.2f}', 'currency': order.currency, 'status': order.status,
            'verified_by': EVIDENCE_TEXT.get(order.evidence, ''), 'trx_id': order.claimed_trx_id if order.evidence == 'PAYMENT_RECORD' else '',
            'buyer': _person(order.buyer), 'seller': _person(order.seller), 'refunded_at': order.refunded_at,
            'delivery': None if order.task_id or order.kind == Order.REQUEST else {'courier': order.courier, 'tracking_id': order.tracking_id, 'sent_at': order.shipped_at, 'received_at': order.received_at}}


def parse_month(raw: str | None) -> tuple[int, int]:
    if not raw:
        now = datetime.now(DHAKA)
        return now.year, now.month
    try:
        y, m = raw.split('-')
        y, m = int(y), int(m)
        if not (2000 <= y <= 2100 and 1 <= m <= 12):
            raise ValueError
        return y, m
    except ValueError:
        raise serializers.ValidationError({'month': ['Use a month like 2026-12.']})


def statement(seller, raw_month: str | None = None) -> dict:
    """The seller's direct sales settled in a month (Bangladesh time), with totals per currency. A sale the seller later refunded is listed but not counted."""
    y, m = parse_month(raw_month)
    start = datetime(y, m, 1, tzinfo=DHAKA)
    end = datetime(y + (m == 12), 1 if m == 12 else m + 1, 1, tzinfo=DHAKA)
    base = Order.objects.filter(seller=seller, funding=Order.DIRECT, practice=False, status__in=[Order.PAID, Order.REFUNDED])
    rows = list(base.filter(paid_at__gte=start, paid_at__lt=end).select_related('buyer').order_by('paid_at', 'id'))
    totals = {}
    for o in rows:
        t = totals.setdefault(o.currency, {'currency': o.currency, 'sales': Decimal('0'), 'count': 0, 'refunded': Decimal('0'), 'refunded_count': 0})
        if o.status == Order.PAID:
            t['sales'] += o.amount
            t['count'] += 1
        else:
            t['refunded'] += o.amount
            t['refunded_count'] += 1
    months = sorted({o.astimezone(DHAKA).strftime('%Y-%m') for o in base.values_list('paid_at', flat=True) if o}, reverse=True)
    return {'month': f'{y:04d}-{m:02d}', 'months': months, 'seller': _person(seller),
            'totals': [{**t, 'sales': f'{t["sales"]:.2f}', 'refunded': f'{t["refunded"]:.2f}'} for t in sorted(totals.values(), key=lambda t: t['currency'])],
            'rows': [{'order_id': o.pk, 'number': o.ref, 'paid_at': o.paid_at, 'item': sales.item_name(o), 'buyer': o.buyer.full_name, 'amount': f'{o.amount:.2f}',
                      'currency': o.currency, 'status': o.status, 'verified_by': EVIDENCE_TEXT.get(o.evidence, '')} for o in rows]}
