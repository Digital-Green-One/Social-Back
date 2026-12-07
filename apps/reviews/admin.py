from django.contrib import admin

from .models import Review


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ('id', 'seller', 'reviewer', 'rating', 'short_comment', 'created_at')
    list_filter = ('rating',)
    search_fields = ('seller__username', 'reviewer__username', 'comment')
    raw_id_fields = ('seller', 'reviewer', 'listing')

    @admin.display(description='comment')
    def short_comment(self, obj):
        return (obj.comment[:60] + '…') if len(obj.comment) > 60 else obj.comment
