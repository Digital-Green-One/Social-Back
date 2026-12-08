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

    def start(self, intent) -> StartResult:
        raise NotImplementedError

    def verify(self, intent) -> VerifyResult:
        """Ask the provider itself (server to server) what happened. Never read the answer from the browser's return trip."""
        raise NotImplementedError
