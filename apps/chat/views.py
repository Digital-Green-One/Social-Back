import base64
import hashlib
import hmac
import time

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.accounts.serializers import MiniUserSerializer
from apps.core.live import jsonable, push
from apps.core.mixins import paginate
from apps.core.pagination import NewestFirstCursor, StandardPage
from apps.core.throttles import GroupChatThrottle, WriteThrottle
from apps.friends.services import blocked_ids, is_blocked_between

from . import services
from .groupcalls import call_state
from .models import Conversation, Message, Participant
from .rooms import Room
from .serializers import MessageInputSerializer, MessageSerializer


def my_participations(user):
    """Rows of *my* membership in conversations, annotated with unread count and last message id.

    What counts as "mine to see": messages after I joined (`history_from_id`) and not written by anyone I have a block
    with. Unread counts only text messages from other people (system notices never count). A 1:1 conversation with a
    blocked person disappears entirely; a group chat stays, minus that person's messages (see services.py)."""
    hidden = blocked_ids(user)
    visible = Message.objects.filter(conversation=OuterRef('conversation_id'), id__gt=OuterRef('history_from_id'))
    if hidden:
        visible = visible.exclude(sender_id__in=hidden)
    unread = (visible.filter(id__gt=OuterRef('last_read_id'), kind=Message.TEXT).exclude(sender=OuterRef('user_id'))
              .order_by().values('conversation').annotate(c=Count('id')).values('c'))
    last_id = visible.order_by('-id').values('id')[:1]
    qs = Participant.objects.filter(user=user)
    if hidden:  # a 1:1 conversation with someone who is blocked (either way) disappears
        qs = qs.exclude(conversation_id__in=Participant.objects.filter(user_id__in=hidden, conversation__kind=Conversation.DIRECT)
                        .values('conversation_id'))
    return (qs
            .select_related('conversation')
            .annotate(unread=Coalesce(Subquery(unread), Value(0)), last_message_id=Subquery(last_id)))


def serialize_conversations(participations, me, detail=False):
    """One dict per conversation, in a constant number of queries however many there are. A 1:1 conversation carries the
    other person as `user`; a group chat has `name`, `member_count`, and `members` (everyone with their role when
    `detail`, otherwise just the first few other people, enough for an avatar)."""
    parts = list(participations)
    conv_ids = [p.conversation_id for p in parts]
    members = {}
    for m in Participant.objects.filter(conversation_id__in=conv_ids).select_related('user').order_by('joined_at', 'pk'):
        members.setdefault(m.conversation_id, []).append(m)
    msgs = {m.id: m for m in Message.objects.filter(id__in=[p.last_message_id for p in parts if p.last_message_id]).select_related('sender')}
    out = []
    for p in parts:
        conv, everyone = p.conversation, members.get(p.conversation_id, [])
        others = [m for m in everyone if m.user_id != me.pk]
        last = msgs.get(p.last_message_id)
        item = {
            'id': p.conversation_id,
            'kind': conv.kind,
            'name': conv.name,
            'user': MiniUserSerializer(others[0].user).data if conv.kind == Conversation.DIRECT and others else None,
            'last_message': {'id': last.id, 'content': last.content, 'sender_id': last.sender_id, 'sender_name': last.sender.full_name,
                             'kind': last.kind, 'created_at': last.created_at} if last else None,
            'unread_count': p.unread,
            'updated_at': conv.updated_at,
        }
        if conv.kind == Conversation.GROUP:
            shown = everyone if detail else others[:4]
            item.update({'member_count': len(everyone), 'my_role': p.role, 'max_members': settings.GROUP_CHAT_MAX_MEMBERS,
                         'members': [{'user': MiniUserSerializer(m.user).data, 'role': m.role} for m in shown]})
        out.append(item)
    return out


def conversation_for(user, pk):
    """404 unless `user` participates: non-participants can never read or write."""
    return get_object_or_404(my_participations(user), conversation_id=pk)


def group_chat_for(user, pk, admin=False):
    """Like conversation_for, but only a group chat (a 1:1 conversation has no members to manage), and with `admin`
    only for a group admin (403: they can see the chat, they just may not do this)."""
    part = get_object_or_404(my_participations(user), conversation_id=pk, conversation__kind=Conversation.GROUP)
    if admin and part.role != Participant.ADMIN:
        raise PermissionDenied('Only a group admin can do that.')
    return part


class ConversationListCreateView(APIView):
    def get(self, request):
        qs = my_participations(request.user).order_by('-conversation__updated_at', '-conversation_id')
        paginator = StandardPage()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response(serialize_conversations(page, request.user))

    def post(self, request):
        try:
            other_id = int(request.data.get('user_id'))
        except (TypeError, ValueError):
            raise serializers.ValidationError({'user_id': ['A valid user id is required.']})
        if other_id == request.user.pk:
            raise serializers.ValidationError({'detail': 'You cannot message yourself.'})
        other = get_object_or_404(User, pk=other_id, is_active=True)
        if is_blocked_between(request.user, other):
            raise serializers.ValidationError({'detail': 'You cannot message this person.'})
        key = '-'.join(map(str, sorted([request.user.pk, other.pk])))
        try:
            # One transaction for the row AND its participants: a half-created conversation (no participants)
            # would 404 for both users forever, because every retry sees `created=False`.
            with transaction.atomic():
                conv, created = Conversation.objects.get_or_create(pair_key=key)
                if created:
                    Participant.objects.bulk_create([Participant(conversation=conv, user=request.user),
                                                     Participant(conversation=conv, user=other)])
        except IntegrityError:  # lost the race to a concurrent request for the same pair
            conv, created = Conversation.objects.get(pair_key=key), False
        part = conversation_for(request.user, conv.pk)
        return Response(serialize_conversations([part], request.user)[0], status=201 if created else 200)


class GroupChatCreateView(APIView):
    """Start a group chat: `{"name": "...", "user_ids": [..]}`. The creator is its admin."""
    throttle_classes = [WriteThrottle, GroupChatThrottle]

    def post(self, request):
        users = services.people(request.data.get('user_ids'))
        conv = services.create_group(request.user, request.data.get('name'), users)
        return Response(serialize_conversations([conversation_for(request.user, conv.pk)], request.user, detail=True)[0], status=201)


class ConversationDetailView(APIView):
    def get(self, request, pk):
        return Response(serialize_conversations([conversation_for(request.user, pk)], request.user, detail=True)[0])

    def patch(self, request, pk):
        """Rename a group chat (admins only)."""
        part = group_chat_for(request.user, pk, admin=True)
        services.rename(part.conversation, request.user, request.data.get('name'))
        return Response(serialize_conversations([conversation_for(request.user, pk)], request.user, detail=True)[0])


class MemberAddView(APIView):
    """Add people to a group chat: `{"user_ids": [..]}` (admins only)."""
    throttle_classes = [WriteThrottle, GroupChatThrottle]

    def post(self, request, pk):
        part = group_chat_for(request.user, pk, admin=True)
        services.add_members(part.conversation, request.user, services.people(request.data.get('user_ids')))
        return Response(serialize_conversations([conversation_for(request.user, pk)], request.user, detail=True)[0], status=201)


class MemberRemoveView(APIView):
    """Take someone out of a group chat (admins), or leave it yourself (anyone: use your own id)."""

    def delete(self, request, pk, user_id):
        part = group_chat_for(request.user, pk)
        if user_id != request.user.pk and part.role != Participant.ADMIN:
            raise PermissionDenied('Only a group admin can do that.')
        target = get_object_or_404(Participant.objects.select_related('user'), conversation_id=pk, user_id=user_id)
        services.remove_member(part.conversation, request.user, target.user)
        return Response(status=204)


class MessageListCreateView(APIView):
    def get(self, request, pk):
        part = conversation_for(request.user, pk)
        qs = (services.visible_messages(Message.objects.filter(conversation_id=pk), request.user, part.history_from_id)
              .select_related('sender', 'about_post__listing').prefetch_related('about_post__media'))
        after = request.query_params.get('after', '')
        if after.isdigit():  # incremental fetch for live updates: only what is newer than the client's newest id
            qs = qs.filter(id__gt=int(after))
        return paginate(self, request, qs, NewestFirstCursor, MessageSerializer)

    def post(self, request, pk):
        part = conversation_for(request.user, pk)
        s = MessageInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        about = None
        if s.validated_data['post_id'] is not None:  # a listing the sender can actually see (privacy rule applies)
            if part.conversation.kind != Conversation.DIRECT:
                raise serializers.ValidationError({'post_id': ['A listing can only be sent in a one-to-one chat.']})
            from apps.marketplace.views import listing_posts
            about = listing_posts(request.user).filter(pk=s.validated_data['post_id']).first()
            if about is None:
                raise serializers.ValidationError({'post_id': ['That listing is not available.']})
        with transaction.atomic():
            msg = Message.objects.create(conversation_id=pk, sender=request.user, content=s.validated_data['content'],
                                         about_post=about)
            Conversation.objects.filter(pk=pk).update(updated_at=timezone.now())
            # Sending implies you have read everything up to your own message.
            Participant.objects.filter(conversation_id=pk, user=request.user).update(last_read_id=msg.id)
        msg = (Message.objects.select_related('sender', 'about_post__listing').prefetch_related('about_post__media')
               .get(pk=msg.pk))
        data = MessageSerializer(msg).data
        # Live push to everyone in the conversation (the sender's other tabs too), after the checks above passed. People
        # with a block against the sender (possible in a group chat) are not told anything.
        push(services.live_recipients(pk, request.user), {'type': 'message', 'conversation_id': pk, 'message': jsonable(data)})
        return Response(data, status=201)


class PaymentRequestView(APIView):
    """Ask someone in this chat to pay you (a card in the chat, backed by a direct order). One-to-one: the other person; a group chat: `payer_id`."""
    throttle_classes = [WriteThrottle]

    def post(self, request, pk):
        from . import payments
        from .serializers import PaymentRequestInput
        part = conversation_for(request.user, pk)
        s = PaymentRequestInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        return Response(payments.request_from_chat(part, d['payer_id'], d['amount'], d['note']), status=201)


class SplitBillView(APIView):
    """I paid a bill: ask everyone else in the chat (or the people I name) for an equal share, or for the amount I name for each. One card and one order each, all or nothing."""
    throttle_classes = [WriteThrottle]

    def post(self, request, pk):
        from . import payments
        from .serializers import SplitBillInput
        part = conversation_for(request.user, pk)
        s = SplitBillInput(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        return Response({'cards': payments.split_bill(part, d['total'], d['note'], d['payer_ids'], d['include_me'], d['amounts'])}, status=201)


class BillView(APIView):
    """Who has paid a split bill: a summary for anyone in the chat the bill was split in."""

    def get(self, request, pk, bill):
        from . import payments
        part = conversation_for(request.user, pk)
        data = payments.bill_summary(part.conversation, bill)
        if data is None:
            return Response({'detail': 'No such bill in this chat.'}, status=404)
        return Response(data)


class BillRemindView(APIView):
    """The person who asked presses "Remind": those who have not paid are told again (each at most once every few hours)."""
    throttle_classes = [WriteThrottle]

    def post(self, request, pk, bill):
        from . import payments
        part = conversation_for(request.user, pk)
        if payments.bill_summary(part.conversation, bill) is None:
            return Response({'detail': 'No such bill in this chat.'}, status=404)
        return Response({'reminded': payments.remind_bill(part.conversation, request.user, bill)})


class MarkReadView(APIView):
    def post(self, request, pk):
        conversation_for(request.user, pk)
        last = Message.objects.filter(conversation_id=pk).order_by('-id').values_list('id', flat=True).first() or 0
        Participant.objects.filter(conversation_id=pk, user=request.user).update(last_read_id=last)
        push([request.user.pk], {'type': 'read', 'conversation_id': pk})  # my other tabs refresh their badges
        return Response(status=204)


class UnreadCountView(APIView):
    def get(self, request):
        return Response({'count': my_participations(request.user).filter(unread__gt=0).count()})


class IceServersView(APIView):
    """STUN/TURN servers for a WebRTC call. TURN credentials are minted per request and expire (coturn's REST API:
    username `<expiry-unix-seconds>:<user id>`, password `base64(HMAC-SHA1(shared secret, username))`), so a leaked
    credential is useless after an hour and the shared secret never reaches the browser."""

    def get(self, request):
        servers = [{'urls': list(settings.STUN_URLS)}] if settings.STUN_URLS else []
        if settings.TURN_URLS and settings.TURN_SECRET:
            username = f'{int(time.time()) + settings.TURN_TTL}:{request.user.pk}'
            digest = hmac.new(settings.TURN_SECRET.encode(), username.encode(), hashlib.sha1).digest()
            servers.append({'urls': list(settings.TURN_URLS), 'username': username,
                            'credential': base64.b64encode(digest).decode()})
        return Response({'ice_servers': servers, 'ttl': settings.TURN_TTL})


class GroupCallStateView(APIView):
    """Is there a call going on in this community Group, and who is in it? Members only (404 otherwise). The group page
    polls this to show a "Join" banner (members are also notified when a call starts: see groupcalls.notify_call_started)."""

    def get(self, request, group_id):
        return Response(call_state(request.user, Room('group', group_id)))


class ChatCallStateView(APIView):
    """The same for a group chat: is there a call in it, who is in it, may I join. Only for group chats you are in (404
    otherwise, which includes 1:1 conversations: those ring instead)."""

    def get(self, request, pk):
        group_chat_for(request.user, pk)
        return Response(call_state(request.user, Room('chat', pk)))
