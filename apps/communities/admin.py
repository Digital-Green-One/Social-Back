from django.contrib import admin
from django.db.models import Count, Q

from .models import Group, Membership


class MembershipInline(admin.TabularInline):
    model = Membership
    extra = 0
    raw_id_fields = ('user',)


@admin.register(Group)
class GroupAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'privacy', 'created_by', 'members', 'pending', 'created_at')
    list_filter = ('privacy', 'created_at')
    search_fields = ('name', 'description', 'created_by__username')
    raw_id_fields = ('created_by',)
    inlines = [MembershipInline]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _members=Count('memberships', filter=Q(memberships__status='approved')),
            _pending=Count('memberships', filter=Q(memberships__status='pending')))

    @admin.display(description='Members', ordering='_members')
    def members(self, obj):
        return obj._members

    @admin.display(description='Pending', ordering='_pending')
    def pending(self, obj):
        return obj._pending


admin.site.register(Membership)
