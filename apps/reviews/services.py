from django.db.models import Avg, Count, Exists, OuterRef

from apps.chat.models import Conversation, Message
from apps.marketplace.models import Listing

from .models import Review

NOT_ELIGIBLE = 'You can review someone after you have exchanged messages with them or completed a deal.'


def _paid_orders():
    """Direct orders that were settled (a sale, or a task done): the seller took part, so the buyer may review them."""
    from apps.fintech.models import Order
    return Order.objects.filter(funding=Order.DIRECT, practice=False, status=Order.PAID).exclude(kind=Order.REQUEST)


def bought_from(reviewer, seller):
    """Did `seller` name `reviewer` as the buyer of one of their listings, or did the two settle a payment or a task? (A confirmed deal.)"""
    return (Listing.objects.filter(post__author=seller, sold_to=reviewer).exists()
            or _paid_orders().filter(seller=seller, buyer=reviewer).exists())


def settled_deal(a, b):
    """Did these two complete a deal, in either direction? Both sides of a deal may review each other (a buyer or a task poster has a reputation too)."""
    return bought_from(a, b) or bought_from(b, a)


def with_verified(qs):
    """Annotate reviews with `verified`: the two people completed a deal, in either direction (one query)."""
    return qs.annotate(verified=Exists(Listing.objects.filter(post__author=OuterRef('seller'), sold_to=OuterRef('reviewer')))
                       | Exists(Listing.objects.filter(post__author=OuterRef('reviewer'), sold_to=OuterRef('seller')))
                       | Exists(_paid_orders().filter(seller=OuterRef('seller'), buyer=OuterRef('reviewer')))
                       | Exists(_paid_orders().filter(seller=OuterRef('reviewer'), buyer=OuterRef('seller'))))


def has_dealt_with(reviewer, seller):
    """Anti-fake-review rule. A confirmed buyer (named by the seller on a sold listing) may always review: naming a buyer is
    the seller's act, so a sock-puppet account cannot give itself that status.

    Everyone else: both people must have written in their shared conversation. A stranger, or a second account of the seller,
    cannot review: it would take a reply from the seller. (Not proof of a sale, but it removes the cheapest attack. See
    docs/adr/0004-verified-interaction-reviews.md.)
    """
    if settled_deal(reviewer, seller):
        return True
    key = '-'.join(map(str, sorted([reviewer.pk, seller.pk])))
    conv = Conversation.objects.filter(pair_key=key).values_list('pk', flat=True).first()
    if conv is None:
        return False
    senders = set(Message.objects.filter(conversation_id=conv, sender_id__in=[reviewer.pk, seller.pk])
                  .values_list('sender_id', flat=True).distinct())
    return senders == {reviewer.pk, seller.pk}


def rating_summary(seller):
    agg = Review.objects.filter(seller=seller).aggregate(average=Avg('rating'), count=Count('id'))
    dist = {str(i): 0 for i in range(5, 0, -1)}
    for row in Review.objects.filter(seller=seller).order_by().values('rating').annotate(n=Count('id')):
        dist[str(row['rating'])] = row['n']
    return {'average': round(agg['average'], 2) if agg['average'] is not None else None,
            'count': agg['count'], 'distribution': dist}
