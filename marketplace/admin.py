from django.contrib import admin

from .models import Listing


@admin.register(Listing)
class ListingAdmin(admin.ModelAdmin):
    list_display = ('id', 'title', 'price', 'currency', 'category', 'condition', 'status', 'seller', 'location')
    list_filter = ('status', 'category', 'condition')
    search_fields = ('title', 'location', 'post__author__username')
    raw_id_fields = ('post',)
    list_select_related = ('post__author',)

    @admin.display(description='Seller', ordering='post__author__username')
    def seller(self, obj):
        return obj.post.author
