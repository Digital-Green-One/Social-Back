from django.conf import settings
from django.db import models
from django.db.models import Q


class Listing(models.Model):
    CATEGORIES = ['Electronics', 'Vehicles', 'Property', 'Fashion', 'Home & Garden', 'Sports', 'Books', 'Toys', 'Other']
    CONDITIONS = [('new', 'New'), ('like_new', 'Like new'), ('good', 'Good'), ('fair', 'Fair')]
    CURRENCIES = ['USD', 'EUR', 'GBP', 'BDT']       # what a seller can price in; a listing keeps one currency once it has offers or payments
    AVAILABLE, SOLD = 'available', 'sold'

    post = models.OneToOneField('posts.Post', on_delete=models.CASCADE, related_name='listing')
    title = models.CharField(max_length=120)
    price = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='USD')
    category = models.CharField(max_length=30, choices=[(c, c) for c in CATEGORIES])
    condition = models.CharField(max_length=10, choices=CONDITIONS, default='good')
    location = models.CharField(max_length=100, blank=True)
    city = models.CharField(max_length=30, blank=True)             # one of core.places.CITIES
    status = models.CharField(max_length=10, choices=[(AVAILABLE, AVAILABLE), (SOLD, SOLD)], default=AVAILABLE)
    # Who bought it, chosen by the seller when marking it sold (None: sold elsewhere or not said). A confirmed buyer can leave a
    # "verified purchase" review without having to chat first (see reviews/services.py).
    sold_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='purchases')
    view_count = models.PositiveIntegerField(default=0)     # opens of the listing page by people other than the seller (approximate)

    class Meta:
        indexes = [models.Index(fields=['status', 'category']), models.Index(fields=['city', 'status'])]


class Offer(models.Model):
    """A buyer's price proposal on a listing. One *pending* offer per buyer and listing: offering again changes it.
    pending -> accepted | declined (by the seller) | withdrawn (by the buyer); pending -> closed when the listing is sold."""
    PENDING, ACCEPTED, DECLINED, WITHDRAWN, CLOSED = 'pending', 'accepted', 'declined', 'withdrawn', 'closed'
    STATUSES = [PENDING, ACCEPTED, DECLINED, WITHDRAWN, CLOSED]

    listing = models.ForeignKey(Listing, on_delete=models.CASCADE, related_name='offers')
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='offers_made')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    message = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=10, choices=[(x, x) for x in STATUSES], default=PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-id']
        constraints = [
            models.UniqueConstraint(fields=['listing', 'buyer'], condition=Q(status='pending'), name='uniq_pending_offer'),
            models.CheckConstraint(condition=Q(amount__gt=0), name='offer_amount_positive'),
        ]
        indexes = [models.Index(fields=['listing', '-id']), models.Index(fields=['buyer', '-id'])]
