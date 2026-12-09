import hashlib
import hmac
import json
from decimal import Decimal

from django.conf import settings

from apps.fintech.models import FakeCharge

from .base import Provider, ProviderError, RefundResult, StartResult, VerifyResult


class FakeProvider(Provider):
    """Practice money. It keeps its own record of each payment, like a real provider does, and `simulate` plays the part of the person
    paying (or failing to) at the provider's checkout page."""
    name = 'fake'
    label = 'Practice payment'
    practice_only = True

    def start(self, intent) -> StartResult:
        ref = 'fk_' + intent.ref
        FakeCharge.objects.get_or_create(provider_ref=ref, defaults={'amount': intent.amount, 'currency': intent.currency})
        return StartResult(provider_ref=ref, redirect_url='')

    def verify(self, intent) -> VerifyResult:
        c = FakeCharge.objects.filter(provider_ref=intent.provider_ref).first()
        if c is None:
            raise ProviderError('The practice provider has no record of this payment.', 'NOT_FOUND')
        paid = c.state in ('paid', 'refunded', 'refund_cancelled')
        return VerifyResult(state='paid' if paid else {'failed': 'failed'}.get(c.state, 'open'), amount=Decimal(c.amount), currency=c.currency,
                            bank_ref='fb_' + c.provider_ref if paid else '')

    def refund(self, payment, amount, refund_id, remark):
        c = FakeCharge.objects.filter(provider_ref=payment.provider_ref, state='paid').first()
        if c is None or Decimal(amount) != Decimal(c.amount):
            return RefundResult('failed')
        c.state = 'refunded'
        c.save(update_fields=['state'])
        return RefundResult('processing', 'fr_' + payment.provider_ref)

    def refund_status(self, refund_ref):
        c = FakeCharge.objects.filter(provider_ref=refund_ref[3:]).first()      # fr_<provider_ref>
        return {'refunded': 'refunded', 'refund_cancelled': 'cancelled'}.get(c.state if c else '', 'processing')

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
