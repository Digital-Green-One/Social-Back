from django.conf import settings
from django.db import models
from django.db.models import F, Q


class Review(models.Model):
    """A buyer's rating of a seller. One per (reviewer, seller): a later review edits the earlier one, so a
    seller's score cannot be inflated by the same account reviewing repeatedly."""
    reviewer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reviews_written')
    seller = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reviews_received')
    rating = models.PositiveSmallIntegerField()
    comment = models.TextField(max_length=1000, blank=True)
    # Optional: which listing the deal was about. SET_NULL keeps the review if the listing is deleted.
    listing = models.ForeignKey('posts.Post', null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-id']
        constraints = [
            models.UniqueConstraint(fields=['reviewer', 'seller'], name='uniq_review_per_pair'),
            models.CheckConstraint(condition=Q(rating__gte=1) & Q(rating__lte=5), name='review_rating_1_to_5'),
            models.CheckConstraint(condition=~Q(reviewer=F('seller')), name='review_not_self'),
        ]
        indexes = [models.Index(fields=['seller', '-id'])]
