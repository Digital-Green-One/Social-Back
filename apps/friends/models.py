from django.conf import settings
from django.db import models
from django.db.models import F, Q


class Friendship(models.Model):
    """One canonical row per pair: user1_id < user2_id."""
    user1 = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    user2 = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user1', 'user2'], name='uniq_friendship_pair'),
            models.CheckConstraint(condition=Q(user1__lt=F('user2')), name='friendship_ordered_pair'),
        ]

    @staticmethod
    def ordered(a_id, b_id):
        return (a_id, b_id) if a_id < b_id else (b_id, a_id)


class FriendRequest(models.Model):
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='sent_friend_requests')
    receiver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='received_friend_requests')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['sender', 'receiver'], name='uniq_friend_request'),
            models.CheckConstraint(condition=~Q(sender=F('receiver')), name='friend_request_not_self'),
        ]
        ordering = ['-id']


class Block(models.Model):
    blocker = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='blocks_made')
    blocked = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='blocks_received')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['blocker', 'blocked'], name='uniq_block'),
            models.CheckConstraint(condition=~Q(blocker=F('blocked')), name='block_not_self'),
        ]
        ordering = ['-id']


class Follow(models.Model):
    """A one-way edge: `follower` sees `followee`'s public posts in their feed. Unlike a friendship it needs no consent and
    gives the follower no extra access (friends-only posts stay friends-only). Marketing for sellers and creators: people can
    follow them without being their friends."""
    follower = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='following_edges')
    followee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='follower_edges')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['follower', 'followee'], name='uniq_follow'),     # also indexes "who do I follow"
            models.CheckConstraint(condition=~Q(follower=F('followee')), name='follow_not_self'),
        ]
        indexes = [models.Index(fields=['followee', '-id'])]                                  # "who follows X", newest first, and its count
        ordering = ['-id']
