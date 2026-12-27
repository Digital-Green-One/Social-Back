from collections import Counter

from django.db import IntegrityError, transaction
from django.db.models import Count, Q

from apps.accounts.models import MEMBER, User
from apps.notifications.services import notify

from .models import Block, Follow, Friendship, FriendRequest


def friend_q(field, user):
    """A filter keeping rows whose `field` (a user id column, e.g. 'author_id' or 'pk') is a friend of `user`.

    Friends are stored as one canonical row per pair (user1 < user2), so a friend is "the other side" of a row either way
    round. Both sides are SQL subqueries, never Python lists: a feed or a profile stays the same number of statements
    however many friends someone has, and nothing is loaded just to be passed back to the database."""
    return (Q(**{f'{field}__in': Friendship.objects.filter(user1=user).values('user2_id')})
            | Q(**{f'{field}__in': Friendship.objects.filter(user2=user).values('user1_id')}))


def blocked_ids(user):
    """Ids of everyone who is blocked by `user` OR has blocked `user` (blocking hides both ways)."""
    rows = Block.objects.filter(Q(blocker=user) | Q(blocked=user)).values_list('blocker_id', 'blocked_id')
    return {b if a == user.pk else a for a, b in rows}


def is_blocked_between(a, b):
    return Block.objects.filter(Q(blocker=a, blocked=b) | Q(blocker=b, blocked=a)).exists()


@transaction.atomic
def block_user(blocker, target):
    if blocker.pk == target.pk:
        raise ValueError('You cannot block yourself.')
    Block.objects.get_or_create(blocker=blocker, blocked=target)
    unfriend(blocker, target)
    Follow.objects.filter(Q(follower=blocker, followee=target) | Q(follower=target, followee=blocker)).delete()   # a block ends following both ways
    FriendRequest.objects.filter(
        Q(sender=blocker, receiver=target) | Q(sender=target, receiver=blocker)).delete()


def unblock_user(blocker, target):
    Block.objects.filter(blocker=blocker, blocked=target).delete()


def are_friends(a, b):
    lo, hi = Friendship.ordered(a.pk, b.pk)
    return Friendship.objects.filter(user1_id=lo, user2_id=hi).exists()


def make_friends(a, b):
    lo, hi = Friendship.ordered(a.pk, b.pk)
    Friendship.objects.get_or_create(user1_id=lo, user2_id=hi)


@transaction.atomic
def send_request(sender, receiver):
    """Returns ('friends'|'request_sent', request|None). Raises ValueError with a user-facing message."""
    if sender.pk == receiver.pk:
        raise ValueError('You cannot add yourself as a friend.')
    if is_blocked_between(sender, receiver):
        raise ValueError('You cannot send a friend request to this person.')
    if are_friends(sender, receiver):
        raise ValueError('You are already friends.')
    reverse = FriendRequest.objects.filter(sender=receiver, receiver=sender).first()
    if reverse:  # they already asked you: treat as acceptance
        accept_request(reverse)
        return 'friends', None
    try:
        req, created = FriendRequest.objects.get_or_create(sender=sender, receiver=receiver)
    except IntegrityError:
        req, created = FriendRequest.objects.get(sender=sender, receiver=receiver), False
    if created:
        notify(receiver, sender, 'friend_request')
    return 'request_sent', req


@transaction.atomic
def accept_request(req):
    make_friends(req.sender, req.receiver)
    # Remove both directions so no stale pending row survives.
    FriendRequest.objects.filter(
        Q(sender=req.sender, receiver=req.receiver) | Q(sender=req.receiver, receiver=req.sender)
    ).delete()
    notify(req.sender, req.receiver, 'friend_accept')


def unfriend(a, b):
    lo, hi = Friendship.ordered(a.pk, b.pk)
    deleted, _ = Friendship.objects.filter(user1_id=lo, user2_id=hi).delete()
    return bool(deleted)


def relationship_map(viewer, user_ids):
    """{user_id: friendship_status} for a batch of users (excludes 'self'/'none' defaults)."""
    ids = set(user_ids)
    result = {}
    for a, b in (Friendship.objects.filter(Q(user1=viewer, user2_id__in=ids) | Q(user2=viewer, user1_id__in=ids))
                 .values_list('user1_id', 'user2_id')):
        result[b if a == viewer.pk else a] = 'friends'
    for rid in FriendRequest.objects.filter(sender=viewer, receiver_id__in=ids).values_list('receiver_id', flat=True):
        result[rid] = 'request_sent'
    for sid in FriendRequest.objects.filter(receiver=viewer, sender_id__in=ids).values_list('sender_id', flat=True):
        result[sid] = 'request_received'
    for bid in Block.objects.filter(blocker=viewer, blocked_id__in=ids).values_list('blocked_id', flat=True):
        result[bid] = 'blocked'
    return result


def mutual_counts(viewer, user_ids):
    """{user_id: number of friends you share} for a batch of users: two grouped queries, whichever side of the pair they are."""
    ids = set(user_ids)
    if not ids:
        return {}
    counts = Counter()
    for mine_side, theirs in (('user2_id', 'user1_id'), ('user1_id', 'user2_id')):
        rows = (Friendship.objects.filter(friend_q(mine_side, viewer), **{f'{theirs}__in': ids})
                .order_by().values(theirs).annotate(c=Count('pk')))
        for row in rows:
            counts[row[theirs]] += row['c']
    return dict(counts)


SUGGESTION_POOL = 500    # candidates read per direction; ranking among more than this is approximate


def suggestions(viewer, limit=20):
    """People you may know: friends-of-friends ranked by mutual count, then newest users."""
    exclude = {viewer.pk} | blocked_ids(viewer)
    exclude |= set(FriendRequest.objects.filter(sender=viewer).values_list('receiver_id', flat=True))
    exclude |= set(FriendRequest.objects.filter(receiver=viewer).values_list('sender_id', flat=True))

    # A friend of a friend is the other side of a row whose one side is one of my friends; people who are already my friends
    # are dropped in SQL, so my friend list is never loaded.
    counts = Counter()
    for mine_side, theirs in (('user1_id', 'user2_id'), ('user2_id', 'user1_id')):
        rows = (Friendship.objects.filter(friend_q(mine_side, viewer)).exclude(friend_q(theirs, viewer)).exclude(**{f'{theirs}__in': exclude})
                .order_by().values(theirs).annotate(c=Count('pk')).order_by('-c')[:SUGGESTION_POOL])
        for row in rows:
            counts[row[theirs]] += row['c']
    ranked = [uid for uid, _ in counts.most_common(limit)]
    users = {u.pk: u for u in User.objects.filter(pk__in=ranked, **MEMBER)}
    result = [(users[i], counts[i]) for i in ranked if i in users]
    if len(result) < limit:
        taken = exclude | {u.pk for u, _ in result}
        for u in User.objects.filter(**MEMBER).exclude(friend_q('pk', viewer)).exclude(pk__in=taken).order_by('-id')[: limit - len(result)]:
            result.append((u, 0))
    return result


# ---- following -------------------------------------------------------------------------------------------------------
def following_ids(user):
    """Who `user` follows, as a SQL subquery (never loaded into Python), so a feed query stays one statement however many
    people they follow. Use it as `author_id__in=following_ids(user)`."""
    return Follow.objects.filter(follower=user).values('followee_id')


def follow_counts(user):
    return {'followers': Follow.objects.filter(followee=user).count(), 'following': Follow.objects.filter(follower=user).count()}


def follow_user(follower, target):
    """Follow `target` (idempotent). Raises ValueError with a user-facing message when it is not allowed."""
    if follower.pk == target.pk:
        raise ValueError('You cannot follow yourself.')
    if not target.is_active or target.is_staff or is_blocked_between(follower, target):
        raise ValueError('You cannot follow this person.')
    _, created = Follow.objects.get_or_create(follower=follower, followee=target)
    if created:
        notify(target, follower, 'follow')


def unfollow_user(follower, target):
    Follow.objects.filter(follower=follower, followee=target).delete()
