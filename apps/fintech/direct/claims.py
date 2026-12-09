"""A TrxID typed by the BUYER is a claim, not a payment. Comparing claims with the seller's own payment records is the "fake payment
screenshot" defence. Scoped to one seller on purpose: looking across sellers would leak one seller's data to another.
(Ported from PayMatch's claims.py; the states and their order are unchanged.)"""
from collections import defaultdict

NONE = 'NONE'
NOT_RECEIVED = 'NOT_RECEIVED'          # the buyer says they paid, but there is no such payment in the seller's records
CONFIRMED = 'CONFIRMED'                # that payment settled this order
RECEIVED_PENDING = 'RECEIVED_PENDING'  # the payment exists and has not been applied yet
AMOUNT_MISMATCH = 'AMOUNT_MISMATCH'    # the payment exists but is a different amount than the order
USED_BY_OTHER = 'USED_BY_OTHER'        # that payment already settled a different order
DUPLICATE_CLAIM = 'DUPLICATE_CLAIM'    # another open order claims the same TrxID
OTHER_PAYER = 'OTHER_PAYER'            # the payment came from a different phone than the buyer said

FLAGGED = {NOT_RECEIVED, USED_BY_OTHER, DUPLICATE_CLAIM, AMOUNT_MISMATCH, OTHER_PAYER}


def claim_states(seller_id: int, orders) -> dict[int, str]:
    """`orders` are one seller's direct orders. Returns {order.pk: state}."""
    from apps.fintech.models import Order, PaymentRecord
    out = {o.pk: NONE for o in orders}
    claimed = [o for o in orders if o.claimed_trx_id]
    if not claimed:
        return out
    ids = {o.claimed_trx_id for o in claimed}
    records = defaultdict(list)
    for r in PaymentRecord.objects.filter(seller_id=seller_id, trx_id__in=ids):
        records[r.trx_id].append(r)
    claimers = defaultdict(set)
    for pk, t in (Order.objects.filter(funding=Order.DIRECT, status__in=[Order.AWAITING, Order.PAID], claimed_trx_id__in=ids,
                                       listing__post__author_id=seller_id).values_list('pk', 'claimed_trx_id')):
        claimers[t].add(pk)
    for o in claimed:
        recs = records.get(o.claimed_trx_id, [])
        if any(r.settled_ref == o.ref for r in recs):
            out[o.pk] = CONFIRMED
        elif len(claimers[o.claimed_trx_id]) > 1:
            out[o.pk] = DUPLICATE_CLAIM
        elif not recs:
            out[o.pk] = NOT_RECEIVED
        elif any(r.settled_ref and r.settled_ref != o.ref for r in recs):
            out[o.pk] = USED_BY_OTHER
        elif all(r.amount != o.amount for r in recs):
            out[o.pk] = AMOUNT_MISMATCH
        elif all(r.sender_phone and r.sender_phone != o.claimed_phone for r in recs):
            out[o.pk] = OTHER_PAYER   # could be a relative paying, or someone quoting another person's TrxID
        else:
            out[o.pk] = RECEIVED_PENDING
    return out
