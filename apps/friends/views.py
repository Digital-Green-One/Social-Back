from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import generics, serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.accounts.serializers import MiniUserSerializer, UserWithStatusSerializer
from apps.core.mixins import ListWithContextMixin

from . import services
from .models import Friendship, FriendRequest


def _friends_queryset(target, q, viewer):
    ids = services.friend_ids(target)
    qs = User.objects.filter(pk__in=ids, is_active=True).exclude(pk__in=services.blocked_ids(viewer))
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
        target = get_object_or_404(User, username__iexact=self.kwargs['username'], is_active=True)
        return _friends_queryset(target, self.request.query_params.get('q'), self.request.user)

    def build_list_context(self, items):
        return {'status_map': services.relationship_map(self.request.user, [u.pk for u in items])}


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
        target = get_object_or_404(User, pk=target_id, is_active=True)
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
