import base64
import hashlib
import hmac
import time

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import Http404
from django.db.models import Count, OuterRef, Subquery, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.accounts.serializers import MiniUserSerializer
from apps.core.live import jsonable, push
from apps.core.mixins import paginate
from apps.communities.services import approved_group_ids
from apps.friends.services import blocked_ids, is_blocked_between
from apps.core.pagination import NewestFirstCursor, StandardPage

from .models import Conversation, Message, Participant
from .serializers import MessageInputSerializer, MessageSerializer


def my_participations(user):
    """Rows of *my* membership in conversations, annotated with unread count and last message id."""
    unread = Message.objects.filter(conversation=OuterRef('conversation_id'), id__gt=OuterRef('last_read_id')) \
        .exclude(sender=OuterRef('user_id')).order_by().values('conversation').annotate(c=Count('id')).values('c')
    last_id = Message.objects.filter(conversation=OuterRef('conversation_id')).order_by('-id').values('id')[:1]
    hidden = blocked_ids(user)
    qs = Participant.objects.filter(user=user)
    if hidden:  # conversations with someone who is blocked (either way) disappear
        qs = qs.exclude(conversation__participants__user_id__in=hidden)
    return (qs
            .select_related('conversation')
            .annotate(unread=Coalesce(Subquery(unread), Value(0)), last_message_id=Subquery(last_id)))


def serialize_conversations(participations, me):
    parts = list(participations)
    conv_ids = [p.conversation_id for p in parts]
    others = {}
    for p in Participant.objects.filter(conversation_id__in=conv_ids).exclude(user=me).select_related('user'):
        others[p.conversation_id] = p.user
    msgs = {m.id: m for m in Message.objects.filter(id__in=[p.last_message_id for p in parts if p.last_message_id])}
    out = []
    for p in parts:
        last = msgs.get(p.last_message_id)
        out.append({
            'id': p.conversation_id,
            'user': MiniUserSerializer(others[p.conversation_id]).data if p.conversation_id in others else None,
            'last_message': {'id': last.id, 'content': last.content, 'sender_id': last.sender_id,
                             'created_at': last.created_at} if last else None,
            'unread_count': p.unread,
            'updated_at': p.conversation.updated_at,
        })
    return out


def conversation_for(user, pk):
    """404 unless `user` participates: non-participants can never read or write."""
    return get_object_or_404(my_participations(user), conversation_id=pk)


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


class ConversationDetailView(APIView):
    def get(self, request, pk):
        return Response(serialize_conversations([conversation_for(request.user, pk)], request.user)[0])


class MessageListCreateView(APIView):
    def get(self, request, pk):
        conversation_for(request.user, pk)
        qs = (Message.objects.filter(conversation_id=pk).select_related('sender', 'about_post__listing')
              .prefetch_related('about_post__media'))
        after = request.query_params.get('after', '')
        if after.isdigit():  # incremental fetch for live updates: only what is newer than the client's newest id
            qs = qs.filter(id__gt=int(after))
        return paginate(self, request, qs, NewestFirstCursor, MessageSerializer)

    def post(self, request, pk):
        conversation_for(request.user, pk)
        s = MessageInputSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        about = None
        if s.validated_data['post_id'] is not None:  # a listing the sender can actually see (privacy rule applies)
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
        # Live push to everyone in the conversation (the sender's other tabs too), after the checks above passed.
        push(Participant.objects.filter(conversation_id=pk).values_list('user_id', flat=True),
             {'type': 'message', 'conversation_id': pk, 'message': jsonable(data)})
        return Response(data, status=201)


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
    polls this to show a "Join" banner; we deliberately do not push a notification to every member when a call starts
    (that fan-out is O(members) for a large group). People you have a block with are not shown, and joining a room
    that contains one of them is refused, so `joinable` says so up front."""

    def get(self, request, group_id):
        if not approved_group_ids(request.user).filter(group_id=group_id).exists():
            raise Http404
        from .groupcalls import _roster_qs
        rows = list(_roster_qs(group_id).select_related('user').order_by('joined_at'))
        hidden = blocked_ids(request.user)
        others = [r for r in rows if r.user_id != request.user.pk]
        shown = [r for r in rows if r.user_id not in hidden]
        return Response({
            'active': bool(shown),
            'participants': [{'user': MiniUserSerializer(r.user).data, 'media': r.media} for r in shown],
            'max': settings.GROUP_CALL_MAX,
            'joinable': len(others) + 1 <= settings.GROUP_CALL_MAX and not any(r.user_id in hidden for r in others),
        })
