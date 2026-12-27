from django.contrib import admin
from django.db.models import Count
from django.urls import reverse
from django.utils.html import format_html

from .models import Comment, Post, PostMedia, Reaction, Report


class MediaInline(admin.TabularInline):
    model = PostMedia
    extra = 0
    fields = ('preview', 'type', 'file')
    readonly_fields = ('preview',)

    @admin.display(description='Preview')
    def preview(self, obj):
        if not obj.pk or not obj.file:
            return '-'
        if obj.type == 'video':
            return format_html('<video src="{}" style="height:90px" controls></video>', obj.file.url)
        return format_html('<img src="{}" style="height:90px">', obj.file.url)


@admin.register(Post)
class PostAdmin(admin.ModelAdmin):
    list_display = ('id', 'author', 'kind', 'privacy', 'is_hidden', 'group', 'short_content', 'media_count', 'comments', 'reactions',
                    'open_reports', 'created_at')
    list_filter = ('kind', 'privacy', 'is_hidden', 'created_at')
    search_fields = ('content', 'author__username', 'author__email', 'group__name', 'listing__title')
    raw_id_fields = ('author', 'group', 'shared_post')
    date_hierarchy = 'created_at'
    inlines = [MediaInline]
    actions = ['hide_posts']
    list_select_related = ('author', 'group')

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _media=Count('media', distinct=True), _comments=Count('comments', distinct=True),
            _reactions=Count('reactions', distinct=True),
            _reports=Count('reports', distinct=True))

    @admin.display(description='Content')
    def short_content(self, obj):
        return (obj.content[:70] + '…') if len(obj.content) > 70 else obj.content

    @admin.display(description='Media', ordering='_media')
    def media_count(self, obj):
        return obj._media

    @admin.display(description='Comments', ordering='_comments')
    def comments(self, obj):
        return obj._comments

    @admin.display(description='Reactions', ordering='_reactions')
    def reactions(self, obj):
        return obj._reactions

    @admin.display(description='Reports', ordering='_reports')
    def open_reports(self, obj):
        return obj._reports

    @admin.action(description='Hide selected posts (visible to their author only)')
    def hide_posts(self, request, queryset):
        n = queryset.update(is_hidden=True)
        self.message_user(request, f'{n} post(s) hidden from everyone but their authors.')


@admin.register(Comment)
class CommentAdmin(admin.ModelAdmin):
    list_display = ('id', 'author', 'post', 'short', 'is_reply', 'created_at')
    search_fields = ('content', 'author__username')
    raw_id_fields = ('author', 'post', 'parent')
    list_select_related = ('author',)
    date_hierarchy = 'created_at'

    @admin.display(description='Comment')
    def short(self, obj):
        return obj.content[:80]

    @admin.display(boolean=True, description='Reply')
    def is_reply(self, obj):
        return obj.parent_id is not None


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    """Moderation queue: review what was reported, then resolve, hide or delete."""
    list_display = ('id', 'resolved', 'kind', 'reason', 'reported_post', 'user', 'reporter', 'details', 'created_at')
    list_filter = ('resolved', 'kind', 'reason', 'created_at')
    search_fields = ('details', 'reporter__username', 'post__content', 'user__username')
    list_select_related = ('reporter', 'post', 'user')
    raw_id_fields = ('reporter', 'post', 'user', 'comment', 'message')
    actions = ['mark_resolved', 'hide_and_resolve', 'delete_post_and_resolve']

    @admin.display(description='Reported post')
    def reported_post(self, obj):
        if not obj.post:
            return obj.excerpt[:60] or '-'
        url = reverse('admin:posts_post_change', args=[obj.post_id])
        return format_html('<a href="{}">#{}: {}</a>', url, obj.post_id, obj.post.content[:60])

    @staticmethod
    def _resolve(request, queryset, resolution):
        from django.utils import timezone
        return queryset.update(resolved=True, resolution=resolution, resolved_by=request.user, resolved_at=timezone.now())

    @admin.action(description='Dismiss selected reports (no action needed)')
    def mark_resolved(self, request, queryset):
        self.message_user(request, f'{self._resolve(request, queryset, "dismissed")} report(s) dismissed.')

    @admin.action(description='Hide the reported posts and resolve')
    def hide_and_resolve(self, request, queryset):
        queryset = queryset.filter(post__isnull=False)
        Post.objects.filter(pk__in=queryset.values('post_id')).update(is_hidden=True)
        self.message_user(request, f'{self._resolve(request, queryset, "post_hidden")} report(s) resolved, posts hidden.')

    @admin.action(description='DELETE the reported posts permanently')
    def delete_post_and_resolve(self, request, queryset):
        post_ids = list(queryset.filter(post__isnull=False).values_list('post_id', flat=True))
        deleted, _ = Post.objects.filter(pk__in=post_ids).delete()
        self.message_user(request, f'Deleted reported posts ({deleted} rows incl. related data).')


admin.site.register(Reaction)
