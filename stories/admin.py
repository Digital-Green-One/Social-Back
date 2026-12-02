from django.contrib import admin
from django.utils.html import format_html

from .models import Story


@admin.register(Story)
class StoryAdmin(admin.ModelAdmin):
    list_display = ('id', 'author', 'media_type', 'caption', 'preview', 'created_at')
    list_filter = ('media_type', 'created_at')
    search_fields = ('author__username', 'caption')
    raw_id_fields = ('author',)

    @admin.display(description='Preview')
    def preview(self, obj):
        if obj.media_type == 'image' and obj.media:
            return format_html('<img src="{}" style="height:50px">', obj.media.url)
        return obj.media_type
