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
    quantity = models.PositiveIntegerField(default=1)       # how many are left; 0 exactly when the listing is sold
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


class Task(models.Model):
    """A short job someone near you needs done ("carry a sofa up two floors", "fix my router"), paid in BDT. The poster is the one who pays (the
    buyer of the resulting order); helpers send a Bid; accepting one makes a direct Order (apps/fintech) closed with the poster's handover code.
    open -> assigned (a bid was accepted) -> done (the order was settled);  open|assigned -> cancelled."""
    OPEN, ASSIGNED, DONE, CANCELLED = 'open', 'assigned', 'done', 'cancelled'
    STATUSES = [OPEN, ASSIGNED, DONE, CANCELLED]
    MAX_OPEN_PER_POSTER = 10

    poster = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='tasks_posted')
    title = models.CharField(max_length=120)
    details = models.CharField(max_length=2000, blank=True)
    budget = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='BDT')
    city = models.CharField(max_length=30, blank=True)              # one of core.places.CITIES: who is told, and what "near me" shows; blank only when remote
    area = models.CharField(max_length=100, blank=True)
    hours = models.PositiveSmallIntegerField(null=True, blank=True)  # roughly how long, 1-8
    remote = models.BooleanField(default=False)                     # an expert job done online, from anywhere: no city needed
    days = models.PositiveSmallIntegerField(null=True, blank=True)   # a longer job: roughly how many days, 1-90
    skills = models.CharField(max_length=200, blank=True)           # up to 5 short tags, comma separated, lower case ("logo design,figma")
    status = models.CharField(max_length=10, choices=[(s, s) for s in STATUSES], default=OPEN)
    helper = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='tasks_taken')
    boosted_until = models.DateTimeField(null=True, blank=True)    # credit was spent to show it in the Boosted strip until then (apps/credits)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-id']
        indexes = [models.Index(fields=['status', 'city'])]


class Bid(models.Model):
    """A helper's offer to do a task for an amount (may differ from the budget). One per helper and task: bidding again changes it.
    pending -> accepted | declined (by the poster) | withdrawn (by the helper) | closed (the task went to someone else or was cancelled)."""
    PENDING, ACCEPTED, DECLINED, WITHDRAWN, CLOSED = 'pending', 'accepted', 'declined', 'withdrawn', 'closed'
    STATUSES = [PENDING, ACCEPTED, DECLINED, WITHDRAWN, CLOSED]

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name='bids')
    helper = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='task_bids')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    message = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=10, choices=[(s, s) for s in STATUSES], default=PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['amount', 'id']
        constraints = [models.UniqueConstraint(fields=['task', 'helper'], name='one_bid_per_helper_and_task'),
                       models.CheckConstraint(condition=Q(amount__gt=0), name='bid_amount_positive')]


class SavedSearch(models.Model):
    """"Tell me when something like this appears": a listing or task that is posted later and matches is announced to the owner (one
    notification per item, however many of their searches match). Empty fields match anything; at least one must be set."""
    LISTING, TASK = 'listing', 'task'
    MAX_PER_USER = 10

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='saved_searches')
    kind = models.CharField(max_length=10, choices=[(LISTING, LISTING), (TASK, TASK)])
    q = models.CharField(max_length=100, blank=True)               # every word (up to four) must appear in the title or text
    category = models.CharField(max_length=30, blank=True)         # listings only
    city = models.CharField(max_length=30, blank=True)
    min_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)    # a listing's price, or a task's budget
    max_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
        indexes = [models.Index(fields=['kind', 'city'])]


class Job(models.Model):
    """A job someone is hiring for ("Shop assistant, 12,000 a month"): an advert, nothing more. People answer it in a chat with the poster and
    Hubbly takes no part in the hiring. It shows for OPEN_DAYS after it was posted; taking it down deletes it."""
    KINDS = [('full_time', 'Full time'), ('part_time', 'Part time')]
    MAX_OPEN_PER_POSTER = 10
    OPEN_DAYS = 30

    poster = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='jobs_posted')
    title = models.CharField(max_length=120)
    details = models.CharField(max_length=2000)
    pay = models.CharField(max_length=60)                           # in the poster's words: "12,000 a month", "500 a day and lunch"
    kind = models.CharField(max_length=10, choices=KINDS)
    city = models.CharField(max_length=30)                          # one of core.places.CITIES
    area = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
        indexes = [models.Index(fields=['city', '-id'])]
