from django.contrib import admin

from .models import ModerationLog


@admin.register(ModerationLog)
class ModerationLogAdmin(admin.ModelAdmin):
    """Read-only audit trail."""
    list_display = ('id', 'created_at', 'admin', 'action', 'target_type', 'target_id', 'target_label', 'note')
    list_filter = ('action', 'target_type')
    search_fields = ('target_label', 'note', 'admin__username')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
