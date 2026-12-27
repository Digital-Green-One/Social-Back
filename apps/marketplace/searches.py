"""Saved searches: matching a new listing or task against what people asked to be told about."""
from django.db.models import Q

from apps.friends.models import Follow
from apps.notifications.models import Notification
from apps.notifications.services import notify_many

from .models import SavedSearch

MAX_ALERTS = 500


def _matches(s: SavedSearch, text: str, price, category: str = '') -> bool:
    text = text.lower()
    if any(word not in text for word in s.q.lower().split()[:4]):
        return False
    if s.category and s.category != category:
        return False
    if s.min_price is not None and price < s.min_price:
        return False
    if s.max_price is not None and price > s.max_price:
        return False
    return True


def _announce(kind, author, city, text, price, category='', skip=(), **target):
    candidates = (SavedSearch.objects.filter(kind=kind).filter(Q(city='') | Q(city=city)).exclude(user=author)
                  .values_list('user_id', 'q', 'category', 'min_price', 'max_price'))
    ids = set()
    for uid, q, cat, lo, hi in candidates[:2000]:
        if uid not in ids and uid not in skip and _matches(SavedSearch(q=q, category=cat, min_price=lo, max_price=hi), text, price, category):
            ids.add(uid)
        if len(ids) >= MAX_ALERTS:
            break
    if ids:
        notify_many(ids, author, 'search_match', **target)
    return len(ids)


def announce_listing(post) -> int:
    li = post.listing
    return _announce(SavedSearch.LISTING, post.author, li.city, f'{li.title} {post.content} {li.location} {li.city}', li.price, li.category, post=post)


def announce_task(task, skip=()) -> int:
    """`skip`: people who were already told about this task (available helpers in its city)."""
    return _announce(SavedSearch.TASK, task.poster, task.city, f'{task.title} {task.details} {task.area} {task.city} {task.skills}', task.budget, skip=set(skip), task=task)


def tell_followers(post) -> int:
    """Tell the seller's followers about a new listing. Someone already told because of a saved search is not told twice, and
    someone who has not opened the last alert from this seller gets no second one: ten new items are one alert, not ten."""
    told = Notification.objects.filter(actor=post.author, read=False, verb='new_listing') | Notification.objects.filter(actor=post.author, post=post)
    # shortcut: the newest 5,000 followers inside the request, move it to a background job when a seller has more
    ids = (Follow.objects.filter(followee=post.author).exclude(follower_id__in=told.order_by().values('recipient_id'))
           .order_by('-id').values_list('follower_id', flat=True)[:5000])
    return notify_many(ids, post.author, 'new_listing', post=post)
