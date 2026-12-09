"""The seller's key for the SMS hook. Random and long, shown once, stored only as a sha256; the seller always comes from the key, never from
what a request says. One key per seller; making a new one replaces the old, and revoking deletes it."""
import hashlib
import secrets
from datetime import timedelta

from django.utils import timezone

from apps.fintech.models import SmsKey

from . import engine

PREFIX = 'hbk_'
TOUCH_EVERY = timedelta(minutes=1)          # last_used_at is only rewritten this often, so a busy phone does not write on every message


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def create(user) -> str:
    """Make (or replace) this seller's key and return it. This is the only time it is ever visible."""
    key = PREFIX + secrets.token_urlsafe(32)
    SmsKey.objects.update_or_create(user=user, defaults={'key_hash': _hash(key), 'hint': key[:len(PREFIX) + 4], 'last_used_at': None,
                                                         'created_at': timezone.now()})
    return key


def revoke(user) -> None:
    SmsKey.objects.filter(user=user).delete()


def authenticate(key: str):
    """The SmsKey for this key, or None (unknown, revoked, or its owner is no longer active)."""
    if not key or not key.startswith(PREFIX) or len(key) > 100:
        return None
    k = SmsKey.objects.select_related('user').filter(key_hash=_hash(key)).first()
    # A key belongs to an active person, or to the platform itself (its system account cannot log in, but staff issue it a key).
    if k is None or not (k.user.is_active or engine.forward_handler(k.user) is not None):
        return None
    now = timezone.now()
    if k.last_used_at is None or now - k.last_used_at > TOUCH_EVERY:
        SmsKey.objects.filter(pk=k.pk).update(last_used_at=now)
    return k
