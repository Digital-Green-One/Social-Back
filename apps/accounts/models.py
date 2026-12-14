from django.contrib.auth.models import AbstractUser
from django.db import models
from django.db.models.functions import Lower

from apps.core.uploads import UploadTo


class User(AbstractUser):
    email = models.EmailField()
    avatar = models.ImageField(upload_to=UploadTo('avatars'), null=True, blank=True)
    cover = models.ImageField(upload_to=UploadTo('covers'), null=True, blank=True)
    bio = models.CharField(max_length=300, blank=True)
    location = models.CharField(max_length=100, blank=True)
    EN, BN = 'en', 'bn'
    language = models.CharField(max_length=2, choices=[(EN, 'English'), (BN, 'বাংলা')], default=EN)   # the language of the app and of notifications
    available_now = models.BooleanField(default=False)               # "I can take a task today": the people told about new tasks in their city
    city = models.CharField(max_length=30, blank=True)             # one of core.places.CITIES: what "near me" uses
    skills = models.CharField(max_length=200, blank=True)          # what they can do, up to 5 tags (apps/core/skills): told about remote jobs that need them
    shop_hours = models.CharField(max_length=100, blank=True)      # shop page: "Sat-Thu 10am-8pm"
    shop_areas = models.CharField(max_length=150, blank=True)      # shop page: where they deliver or work, in their own words
    workplace = models.CharField(max_length=100, blank=True)
    education = models.CharField(max_length=100, blank=True)
    website = models.URLField(blank=True)
    birthday = models.DateField(null=True, blank=True)
    # Email: confirmed by following a link we send (only possible when the server has email credentials). Accounts that existed
    # before this was added count as verified (the migration marks them).
    email_verified = models.BooleanField(default=False)
    # Digest emails about unread notifications and messages; `last_digest_at` spaces them out (see send_notification_emails).
    email_notifications = models.BooleanField(default=True)
    last_digest_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            # Case-insensitive uniqueness (Alice@x.com == alice@x.com; Bob == bob).
            models.UniqueConstraint(Lower('email'), name='uniq_user_email_ci'),
            models.UniqueConstraint(Lower('username'), name='uniq_user_username_ci'),
        ]

    @property
    def full_name(self):
        return f'{self.first_name} {self.last_name}'.strip() or self.username

    def save(self, *args, **kwargs):
        self.email = (self.email or '').strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.username
