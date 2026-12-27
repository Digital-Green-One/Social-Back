"""What stays when someone deletes their account: the money records, because the other person and the books need them, handed to an
anonymous "Deleted user" of their own (one each, so two buyers stay two buyers). Everything else goes with the account."""
import uuid

from django.db.models import Q
from rest_framework import serializers

from .models import User


def close_account(user) -> None:
    """Delete `user` for good, for the person themselves or for staff. Call inside a transaction. Uploaded files go too; orders and payment records
    stay without the name."""
    from apps.communities.models import Membership
    # Never orphan a community: the only admin of a group that still has other members must hand over first.
    for m in Membership.objects.filter(user=user, role=Membership.ADMIN, status=Membership.APPROVED).select_related('group'):
        others = Membership.objects.filter(group=m.group, status=Membership.APPROVED).exclude(user=user)
        if others.exists() and not others.filter(role=Membership.ADMIN).exists():
            raise serializers.ValidationError({'detail': f'This account is the only admin of "{m.group.name}". Promote another admin or delete the group first.'})
    hand_over_money_records(user)
    for f in (user.avatar, user.cover):
        if f:
            f.delete(save=False)
    user.delete()


def hand_over_money_records(user) -> None:
    """Call inside the transaction that deletes `user`, just before it."""
    from apps.credits.models import CreditAccount, CreditEntry, TopUp
    from apps.fintech.models import Order, OrderReport, PaymentRecord

    mine = Q(buyer=user) | Q(seller=user)
    if OrderReport.objects.filter(resolved=False, order__in=Order.objects.filter(mine)).exists():
        raise serializers.ValidationError({'detail': 'Staff are still looking at a problem with an order on this account. It can be deleted when that is settled.'})
    # Nobody has paid these yet. An order somebody says they paid stays open, so the other person can still confirm it or ask staff.
    Order.objects.filter(mine, status=Order.AWAITING, claimed_trx_id='').update(status=Order.CANCELLED)
    Order.objects.filter(buyer=user).update(delivery_name='', delivery_phone='', delivery_address='', claimed_phone='')
    TopUp.objects.filter(user=user).update(claimed_phone='')
    held = [(Order, 'buyer'), (Order, 'seller'), (OrderReport, 'reporter'), (PaymentRecord, 'seller'),
            (CreditAccount, 'user'), (CreditEntry, 'user'), (TopUp, 'user')]
    if not any(m.objects.filter(**{f: user}).exists() for m, f in held):
        return
    tag = uuid.uuid4().hex[:12]                     # the dot keeps the name out of reach of sign-up, like hubbly.system
    ghost = User.objects.create_user(username=f'deleted.{tag}', email=f'{tag}@deleted.invalid', password=None, first_name='Deleted', last_name='user',
                                     is_active=False, email_notifications=False)
    for m, f in held:
        m.objects.filter(**{f: user}).update(**{f: ghost})
