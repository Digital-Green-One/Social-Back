"""The Verified seller mark: a seller sends the shop's name and a photo that shows it is theirs, staff look and decide. The mark says only that staff
checked who runs the shop; it promises nothing about a sale. The photo is deleted as soon as there is a decision."""
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.core.mail import mail_enabled
from apps.core.uploads import sanitize_image, validate_image_file

from .models import SellerCheck, User


class SellerCheckInput(serializers.Serializer):
    shop_name = serializers.CharField(max_length=100)
    photo = serializers.ImageField(validators=[validate_image_file])

    def validate_photo(self, f):
        return sanitize_image(f)


def _drop(photo):
    if photo:
        photo.storage.delete(photo.name)


def submit(user, shop_name, photo):
    if mail_enabled() and not user.email_verified:
        raise PermissionDenied('Verify your email address first. Check your inbox for the link, or resend it from the banner.')
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)                 # two quick taps must not make two
        c = SellerCheck.objects.filter(user=user).first() or SellerCheck(user=user)
        if c.status == SellerCheck.APPROVED:
            raise serializers.ValidationError({'detail': 'Your shop is already verified.'})
        old = c.photo if c.pk else None
        c.shop_name, c.photo, c.status, c.reason, c.decided_by, c.sent_at = shop_name, photo, SellerCheck.PENDING, '', None, timezone.now()
        c.save()
    _drop(old)
    return c


def decide(check_id, staff, approve, reason=''):
    """Approve or decline a waiting request, or take the mark back (decline an approved one)."""
    from apps.moderation.models import log_action
    from apps.notifications.services import notify, system_user
    with transaction.atomic():
        c = SellerCheck.objects.select_for_update().get(pk=check_id)
        if c.user_id == staff.pk:
            raise PermissionDenied('Somebody else on the team has to check your own shop.')
        if c.status == SellerCheck.DECLINED or (approve and c.status == SellerCheck.APPROVED):
            raise serializers.ValidationError({'detail': 'This was already decided. Reload the list.'})
        if not approve and not reason:
            raise serializers.ValidationError({'reason': ['Tell the seller why.']})
        action = 'seller_verified' if approve else 'seller_mark_removed' if c.status == SellerCheck.APPROVED else 'seller_declined'
        photo = c.photo
        c.status, c.reason, c.decided_by, c.photo = SellerCheck.APPROVED if approve else SellerCheck.DECLINED, '' if approve else reason, staff, None
        c.save()
        User.objects.filter(pk=c.user_id).update(seller_verified_at=timezone.now() if approve else None)
        log_action(staff, action, 'user', c.user_id, c.user.username, reason or c.shop_name)
        notify(c.user, system_user(), 'seller_verified' if approve else 'seller_declined')
    _drop(photo)
    return c


def name_changed(user):
    """The mark was given to a name, so a new name has to be checked again (otherwise a verified account could be renamed to look like another shop)."""
    user.seller_verified_at = None
    SellerCheck.objects.filter(user=user, status=SellerCheck.APPROVED).update(
        status=SellerCheck.DECLINED, reason='You changed your name. Send a photo again to get the mark back.')
