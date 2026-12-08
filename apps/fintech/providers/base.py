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


class Provider:
    name = 'base'
    practice_only = False        # True: never allowed when real money is switched on
    custody = False              # True: a licensed partner holds each person's funds, so a Hubbly wallet may mirror them in live mode

    def start(self, intent) -> StartResult:
        raise NotImplementedError

    def verify(self, intent) -> VerifyResult:
        """Ask the provider itself (server to server) what happened. Never read the answer from the browser's return trip."""
        raise NotImplementedError

    def parse_webhook(self, body: bytes, headers) -> tuple:
        """Check the provider's signature over the raw body and return (event_id, provider_ref). Raise ProviderError when it is not genuine.
        The caller then asks the provider (`verify`) what really happened: the payload's own status and amount are never trusted."""
        raise ProviderError('This provider does not send webhooks.', 'NO_WEBHOOK')
