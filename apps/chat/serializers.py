from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer

from .models import Message


class MessageSerializer(serializers.ModelSerializer):
    sender = MiniUserSerializer(read_only=True)

    class Meta:
        model = Message
        fields = ['id', 'conversation', 'sender', 'content', 'created_at']
        read_only_fields = fields


class MessageInputSerializer(serializers.Serializer):
    content = serializers.CharField(max_length=3000)

    def validate_content(self, v):
        v = v.strip()
        if not v:
            raise serializers.ValidationError('Message cannot be empty.')
        return v
