from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import SellerCheck


@receiver(post_delete, sender=SellerCheck)
def delete_seller_photo(sender, instance, **kwargs):
    if instance.photo:
        instance.photo.delete(save=False)
