from django.conf import settings
from django.db import models

from apps.core.uploads import UploadTo

User = settings.AUTH_USER_MODEL

REACTION_TYPES = ['like', 'love', 'haha', 'wow', 'sad', 'angry']


class Post(models.Model):
    PUBLIC, FRIENDS, ONLY_ME = 'public', 'friends', 'only_me'
    PRIVACY = [(PUBLIC, 'Public'), (FRIENDS, 'Friends'), (ONLY_ME, 'Only me')]
    POST, LISTING, SHARE, REEL = 'post', 'listing', 'share', 'reel'
    KINDS = [(POST, 'Post'), (LISTING, 'Marketplace listing'), (SHARE, 'Share'), (REEL, 'Reel')]

    author = models.ForeignKey(User, on_delete=models.CASCADE, related_name='posts')
    group = models.ForeignKey('communities.Group', null=True, blank=True, on_delete=models.CASCADE, related_name='posts')
    kind = models.CharField(max_length=10, choices=KINDS, default=POST)
    content = models.TextField(blank=True, max_length=5000)
    privacy = models.CharField(max_length=10, choices=PRIVACY, default=PUBLIC)
    shared_post = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL, related_name='shares')
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)
    # Moderation: a hidden post is visible to its author only (works for group posts too).
    is_hidden = models.BooleanField(default=False)

    class Meta:
        indexes = [
            models.Index(fields=['author', '-id']),
            models.Index(fields=['group', '-id']),
            models.Index(fields=['kind', 'privacy']),
        ]


class PostMedia(models.Model):
    IMAGE, VIDEO = 'image', 'video'
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='media')
    file = models.FileField(upload_to=UploadTo('posts'))
    type = models.CharField(max_length=10, choices=[(IMAGE, IMAGE), (VIDEO, VIDEO)])
    position = models.PositiveSmallIntegerField(default=0)
    duration = models.FloatField(null=True, blank=True)   # seconds, read from the file's header for videos (None: unknown)

    class Meta:
        ordering = ['position', 'id']


class Reaction(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='reactions')
    type = models.CharField(max_length=10, choices=[(t, t) for t in REACTION_TYPES])
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'post'], name='uniq_reaction_per_user_post')]


class Comment(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='comments')
    author = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.CASCADE, related_name='replies')
    content = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)
    edited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=['post', 'parent'])]


class CommentLike(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    comment = models.ForeignKey(Comment, on_delete=models.CASCADE, related_name='likes')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'comment'], name='uniq_comment_like')]


class SavedPost(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='saved_posts')
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='saves')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'post'], name='uniq_saved_post')]


class Report(models.Model):
    REASONS = ['spam', 'abuse', 'nudity', 'violence', 'false_info', 'other']
    RESOLUTIONS = ['dismissed', 'post_hidden', 'post_deleted', 'comment_deleted', 'author_deactivated']
    POST, USER, COMMENT, MESSAGE = 'post', 'user', 'comment', 'message'
    # reporter is NULL for reports raised automatically by the spam filter
    reporter = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    kind = models.CharField(max_length=10, default=POST, choices=[(k, k) for k in (POST, USER, COMMENT, MESSAGE)])
    # Who the report is about, whatever its kind (a post's author is filled in by save()).
    user = models.ForeignKey(User, null=True, on_delete=models.CASCADE, related_name='+')
    post = models.ForeignKey(Post, null=True, blank=True, on_delete=models.CASCADE, related_name='reports')
    comment = models.ForeignKey('Comment', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    message = models.ForeignKey('chat.Message', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    excerpt = models.TextField(blank=True)      # the comment's or message's words when it was reported
    reason = models.CharField(max_length=20, choices=[(r, r) for r in REASONS])
    details = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved = models.BooleanField(default=False)
    resolution = models.CharField(max_length=20, blank=True, choices=[(r, r) for r in RESOLUTIONS])
    resolved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['reporter', 'post'], name='uniq_report_per_user_post'),
            models.UniqueConstraint(fields=['reporter', 'comment'], name='uniq_report_per_user_comment'),
            models.UniqueConstraint(fields=['reporter', 'message'], name='uniq_report_per_user_message'),
            models.UniqueConstraint(fields=['reporter', 'user'], condition=models.Q(kind='user', resolved=False), name='uniq_open_report_per_user_user'),
        ]

    def save(self, *args, **kwargs):
        if self.user_id is None and self.post_id:
            self.user_id = self.post.author_id
        super().save(*args, **kwargs)

    def same_target(self):
        """The open reports about the same thing as this one: staff settle them together."""
        qs = Report.objects.filter(resolved=False, kind=self.kind)
        for field in ('post_id', 'comment_id', 'message_id'):
            if getattr(self, field):
                return qs.filter(**{field: getattr(self, field)})
        return qs.filter(user_id=self.user_id) if self.kind == self.USER else qs.filter(pk=self.pk)      # else: since deleted
