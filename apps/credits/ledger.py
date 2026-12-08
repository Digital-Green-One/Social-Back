"""The credit ledger: the only code that changes a balance. Every change is one append-only entry plus the new cached balance, written
together under a row lock, and idempotent on `ref`."""
from django.db import transaction
from django.db.models import F, Sum
from django.db.models.functions import Coalesce
from rest_framework.exceptions import ValidationError

from .models import CreditAccount, CreditEntry


class InsufficientCredits(ValidationError):
    def __init__(self, shortfall: int):
        super().__init__({'detail': f'You need {shortfall} more credit for this.', 'shortfall': shortfall})
        self.shortfall = shortfall


def balance(user) -> int:
    return CreditAccount.objects.filter(user=user).values_list('balance', flat=True).first() or 0


def post(user, amount: int, kind: str, ref: str, *, by=None, note: str = '', floor: bool = True):
    """Add `amount` (signed) to the user's balance. Returns (entry, created); a repeated `ref` returns the first entry and changes nothing.
    With `floor` the balance may not go below zero (spending); reversals and staff adjustments pass floor=False."""
    if amount == 0:
        raise ValueError('a ledger entry must move something')
    with transaction.atomic():
        CreditAccount.objects.get_or_create(user=user)
        acct = CreditAccount.objects.select_for_update().get(user=user)
        existing = CreditEntry.objects.filter(ref=ref).first()
        if existing is not None:
            return existing, False
        new = acct.balance + amount
        if floor and new < 0:
            raise InsufficientCredits(-new)
        entry = CreditEntry.objects.create(user=user, amount=amount, kind=kind, ref=ref, balance_after=new, note=note[:200], created_by=by)
        acct.balance = new
        acct.save(update_fields=['balance', 'updated_at'])
        return entry, True


def mismatches():
    """Accounts whose cached balance is not the sum of their entries. Empty when the books agree (they always should)."""
    return list(CreditAccount.objects.annotate(total=Coalesce(Sum('user__credit_entries__amount'), 0)).exclude(balance=F('total'))
                .values('user_id', 'balance', 'total'))
