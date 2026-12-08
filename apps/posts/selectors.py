"""All post visibility rules live here. Every endpoint that returns or accepts a post goes through
`visible_posts` so privacy cannot be bypassed by a side door (comments, reactions, shares, search...)."""
from django.db.models import Count, Exists, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404

from apps.communities.services import approved_group_ids
from apps.friends.services import blocked_ids, following_ids, friend_ids

from .models import REACTION_TYPES, Comment, Post, Reaction, SavedPost


def visible_posts(user):
    """Posts `user` is allowed to see."""
    friends = friend_ids(user)
    my_groups = approved_group_ids(user)
    own = Q(author=user, group__isnull=True)
    personal = Q(group__isnull=True) & (
        Q(privacy=Post.PUBLIC) | (Q(privacy=Post.FRIENDS) & Q(author_id__in=friends))
    )
    in_group = Q(group__isnull=False) & (Q(group__privacy='public') | Q(group_id__in=my_groups))
    qs = Post.objects.filter(own | personal | in_group).exclude(Q(is_hidden=True) & ~Q(author=user))
    blocked = blocked_ids(user)
    return qs.exclude(author_id__in=blocked) if blocked else qs


def annotate_posts(qs, user):
    """Add counts / viewer state with subqueries (no join multiplication) and avoid N+1 on relations."""
    def count_of(model, field='post'):
        return Coalesce(Subquery(
            model.objects.filter(**{field: OuterRef('pk')}).order_by().values(field).annotate(c=Count('pk')).values('c')
        ), Value(0))

    qs = qs.select_related('author', 'group', 'shared_post__author', 'shared_post__group', 'listing',
                           'shared_post__listing').prefetch_related('media', 'shared_post__media')
    qs = qs.annotate(
        comment_total=count_of(Comment),
        share_total=Coalesce(Subquery(
            Post.objects.filter(shared_post=OuterRef('pk')).order_by().values('shared_post').annotate(c=Count('pk')).values('c')
        ), Value(0)),
        is_saved=Exists(SavedPost.objects.filter(post=OuterRef('pk'), user=user)),
        my_reaction_type=Subquery(Reaction.objects.filter(post=OuterRef('pk'), user=user).values('type')[:1]),
    )
    # Per-type counts as correlated subqueries, NOT a join + GROUP BY: an aggregate join forces the database
    # to aggregate and sort every visible post before LIMIT applies (O(all posts) per page; ~250 ms at 30k
    # posts on /explore). Subqueries are only evaluated for the rows of the page actually returned.
    return qs.annotate(**{
        f'rc_{t}': Coalesce(Subquery(
            Reaction.objects.filter(post=OuterRef('pk'), type=t).order_by().values('post').annotate(c=Count('pk')).values('c')
        ), Value(0))
        for t in REACTION_TYPES
    })


def get_visible_post(user, pk, annotated=True):
    qs = visible_posts(user)
    if annotated:
        qs = annotate_posts(qs, user)
    return get_object_or_404(qs, pk=pk)


def feed_posts(user):
    friends = friend_ids(user)
    # People you follow add their posts you are allowed to see (visible_posts already drops friends-only ones). The follow
    # list is a subquery, not a Python list, so this stays one statement however many people someone follows.
    return visible_posts(user).filter(
        Q(group__isnull=True, author_id__in=[*friends, user.pk]) | Q(group_id__in=approved_group_ids(user))
        | Q(group__isnull=True, author_id__in=following_ids(user))
    ).exclude(kind=Post.LISTING)


def explore_posts(user):
    return visible_posts(user).filter(group__isnull=True, privacy=Post.PUBLIC).exclude(kind=Post.LISTING)


def reel_posts(user):
    """Reels `user` may watch: public short videos, newest first (the view orders them). A reel is never in a group."""
    return visible_posts(user).filter(kind=Post.REEL, group__isnull=True, privacy=Post.PUBLIC)
