from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer

from .models import Boost, CreditEntry, TopUp


class TopUpSerializer(serializers.ModelSerializer):
    user = MiniUserSerializer(read_only=True)
    trx_id = serializers.CharField(source='claimed_trx_id', read_only=True)       # what the person says they paid with

    class Meta:
        model = TopUp
        fields = ['id', 'user', 'amount', 'status', 'trx_id', 'claim_state', 'evidence', 'instructions', 'created_at', 'paid_at']
        read_only_fields = fields


class EntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = CreditEntry
        fields = ['id', 'amount', 'kind', 'balance_after', 'note', 'created_at']
        read_only_fields = fields


class BoostSerializer(serializers.ModelSerializer):
    listing_id = serializers.IntegerField(source='listing.post_id', read_only=True)

    class Meta:
        model = Boost
        fields = ['id', 'listing_id', 'days', 'credits', 'starts_at', 'ends_at']
        read_only_fields = fields


class AmountInput(serializers.Serializer):
    amount = serializers.IntegerField()


class ClaimInput(serializers.Serializer):
    trx_id = serializers.CharField(max_length=20)
    sender_phone = serializers.CharField(max_length=20)


class SmsInput(serializers.Serializer):
    text = serializers.CharField(max_length=20000)


class BoostInput(serializers.Serializer):
    days = serializers.IntegerField()
    request_id = serializers.CharField(max_length=40)


class AdjustInput(serializers.Serializer):
    user_id = serializers.IntegerField()
    amount = serializers.IntegerField()
    note = serializers.CharField(max_length=200)

    def validate_amount(self, v):
        if v == 0 or abs(v) > 100000:
            raise serializers.ValidationError('Enter a non-zero amount of at most 100000.')
        return v
