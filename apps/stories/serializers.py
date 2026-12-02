from rest_framework import serializers

from apps.core.fields import RelativeFileField

from .models import Story


class StorySerializer(serializers.ModelSerializer):
    media_url = RelativeFileField(source='media', read_only=True)
    expires_at = serializers.DateTimeField(read_only=True)
    seen = serializers.BooleanField(read_only=True, default=False)
    view_count = serializers.SerializerMethodField()

    class Meta:
        model = Story
        fields = ['id', 'media_url', 'media_type', 'caption', 'created_at', 'expires_at', 'seen', 'view_count']
        read_only_fields = fields

    def get_view_count(self, obj):
        # Only the owner may see how many people viewed a story.
        if obj.author_id != self.context['request'].user.pk:
            return None
        return getattr(obj, 'view_total', 0)
