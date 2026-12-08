import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


def new_ref() -> str:
    return 'hp_' + uuid.uuid4().hex[:24]


class PaymentProfile(models.Model):
    """Where a seller's buyers send money: the seller's own bKash and Nagad numbers (Hubbly never holds the money)."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='payment_profile')
    bkash_number = models.CharField(max_length=11, blank=True)
    nagad_number = models.CharField(max_length=11, blank=True)
    linked_at = models.DateTimeField(null=True, blank=True)     # when the payments service last accepted these numbers
    updated_at = models.DateTimeField(auto_now=True)


class Payment(models.Model):
    """One buyer's payment for one listing, as Hubbly last heard from the payments service (PayMatch), which holds the records.
    pending -> paid | cancelled; paid -> reversed. Hubbly keeps no money and no ledger: only this status and the evidence behind it."""
    PENDING, PAID, REVERSED, CANCELLED = 'pending', 'paid', 'reversed', 'cancelled'
    STATUSES = [PENDING, PAID, REVERSED, CANCELLED]
    # What proved the money arrived: the seller's own payment record, a payment gateway, or only the seller's word.
    RECORD, GATEWAY, SELLER = 'PAYMENT_RECORD', 'GATEWAY', 'SELLER_CONFIRMED'

    listing = models.ForeignKey('marketplace.Listing', on_delete=models.CASCADE, related_name='payments')
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='payments_made')
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='BDT')
    status = models.CharField(max_length=10, choices=[(s, s) for s in STATUSES], default=PENDING)
    ref = models.CharField(max_length=40, unique=True, default=new_ref)        # our id for the deal, the payments service's `external_ref`
    trx_id = models.CharField(max_length=20, blank=True)                       # what the buyer says they paid with (a claim)
    claim_state = models.CharField(max_length=20, blank=True)                  # the payments service's reading of that claim
    evidence = models.CharField(max_length=20, blank=True)
    instructions = models.JSONField(default=dict, blank=True)                  # {pay_to: {bkash, nagad}, reference}
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            # One live payment per buyer and listing; a cancelled or reversed one does not block a new try.
            models.UniqueConstraint(fields=['listing', 'buyer'], condition=Q(status__in=['pending', 'paid']), name='one_live_payment_per_buyer'),
            models.CheckConstraint(condition=Q(amount__gt=0), name='payment_amount_positive'),
        ]
        ordering = ['-id']


class WebhookReceipt(models.Model):
    """Every event id we have processed, so a redelivery (the payments service retries) does nothing the second time."""
    event_id = models.CharField(max_length=80, unique=True)
    received_at = models.DateTimeField(auto_now_add=True)
