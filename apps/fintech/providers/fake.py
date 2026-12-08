import hashlib
import hmac
import json
from decimal import Decimal

from django.conf import settings

from apps.fintech.models import FakeCharge

from .base import Provider, ProviderError, StartResult, VerifyResult


class FakeProvider(Provider):
    """Practice money. It keeps its own record of each payment, like a real provider does, and `simulate` plays the part of the person
    paying (or failing to) at the provider's checkout page."""
    name = 'fake'
    practice_only = True

    def start(self, intent) -> StartResult:
        ref = 'fk_' + intent.ref
        FakeCharge.objects.get_or_create(provider_ref=ref, defaults={'amount': intent.amount, 'currency': intent.currency})
        return StartResult(provider_ref=ref, redirect_url='')

    def verify(self, intent) -> VerifyResult:
        c = FakeCharge.objects.filter(provider_ref=intent.provider_ref).first()
        if c is None:
            raise ProviderError('The practice provider has no record of this payment.', 'NOT_FOUND')
        return VerifyResult(state={'paid': 'paid', 'failed': 'failed'}.get(c.state, 'open'), amount=Decimal(c.amount), currency=c.currency)

    def simulate(self, intent, outcome: str, amount=None):
        c = FakeCharge.objects.get(provider_ref=intent.provider_ref)
        if c.state == 'open':
            c.state = 'paid' if outcome == 'success' else 'failed'
            if amount is not None:
                c.amount = amount                    # lets tests play a provider that reports a different amount
            c.save(update_fields=['state', 'amount'])

    def parse_webhook(self, body, headers):
        secret = settings.FINTECH_WEBHOOK_SECRET
        got = headers.get('X-Fake-Signature', '')
        if not secret or not got or not hmac.compare_digest(hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(), got):
            raise ProviderError('Bad signature.', 'BAD_SIGNATURE')
        try:
            data = json.loads(body)
            return str(data['id']), str(data['provider_ref'])
        except (ValueError, KeyError, TypeError):
            raise ProviderError('Malformed event.', 'BAD_EVENT')
