from django.conf import settings
from django.db import models

from apps.core.uploads import UploadTo


class Group(models.Model):
    PUBLIC, PRIVATE = 'public', 'private'
    name = models.CharField(max_length=100)
    description = models.CharField(max_length=1000, blank=True)
    privacy = models.CharField(max_length=10, choices=[(PUBLIC, 'Public'), (PRIVATE, 'Private')], default=PUBLIC)
    cover = models.ImageField(upload_to=UploadTo('group_covers'), null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='created_groups')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class Membership(models.Model):
    ADMIN, MODERATOR, MEMBER = 'admin', 'moderator', 'member'
    APPROVED, PENDING = 'approved', 'pending'
    group = models.ForeignKey(Group, on_delete=models.CASCADE, related_name='memberships')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='group_memberships')
    role = models.CharField(max_length=10, choices=[(ADMIN, ADMIN), (MODERATOR, MODERATOR), (MEMBER, MEMBER)], default=MEMBER)
    status = models.CharField(max_length=10, choices=[(APPROVED, APPROVED), (PENDING, PENDING)], default=APPROVED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['group', 'user'], name='uniq_group_member')]
        indexes = [models.Index(fields=['user', 'status'])]

    @property
    def is_staff(self):
        return self.status == self.APPROVED and self.role in (self.ADMIN, self.MODERATOR)
