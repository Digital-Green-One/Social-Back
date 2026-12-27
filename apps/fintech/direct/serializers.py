from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer
from apps.fintech.models import Order, OrderReport

from . import delivery, sales


class DirectOrderSerializer(serializers.ModelSerializer):
    """`context['states']` maps order id -> claim state (computed once for the whole list); `context['request']` says who is asking."""
    buyer = MiniUserSerializer(read_only=True)
    listing_id = serializers.SerializerMethodField()
    task_id = serializers.IntegerField(read_only=True)
    seller = MiniUserSerializer(read_only=True)
    trx_id = serializers.CharField(source='claimed_trx_id', read_only=True)
    claim_state = serializers.SerializerMethodField()
    pay_to = serializers.SerializerMethodField()
    you = serializers.SerializerMethodField()
    handover_code = serializers.SerializerMethodField()
    delivery = serializers.SerializerMethodField()
    actions = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ['id', 'ref', 'kind', 'listing_id', 'task_id', 'title', 'quantity', 'buyer', 'seller', 'amount', 'currency', 'status', 'trx_id', 'claim_state', 'evidence', 'pay_to', 'handover_code',
                  'delivery', 'courier', 'tracking_id', 'shipped_at', 'received_at', 'created_at', 'paid_at', 'refunded_at', 'you', 'actions']
        read_only_fields = fields

    def get_listing_id(self, o):
        return o.listing.post_id if o.listing_id else None

    def get_claim_state(self, o):
        return (self.context.get('states') or {}).get(o.pk, '')

    def get_pay_to(self, o):
        return sales.pay_to(o) if o.status == Order.AWAITING else None

    def get_handover_code(self, o):
        """Only the buyer, only while the order is open: the seller must hear it from them."""
        return sales.handover_code(o) if o.status == Order.AWAITING and self.context['request'].user.pk == o.buyer_id else None

    def get_delivery(self, o):
        """Where to send it, for the two people on the order, only while the deal stands (not once cancelled or refunded)."""
        if not o.delivery_address or o.status not in (Order.AWAITING, Order.PAID) or self.context['request'].user.pk not in (o.buyer_id, o.seller_id):
            return None
        return {'name': o.delivery_name, 'phone': o.delivery_phone, 'address': o.delivery_address}

    def get_you(self, o):
        return 'buyer' if self.context['request'].user.pk == o.buyer_id else 'seller'

    def get_actions(self, o):
        uid = self.context['request'].user.pk
        waiting = o.status == Order.AWAITING
        return {'claim': waiting and uid == o.buyer_id, 'cancel': waiting and uid == o.buyer_id, 'confirm': waiting and uid == o.seller_id,
                'handover': waiting and uid == o.seller_id and o.code_tries < sales.MAX_CODE_TRIES,
                'refund': o.status == Order.PAID and uid == o.seller_id,
                'address': delivery.can_set_address(o, self.context['request'].user),
                'ship': o.status == Order.PAID and uid == o.seller_id and not o.task_id and o.kind != Order.REQUEST and not o.received_at,
                'receive': o.status == Order.PAID and uid == o.buyer_id and not o.task_id and o.kind != Order.REQUEST and not o.received_at,
                'receipt': o.status in (Order.PAID, Order.REFUNDED),
                'report': o.status in (Order.PAID, Order.REFUNDED) or (o.status == Order.AWAITING and bool(o.claimed_trx_id))}


class SellerNumbersInput(serializers.Serializer):
    bkash_number = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    nagad_number = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')


class PayInput(serializers.Serializer):
    quantity = serializers.IntegerField(min_value=1, required=False, default=1)


class ClaimInput(serializers.Serializer):
    trx_id = serializers.CharField(max_length=20)
    sender_phone = serializers.CharField(max_length=20)


class HandoverInput(serializers.Serializer):
    code = serializers.CharField(max_length=12)


class AddressInput(serializers.Serializer):
    name = serializers.CharField(max_length=80, required=False, allow_blank=True, default='')
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    address = serializers.CharField(max_length=300, required=False, allow_blank=True, default='')


class ShipInput(serializers.Serializer):
    courier = serializers.CharField(max_length=40, required=False, allow_blank=True, default='')
    tracking_id = serializers.CharField(max_length=40, required=False, allow_blank=True, default='')


class SmsInput(serializers.Serializer):
    text = serializers.CharField(max_length=20000)


class ReportInput(serializers.Serializer):
    reason = serializers.ChoiceField(OrderReport.REASONS)
    details = serializers.CharField(max_length=500, required=False, allow_blank=True, default='')


class ResolveReportInput(serializers.Serializer):
    note = serializers.CharField(max_length=500)


class OrderReportSerializer(serializers.ModelSerializer):
    """For the person who reported it and for staff. Staff also get the order's evidence and how many reports the other person has had."""
    reporter = MiniUserSerializer(read_only=True)
    resolved_by = MiniUserSerializer(read_only=True)
    order = serializers.SerializerMethodField()
    against = serializers.SerializerMethodField()

    class Meta:
        model = OrderReport
        fields = ['id', 'reason', 'details', 'created_at', 'resolved', 'resolution_note', 'resolved_by', 'resolved_at', 'reporter', 'order', 'against']
        read_only_fields = fields

    def get_order(self, r):
        o = r.order
        return {'id': o.pk, 'listing_id': o.listing.post_id if o.listing_id else None, 'title': o.title, 'quantity': o.quantity, 'amount': str(o.amount), 'currency': o.currency,
                'status': o.status, 'evidence': o.evidence, 'trx_id': o.claimed_trx_id, 'created_at': o.created_at, 'paid_at': o.paid_at,
                'refunded_at': o.refunded_at, 'buyer': MiniUserSerializer(o.buyer).data, 'seller': MiniUserSerializer(o.seller).data}

    def get_against(self, r):
        o = r.order
        user = o.seller if r.reporter_id == o.buyer_id else o.buyer
        return {'user': MiniUserSerializer(user).data, 'reports': (self.context.get('against') or {}).get(user.pk)}
