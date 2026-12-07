from django.db.models import Q

from apps.friends.models import Block

from .models import Notification

# Verbs where repeating the same event should not spam the recipient.
DEDUPE = {'reaction', 'friend_request', 'friend_accept', 'group_join_request', 'group_approved', 'review', 'listing_sold'}


def notify(recipient, actor, verb, post=None, comment=None, group=None):
    if recipient.pk == actor.pk:
        return None
    if Block.objects.filter(Q(blocker=recipient, blocked=actor) | Q(blocker=actor, blocked=recipient)).exists():
        return None
    if verb in DEDUPE and Notification.objects.filter(
        recipient=recipient, actor=actor, verb=verb, post=post, group=group, read=False
    ).exists():
        return None
    return Notification.objects.create(recipient=recipient, actor=actor, verb=verb, post=post, comment=comment, group=group)

