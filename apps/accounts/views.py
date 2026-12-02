from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import generics, permissions, serializers, status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from apps.core.mixins import ListWithContextMixin
from apps.friends import services as friend_services
from apps.friends.models import Friendship, FriendRequest

from .models import User
from .serializers import (LoginSerializer, MeSerializer, MeUpdateSerializer, PasswordChangeSerializer,
                          ProfileSerializer, RegisterSerializer, UserWithStatusSerializer)


def token_response(user, http_status=200):
    refresh = RefreshToken.for_user(user)
    return Response({'access': str(refresh.access_token), 'refresh': str(refresh), 'user': MeSerializer(user).data},
                    status=http_status)


class AuthThrottleMixin:
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'
    permission_classes = [permissions.AllowAny]
    authentication_classes = []


class RegisterView(AuthThrottleMixin, APIView):
    def post(self, request):
        s = RegisterSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return token_response(s.save(), 201)


class LoginView(AuthThrottleMixin, APIView):
    def post(self, request):
        s = LoginSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        login = s.validated_data['login'].strip()
        user = User.objects.filter(Q(username__iexact=login) | Q(email__iexact=login)).first()
        if not user or not user.is_active or not user.check_password(s.validated_data['password']):
            return Response({'detail': 'Invalid username/email or password.'}, status=401)
        return token_response(user)


class LogoutView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        try:
            RefreshToken(request.data.get('refresh', '')).blacklist()
        except TokenError:
            pass  # already invalid: the goal (no usable refresh token) is met
        return Response(status=204)


class PasswordChangeView(APIView):
    def post(self, request):
        s = PasswordChangeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        if not request.user.check_password(s.validated_data['old_password']):
            raise serializers.ValidationError({'old_password': ['Current password is incorrect.']})
        try:
            password_validation.validate_password(s.validated_data['new_password'], request.user)
        except DjangoValidationError as e:
            raise serializers.ValidationError({'new_password': list(e.messages)})
        request.user.set_password(s.validated_data['new_password'])
        request.user.save(update_fields=['password'])
        return Response(status=204)


class MeView(generics.RetrieveUpdateAPIView):
    def get_object(self):
        return self.request.user

    def get_serializer_class(self):
        return MeUpdateSerializer if self.request.method in ('PATCH', 'PUT') else MeSerializer

    def update(self, request, *args, **kwargs):
        s = MeUpdateSerializer(request.user, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        user = s.save()
        return Response(MeSerializer(user).data)


class UserSearchView(ListWithContextMixin, generics.ListAPIView):
    serializer_class = UserWithStatusSerializer

    def get_queryset(self):
        qs = User.objects.filter(is_active=True)
        q = (self.request.query_params.get('q') or '').strip()
        for token in q.split()[:4]:
            qs = qs.filter(Q(username__icontains=token) | Q(first_name__icontains=token) | Q(last_name__icontains=token))
        return qs.order_by('first_name', 'username')

    def build_list_context(self, items):
        return {'status_map': friend_services.relationship_map(self.request.user, [u.pk for u in items])}


class ProfileView(APIView):
    def get(self, request, username):
        user = get_object_or_404(User, username__iexact=username, is_active=True)
        me = request.user
        data = ProfileSerializer(user).data
        data['friends_count'] = Friendship.objects.filter(Q(user1=user) | Q(user2=user)).count()
        if user.pk == me.pk:
            data.update(friendship_status='self', mutual_friends_count=0, friend_request_id=None)
        else:
            status_ = friend_services.relationship_map(me, [user.pk]).get(user.pk, 'none')
            req_id = None
            if status_ in ('request_sent', 'request_received'):
                req = FriendRequest.objects.filter(
                    Q(sender=me, receiver=user) | Q(sender=user, receiver=me)).first()
                req_id = req.pk if req else None
            data.update(friendship_status=status_, friend_request_id=req_id,
                        mutual_friends_count=friend_services.mutual_counts(me, [user.pk]).get(user.pk, 0))
        return Response(data)
