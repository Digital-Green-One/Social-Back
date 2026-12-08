from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer

from .models import Entry, Intent, Order


class EntrySerializer(serializers.ModelSerializer):
    kind = serializers.CharField(source='journal.kind', read_only=True)
    memo = serializers.CharField(source='journal.memo', read_only=True)

    class Meta:
        model = Entry
        fields = ['id', 'amount', 'balance_after', 'kind', 'memo', 'created_at']
        read_only_fields = fields


class IntentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Intent
        fields = ['id', 'provider', 'amount', 'currency', 'status', 'redirect_url', 'failure', 'created_at', 'completed_at']
        read_only_fields = fields


class TopUpInput(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2)
    provider = serializers.CharField(max_length=20, required=False, default='fake')


class PracticeInput(serializers.Serializer):
    outcome = serializers.ChoiceField(choices=['success', 'fail'])


class OrderSerializer(serializers.ModelSerializer):
    buyer = MiniUserSerializer(read_only=True)
    seller = MiniUserSerializer(read_only=True)
    listing_id = serializers.SerializerMethodField()
    you = serializers.SerializerMethodField()
    actions = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = ['id', 'ref', 'listing_id', 'title', 'buyer', 'seller', 'amount', 'fee', 'currency', 'practice', 'status', 'deadline_at',
                  'shipped_at', 'released_at', 'dispute_reason', 'resolution_note', 'created_at', 'you', 'actions']
        read_only_fields = fields

    def get_listing_id(self, o):
        return o.listing.post_id if o.listing_id else None

    def get_you(self, o):
        uid = self.context['request'].user.pk
        return 'buyer' if uid == o.buyer_id else 'seller' if uid == o.seller_id else 'staff'

    def get_actions(self, o):
        from . import orders
        return orders.actions(o, self.context['request'].user)


class BuyInput(serializers.Serializer):
    request_id = serializers.CharField(max_length=40)


class DisputeInput(serializers.Serializer):
    reason = serializers.CharField(max_length=500)


class ResolveInput(serializers.Serializer):
    outcome = serializers.ChoiceField(choices=['release', 'refund'])
    note = serializers.CharField(max_length=500)


class ProfileInput(serializers.Serializer):
    practice = serializers.BooleanField()
