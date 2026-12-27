from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.core.uploads import UploadTo


class Conversation(models.Model):
    """A direct (1:1) conversation or a group chat.

    Direct: `pair_key` ('<low id>-<high id>') makes get-or-create race-safe and the two people are its only participants.
    Group chat: no pair_key; has a `name`, a creator, and up to GROUP_CHAT_MAX_MEMBERS participants, of whom
    the ones with role 'admin' manage the membership (see docs/adr/0010)."""
    DIRECT, GROUP = 'direct', 'group'
    KINDS = [(DIRECT, 'Direct'), (GROUP, 'Group chat')]

    kind = models.CharField(max_length=6, choices=KINDS, default=DIRECT)
    pair_key = models.CharField(max_length=40, unique=True, null=True, blank=True)   # NULL for group chats (NULLs never collide)
    name = models.CharField(max_length=60, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(kind='direct', pair_key__isnull=False) | Q(kind='group', pair_key__isnull=True),
                name='pair_key_only_for_direct_conversations'),
        ]


class Participant(models.Model):
    ADMIN, MEMBER = 'admin', 'member'
    ROLES = [(ADMIN, 'Admin'), (MEMBER, 'Member')]

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='participants')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='conversations')
    last_read_id = models.BigIntegerField(default=0)  # highest message id this user has read
    role = models.CharField(max_length=6, choices=ROLES, default=MEMBER)     # only meaningful in group chats
    joined_at = models.DateTimeField(default=timezone.now)
    # A person added to a group chat sees what is sent from then on, not what was said before they were there: messages
    # with an id at or below this are not theirs to read. (Always 0 for the people who start a chat.) `last_read_id` is
    # never below it, so unread counts need no second rule.
    history_from_id = models.BigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['conversation', 'user'], name='uniq_participant')]


class Message(models.Model):
    TEXT, SYSTEM, PAYREQ = 'text', 'system', 'payreq'
    KINDS = [(TEXT, 'Text'), (SYSTEM, 'System notice'), (PAYREQ, 'Payment request')]

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages')
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    content = models.TextField(max_length=3000)                       # blank only when there is a photo
    image = models.FileField(upload_to=UploadTo('chat'), blank=True)    # shortcut: one photo per message, add a MessageMedia table when people ask for albums
    # Optional listing this message is about ("Is this still available?"). SET_NULL: the chat outlives the listing.
    about_post = models.ForeignKey('posts.Post', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    # 'system' = a notice the server writes ("Amy added Bob"); `sender` is whoever did it. Clients can never create one,
    # and they do not count as unread or as something a person "sent".
    kind = models.CharField(max_length=6, choices=KINDS, default=TEXT)
    # 'payreq' = a card asking `order.buyer` to pay `sender` (apps/chat/payments.py). The card reads the order live, so it shows who paid.
    order = models.ForeignKey('fintech.Order', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['conversation', '-id'])]


class GroupCallParticipant(models.Model):
    """Who is in a call room right now. A room is either a community Group or a group chat (exactly one of `group` and
    `conversation` is set). This is the shared roster the live sockets (possibly in several processes) read; the media
    itself never touches the server. One slot per (room, user); `channel_name` is the socket that holds it, so a late
    "disconnect" from an old socket cannot evict the same person's new one. `last_seen` is refreshed by the socket's
    keep-alive ping; rows older than GROUP_CALL_STALE_SECONDS are ignored, so a crashed server cannot leave ghosts in
    the room."""
    group = models.ForeignKey('communities.Group', null=True, blank=True, on_delete=models.CASCADE, related_name='call_participants')
    conversation = models.ForeignKey(Conversation, null=True, blank=True, on_delete=models.CASCADE, related_name='call_participants')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    channel_name = models.CharField(max_length=255)
    media = models.CharField(max_length=5, default='audio')   # what they joined with: 'audio' or 'video'
    joined_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['group', 'user'], name='one_call_slot_per_user_and_group'),
            models.UniqueConstraint(fields=['conversation', 'user'], name='one_call_slot_per_user_and_chat'),
            models.CheckConstraint(
                condition=Q(group__isnull=False, conversation__isnull=True) | Q(group__isnull=True, conversation__isnull=False),
                name='call_slot_in_exactly_one_room'),
        ]
        indexes = [models.Index(fields=['group', 'last_seen']), models.Index(fields=['conversation', 'last_seen'])]
