import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


def new_ref(prefix: str = 'fi') -> str:
    return f'{prefix}_' + uuid.uuid4().hex[:24]


def new_order_ref() -> str:
    return new_ref('fo')


class FakeCharge(models.Model):
    """The practice provider's own memory of a payment (stands in for the real provider's records). Only used in practice mode."""
    provider_ref = models.CharField(max_length=80, unique=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default='BDT')
    state = models.CharField(max_length=10, default='open')          # open | paid | failed


class FintechProfile(models.Model):
    """A seller's own payment numbers: where buyers send money for a direct purchase."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='fintech_profile')
    bkash_number = models.CharField(max_length=11, blank=True)    # the seller's OWN numbers
    nagad_number = models.CharField(max_length=11, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class Order(models.Model):
    """What one person owes another, paid straight to the seller's own bKash/Nagad number or in cash, and proved by the seller's payment message,
    the buyer's handover code, or the seller's word. Hubbly holds nothing and posts nothing to any ledger.
    awaiting -> paid | cancelled, and paid -> refunded when the seller records paying the buyer back (outside Hubbly).
    `kind`: a sale (a listing or a task) or a request (one person asked another to pay, in a chat)."""
    REFUNDED = 'refunded'
    AWAITING, PAID, CANCELLED = 'awaiting', 'paid', 'cancelled'
    STATUSES = [REFUNDED, AWAITING, PAID, CANCELLED]
    DIRECT = 'direct'

    listing = models.ForeignKey('marketplace.Listing', null=True, on_delete=models.SET_NULL, related_name='fintech_orders')
    task = models.ForeignKey('marketplace.Task', null=True, blank=True, on_delete=models.SET_NULL, related_name='orders')   # a job instead of a listing
    title = models.CharField(max_length=120)                      # kept if the listing is later deleted
    kind = models.CharField(max_length=8, default='sale')         # sale (a listing or a task) | request (one person asked another to pay, in a chat)
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='fintech_orders_bought')
    seller = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='fintech_orders_sold')
    quantity = models.PositiveIntegerField(default=1)               # how many of the listing; `amount` is for all of them
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default='BDT')
    funding = models.CharField(max_length=10, default='direct')
    practice = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=[(s, s) for s in STATUSES], default=AWAITING)
    ref = models.CharField(max_length=40, unique=True, default=new_order_ref)
    REQUEST = 'request'
    request_key = models.CharField(max_length=80, unique=True)    # "<buyer id>:<request id>": a double click cannot fund twice
    shipped_at = models.DateTimeField(null=True, blank=True)
    # direct orders: what the buyer says they paid with (a claim, checked against the seller's own payment messages)
    claimed_trx_id = models.CharField(max_length=20, blank=True)
    claimed_phone = models.CharField(max_length=11, blank=True)
    claim_changes = models.PositiveSmallIntegerField(default=0)
    evidence = models.CharField(max_length=20, blank=True)         # PAYMENT_RECORD | HANDOVER_CODE | SELLER_CONFIRMED
    # listing sales: where the buyer wants it sent (blank: they meet). Personal: only the order's buyer and seller ever see it
    delivery_name = models.CharField(max_length=80, blank=True)
    delivery_phone = models.CharField(max_length=11, blank=True)
    delivery_address = models.CharField(max_length=300, blank=True)
    courier = models.CharField(max_length=40, blank=True)          # direct sales: how it was sent (the seller's word)
    tracking_id = models.CharField(max_length=40, blank=True)
    took_stock = models.BooleanField(default=False)                 # this sale took its `quantity` off the listing's: a refund puts it back
    received_at = models.DateTimeField(null=True, blank=True)       # direct sales: when the buyer said it arrived
    code_tries = models.PositiveSmallIntegerField(default=0)       # wrong handover codes the seller has typed (locked at MAX_CODE_TRIES)
    paid_at = models.DateTimeField(null=True, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True)       # direct orders: when the buyer was nudged to finish paying (once)
    refunded_at = models.DateTimeField(null=True, blank=True)       # direct orders: when the seller said they paid the buyer back
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-id']
        constraints = [
            models.UniqueConstraint(fields=['listing', 'buyer'], condition=Q(funding='direct', status='awaiting'), name='one_open_direct_order_per_buyer'),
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
