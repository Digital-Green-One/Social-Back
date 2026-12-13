from django.db.models import Q

from apps.core.live import push
from apps.friends.models import Block

from .models import Notification

# Verbs where repeating the same event should not spam the recipient.
DEDUPE = {'reaction', 'friend_request', 'friend_accept', 'group_join_request', 'group_approved', 'review', 'listing_sold', 'price_drop',
          'chat_added', 'follow', 'offer_received', 'offer_accepted', 'offer_declined', 'sold_to_you', 'task_bid', 'task_bid_accepted', 'search_match'}


def notify(recipient, actor, verb, post=None, comment=None, group=None, conversation=None, task=None):
    if recipient.pk == actor.pk:
        return None
    if Block.objects.filter(Q(blocker=recipient, blocked=actor) | Q(blocker=actor, blocked=recipient)).exists():
        return None
    if verb in DEDUPE and Notification.objects.filter(
        recipient=recipient, actor=actor, verb=verb, post=post, group=group, conversation=conversation, task=task, read=False
    ).exists():
        return None
    n = Notification.objects.create(recipient=recipient, actor=actor, verb=verb, post=post, comment=comment, group=group,
                                    conversation=conversation, task=task)
    push([recipient.pk], {'type': 'notification'})
    return n


def notify_many(recipients, actor, verb, post=None, group=None, conversation=None, event=None, task=None):
    """Notify a set of users at once (e.g. everyone who saved a listing). One query to find who must be
    skipped (blocks either way, the actor, unread duplicates), one bulk insert."""
    from apps.friends.services import blocked_ids

    skip = blocked_ids(actor) | {actor.pk}
    ids = {u.pk if hasattr(u, 'pk') else u for u in recipients} - skip
    if verb in DEDUPE:
        ids -= set(Notification.objects.filter(recipient_id__in=ids, actor=actor, verb=verb, post=post, group=group, conversation=conversation,
                                               task=task, read=False)
                   .values_list('recipient_id', flat=True))
    Notification.objects.bulk_create([Notification(recipient_id=i, actor=actor, verb=verb, post=post, group=group, conversation=conversation, task=task)
                                      for i in ids], batch_size=500)
    # bulk_create sends no signals, so push explicitly. `event` lets the caller send something richer than "refresh your
    # badge" (e.g. a live "Alice started a call" prompt) in the same single fan-out.
    push(ids, event or {'type': 'notification'})
    return len(ids)


def system_user():
    """The sender of automatic notices ("Hubbly added credit to your account"). Cannot log in, and its name cannot be registered
    (usernames are letters, numbers and underscores)."""
    from apps.accounts.models import User
    u = User.objects.filter(username='hubbly.system').first()
    if u is None:
        u = User.objects.create_user(username='hubbly.system', email='system@hubbly.invalid', password=None, first_name='Hubbly', is_active=False)
    return u
