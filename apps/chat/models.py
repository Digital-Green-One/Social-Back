from django.conf import settings
from django.db import models


class Conversation(models.Model):
    """1:1 conversation. pair_key ('<low id>-<high id>') makes get-or-create race-safe."""
    pair_key = models.CharField(max_length=40, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now_add=True)


class Participant(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='participants')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='conversations')
    last_read_id = models.BigIntegerField(default=0)  # highest message id this user has read

    class Meta:
        constraints = [models.UniqueConstraint(fields=['conversation', 'user'], name='uniq_participant')]


class Message(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages')
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    content = models.TextField(max_length=3000)
    # Optional listing this message is about ("Is this still available?"). SET_NULL: the chat outlives the listing.
    about_post = models.ForeignKey('posts.Post', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['conversation', '-id'])]
