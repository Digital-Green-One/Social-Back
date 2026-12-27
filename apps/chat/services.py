"""Group chats in Messages: creating one, who may be in it, and what happens when people are added, removed, leave, or the
chat is renamed. The rules live here so the REST views, the account-deletion hook and the tests share one copy.

The rules, in one place (docs/adr/0010 has the reasoning):
  * Anyone who is not blocked (either way) with the person adding them can be added, up to GROUP_CHAT_MAX_MEMBERS people.
  * Whoever creates a chat is its admin. Admins add and remove people and rename the chat; anyone may leave. When the last
    admin leaves, the member who has been there longest becomes the admin, so a chat is never left without one. When the
    last person leaves, the chat is deleted.
  * Someone added later reads only what is sent from then on (`Participant.history_from_id`).
  * Every change is written into the chat as a *system message* (kind='system') that only this module creates.
  * Blocks do not dissolve a group chat (unlike a 1:1 one): the chat stays, and you simply do not see the messages,
    typing or calls of anyone you have a block with. See `visible_messages`.
"""
from django.conf import settings
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.accounts.models import MEMBER, User
from apps.core.live import jsonable, push
from apps.friends.services import blocked_ids
from apps.notifications.services import notify_many

from .groupcalls import eject_from_call
from .models import Conversation, Message, Participant
from .rooms import Room


def label(user):
    return user.full_name


def _names(users):
    """"Ann", "Ann and Bo", "Ann, Bo and Cy", "Ann, Bo, Cy and 4 others": a notice must stay one short line."""
    names = [label(u) for u in users]
    if len(names) > 3:
        names = names[:3] + [f'{len(names) - 3} others']
    return names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1]


def visible_messages(qs, user, history_from_id=0):
    """Narrow a Message queryset to what `user` may read: nothing from before they joined, and nothing written by anyone
    they have a block with (either direction). In a 1:1 chat a block hides the whole conversation, so for those this
    only ever removes nothing."""
    qs = qs.filter(id__gt=history_from_id)
    hidden = blocked_ids(user)
    return qs.exclude(sender_id__in=hidden) if hidden else qs


def live_recipients(conversation_id, sender):
    """Who should be pushed something `sender` caused in this conversation: its participants, minus anyone who has a block
    with the sender (they must not even learn that something was said)."""
    qs = Participant.objects.filter(conversation_id=conversation_id)
    hidden = blocked_ids(sender)
    if hidden:
        qs = qs.exclude(user_id__in=hidden)
    return list(qs.values_list('user_id', flat=True))


def write_system_message(conversation, actor, text):
    """The only place a system message is created. Returns the serialisable form to push."""
    from .serializers import MessageSerializer
    msg = Message.objects.create(conversation=conversation, sender=actor, content=text, kind=Message.SYSTEM)
    Conversation.objects.filter(pk=conversation.pk).update(updated_at=timezone.now())
    msg = Message.objects.select_related('sender').get(pk=msg.pk)
    return jsonable(MessageSerializer(msg).data)


def _announce(conversation, actor, text):
    data = write_system_message(conversation, actor, text)
    push(live_recipients(conversation.pk, actor), {'type': 'message', 'conversation_id': conversation.pk, 'message': data})


def direct_notice(a, b, actor, text) -> bool:
    """A system line in the existing 1:1 chat between two people (e.g. a payment event on a listing they discussed). Does nothing if they never
    chatted (a payment must not open a conversation) or have a block with each other. Returns whether it was written."""
    from apps.friends.services import is_blocked_between
    if a.pk == b.pk or is_blocked_between(a, b):
        return False
    conv = Conversation.objects.filter(pair_key='-'.join(map(str, sorted([a.pk, b.pk])))).first()
    if conv is None:
        return False
    _announce(conv, actor, text)
    return True


def _changed(conversation_id, user_ids, change='updated'):
    """Tell open screens that the chat's name or members changed (they re-fetch it)."""
    push(user_ids, {'type': 'conversation', 'conversation_id': conversation_id, 'change': change})


def check_addable(actor, users):
    """A readable 400 for anyone `actor` may not put in a chat."""
    hidden = blocked_ids(actor)
    for u in users:
        if u.pk == actor.pk or not u.is_active or u.pk in hidden:
            raise serializers.ValidationError({'user_ids': [f'You cannot add {label(u)}.']})


def clean_name(value):
    name = ' '.join(str(value or '').split())
    if not name:
        raise serializers.ValidationError({'name': ['Give the group a name.']})
    if len(name) > 60:
        raise serializers.ValidationError({'name': ['The name can be at most 60 characters.']})
    return name


def people(ids, field='user_ids'):
    """Resolve a list of user ids from a request into active users, in the order given, with no repeats."""
    if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise serializers.ValidationError({field: ['A list of user ids is required.']})
    ids = list(dict.fromkeys(ids))
    if len(ids) > settings.GROUP_CHAT_MAX_MEMBERS:          # before touching the database: never look up a huge list
        raise serializers.ValidationError({field: [f'A group chat can have at most {settings.GROUP_CHAT_MAX_MEMBERS} people.']})
    found = {u.pk: u for u in User.objects.filter(pk__in=ids, **MEMBER)}
    missing = [i for i in ids if i not in found]
    if missing:
        raise serializers.ValidationError({field: ['Someone you picked does not exist.']})
    return [found[i] for i in ids]


@transaction.atomic
def create_group(creator, name, users):
    name = clean_name(name)
    users = [u for u in users if u.pk != creator.pk]
    if not users:
        raise serializers.ValidationError({'user_ids': ['Pick at least one person.']})
    if len(users) + 1 > settings.GROUP_CHAT_MAX_MEMBERS:
        raise serializers.ValidationError({'user_ids': [f'A group chat can have at most {settings.GROUP_CHAT_MAX_MEMBERS} people.']})
    check_addable(creator, users)
    conv = Conversation.objects.create(kind=Conversation.GROUP, name=name, created_by=creator)
    Participant.objects.bulk_create([Participant(conversation=conv, user=creator, role=Participant.ADMIN)]
                                    + [Participant(conversation=conv, user=u) for u in users])
    _announce(conv, creator, f'{label(creator)} created the group “{name}”')
    notify_many(users, creator, 'chat_added', conversation=conv)
    return conv


@transaction.atomic
def add_members(conversation, actor, users):
    conv = Conversation.objects.select_for_update().get(pk=conversation.pk)     # two admins adding at once cannot pass the cap together
    current = set(conv.participants.values_list('user_id', flat=True))
    new = [u for u in users if u.pk not in current]
    if not new:
        raise serializers.ValidationError({'user_ids': ['Everyone you picked is already in this chat.']})
    if len(current) + len(new) > settings.GROUP_CHAT_MAX_MEMBERS:
        raise serializers.ValidationError({'user_ids': [f'A group chat can have at most {settings.GROUP_CHAT_MAX_MEMBERS} people.']})
    check_addable(actor, new)
    # What was said before they came is not theirs to read, and does not count as unread for them.
    last = Message.objects.filter(conversation=conv).aggregate(m=Max('id'))['m'] or 0
    Participant.objects.bulk_create([Participant(conversation=conv, user=u, history_from_id=last, last_read_id=last) for u in new])
    _announce(conv, actor, f'{label(actor)} added {_names(new)}')
    notify_many(new, actor, 'chat_added', conversation=conv)
    _changed(conv.pk, current | {u.pk for u in new})
    return conv


@transaction.atomic
def rename(conversation, actor, name):
    name = clean_name(name)
    conv = Conversation.objects.select_for_update().get(pk=conversation.pk)
    if conv.name == name:
        return conv
    conv.name = name
    conv.save(update_fields=['name'])
    _announce(conv, actor, f'{label(actor)} renamed the group to “{name}”')
    _changed(conv.pk, conv.participants.values_list('user_id', flat=True))
    return conv


def _promote_if_no_admin(conv, actor):
    """Hand the chat to the member who has been in it longest when nobody is left to run it."""
    rest = Participant.objects.filter(conversation=conv)
    if not rest.exists() or rest.filter(role=Participant.ADMIN).exists():
        return None
    heir = rest.select_related('user').order_by('joined_at', 'pk').first()
    Participant.objects.filter(pk=heir.pk).update(role=Participant.ADMIN)
    return heir.user


@transaction.atomic
def remove_member(conversation, actor, target, announce=True):
    """`actor` takes `target` out of the chat (the same person: leaving). The caller has checked who may do what.
    Returns False if the chat was deleted because nobody is left."""
    conv = Conversation.objects.select_for_update().get(pk=conversation.pk)
    gone = Participant.objects.filter(conversation=conv, user=target).delete()[0]
    if not gone:
        return True
    eject_from_call(Room('chat', conv.pk), target.pk)          # a removed person must not keep listening to the call
    _changed(conv.pk, [target.pk], 'removed')
    if not Participant.objects.filter(conversation=conv).exists():
        conv.delete()                                          # nobody left: the chat (messages, call slots) goes with it
        return False
    heir = _promote_if_no_admin(conv, actor)
    remaining = list(Participant.objects.filter(conversation=conv).values_list('user_id', flat=True))
    if announce:
        text = f'{label(target)} left' if actor.pk == target.pk else f'{label(actor)} removed {label(target)}'
        _announce(conv, target if actor.pk == target.pk else actor, text)
        if heir is not None:
            _announce(conv, heir, f'{label(heir)} is now the group admin')
    _changed(conv.pk, remaining)
    return True


def leave_group_chats_of(user):
    """Called just before a user is deleted: leave every group chat properly, so none is left without an admin or empty.
    (No system message: the person is about to stop existing, and a message of theirs could not outlive them.)"""
    for conv in Conversation.objects.filter(kind=Conversation.GROUP, participants__user=user):
        remove_member(conv, user, user, announce=False)
