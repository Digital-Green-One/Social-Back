"""After a direct sale is settled: the seller says it was sent (optionally with a courier and a tracking number) and the buyer says it arrived.
Nothing here moves money. It gives a sale a visible journey, and a "received" the buyer chose to give. Jobs (tasks) have no delivery."""
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.chat import services as chat
from apps.notifications.services import notify

from apps.fintech.models import Order

from . import sales


def _lock(order: Order) -> Order:
    return Order.objects.select_for_update().select_related('seller', 'buyer', 'listing__post').get(pk=order.pk)


def _check_open(o: Order) -> None:
    if o.funding != Order.DIRECT or o.practice:
        raise serializers.ValidationError({'detail': 'Only a real direct sale has a delivery.'})
    if o.kind == Order.REQUEST:
        raise serializers.ValidationError({'detail': 'A payment request has no delivery.'})
    if o.task_id:
        raise serializers.ValidationError({'detail': 'A job has no delivery. It is closed with the handover code.'})
    if o.status != Order.PAID:
        raise serializers.ValidationError({'detail': 'The delivery can be recorded once the sale is settled.' if o.status == Order.AWAITING else f'This order is {o.status}.'})


def ship(order: Order, seller, courier: str, tracking_id: str) -> Order:
    """The seller says the item was sent (or changes the courier or tracking number they gave)."""
    sales.require_enabled()
    with transaction.atomic():
        o = _lock(order)
        if o.seller_id != seller.pk:
            raise PermissionDenied('Only the seller can record a delivery.')
        _check_open(o)
        if o.received_at:
            raise serializers.ValidationError({'detail': 'The buyer already confirmed they received it.'})
        first = o.shipped_at is None
        o.courier, o.tracking_id = courier.strip()[:40], tracking_id.strip()[:40]
        o.shipped_at = o.shipped_at or timezone.now()
        o.save(update_fields=['courier', 'tracking_id', 'shipped_at', 'updated_at'])
        if first:
            notify(o.buyer, o.seller, 'order_shipped', post=o.listing.post if o.listing_id else None)
            how = f' with {o.courier}' if o.courier else ''
            chat.direct_notice(o.buyer, o.seller, o.seller, f'The seller says “{o.title}” was sent{how}{f", tracking {o.tracking_id}" if o.tracking_id else ""}.')
    return o


def receive(order: Order, buyer) -> Order:
    """The buyer says it arrived. Idempotent."""
    sales.require_enabled()
    with transaction.atomic():
        o = _lock(order)
        if o.buyer_id != buyer.pk:
            raise PermissionDenied('Only the buyer can confirm they received it.')
        _check_open(o)
        if o.received_at:
            return o
        o.received_at = timezone.now()
        o.save(update_fields=['received_at', 'updated_at'])
        notify(o.seller, o.buyer, 'order_received', post=o.listing.post if o.listing_id else None)
        chat.direct_notice(o.buyer, o.seller, o.buyer, f'The buyer confirmed they received “{o.title}”.')
    return o
