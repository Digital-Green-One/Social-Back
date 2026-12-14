"""Asking for money in a chat. A card in the conversation says "Amy asks Bob for BDT 450: lunch"; it is backed by a direct order (apps/fintech) that
Bob pays to Amy's own bKash/Nagad number or in cash, and Amy's payment message or Bob's handover code settles. Hubbly holds nothing."""
import uuid

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from apps.core.live import jsonable, push
from apps.notifications.services import notify

from . import services
from .models import Conversation, Message, Participant


def _card(conversation, requester, order, text):
    from .serializers import MessageSerializer
    msg = Message.objects.create(conversation=conversation, sender=requester, content=text, kind=Message.PAYREQ, order=order)
    Conversation.objects.filter(pk=conversation.pk).update(updated_at=timezone.now())
    Participant.objects.filter(conversation=conversation, user=requester).update(last_read_id=msg.pk)
    data = jsonable(MessageSerializer(Message.objects.select_related('sender').get(pk=msg.pk)).data)
    push(services.live_recipients(conversation.pk, requester), {'type': 'message', 'conversation_id': conversation.pk, 'message': data})
    return data


def card_text(requester, payer, order):
    return f'{requester.full_name} asks {payer.full_name} for {order.currency} {order.amount:,.2f}: {order.title}'


def request_from_chat(part, payer_id, amount, note):
    """`part` is the requester's membership of a chat. In a one-to-one chat the payer is the other person; in a group chat `payer_id` names a member.
    Returns the card message as JSON."""
    from apps.fintech.direct import sales
    conv, requester = part.conversation, part.user
    members = {p.user_id: p.user for p in Participant.objects.filter(conversation=conv).select_related('user')}
    if conv.kind == Conversation.DIRECT:
        others = [u for uid, u in members.items() if uid != requester.pk]
        payer = others[0] if len(others) == 1 else None
    else:
        payer = members.get(payer_id) if payer_id else None
        if payer is None or payer.pk == requester.pk:
            raise serializers.ValidationError({'payer_id': ['Choose someone in this chat.']})
    if payer is None:
        raise serializers.ValidationError({'detail': 'There is nobody to ask.'})
    with transaction.atomic():
        order = sales.request_payment(requester, payer, amount, note)
        data = _card(conv, requester, order, card_text(requester, payer, order))
        notify(payer, requester, 'payment_request')
    return data


def shares(total, people: int, requester_pays: bool):
    """Split `total` into `people` shares in whole cents: nobody is asked for a fraction of a cent and the shares add up to the total.
    Returns (requester's own share or None, [each payer's share]). The leftover cents go to the payers, one cent each, in order."""
    from decimal import Decimal
    cents = int((Decimal(total) * 100).to_integral_value())
    n = people + (1 if requester_pays else 0)
    base, extra = divmod(cents, n)
    mine = base if requester_pays else None
    each = [base + (1 if i < extra else 0) for i in range(people)]
    return (Decimal(mine) / 100 if mine is not None else None), [Decimal(c) / 100 for c in each]


def split_bill(part, total, note, payer_ids, include_me, amounts=None):
    """`part`'s member paid a bill of `total`; ask each of `payer_ids` (default: everyone else in the chat) for an equal share. `include_me` counts the
    requester as one of the people sharing it. `amounts` ({user id: share}) asks each person for their own amount instead, and `total` is then ignored. One card and one order per person, all or nothing. Returns the cards as JSON."""
    from decimal import Decimal
    from apps.fintech.direct import sales
    conv, requester = part.conversation, part.user
    members = {p.user_id: p.user for p in Participant.objects.filter(conversation=conv).select_related('user').order_by('joined_at', 'pk')}
    members.pop(requester.pk, None)
    if amounts:
        payer_ids = list(amounts)
    if payer_ids:
        missing = [i for i in payer_ids if i not in members]
        if missing:
            raise serializers.ValidationError({'payer_ids': ['Everyone you split with must be in this chat.']})
        payers = [members[i] for i in dict.fromkeys(payer_ids)]
    else:
        payers = list(members.values())
    if not payers:
        raise serializers.ValidationError({'detail': 'There is nobody to split it with.'})
    if amounts:
        each = [Decimal(amounts[p.pk]) for p in payers]
        if min(each) <= 0 or max(each) > sales.MAX_REQUEST:
            raise serializers.ValidationError({'amounts': [f'Each amount must be more than zero and at most {sales.MAX_REQUEST:,.0f}.']})
    else:
        total = Decimal(total)
        if total <= 0 or total > sales.MAX_REQUEST:
            raise serializers.ValidationError({'total': [f'The bill must be more than zero and at most {sales.MAX_REQUEST:,.0f}.']})
        _, each = shares(total, len(payers), include_me)
        if min(each) <= 0:
            raise serializers.ValidationError({'total': ['That is too little to split between this many people.']})
    label = (note or '').strip()[:80] or 'Shared bill'
    out = []
    bill = uuid.uuid4().hex[:10]
    with transaction.atomic():
        for payer, share in zip(payers, each):
            order = sales.request_payment(requester, payer, share, f'{label} (your share)' if amounts else f'{label} (your share of {total:,.2f})', bill=bill)
            out.append(_card(conv, requester, order, card_text(requester, payer, order)))
            notify(payer, requester, 'payment_request')
    return out


def bill_summary(conversation, bill: str):
    from decimal import Decimal
    """Who has paid a split bill made in this chat: each person's share and whether it is settled. None if there is no such bill here."""
    from apps.fintech.models import Order
    from apps.accounts.serializers import MiniUserSerializer
    ids = Message.objects.filter(conversation=conversation, order__bill=bill, order__kind=Order.REQUEST).values_list('order_id', flat=True)
    orders = list(Order.objects.filter(pk__in=ids, bill=bill).select_related('buyer', 'seller').order_by('id'))
    if not orders:
        return None
    paid = [o for o in orders if o.status == Order.PAID]
    return {'bill': bill, 'requester': MiniUserSerializer(orders[0].seller).data, 'currency': orders[0].currency, 'title': orders[0].title.split(' (your share')[0],
            'asked': f'{sum(o.amount for o in orders):.2f}', 'collected': f'{sum((o.amount for o in paid), Decimal(0)):.2f}', 'count': len(orders), 'paid_count': len(paid),
            'people': [{'user': MiniUserSerializer(o.buyer).data, 'amount': str(o.amount), 'status': o.status, 'order_id': o.pk} for o in orders]}


REMIND_EVERY_HOURS = 6


def remind_bill(conversation, requester, bill: str) -> int:
    """The person who asked presses "Remind": everyone in the bill who has not paid is told again, at most once every few hours each. Returns how
    many were told (0 when everyone has paid or was reminded recently)."""
    from datetime import timedelta
    from apps.fintech.models import Order
    ids = Message.objects.filter(conversation=conversation, order__bill=bill, order__kind=Order.REQUEST).values_list('order_id', flat=True)
    cutoff = timezone.now() - timedelta(hours=REMIND_EVERY_HOURS)
    told = 0
    with transaction.atomic():
        for o in (Order.objects.select_for_update().filter(pk__in=ids, bill=bill, seller=requester, status=Order.AWAITING).select_related('buyer')):
            if o.nudged_at and o.nudged_at > cutoff:
                continue
            o.nudged_at = timezone.now()
            o.save(update_fields=['nudged_at', 'updated_at'])
            notify(o.buyer, requester, 'request_reminder')
            told += 1
    return told
