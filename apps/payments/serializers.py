from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer

from .models import Payment, PaymentProfile


class PaymentSerializer(serializers.ModelSerializer):
    buyer = MiniUserSerializer(read_only=True)
    listing_id = serializers.IntegerField(source='listing.post_id', read_only=True)

    class Meta:
        model = Payment
        fields = ['id', 'listing_id', 'buyer', 'amount', 'currency', 'status', 'trx_id', 'claim_state', 'evidence', 'instructions',
                  'created_at', 'paid_at']
        read_only_fields = fields


class ProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentProfile
        fields = ['bkash_number', 'nagad_number']
        read_only_fields = fields


class SellerNumbersInput(serializers.Serializer):
    bkash_number = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    nagad_number = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')


class ClaimInput(serializers.Serializer):
    trx_id = serializers.CharField(max_length=20)
    sender_phone = serializers.CharField(max_length=20)


class SmsInput(serializers.Serializer):
    text = serializers.CharField(max_length=20000)
