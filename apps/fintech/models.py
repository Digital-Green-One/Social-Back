import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


def new_ref(prefix: str = 'fi') -> str:
    return f'{prefix}_' + uuid.uuid4().hex[:24]


def new_order_ref() -> str:
    return new_ref('fo')


class Account(models.Model):
    """A place money is counted. Hubbly's ledger is a *mirror*: real money is held by providers (bKash, a gateway, a licensed partner),
    never by Hubbly. A WALLET is what Hubbly owes a user on a provider's behalf (never negative); a CLEARING account is the matching
    counter-side, one per provider, and goes negative by exactly what that provider is holding for us. Every journal sums to zero, so
    all balances together always sum to zero."""
    WALLET, CLEARING, FEES, HOLD = 'wallet', 'clearing', 'fees', 'hold'
    KINDS = [WALLET, CLEARING, FEES, HOLD]       # HOLD: what one open order has set aside (never negative)

    code = models.CharField(max_length=80, unique=True)         # user:12:wallet:BDT, provider:fake:clearing:BDT, order:fo_x:hold:BDT
    kind = models.CharField(max_length=10, choices=[(k, k) for k in KINDS])
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name='fintech_accounts')
    currency = models.CharField(max_length=3, default='BDT')
    balance = models.DecimalField(max_digits=14, decimal_places=2, default=0)       # cached sum of this account's entries
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'kind', 'currency'], condition=Q(kind='wallet'), name='one_wallet_per_user_currency'),
            models.CheckConstraint(condition=~Q(kind__in=['wallet', 'hold']) | Q(balance__gte=0), name='wallet_never_negative'),
        ]


class Journal(models.Model):
    """One business event: its entries add up to zero. `ref` is unique, so replaying the event (a webhook delivered twice) posts once."""
    ref = models.CharField(max_length=80, unique=True)
    kind = models.CharField(max_length=20)                       # deposit, adjust, ...
    memo = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)


class Entry(models.Model):
    """Append-only: never edited or deleted."""
    journal = models.ForeignKey(Journal, on_delete=models.PROTECT, related_name='entries')
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='entries')
    amount = models.DecimalField(max_digits=14, decimal_places=2)    # signed
    balance_after = models.DecimalField(max_digits=14, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
        constraints = [models.CheckConstraint(condition=~Q(amount=0), name='fintech_entry_not_zero')]
        indexes = [models.Index(fields=['account', '-id'])]


class Intent(models.Model):
    """Money coming in through a provider (a deposit). created -> pending (sent to the provider) -> succeeded | failed | cancelled.
    Success is decided only by the provider's own server-side answer (`verify`), never by the browser coming back."""
    CREATED, PENDING, SUCCEEDED, FAILED, CANCELLED = 'created', 'pending', 'succeeded', 'failed', 'cancelled'
    STATUSES = [CREATED, PENDING, SUCCEEDED, FAILED, CANCELLED]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='fintech_intents')
    provider = models.CharField(max_length=20)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default='BDT')
    status = models.CharField(max_length=10, choices=[(s, s) for s in STATUSES], default=CREATED)
    ref = models.CharField(max_length=40, unique=True, default=new_ref)
    provider_ref = models.CharField(max_length=80, blank=True)
    redirect_url = models.CharField(max_length=500, blank=True)      # where the provider's hosted checkout is
    failure = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-id']
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name='fintech_intent_amount_positive')]


class FakeCharge(models.Model):
    """The practice provider's own memory of a payment (stands in for the real provider's records). Only used in practice mode."""
    provider_ref = models.CharField(max_length=80, unique=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default='BDT')
    state = models.CharField(max_length=10, default='open')          # open | paid | failed


class FintechProfile(models.Model):
    """Per-person wallet settings. `practice` = "I take part in practice (play-money) purchases". Practice money never reaches real
    listings or reviews, and only people who both switched it on can trade with it."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='fintech_profile')
    practice = models.BooleanField(default=False)
    bkash_number = models.CharField(max_length=11, blank=True)    # where buyers send money for a direct (real) purchase: the seller's OWN numbers
    nagad_number = models.CharField(max_length=11, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class WebhookReceipt(models.Model):
    """Provider events already processed (written after success, so an event that crashed is retried, not dropped)."""
    provider = models.CharField(max_length=20)
    event_id = models.CharField(max_length=80)
    received_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['provider', 'event_id'], name='one_receipt_per_provider_event')]


class Order(models.Model):
    """A purchase paid from the buyer's wallet, with the money set aside (a HOLD account) until the buyer confirms, a deadline passes, or
    staff decide a dispute.   funded -> shipped -> released;  funded|shipped -> refunded;  shipped -> disputed -> released|refunded.
    A *practice* order (play money) never touches the real listing: no sold status, no sold-to, no verified purchase."""
    FUNDED, SHIPPED, RELEASED, REFUNDED, DISPUTED = 'funded', 'shipped', 'released', 'refunded', 'disputed'
    # A DIRECT order (real money, the buyer pays the seller's own bKash/Nagad number, proved by the seller's SMS) has no escrow and posts nothing
    # to the ledger: awaiting -> paid | cancelled, and paid -> refunded when the seller records paying the buyer back (outside Hubbly).
    AWAITING, PAID, CANCELLED = 'awaiting', 'paid', 'cancelled'
    STATUSES = [FUNDED, SHIPPED, RELEASED, REFUNDED, DISPUTED, AWAITING, PAID, CANCELLED]
    LIVE = [FUNDED, SHIPPED, DISPUTED]          # wallet orders: the money is still set aside
    WALLET, DIRECT = 'wallet', 'direct'

    listing = models.ForeignKey('marketplace.Listing', null=True, on_delete=models.SET_NULL, related_name='fintech_orders')
    task = models.ForeignKey('marketplace.Task', null=True, blank=True, on_delete=models.SET_NULL, related_name='orders')   # a job instead of a listing
    title = models.CharField(max_length=120)                      # kept if the listing is later deleted
    kind = models.CharField(max_length=8, default='sale')         # sale (a listing or a task) | request (one person asked another to pay, in a chat)
    bill = models.CharField(max_length=12, blank=True, db_index=True)   # requests made by one "split a bill" share this, so the chat can show who has paid
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='fintech_orders_bought')
    seller = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='fintech_orders_sold')
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    fee = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default='BDT')
    funding = models.CharField(max_length=10, default='wallet')   # wallet (escrow) | direct (seller paid directly, verified)
    practice = models.BooleanField(default=True)
    status = models.CharField(max_length=10, choices=[(s, s) for s in STATUSES], default=FUNDED)
    ref = models.CharField(max_length=40, unique=True, default=new_order_ref)
    REQUEST = 'request'
    request_key = models.CharField(max_length=80, unique=True)    # "<buyer id>:<request id>": a double click cannot fund twice
    deadline_at = models.DateTimeField(null=True, blank=True)     # funded: seller must ship by then (else refund); shipped: auto-release
    shipped_at = models.DateTimeField(null=True, blank=True)
    released_at = models.DateTimeField(null=True, blank=True)
    # direct orders: what the buyer says they paid with (a claim, checked against the seller's own payment messages)
    claimed_trx_id = models.CharField(max_length=20, blank=True)
    claimed_phone = models.CharField(max_length=11, blank=True)
    claim_changes = models.PositiveSmallIntegerField(default=0)
    evidence = models.CharField(max_length=20, blank=True)         # PAYMENT_RECORD | HANDOVER_CODE | SELLER_CONFIRMED
    courier = models.CharField(max_length=40, blank=True)          # direct sales: how it was sent (the seller's word)
    tracking_id = models.CharField(max_length=40, blank=True)
    received_at = models.DateTimeField(null=True, blank=True)       # direct sales: when the buyer said it arrived
    code_tries = models.PositiveSmallIntegerField(default=0)       # wrong handover codes the seller has typed (locked at MAX_CODE_TRIES)
    paid_at = models.DateTimeField(null=True, blank=True)
    nudged_at = models.DateTimeField(null=True, blank=True)         # payment requests: when the requester last pressed "Remind"
    reminded_at = models.DateTimeField(null=True, blank=True)       # direct orders: when the buyer was nudged to finish paying (once)
    refunded_at = models.DateTimeField(null=True, blank=True)       # direct orders: when the seller said they paid the buyer back
    dispute_reason = models.CharField(max_length=500, blank=True)
    resolution_note = models.CharField(max_length=500, blank=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-id']
        constraints = [
            # Practice money must never get in the way of a real sale, so each kind has its own rule.
            models.UniqueConstraint(fields=['listing'], condition=Q(funding='wallet', practice=True, status__in=['funded', 'shipped', 'disputed']), name='one_live_practice_order_per_listing'),
            models.UniqueConstraint(fields=['listing'], condition=Q(funding='wallet', practice=False, status__in=['funded', 'shipped', 'disputed']), name='one_live_wallet_order_per_listing'),
            models.UniqueConstraint(fields=['listing', 'buyer'], condition=Q(funding='direct', status__in=['awaiting', 'paid']), name='one_live_direct_order_per_buyer'),
            models.UniqueConstraint(fields=['task'], condition=Q(funding='direct', status__in=['awaiting', 'paid']), name='one_live_direct_order_per_task'),
            models.CheckConstraint(condition=Q(amount__gt=0), name='fintech_order_amount_positive'),
        ]


class OrderReport(models.Model):
    """One party says something is wrong with a direct order. Hubbly holds no money and cannot make anyone pay or refund, so this is a record staff
    can act on: they see the order and its evidence, contact the people, and write down what they found. One open report per person per order."""
    REASONS = ['item_not_received', 'item_not_as_described', 'refund_not_received', 'payment_not_received', 'other']
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='reports')
    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')
    reason = models.CharField(max_length=24, choices=[(r, r) for r in REASONS])
    details = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved = models.BooleanField(default=False)
    resolution_note = models.CharField(max_length=500, blank=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-id']
        constraints = [models.UniqueConstraint(fields=['order', 'reporter'], condition=Q(resolved=False), name='one_open_report_per_order_reporter')]


class SmsKey(models.Model):
    """A seller's key for the SMS hook: their phone forwards each payment SMS to Hubbly with it. Only the sha256 of the key is stored (it is
    random and long, so a plain hash is enough); the key itself is shown once. One key per seller: making a new one replaces the old."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='sms_key')
    key_hash = models.CharField(max_length=64, unique=True)
    hint = models.CharField(max_length=12)                     # the first few characters, so the seller can tell which key their phone holds
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)


class PaymentRecord(models.Model):
    """A payment the seller's own phone received, read from their payment SMS: evidence that money ARRIVED, the only thing that can settle a
    direct order. (seller, provider, trx_id) is unique, so pasting the same message twice counts once. `settled_ref` is the order (or
    top-up) it paid, set once."""
    SMS, MANUAL = 'SMS', 'MANUAL'
    FORWARDED, FORWARDED_UNVERIFIED = 'FWD', 'FWDX'               # from the seller's phone through the SMS hook; FWDX = the sender is not a known provider, never settles by machine
    seller = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='fintech_records')
    provider = models.CharField(max_length=8)
    trx_id = models.CharField(max_length=20)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    sender_phone = models.CharField(max_length=11, blank=True)
    received_at = models.DateTimeField()
    time_inferred = models.BooleanField(default=False)            # the message had no readable time
    raw_text = models.TextField(blank=True)
    parser = models.CharField(max_length=40, blank=True)
    parser_version = models.CharField(max_length=10, blank=True)
    source = models.CharField(max_length=6, default=SMS)
    settled_ref = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-received_at', '-id']
        constraints = [
            models.UniqueConstraint(fields=['seller', 'provider', 'trx_id'], name='one_record_per_seller_provider_trx'),
            models.CheckConstraint(condition=Q(amount__gt=0), name='fintech_record_amount_positive'),
        ]
        indexes = [models.Index(fields=['seller', 'trx_id'])]
