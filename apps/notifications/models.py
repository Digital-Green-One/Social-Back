from django.conf import settings
from django.db import models


class Notification(models.Model):
    VERBS = {
        'reaction': 'reacted to your post',
        'comment': 'commented on your post',
        'reply': 'replied to your comment',
        'share': 'shared your post',
        'friend_request': 'sent you a friend request',
        'friend_accept': 'accepted your friend request',
        'group_join_request': 'asked to join your group',
        'group_approved': 'approved your request to join the group',
        'review': 'left you a review',
        'listing_sold': 'sold a listing you saved',
        'price_drop': 'lowered the price of a listing you saved',
        'group_call': 'started a call in',
        'chat_added': 'added you to the group chat',
        'follow': 'started following you',
        'offer_received': 'made an offer on your listing',
        'offer_accepted': 'accepted your offer',
        'offer_declined': 'declined your offer',
        'sold_to_you': 'marked a listing as sold to you',
        'payment_received': 'paid for your listing',
        'payment_confirmed': 'confirmed your payment',
        'payment_reversed': 'had a payment reversed on your listing',
        'payment_refunded': 'says they refunded your payment',
        'order_reported': 'reported a problem with an order',
        'order_report_resolved': 'looked at the problem you reported with an order',
        'payment_reminder': 'is waiting for your payment: finish paying or cancel your order',
        'payment_expired': 'closed your unpaid order because it was not paid in time',
        'fin_funded': 'placed a PRACTICE order on your listing (play money: do not hand over goods)',
        'fin_shipped': 'marked your practice order as shipped',
        'fin_released': 'released the practice payment on an order',
        'fin_refunded': 'cancelled or refunded a practice order',
        'fin_disputed': 'opened a dispute on a practice order',
        'search_match': 'posted something that matches your saved search',
        'new_listing': 'has something new for sale',
        'order_shipped': 'sent your order',
        'order_received': 'confirmed they received the order',
    'payment_request': 'asked you to pay',
    'payment_request_paid': 'paid your payment request',
        'review_invite': 'completed a deal with you: leave a review',
        'task_nearby': 'posted a task near you',
        'task_bid': 'offered to do your task',
        'task_bid_accepted': 'chose you for a task',
        'task_helper_left': 'can no longer do your task',
        'task_done': 'closed a task as done',
        'task_cancelled': 'cancelled a task you were chosen for',
        'seller_verified': 'checked your shop: you now have the Verified seller mark',
        'seller_declined': 'looked at your Verified seller mark: open to see what to do',
        'credits_added': 'added credit to your account',
        'credits_reversed': 'took back credit because a top-up payment was reversed',
    }
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='notifications')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    verb = models.CharField(max_length=30, choices=[(k, k) for k in VERBS])
    post = models.ForeignKey('posts.Post', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    comment = models.ForeignKey('posts.Comment', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    group = models.ForeignKey('communities.Group', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    # A group chat ("Alice started a call in Weekend trip"): set instead of `group` when the place is a chat, not a community.
    conversation = models.ForeignKey('chat.Conversation', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    task = models.ForeignKey('marketplace.Task', null=True, blank=True, on_delete=models.CASCADE, related_name='+')
    read = models.BooleanField(default=False)
    emailed_at = models.DateTimeField(null=True, blank=True)    # when it went out in a digest email (None: not yet / never)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['recipient', 'read'])]
        ordering = ['-id']

    @property
    def message(self):
        return self.message_for('en')

    def message_for(self, language='en'):
        """The sentence in the reader's language (English unless it is Bangla)."""
        place = ''
        if self.verb in ('group_call', 'chat_added'):
            place = self.group.name if self.group_id else self.conversation.name if self.conversation_id else ''
        if language == 'bn':
            from .bn import BN_VERBS
            if self.verb in BN_VERBS:
                return f'{self.actor.full_name} {BN_VERBS[self.verb].format(place=place)}'.rstrip()
        text = f'{self.actor.full_name} {self.VERBS[self.verb]}'
        # "Alice started a call in Gadget Talk": the verb alone would not say where.
        return f'{text} {place}'.rstrip() if self.verb in ('group_call', 'chat_added') else text
