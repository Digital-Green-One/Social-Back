from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer
from apps.fintech.models import Order

from . import sales


class DirectOrderSerializer(serializers.ModelSerializer):
    """`context['states']` maps order id -> claim state (computed once for the whole list); `context['request']` says who is asking."""
    buyer = MiniUserSerializer(read_only=True)
    listing_id = serializers.SerializerMethodField()
    trx_id = serializers.CharField(source='claimed_trx_id', read_only=True)
    claim_state = serializers.SerializerMethodField()
    pay_to = serializers.SerializerMethodField()
    you = serializers.SerializerMethodField()
    actions = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ['id', 'ref', 'listing_id', 'title', 'buyer', 'amount', 'currency', 'status', 'trx_id', 'claim_state', 'evidence', 'pay_to',
                  'created_at', 'paid_at', 'refunded_at', 'you', 'actions']
        read_only_fields = fields

    def get_listing_id(self, o):
        return o.listing.post_id if o.listing_id else None

    def get_claim_state(self, o):
        return (self.context.get('states') or {}).get(o.pk, '')

    def get_pay_to(self, o):
        return sales.pay_to(o) if o.status == Order.AWAITING else None

    def get_you(self, o):
        return 'buyer' if self.context['request'].user.pk == o.buyer_id else 'seller'

    def get_actions(self, o):
        uid = self.context['request'].user.pk
        waiting = o.status == Order.AWAITING
        return {'claim': waiting and uid == o.buyer_id, 'cancel': waiting and uid == o.buyer_id, 'confirm': waiting and uid == o.seller_id,
                'refund': o.status == Order.PAID and uid == o.seller_id}


class SellerNumbersInput(serializers.Serializer):
    bkash_number = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    nagad_number = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')


class ClaimInput(serializers.Serializer):
    trx_id = serializers.CharField(max_length=20)
    sender_phone = serializers.CharField(max_length=20)


class SmsInput(serializers.Serializer):
    text = serializers.CharField(max_length=20000)
