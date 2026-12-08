"""Signed, self-contained links for email: verify an address, and unsubscribe from digests. Nothing is stored; the token is
the proof, signed with SECRET_KEY, so it cannot be forged or edited."""
from django.conf import settings
from django.core import signing

from .models import User

VERIFY_SALT, UNSUB_SALT = 'email-verify', 'email-unsubscribe'
VERIFY_MAX_AGE = 3 * 24 * 3600     # a verification link works for three days; "resend" makes a new one


def verify_token(user):
    # The address is inside the token, so a link for an old address stops working if it ever changes.
    return signing.dumps({'u': user.pk, 'e': user.email}, salt=VERIFY_SALT)


def user_from_verify_token(token):
    try:
        data = signing.loads(token, salt=VERIFY_SALT, max_age=VERIFY_MAX_AGE)
        return User.objects.filter(pk=data['u'], email=data['e'], is_active=True).first()
    except (signing.BadSignature, KeyError, TypeError):
        return None


def unsubscribe_token(user):
    return signing.dumps({'u': user.pk}, salt=UNSUB_SALT)          # no expiry: an old email must still be able to unsubscribe


def user_from_unsubscribe_token(token):
    try:
        return User.objects.filter(pk=signing.loads(token, salt=UNSUB_SALT)['u']).first()
    except (signing.BadSignature, KeyError, TypeError):
        return None


def verify_link(user):
    return f'{settings.FRONTEND_URL}/verify-email?token={verify_token(user)}'


def unsubscribe_link(user):
    return f'{settings.FRONTEND_URL}/unsubscribe?token={unsubscribe_token(user)}'
