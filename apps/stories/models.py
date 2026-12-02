from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.core.uploads import UploadTo

STORY_LIFETIME = timedelta(hours=24)


class Story(models.Model):
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='stories')
    media = models.FileField(upload_to=UploadTo('stories'))
    media_type = models.CharField(max_length=10, choices=[('image', 'image'), ('video', 'video')])
    caption = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['author', 'created_at'])]
        ordering = ['id']

    @property
    def expires_at(self):
        return self.created_at + STORY_LIFETIME

    @classmethod
    def active(cls):
        return cls.objects.filter(created_at__gte=timezone.now() - STORY_LIFETIME)


class StoryView(models.Model):
    story = models.ForeignKey(Story, on_delete=models.CASCADE, related_name='views')
    viewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['story', 'viewer'], name='uniq_story_view')]
