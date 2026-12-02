from django.db import models


class Listing(models.Model):
    CATEGORIES = ['Electronics', 'Vehicles', 'Property', 'Fashion', 'Home & Garden', 'Sports', 'Books', 'Toys', 'Other']
    CONDITIONS = [('new', 'New'), ('like_new', 'Like new'), ('good', 'Good'), ('fair', 'Fair')]
    AVAILABLE, SOLD = 'available', 'sold'

    post = models.OneToOneField('posts.Post', on_delete=models.CASCADE, related_name='listing')
    title = models.CharField(max_length=120)
    price = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='USD')
    category = models.CharField(max_length=30, choices=[(c, c) for c in CATEGORIES])
    condition = models.CharField(max_length=10, choices=CONDITIONS, default='good')
    location = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=10, choices=[(AVAILABLE, AVAILABLE), (SOLD, SOLD)], default=AVAILABLE)

    class Meta:
        indexes = [models.Index(fields=['status', 'category'])]
