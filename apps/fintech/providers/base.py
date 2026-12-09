from dataclasses import dataclass
from decimal import Decimal


class ProviderError(Exception):
    """The provider could not be reached or refused. The message is safe to show."""

    def __init__(self, message, code='PROVIDER_ERROR'):
        super().__init__(message)
        self.message, self.code = message, code


@dataclass
class StartResult:
    provider_ref: str            # the provider's id for this payment
    redirect_url: str            # where the user pays (hosted checkout); '' if nothing to open


@dataclass
class VerifyResult:
    state: str                   # 'paid' | 'failed' | 'open'
    amount: Decimal | None = None
    currency: str = ''
    bank_ref: str = ''           # the bank-side id a refund is asked against
    risky: bool = False          # the provider flags it high risk: never credit by machine, a person looks first


@dataclass
class RefundResult:
    state: str                   # 'done' | 'processing' | 'failed'
    ref: str = ''                # the provider's id for the refund, used to ask about it later


class Provider:
    """What a payment is, to a provider: any object with `ref` (our unique id for it), `amount`, `currency`, `user`, `provider_ref` and
    `bank_ref`. A wallet `Intent` and a credits `TopUp` both qualify."""
    name = 'base'
    label = 'Pay online'
    practice_only = False        # True: never allowed when real money is switched on
    custody = False              # True: a licensed partner holds each person's funds, so a Hubbly wallet may mirror them in live mode

    @classmethod
    def configured(cls) -> bool:
        return True

    def start(self, payment) -> StartResult:
        raise NotImplementedError

    def verify(self, payment) -> VerifyResult:
        """Ask the provider itself (server to server) what happened. Never read the answer from the browser's return trip."""
        raise NotImplementedError

    def parse_webhook(self, body: bytes, headers) -> tuple:
        """Check the provider's signature over the raw body and return (event_id, provider_ref). Raise ProviderError when it is not genuine.
        The caller then asks the provider (`verify`) what really happened: the payload's own status and amount are never trusted."""
        raise ProviderError('This provider does not send webhooks.', 'NO_WEBHOOK')

    def refund(self, payment, amount, refund_id: str, remark: str) -> RefundResult:
        raise ProviderError('This provider cannot refund.', 'NO_REFUND')

    def refund_status(self, refund_ref: str) -> str:
        """'refunded' | 'processing' | 'cancelled'"""
        raise ProviderError('This provider cannot refund.', 'NO_REFUND')
