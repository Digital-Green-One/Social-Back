"""The only code that changes a balance. A journal is a set of (account, signed amount) lines that add up to zero, written with the new
balances under row locks (taken in a fixed order so two events cannot deadlock), idempotent on the journal `ref`."""
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import F, Sum
from django.db.models.functions import Coalesce
from rest_framework.exceptions import ValidationError

from .models import Account, Entry, Journal

CENT = Decimal('0.01')


def q(amount) -> Decimal:
    return Decimal(str(amount)).quantize(CENT, rounding=ROUND_HALF_UP)       # money rounds half up, not to the even cent


class InsufficientFunds(ValidationError):
    def __init__(self, shortfall):
        super().__init__({'detail': f'You need {shortfall} more for this.', 'shortfall': str(shortfall)})
        self.shortfall = shortfall


def account(code: str, kind: str, user=None, currency: str = 'BDT') -> Account:
    acct, _ = Account.objects.get_or_create(code=code, defaults={'kind': kind, 'user': user, 'currency': currency})
    return acct


def wallet(user, currency: str = 'BDT') -> Account:
    return account(f'user:{user.pk}:wallet:{currency}', Account.WALLET, user, currency)


def clearing(provider: str, currency: str = 'BDT') -> Account:
    return account(f'provider:{provider}:clearing:{currency}', Account.CLEARING, None, currency)


def hold(order_ref: str, currency: str = 'BDT') -> Account:
    return account(f'order:{order_ref}:hold:{currency}', Account.HOLD, None, currency)


def fees(currency: str = 'BDT') -> Account:
    return account(f'platform:fees:{currency}', Account.FEES, None, currency)


def balance(user, currency: str = 'BDT') -> Decimal:
    return Account.objects.filter(user=user, kind=Account.WALLET, currency=currency).values_list('balance', flat=True).first() or Decimal('0')


def post(ref: str, kind: str, lines, *, memo: str = '', by=None):
    """Write one journal. `lines` is [(account, amount), ...] summing to zero. Returns (journal, created); a repeated `ref` returns the first
    journal and changes nothing. A wallet may never go below zero (the database refuses it too); money a person already spent and that
    must be clawed back is a debt on a separate account, never a negative wallet."""
    lines = [(a, q(x)) for a, x in lines if q(x) != 0]
    if not lines or sum(x for _, x in lines) != 0:
        raise ValueError('a journal must be non-empty and add up to zero')
    if len({a.currency for a, _ in lines}) != 1:
        raise ValueError('a journal cannot mix currencies')
    with transaction.atomic():
        existing = Journal.objects.filter(ref=ref).first()
        if existing is not None:
            return existing, False
        locked = {a.pk: a for a in Account.objects.select_for_update().filter(pk__in={a.pk for a, _ in lines}).order_by('pk')}
        journal = Journal.objects.create(ref=ref, kind=kind, memo=memo[:200], created_by=by)
        running = {pk: acct.balance for pk, acct in locked.items()}
        for a, amount in lines:
            running[a.pk] += amount
            acct = locked[a.pk]
            if acct.kind in (Account.WALLET, Account.HOLD) and running[a.pk] < 0:
                raise InsufficientFunds(-running[a.pk])
            Entry.objects.create(journal=journal, account=acct, amount=amount, balance_after=running[a.pk])
        for pk, acct in locked.items():
            acct.balance = running[pk]
            acct.save(update_fields=['balance'])
        return journal, True


def mismatches():
    """Problems in the books; an empty list means: every cached balance equals the sum of its entries, every journal adds up to zero, and
    all balances together add up to zero."""
    out = []
    for a in Account.objects.annotate(total=Coalesce(Sum('entries__amount'), Decimal('0'))).exclude(balance=F('total')):
        out.append({'problem': 'balance', 'account': a.code, 'balance': str(a.balance), 'entries': str(a.total)})
    for j in Journal.objects.annotate(total=Sum('entries__amount')).exclude(total=0):
        out.append({'problem': 'journal', 'journal': j.ref, 'total': str(j.total)})
    from .models import Order            # escrow: a live order's hold equals its amount, every other order's hold is empty
    holds = dict(Account.objects.filter(kind=Account.HOLD).values_list('code', 'balance'))
    for o in Order.objects.filter(funding=Order.WALLET):          # direct orders move no money through Hubbly: nothing to hold
        want = o.amount if o.status in Order.LIVE else Decimal('0')
        got = holds.get(f'order:{o.ref}:hold:{o.currency}', Decimal('0'))
        if got != want:
            out.append({'problem': 'escrow', 'order': o.ref, 'status': o.status, 'hold': str(got), 'expected': str(want)})
    grand = Account.objects.aggregate(t=Coalesce(Sum('balance'), Decimal('0')))['t']
    if grand != 0:
        out.append({'problem': 'books', 'total': str(grand)})
    return out
