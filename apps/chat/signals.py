from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver

from apps.accounts.models import User

from .models import Message


@receiver(pre_delete, sender=User)
def leave_group_chats_before_the_account_goes(sender, instance, **kwargs):
    """Deleting an account would otherwise just drop its seats in group chats: a chat could be left with no admin, or with
    nobody in it. Leave them properly first (hands the chat to the longest-standing member, deletes an emptied chat)."""
    from .services import leave_group_chats_of
    leave_group_chats_of(instance)


@receiver(post_delete, sender=Message)
def delete_message_photo(sender, instance, **kwargs):
    if instance.image:
        instance.image.delete(save=False)
