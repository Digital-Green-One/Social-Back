from django.db.models import Avg, Count

from apps.chat.models import Conversation, Message

from .models import Review

NOT_ELIGIBLE = 'You can review a seller after you have exchanged messages with them.'


def has_dealt_with(reviewer, seller):
    """Anti-fake-review rule: both people must have written in their shared conversation.

    A stranger, or a second account of the seller, cannot review: it would take a reply from the seller.
    (Not proof of a sale, but it removes the cheapest attack. See docs/adr/0004-verified-interaction-reviews.md.)
    """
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
