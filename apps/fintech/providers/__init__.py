"""Providers: the real parties that hold and move money (bKash, Nagad, a payment gateway, a licensed partner). Hubbly only asks them to
start a payment and asks them again, server to server, whether it happened. Each provider is a small class with the same methods."""
from django.conf import settings
from rest_framework.exceptions import ValidationError

from .base import Provider, ProviderError, StartResult, VerifyResult      # noqa: F401
from .fake import FakeProvider
from .sslcommerz import SslCommerz

REGISTRY = {'fake': FakeProvider, 'sslcommerz': SslCommerz}


def live() -> bool:
    return settings.FINTECH_MODE == 'live'


def get(name: str) -> Provider:
    cls = REGISTRY.get(name)
    if cls is None:
        raise ValidationError({'provider': ['Unknown payment provider.']})
    if cls.practice_only and live():
        raise ValidationError({'provider': ['The practice provider is not available when real money is on.']})
    if not cls.configured():
        raise ValidationError({'provider': ['This payment provider is not set up on this server.']})
    return cls()


def available() -> list:
    return [n for n, c in REGISTRY.items() if not (c.practice_only and live()) and c.configured()]


def checkout() -> list:
    """Providers a person can pay through to buy Hubbly's own services (credits). The practice provider only in practice mode; a real gateway
    only when its credentials are set. Gateways pay Hubbly's merchant account, which is fine for a sale of Hubbly's own service."""
    return available()


def custody_available() -> bool:
    """Is there a real provider that holds each person's funds under its own licence? Without one, a wallet cannot hold real money."""
    return any(c.custody and not c.practice_only for c in REGISTRY.values())
