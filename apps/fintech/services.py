"""Hubbly's fintech layer: orchestration, not custody (ADR 0020). Real money is held and moved by providers; Hubbly records it in a ledger
that mirrors what they report, and decides what it means for the person (a balance, a purchase, a boost)."""
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied

from . import ledger, providers
from .models import Intent
from .providers import ProviderError


class ProviderDown(APIException):
    status_code = 503
    default_code = 'provider_unavailable'
    default_detail = 'The payment provider is not available right now. Try again in a moment.'


def enabled() -> bool:
    return bool(settings.FINTECH_ENABLED)


def require_enabled():
    if not enabled():
        raise serializers.ValidationError({'detail': 'Wallet is not set up on this server yet.'})


def start_topup(user, amount, provider_name: str = 'fake') -> Intent:
    require_enabled()
    amount = ledger.q(amount)
    lo, hi, cap = Decimal(settings.FINTECH_TOPUP_MIN), Decimal(settings.FINTECH_TOPUP_MAX), Decimal(settings.FINTECH_MAX_BALANCE)
    if not lo <= amount <= hi:
        raise serializers.ValidationError({'amount': [f'Add between {lo} and {hi}.']})
    if ledger.balance(user) + amount > cap:
        raise serializers.ValidationError({'amount': [f'Your balance cannot go above {cap}.']})
    provider = providers.get(provider_name)
    if not providers.live() and not provider.practice_only:
        # Practice money must never be funded by a real payment (a gateway sandbox is a real session): only the practice provider fills a practice wallet.
        raise serializers.ValidationError({'provider': ['Only the practice provider can fund a practice wallet.']})
    if providers.live() and not provider.custody:
        # A gateway pays Hubbly's own merchant account. Crediting a user wallet from it would be Hubbly holding customer money, whatever the
        # ledger calls it. Real-money wallets exist only behind a provider that holds each person's funds under its own licence.
        raise serializers.ValidationError({'provider': ['This provider cannot fund a wallet: it does not hold your money for you.']})
    with transaction.atomic():
        intent = Intent.objects.create(user=user, provider=provider.name, amount=amount)
        try:
            started = provider.start(intent)
        except ProviderError as e:
            raise ProviderDown(e.message)
        intent.provider_ref, intent.redirect_url, intent.status = started.provider_ref, started.redirect_url, Intent.PENDING
        intent.save(update_fields=['provider_ref', 'redirect_url', 'status', 'updated_at'])
    return intent


def settle(intent: Intent) -> Intent:
    """Ask the provider what happened and act on it. Safe to call any number of times (the webhook, a page refresh, a retry): the journal
    ref makes the credit happen once. A paid answer for a different amount or currency credits nothing."""
    if intent.status not in (Intent.PENDING, Intent.CREATED):
        return intent
    try:
        result = providers.get(intent.provider).verify(intent)
    except ProviderError as e:
        raise ProviderDown(e.message)
    if result.state == 'open':
        return intent
    with transaction.atomic():
        i = Intent.objects.select_for_update().select_related('user').get(pk=intent.pk)
        if i.status not in (Intent.PENDING, Intent.CREATED):
            return i
        if result.state == 'failed':
            i.status, i.failure, i.completed_at = Intent.FAILED, 'The payment did not go through.', timezone.now()
        elif result.amount != i.amount or result.currency != i.currency:
            i.status, i.failure, i.completed_at = Intent.FAILED, 'The provider reported a different amount; nothing was added.', timezone.now()
        else:
            ledger.post(f'deposit:{i.ref}', 'deposit', [(ledger.wallet(i.user, i.currency), i.amount), (ledger.clearing(i.provider, i.currency), -i.amount)],
                        memo=f'Added through {i.provider}')
            i.status, i.completed_at = Intent.SUCCEEDED, timezone.now()
        i.save(update_fields=['status', 'failure', 'completed_at', 'updated_at'])
    return i


def cancel(intent: Intent, user) -> Intent:
    if intent.user_id != user.pk:
        raise PermissionDenied()
    with transaction.atomic():
        i = Intent.objects.select_for_update().get(pk=intent.pk)
        if i.status in (Intent.PENDING, Intent.CREATED):
            i.status, i.completed_at = Intent.CANCELLED, timezone.now()
            i.save(update_fields=['status', 'completed_at', 'updated_at'])
        return i
