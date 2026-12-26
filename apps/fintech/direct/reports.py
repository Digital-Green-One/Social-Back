"""Problems with a direct order. Hubbly holds no money and cannot make anyone pay or refund, so a report is a record for staff to act on (they see
the order and its evidence and write down what they found), plus a note to the other person. Nothing here moves money or changes the order."""
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.fintech.models import Order, OrderReport
from apps.notifications.services import notify

from . import sales


def other_party(order: Order, user):
    return order.seller if user.pk == order.buyer_id else order.buyer


def open_report(order: Order, user, reason: str, details: str = '') -> OrderReport:
    sales.require_enabled()
    if order.funding != Order.DIRECT or user.pk not in (order.buyer_id, order.seller_id):
        raise PermissionDenied()
    if reason not in OrderReport.REASONS:
        raise serializers.ValidationError({'reason': ['Choose what went wrong.']})
    if order.status == Order.CANCELLED:
        raise serializers.ValidationError({'detail': 'This order was cancelled: there is nothing to report.'})
    details = (details or '').strip()
    if reason == 'other' and not details:
        raise serializers.ValidationError({'details': ['Tell us what happened.']})
    try:
        with transaction.atomic():
            report = OrderReport.objects.create(order=order, reporter=user, reason=reason, details=details[:500])
    except IntegrityError:
        raise serializers.ValidationError({'detail': 'You already reported this order. Staff will look at it.'})
    notify(other_party(order, user), user, 'order_reported', post=order.listing.post if order.listing_id else None)
    return report


def open_reports():
    return OrderReport.objects.filter(resolved=False).select_related('order__buyer', 'order__seller', 'order__listing', 'reporter')


def against_counts(user_ids) -> dict:
    """How many reports (any state) have been made against each person: the OTHER party of the order. Staff context, never shown publicly."""
    out = {}
    rows = OrderReport.objects.values('order__buyer_id', 'order__seller_id', 'reporter_id')
    for r in rows:
        against = r['order__seller_id'] if r['reporter_id'] == r['order__buyer_id'] else r['order__buyer_id']
        out[against] = out.get(against, 0) + 1
    return {u: out.get(u, 0) for u in user_ids}


def resolve(report: OrderReport, staff, note: str) -> OrderReport:
    note = (note or '').strip()
    if not note:
        raise serializers.ValidationError({'note': ['Write down what you found or did.']})
    with transaction.atomic():
        r = OrderReport.objects.select_for_update(of=('self',)).select_related('order__listing__post', 'reporter').get(pk=report.pk)
        if r.resolved:
            raise serializers.ValidationError({'detail': 'This report is already resolved.'})
        r.resolved, r.resolution_note, r.resolved_by, r.resolved_at = True, note[:500], staff, timezone.now()
        r.save(update_fields=['resolved', 'resolution_note', 'resolved_by', 'resolved_at'])
        notify(r.reporter, staff, 'order_report_resolved', post=r.order.listing.post if r.order.listing_id else None)
    return r
