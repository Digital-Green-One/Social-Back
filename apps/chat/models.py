from django.conf import settings
from django.db import models
from django.utils import timezone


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


class GroupCallParticipant(models.Model):
    """Who is in a community Group's call room right now. This is the shared roster the live sockets (possibly in
    several processes) read; the media itself never touches the server. One slot per (group, user); `channel_name`
    is the socket that holds it, so a late "disconnect" from an old socket cannot evict the same person's new one.
    `last_seen` is refreshed by the socket's keep-alive ping; rows older than GROUP_CALL_STALE_SECONDS are ignored,
    so a crashed server cannot leave ghosts in the room."""
    group = models.ForeignKey('communities.Group', on_delete=models.CASCADE, related_name='call_participants')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    channel_name = models.CharField(max_length=255)
    media = models.CharField(max_length=5, default='audio')   # what they joined with: 'audio' or 'video'
    joined_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['group', 'user'], name='one_call_slot_per_user_and_group')]
        indexes = [models.Index(fields=['group', 'last_seen'])]
