from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from rest_framework import generics, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import MEMBER, User
from apps.accounts.serializers import MiniUserSerializer, UserWithStatusSerializer
from apps.core.mixins import ListWithContextMixin

from . import services
from .models import Block, Follow, Friendship, FriendRequest


def _friends_queryset(target, q, viewer):
    qs = User.objects.filter(services.friend_q('pk', target), **MEMBER).exclude(pk__in=services.blocked_ids(viewer))
    for token in (q or '').split()[:4]:
        qs = qs.filter(Q(username__icontains=token) | Q(first_name__icontains=token) | Q(last_name__icontains=token))
    return qs.order_by('first_name', 'username')


class MyFriendsView(generics.ListAPIView):
    serializer_class = MiniUserSerializer

    def get_queryset(self):
        return _friends_queryset(self.request.user, self.request.query_params.get('q'), self.request.user)


class UserFriendsView(ListWithContextMixin, generics.ListAPIView):
    serializer_class = UserWithStatusSerializer

    def get_queryset(self):
        target = get_object_or_404(User, username__iexact=self.kwargs['username'], **MEMBER)
        return _friends_queryset(target, self.request.query_params.get('q'), self.request.user)

    def build_list_context(self, items):
        return {'status_map': services.relationship_map(self.request.user, [u.pk for u in items])}


def _visible_target(request, username, who=MEMBER):
    """The person a follow screen is about. Someone who blocked you does not exist as far as you can tell (404)."""
    target = get_object_or_404(User, username__iexact=username, **who)
    if Block.objects.filter(blocker=target, blocked=request.user).exists():
        raise Http404
    return target


class FollowView(APIView):
    """`POST` follow, `DELETE` unfollow. Both are idempotent and answer `{following, followers_count}`."""

    def _answer(self, target, following):
        return Response({'following': following, 'followers_count': Follow.objects.filter(followee=target).count()})

    def post(self, request, username):
        target = _visible_target(request, username)
        try:
            services.follow_user(request.user, target)
        except ValueError as e:
            raise serializers.ValidationError({'detail': str(e)})
        return self._answer(target, True)

    def delete(self, request, username):
        target = _visible_target(request, username, {'is_active': True})      # someone who became staff can still be unfollowed
        services.unfollow_user(request.user, target)
        return self._answer(target, False)


class _FollowListView(ListWithContextMixin, generics.ListAPIView):
    """Followers or following of a person: the same people-list shape as friends, minus anyone the viewer has a block with."""
    serializer_class = UserWithStatusSerializer

    def edge_filter(self, target):
        raise NotImplementedError

    def get_queryset(self):
        target = _visible_target(self.request, self.kwargs['username'])
        qs = User.objects.filter(pk__in=self.edge_filter(target), **MEMBER).exclude(pk__in=services.blocked_ids(self.request.user))
        return qs.order_by('first_name', 'username')

    def build_list_context(self, items):
        return {'status_map': services.relationship_map(self.request.user, [u.pk for u in items])}


class FollowersView(_FollowListView):
    def edge_filter(self, target):
        return Follow.objects.filter(followee=target).values('follower_id')


class FollowingView(_FollowListView):
    def edge_filter(self, target):
        return Follow.objects.filter(follower=target).values('followee_id')


class FriendRequestSerializer(serializers.ModelSerializer):
    user = serializers.SerializerMethodField()
    mutual_friends_count = serializers.SerializerMethodField()

    class Meta:
        model = FriendRequest
        fields = ['id', 'user', 'mutual_friends_count', 'created_at']

    def _other(self, obj):
        return obj.receiver if self.context['direction'] == 'sent' else obj.sender

    def get_user(self, obj):
        return MiniUserSerializer(self._other(obj)).data

    def get_mutual_friends_count(self, obj):
        return self.context.get('mutual', {}).get(self._other(obj).pk, 0)


class RequestListCreateView(ListWithContextMixin, generics.ListAPIView):
    serializer_class = FriendRequestSerializer

    def _direction(self):
        return 'sent' if self.request.query_params.get('direction') == 'sent' else 'received'

    def get_queryset(self):
        me = self.request.user
        if self._direction() == 'sent':
            return FriendRequest.objects.filter(sender=me).select_related('receiver')
        return FriendRequest.objects.filter(receiver=me).select_related('sender')

    def build_list_context(self, items):
        other = (lambda r: r.receiver_id) if self._direction() == 'sent' else (lambda r: r.sender_id)
        return {'direction': self._direction(), 'mutual': services.mutual_counts(self.request.user, [other(r) for r in items])}

    def post(self, request):
        try:
            target_id = int(request.data.get('user_id'))
        except (TypeError, ValueError):
            raise serializers.ValidationError({'user_id': ['A valid user id is required.']})
        target = get_object_or_404(User, pk=target_id, **MEMBER)
        try:
            status_, req = services.send_request(request.user, target)
        except ValueError as e:
            raise serializers.ValidationError({'detail': str(e)})
        return Response({'status': status_, 'request_id': req.pk if req else None}, status=201)


class RequestDetailView(APIView):
    def delete(self, request, pk):  # sender cancels
        req = get_object_or_404(FriendRequest, pk=pk, sender=request.user)
        req.delete()
        return Response(status=204)


class RequestAcceptView(APIView):
    def post(self, request, pk):
        req = get_object_or_404(FriendRequest, pk=pk, receiver=request.user)
        services.accept_request(req)
        return Response({'status': 'friends'})


class RequestDeclineView(APIView):
    def post(self, request, pk):
        get_object_or_404(FriendRequest, pk=pk, receiver=request.user).delete()
        return Response(status=204)


class UnfriendView(APIView):
    def delete(self, request, user_id):
        other = get_object_or_404(User, pk=user_id)
        if not services.unfriend(request.user, other):
            return Response({'detail': 'You are not friends.'}, status=404)
        return Response(status=204)


class SuggestionsView(APIView):
    def get(self, request):
        pairs = services.suggestions(request.user)
        out = []
        for user, mutual in pairs:
            d = MiniUserSerializer(user).data
            d['mutual_friends_count'] = mutual
            out.append(d)
        return Response({'results': out})
