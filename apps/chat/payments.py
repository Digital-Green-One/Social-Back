"""Asking for money in a chat. A card in the conversation says "Amy asks Bob for BDT 450: lunch"; it is backed by a direct order (apps/fintech) that
Bob pays to Amy's own bKash/Nagad number or in cash, and Amy's payment message or Bob's handover code settles. Hubbly holds nothing."""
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
