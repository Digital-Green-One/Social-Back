from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.db.models import Count
from django.utils.html import format_html

from .models import User


@admin.register(User)
class HubblyUserAdmin(UserAdmin):
    list_display = ('username', 'email', 'full_name', 'avatar_preview', 'is_active', 'is_staff', 'post_count',
                    'friend_requests_sent', 'date_joined', 'last_login')
    list_filter = ('is_active', 'is_staff', 'is_superuser', 'date_joined')
    search_fields = ('username', 'email', 'first_name', 'last_name', 'location', 'workplace')
    ordering = ('-date_joined',)
    actions = ['deactivate', 'activate']
    readonly_fields = UserAdmin.readonly_fields + ('avatar_preview',)
    fieldsets = UserAdmin.fieldsets + (
        ('Profile', {'fields': ('avatar_preview', 'avatar', 'cover', 'bio', 'location', 'workplace', 'education',
                                'website', 'birthday')}),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_posts=Count('posts', distinct=True))

    @admin.display(description='Posts', ordering='_posts')
    def post_count(self, obj):
        return obj._posts

    @admin.display(description='Requests sent')
    def friend_requests_sent(self, obj):
        return obj.sent_friend_requests.count()

    @admin.display(description='Avatar')
    def avatar_preview(self, obj):
        if obj.avatar:
            return format_html('<img src="{}" style="height:36px;width:36px;border-radius:50%;object-fit:cover">', obj.avatar.url)
        return '-'

    @admin.action(description='Deactivate selected users (they can no longer log in)')
    def deactivate(self, request, queryset):
        n = queryset.exclude(pk=request.user.pk).update(is_active=False)
        self.message_user(request, f'{n} user(s) deactivated.')

    @admin.action(description='Re-activate selected users')
    def activate(self, request, queryset):
        self.message_user(request, f'{queryset.update(is_active=True)} user(s) activated.')
