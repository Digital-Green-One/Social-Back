import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


def new_ref() -> str:
    return 'hc_' + uuid.uuid4().hex[:24]


class CreditAccount(models.Model):
    """One person's credit balance (1 credit = 1 taka). A cached total of their CreditEntry rows: the entries are the truth, and
    `manage.py check_credits` proves the two agree. It goes below zero only through a payment reversal or a staff adjustment."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='credit_account')
    balance = models.IntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)


class CreditEntry(models.Model):
    """Append-only: never edited or deleted. `ref` is unique, so replaying the same event (a webhook delivered twice, a double click)
    can only ever post once."""
    TOPUP, SPEND, REVERSAL, ADJUST = 'topup', 'spend', 'reversal', 'adjust'
    KINDS = [TOPUP, SPEND, REVERSAL, ADJUST]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='credit_entries')
    amount = models.IntegerField()                       # signed: + adds credit, - spends it
    kind = models.CharField(max_length=10, choices=[(k, k) for k in KINDS])
    ref = models.CharField(max_length=80, unique=True)
    balance_after = models.IntegerField()
    note = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')   # staff, for adjustments
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
        constraints = [models.CheckConstraint(condition=~Q(amount=0), name='credit_entry_not_zero')]
        indexes = [models.Index(fields=['user', '-id'])]


class TopUp(models.Model):
    """Someone paying for credit. Two routes (`method`): DIRECT = they pay the platform's own bKash/Nagad number and the platform's own payment SMS
    (direct-payment engine) proves it; GATEWAY = they pay at a payment gateway, which we ask server to server (ADR 0021). Only proof posts credit.
    pending -> paid | cancelled; paid -> reversed (payment taken back) or refunding -> refunded (staff refund through the gateway; terminal)."""
    PENDING, PAID, REVERSED, CANCELLED, REFUNDING, REFUNDED = 'pending', 'paid', 'reversed', 'cancelled', 'refunding', 'refunded'
    STATUSES = [PENDING, PAID, REVERSED, CANCELLED, REFUNDING, REFUNDED]
    DIRECT, VIA_GATEWAY = 'direct', 'gateway'
    RISK_REVIEW, REFUND_REVIEW = 'RISK_REVIEW', 'REFUND_REVIEW'      # `flag`: needs a person (a paid-but-risky payment; a refund the gateway cancelled)
    RECORD, GATEWAY, SELLER = 'PAYMENT_RECORD', 'GATEWAY', 'SELLER_CONFIRMED'     # what backs it (SELLER = a staff member's word)

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='topups')
    amount = models.PositiveIntegerField()
    status = models.CharField(max_length=10, choices=[(s, s) for s in STATUSES], default=PENDING)
    ref = models.CharField(max_length=40, unique=True, default=new_ref)
    claimed_trx_id = models.CharField(max_length=20, blank=True)
    claimed_phone = models.CharField(max_length=11, blank=True)
    claim_changes = models.PositiveSmallIntegerField(default=0)
    claim_state = models.CharField(max_length=20, blank=True)
    method = models.CharField(max_length=8, default='direct')
    provider = models.CharField(max_length=20, blank=True)           # the gateway used, when method is gateway
    provider_ref = models.CharField(max_length=80, blank=True)       # its id for the payment session
    bank_ref = models.CharField(max_length=80, blank=True)           # the bank-side id a refund is asked against
    redirect_url = models.CharField(max_length=500, blank=True)      # where the gateway's hosted checkout is
    refund_ref = models.CharField(max_length=80, blank=True)
    flag = models.CharField(max_length=20, blank=True)
    evidence = models.CharField(max_length=20, blank=True)
    instructions = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-id']
        constraints = [
            models.UniqueConstraint(fields=['user'], condition=Q(status='pending'), name='one_pending_topup_per_user'),
            models.CheckConstraint(condition=Q(amount__gt=0), name='topup_amount_positive'),
        ]


    @property
    def currency(self) -> str:         # a payment, to a provider (see fintech.providers.base.Provider)
        return 'BDT'


class Boost(models.Model):
    """Credit spent to feature a listing in the Sponsored strip until `ends_at`. Buying again while one is running adds days to the end.
    "Active" is just `ends_at > now` on an available listing: nothing to schedule or expire."""
    listing = models.ForeignKey('marketplace.Listing', on_delete=models.CASCADE, related_name='boosts')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='boosts')
    days = models.PositiveSmallIntegerField()
    credits = models.PositiveIntegerField()
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    views_at_start = models.PositiveIntegerField()       # Listing.view_count when this campaign began: the seller's "views since boost"
    entry = models.OneToOneField(CreditEntry, on_delete=models.PROTECT, related_name='boost')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
        indexes = [models.Index(fields=['ends_at'])]
