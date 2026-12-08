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
    RESOLUTIONS = ['dismissed', 'post_hidden', 'post_deleted', 'author_deactivated']
    # reporter is NULL for reports raised automatically by the spam filter
    reporter = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name='reports')
    reason = models.CharField(max_length=20, choices=[(r, r) for r in REASONS])
    details = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved = models.BooleanField(default=False)
    resolution = models.CharField(max_length=20, blank=True, choices=[(r, r) for r in RESOLUTIONS])
    resolved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['reporter', 'post'], name='uniq_report_per_user_post')]
