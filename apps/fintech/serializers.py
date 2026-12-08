from rest_framework import serializers

from .models import Entry, Intent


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
