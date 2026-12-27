import hashlib

from django.contrib.auth import password_validation
from django.core.cache import cache
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from rest_framework import generics, permissions, serializers, status
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken

from apps.core.mail import mail_enabled, send_email
from apps.core.mixins import ListWithContextMixin
from apps.core.throttles import EmailThrottle
from apps.friends import services as friend_services
from apps.communities.models import Membership
from apps.friends.models import Block, Follow, Friendship, FriendRequest

from . import emailtokens, seller_check
from .closing import hand_over_money_records
from .models import SellerCheck, User
from .serializers import (LoginSerializer, MeSerializer, MiniUserSerializer, MeUpdateSerializer, PasswordChangeSerializer,
                          PasswordResetConfirmSerializer, PasswordResetRequestSerializer, ProfileSerializer,
                          RegisterSerializer, TokenSerializer, UserWithStatusSerializer)


DUMMY_HASH = make_password('not-a-real-password')


def token_response(user, http_status=200):
    refresh = RefreshToken.for_user(user)
    return Response({'access': str(refresh.access_token), 'refresh': str(refresh), 'user': MeSerializer(user).data},
                    status=http_status)


class AuthThrottleMixin:
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'auth'
    permission_classes = [permissions.AllowAny]
    authentication_classes = []


def send_verification_email(user):
    """Email the verification link. Does nothing (returns False) when the server has no email credentials."""
    return send_email(
        user.email, 'Confirm your email address for Hubbly',
        f"Hi {user.first_name or user.username},\n\nConfirm your email address to finish setting up your Hubbly account "
        f"(the link works for 3 days):\n{emailtokens.verify_link(user)}\n\nIf you did not create this account, ignore this email.")


class RegisterView(AuthThrottleMixin, APIView):
    def post(self, request):
        s = RegisterSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = s.save()
        send_verification_email(user)       # a no-op without email credentials; a failure never fails the sign-up
        return token_response(user, 201)


class VerifyEmailView(AuthThrottleMixin, APIView):
    """`POST {token}`: confirm the address the link was sent to. Needs no login (the link is opened from an inbox)."""

    def post(self, request):
        s = TokenSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = emailtokens.user_from_verify_token(s.validated_data['token'])
        if user is None:
            return Response({'detail': 'This link is invalid or has expired. Ask for a new one from your account.'}, status=400)
        if not user.email_verified:
            user.email_verified = True
            user.save(update_fields=['email_verified'])
        return Response(status=204)


class ResendVerificationView(APIView):
    """`POST`: send me a fresh verification link."""
    throttle_classes = [EmailThrottle]

    def post(self, request):
        if request.user.email_verified:
            return Response(status=204)
        if not mail_enabled():
            return Response({'detail': 'Email is not set up on this server yet.'}, status=400)
        send_verification_email(request.user)
        return Response(status=204)


class UnsubscribeView(AuthThrottleMixin, APIView):
    """`POST {token}` from the link in a digest email: stop the digests. Needs no login."""

    def post(self, request):
        s = TokenSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = emailtokens.user_from_unsubscribe_token(s.validated_data['token'])
        if user is None:
            return Response({'detail': 'This link is not valid.'}, status=400)
        if user.email_notifications:
            user.email_notifications = False
            user.save(update_fields=['email_notifications'])
        return Response(status=204)


def _failure_key(login):
    return 'loginfail:' + hashlib.sha256(login.lower().encode()).hexdigest()


class LoginView(AuthThrottleMixin, APIView):
    """Besides the per-address `auth` throttle, failed attempts are counted per *account name* (known or not, so the
    answer never reveals which exist). The address alone is not enough: behind the Next.js proxy it is whatever the
    client put in X-Forwarded-For, so a script can rotate it for free. Success clears the count. The count lives in the
    default cache (per process, like the other throttles: use a shared cache with several workers)."""

    def post(self, request):
        s = LoginSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        login = s.validated_data['login'].strip()
        key = _failure_key(login)
        if cache.get(key, 0) >= settings.LOGIN_FAILURE_LIMIT:
            # Refused before the password is looked at, so a correct guess cannot get through while locked.
            return Response({'detail': 'Too many failed sign-in attempts. Try again in a few minutes.'}, status=429,
                            headers={'Retry-After': str(settings.LOGIN_FAILURE_WINDOW)})
        user = User.objects.filter(Q(username__iexact=login) | Q(email__iexact=login)).first()
        if not user:
            check_password(s.validated_data['password'], DUMMY_HASH)  # same work as a real check: no user-enumeration timing leak
        if not user or not user.is_active or not user.check_password(s.validated_data['password']):
            if cache.add(key, 1, settings.LOGIN_FAILURE_WINDOW) is False:
                try:
                    cache.incr(key)
                except ValueError:       # expired between add and incr
                    cache.add(key, 1, settings.LOGIN_FAILURE_WINDOW)
            return Response({'detail': 'Invalid username/email or password.'}, status=401)
        cache.delete(key)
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
        # A changed password must end every other session (a stolen refresh token would otherwise outlive it for a
        # week). The browser sends its own refresh token so this device stays signed in; without one, all are revoked.
        revoke_sessions(request.user, keep=s.validated_data.get('refresh'))
        return Response(status=204)


class MeView(generics.RetrieveUpdateAPIView):
    def get_object(self):
        return self.request.user

    def get_serializer_class(self):
        return MeUpdateSerializer if self.request.method in ('PATCH', 'PUT') else MeSerializer

    @transaction.atomic
    def delete(self, request):
        """Permanently delete the account (password required). Uploaded files go with it; orders and payment records stay without the name."""
        user = request.user
        if not user.check_password(str(request.data.get('password', ''))):
            raise serializers.ValidationError({'password': ['Password is incorrect.']})
        if user.is_superuser:
            raise serializers.ValidationError({'detail': 'Superusers cannot delete themselves here.'})
        # Never orphan a community: the only admin of a group that still has other members must hand over first.
        for m in Membership.objects.filter(user=user, role=Membership.ADMIN, status=Membership.APPROVED).select_related('group'):
            others = Membership.objects.filter(group=m.group, status=Membership.APPROVED).exclude(user=user)
            if others.exists() and not others.filter(role=Membership.ADMIN).exists():
                raise serializers.ValidationError({'detail': f'You are the only admin of "{m.group.name}". '
                                                             'Promote another admin or delete the group first.'})
        hand_over_money_records(user)
        for f in (user.avatar, user.cover):
            if f:
                f.delete(save=False)
        user.delete()
        return Response(status=204)

    def update(self, request, *args, **kwargs):
        s = MeUpdateSerializer(request.user, data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        user = s.save()
        return Response(MeSerializer(user).data)


class SellerCheckView(APIView):
    """My request for the Verified seller mark. The photo is never sent back, not even to the seller."""

    def get(self, request):
        c = SellerCheck.objects.filter(user=request.user).first()
        return Response({'status': c.status if c else 'none', 'shop_name': c.shop_name if c else '', 'reason': c.reason if c else ''})

    def post(self, request):
        s = seller_check.SellerCheckInput(data=request.data)
        s.is_valid(raise_exception=True)
        seller_check.submit(request.user, **s.validated_data)
        return self.get(request)


class UserSearchView(ListWithContextMixin, generics.ListAPIView):
    serializer_class = UserWithStatusSerializer

    def get_queryset(self):
        qs = User.objects.filter(is_active=True).exclude(pk__in=friend_services.blocked_ids(self.request.user))
        q = (self.request.query_params.get('q') or '').strip()
        for token in q.split()[:4]:
            qs = qs.filter(Q(username__icontains=token) | Q(first_name__icontains=token) | Q(last_name__icontains=token))
        p = self.request.query_params
        if p.get('city'):                                  # people near you
            qs = qs.filter(city=p['city'])
        if p.get('available') in ('1', 'true'):           # ... who can take a task
            qs = qs.filter(available_now=True)
        return qs.order_by('first_name', 'username')

    def build_list_context(self, items):
        return {'status_map': friend_services.relationship_map(self.request.user, [u.pk for u in items])}


class ProfileView(APIView):
    def get(self, request, username):
        user = get_object_or_404(User, username__iexact=username, is_active=True)
        me = request.user
        # If they blocked me the profile does not exist as far as I can tell.
        if Block.objects.filter(blocker=user, blocked=me).exists():
            raise Http404
        data = ProfileSerializer(user).data
        data['friends_count'] = Friendship.objects.filter(Q(user1=user) | Q(user2=user)).count()
        from apps.reviews.services import rating_summary
        summary = rating_summary(user)
        data['rating'] = {'average': summary['average'], 'count': summary['count']}
        # Marketing and sales on the profile: how many people follow them, and what they have for sale or have sold.
        from apps.marketplace.views import listing_posts
        counts = friend_services.follow_counts(user)
        data['followers_count'], data['following_count'] = counts['followers'], counts['following']
        data['seller'] = listing_posts(me).filter(author=user).aggregate(
            listings_available=Count('pk', filter=Q(listing__status='available')), listings_sold=Count('pk', filter=Q(listing__status='sold')))
        from apps.fintech.direct.dashboard import verified_sales
        data['seller']['verified_sales'] = verified_sales(user)
        from apps.fintech.direct.trust import trust
        data['trust'] = trust(user)
        if user.pk == me.pk:
            data.update(friendship_status='self', mutual_friends_count=0, friend_request_id=None, is_following=False)
        else:
            status_ = friend_services.relationship_map(me, [user.pk]).get(user.pk, 'none')
            req_id = None
            if status_ in ('request_sent', 'request_received'):
                req = FriendRequest.objects.filter(
                    Q(sender=me, receiver=user) | Q(sender=user, receiver=me)).first()
                req_id = req.pk if req else None
            data.update(friendship_status=status_, friend_request_id=req_id,
                        is_following=Follow.objects.filter(follower=me, followee=user).exists(),
                        mutual_friends_count=friend_services.mutual_counts(me, [user.pk]).get(user.pk, 0))
        return Response(data)


class BlockView(APIView):
    def _target(self, request, username):
        target = get_object_or_404(User, username__iexact=username, is_active=True)
        # Someone who blocked you stays invisible to you.
        if Block.objects.filter(blocker=target, blocked=request.user).exists():
            raise Http404
        return target

    def post(self, request, username):
        target = self._target(request, username)
        try:
            friend_services.block_user(request.user, target)
        except ValueError as e:
            raise serializers.ValidationError({'detail': str(e)})
        return Response(status=204)

    def delete(self, request, username):
        friend_services.unblock_user(request.user, self._target(request, username))
        return Response(status=204)


class BlockedListView(generics.ListAPIView):
    serializer_class = MiniUserSerializer

    def get_queryset(self):
        return User.objects.filter(blocks_received__blocker=self.request.user).order_by('-blocks_received__id')


def revoke_sessions(user, keep=None):
    """Blacklist every outstanding refresh token so all devices must log in again. `keep` is a refresh token string whose
    session survives, but only if it really belongs to `user` and is still valid (anyone else's, or junk, keeps nothing)."""
    keep_jti = None
    if keep:
        try:
            token = RefreshToken(keep)
            if str(token.get('user_id')) == str(user.pk):
                keep_jti = token['jti']
        except TokenError:
            pass
    tokens = OutstandingToken.objects.filter(user=user)
    if keep_jti:
        tokens = tokens.exclude(jti=keep_jti)
    for t in tokens:
        BlacklistedToken.objects.get_or_create(token=t)


class PasswordResetRequestView(AuthThrottleMixin, APIView):
    def post(self, request):
        s = PasswordResetRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        user = User.objects.filter(email__iexact=s.validated_data['email'], is_active=True).first()
        if user:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)   # single-use: changes when the password changes
            link = f"{settings.FRONTEND_URL}/reset-password?uid={uid}&token={token}"
            # Through the configured backend (the console in development, SMTP once credentials are set). A mail-server failure is
            # logged and swallowed: the answer must be the same 204 whether or not the address exists or the email could go out.
            send_email(
                user.email, 'Reset your Hubbly password',
                f"Hi {user.first_name or user.username},\n\nUse this link to choose a new password "
                f"(valid for 1 hour):\n{link}\n\nIf you did not ask for this, ignore this email.", require_enabled=False)
        return Response(status=204)   # identical answer whether or not the email exists


class PasswordResetConfirmView(AuthThrottleMixin, APIView):
    INVALID = {'detail': 'This reset link is invalid or has expired.'}

    def post(self, request):
        s = PasswordResetConfirmSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        d = s.validated_data
        try:
            user = User.objects.get(pk=force_str(urlsafe_base64_decode(d['uid'])), is_active=True)
        except (ValueError, TypeError, OverflowError, User.DoesNotExist):
            return Response(self.INVALID, status=400)
        if not default_token_generator.check_token(user, d['token']):
            return Response(self.INVALID, status=400)
        try:
            password_validation.validate_password(d['new_password'], user)
        except DjangoValidationError as e:
            raise serializers.ValidationError({'new_password': list(e.messages)})
        user.set_password(d['new_password'])
        user.save(update_fields=['password'])
        revoke_sessions(user)
        return Response(status=204)


class AccountExportView(APIView):
    """GDPR-style data portability: everything the user created, as one JSON download."""

    def get(self, request):
        from apps.chat.models import Message
        from apps.posts.models import Comment, Post, Reaction, SavedPost
        from apps.posts.serializers import listing_dict
        u = request.user
        data = {
            'profile': MeSerializer(u).data,
            'posts': [{'id': p.id, 'kind': p.kind, 'content': p.content, 'privacy': p.privacy,
                       'group_id': p.group_id, 'created_at': p.created_at,
                       'media': [m.file.url for m in p.media.all()], 'listing': listing_dict(p)}
                      for p in Post.objects.filter(author=u).select_related('listing').prefetch_related('media')],
            'comments': list(Comment.objects.filter(author=u).values('id', 'post_id', 'content', 'created_at')),
            'reactions': list(Reaction.objects.filter(user=u).values('post_id', 'type', 'created_at')),
            'saved_post_ids': list(SavedPost.objects.filter(user=u).values_list('post_id', flat=True)),
            'friends': list(User.objects.filter(friend_services.friend_q('pk', u)).values_list('username', flat=True)),
            'following': list(User.objects.filter(pk__in=friend_services.following_ids(u)).values_list('username', flat=True)),
            'blocked': list(User.objects.filter(blocks_received__blocker=u).values_list('username', flat=True)),
            'jobs': list(u.jobs_posted.values('id', 'title', 'details', 'pay', 'kind', 'city', 'area', 'created_at')),
            'tasks': list(u.tasks_posted.values('id', 'title', 'details', 'budget', 'currency', 'city', 'area', 'status', 'created_at')),
            'groups': list(Membership.objects.filter(user=u).values('group__name', 'role', 'status')),
            'messages_sent': [{'conversation_id': m.conversation_id, 'content': m.content, 'image': m.image.url if m.image else None, 'created_at': m.created_at}
                              for m in Message.objects.filter(sender=u, kind=Message.TEXT)],
        }
        resp = Response(data)
        resp['Content-Disposition'] = f'attachment; filename="hubbly-data-{u.username}.json"'
        return resp
