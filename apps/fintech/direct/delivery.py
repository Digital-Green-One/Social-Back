"""The delivery of a direct sale: the buyer can say where to send it; once it is settled the seller says it was sent (optionally with a courier and a tracking number) and the buyer says it arrived.
Nothing here moves money. It gives a sale a visible journey, and a "received" the buyer chose to give. Jobs (tasks) have no delivery."""
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.chat import services as chat
from apps.notifications.services import notify

from apps.fintech.models import Order

from . import phone, sales


def _lock(order: Order) -> Order:
    return Order.objects.select_for_update(of=('self',)).select_related('seller', 'buyer', 'listing__post').get(pk=order.pk)


def _check_open(o: Order) -> None:
    if o.funding != Order.DIRECT or o.practice:
        raise serializers.ValidationError({'detail': 'Only a real direct sale has a delivery.'})
    if o.kind == Order.REQUEST:
        raise serializers.ValidationError({'detail': 'A payment request has no delivery.'})
    if o.task_id:
        raise serializers.ValidationError({'detail': 'A job has no delivery. It is closed with the handover code.'})
    if o.status != Order.PAID:
        raise serializers.ValidationError({'detail': 'The delivery can be recorded once the sale is settled.' if o.status == Order.AWAITING else f'This order is {o.status}.'})


def can_set_address(o: Order, user) -> bool:
    return (o.buyer_id == user.pk and o.funding == Order.DIRECT and not o.task_id and o.kind != Order.REQUEST
            and o.status in (Order.AWAITING, Order.PAID) and not o.shipped_at and not o.received_at)


def last_address(user) -> dict | None:
    """Where this buyer had their last order sent, to fill the form with. It is their own: nobody else is ever given it from here."""
    return (Order.objects.filter(buyer=user).exclude(delivery_address='').order_by('-id')
            .values(name=F('delivery_name'), phone=F('delivery_phone'), address=F('delivery_address')).first())


def set_address(order: Order, buyer, name: str, phone_no: str, address: str) -> Order:
    """The buyer says where to send it, until it is sent. All blank removes it."""
    sales.require_enabled()
    name, address = name.strip(), address.strip()
    if name or phone_no.strip() or address:
        if not (name and address):
            raise serializers.ValidationError({'detail': 'Give a name, a phone number and an address.'})
        try:
            phone_no = phone.normalize(phone_no)
        except ValueError as e:
            raise serializers.ValidationError({'detail': str(e)})
    with transaction.atomic():
        o = _lock(order)
        if o.buyer_id != buyer.pk:
            raise PermissionDenied('Only the buyer can give the delivery address.')
        if not can_set_address(o, buyer):
            raise serializers.ValidationError({'detail': 'The delivery address can no longer be changed.'})
        o.delivery_name, o.delivery_phone, o.delivery_address = name, phone_no.strip(), address
        o.save(update_fields=['delivery_name', 'delivery_phone', 'delivery_address', 'updated_at'])
        if address:                                     # said in the chat without the address itself
            chat.direct_notice(o.buyer, o.seller, o.buyer, f'The buyer gave a delivery address for “{o.title}”. The seller can see it on the order.')
    return o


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
