from rest_framework import serializers

from apps.accounts.serializers import MiniUserSerializer

from .models import Notification


class NotificationSerializer(serializers.ModelSerializer):
    actor = MiniUserSerializer(read_only=True)
    message = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        fields = ['id', 'verb', 'message', 'actor', 'post_id', 'comment_id', 'group_id', 'conversation_id', 'task_id', 'read', 'created_at']
        read_only_fields = fields

    def get_message(self, n):
        return n.message_for(getattr(self.context['request'].user, 'language', 'en'))
