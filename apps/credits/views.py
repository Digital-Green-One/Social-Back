import logging
import random
import uuid

from django.conf import settings
from django.db.models import Count, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.marketplace.models import Listing
from apps.marketplace.views import listing_posts
from apps.posts.models import Post
from apps.posts.selectors import annotate_posts
from apps.posts.serializers import PostSerializer

from . import ledger, services
from . import serializers as s
from .models import CreditAccount, CreditEntry, TopUp

log = logging.getLogger('apps.credits')


def _config():
    return {'topup': {'min': settings.CREDITS_TOPUP_MIN, 'max': settings.CREDITS_TOPUP_MAX, 'max_balance': settings.CREDITS_MAX_BALANCE},
            'boost_prices': [{'days': d, 'credits': c} for d, c in sorted(services.prices().items())]}


class MyCreditsView(APIView):
    """The Credits page: balance, the open top-up (if any) and recent history."""

    def get(self, request):
        if not services.enabled():
            return Response({'enabled': False, 'balance': 0, 'pending': None, 'entries': []})
        services.expire_stale(request.user)
        pending = TopUp.objects.filter(user=request.user, status=TopUp.PENDING).first()
        if pending is not None:
            try:
                pending = services.refresh(pending)
            except Exception:           # a slow payments service must not stop the page loading
                log.info('refresh failed for top-up %s', pending.pk, exc_info=True)
        pending = pending if pending is not None and pending.status == TopUp.PENDING else None
        entries = CreditEntry.objects.filter(user=request.user)[:30]
        return Response({'enabled': True, 'balance': ledger.balance(request.user), **_config(),
                         'pending': s.TopUpSerializer(pending).data if pending else None, 'entries': s.EntrySerializer(entries, many=True).data})


class TopUpCreateView(APIView):
    def post(self, request):
        ser = s.AmountInput(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(s.TopUpSerializer(services.start_topup(request.user, ser.validated_data['amount'])).data, status=201)


def _mine(request, pk):
    t = TopUp.objects.select_related('user').filter(pk=pk).first()
    if t is None or t.user_id != request.user.pk:
        raise NotFound()
    return t


class TopUpDetailView(APIView):
    def get(self, request, pk):
        return Response(s.TopUpSerializer(services.refresh(_mine(request, pk))).data)


class TopUpClaimView(APIView):
    def post(self, request, pk):
        t = _mine(request, pk)
        ser = s.ClaimInput(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(s.TopUpSerializer(services.claim(t, request.user, ser.validated_data['trx_id'], ser.validated_data['sender_phone'])).data)


class BoostView(APIView):
    """GET: can I boost this listing and what would it cost; POST: boost it."""

    def _listing(self, request, post_id):
        post = get_object_or_404(listing_posts(request.user).select_related('listing', 'author'), pk=post_id)
        if post.author_id != request.user.pk:
            raise PermissionDenied('Only the seller can boost this listing.')
        return post.listing

    def get(self, request, post_id):
        listing = self._listing(request, post_id)
        if not services.enabled():
            return Response({'enabled': False})
        return Response({'enabled': True, 'balance': ledger.balance(request.user), **_config(), **services.boost_status(listing),
                         'can_boost': listing.status == Listing.AVAILABLE})

    def post(self, request, post_id):
        listing = self._listing(request, post_id)
        ser = s.BoostInput(data=request.data)
        ser.is_valid(raise_exception=True)
        boost = services.buy_boost(request.user, listing, ser.validated_data['days'], ser.validated_data['request_id'])
        return Response({'boost': s.BoostSerializer(boost).data, 'balance': ledger.balance(request.user), **services.boost_status(listing)}, status=201)


class SponsoredView(APIView):
    """A few listings that people paid to feature, picked at random from those running now. Built from the same visibility rules as
    every listing list (blocks, moderation), in a constant number of queries. Always labelled "Sponsored" by the page."""

    def get(self, request):
        if not services.enabled():
            return Response({'results': []})
        qs = listing_posts(request.user).filter(listing__status=Listing.AVAILABLE, listing__boosts__ends_at__gt=timezone.now())
        category = request.query_params.get('category')
        if category:
            qs = qs.filter(listing__category=category)
        ids = list(qs.order_by().values_list('pk', flat=True).distinct()[:200])
        picked = random.sample(ids, min(settings.SPONSORED_COUNT, len(ids)))
        posts = {p.pk: p for p in annotate_posts(Post.objects.filter(pk__in=picked), request.user)}
        ordered = [posts[i] for i in picked if i in posts]
        return Response({'results': PostSerializer(ordered, many=True, context={'request': request}).data})


# ---- staff ----------------------------------------------------------------------------------------------------------------------
class StaffView(APIView):
    permission_classes = [IsAdminUser]       # is_staff; anonymous 401, others 403


class StaffSummaryView(StaffView):
    def get(self, request):
        agg = CreditAccount.objects.aggregate(total=Sum('balance'), n=Count('pk'))
        return Response({'enabled': services.enabled(), 'outstanding': agg['total'] or 0, 'accounts': agg['n'],
                         'negative': CreditAccount.objects.filter(balance__lt=0).count(),
                         'pending_topups': services.waiting().count(), 'reconciles': not ledger.mismatches()})


class StaffTopUpsView(StaffView):
    def get(self, request):
        status = request.query_params.get('status', TopUp.PENDING)
        if status == TopUp.PENDING:           # the default view hides abandoned ones; ?all=1 shows them too
            qs = services.waiting(include_stale=request.query_params.get('all') in ('1', 'true')).select_related('user').order_by('-id')
        else:
            qs = TopUp.objects.select_related('user').order_by('-id')
            if status in TopUp.STATUSES:
                qs = qs.filter(status=status)
        return Response({'results': s.TopUpSerializer(qs[:100], many=True).data})


class StaffTopUpConfirmView(StaffView):
    def post(self, request, pk):
        t = get_object_or_404(TopUp.objects.select_related('user'), pk=pk)
        return Response(s.TopUpSerializer(services.staff_confirm(t, request.user)).data)


class StaffSmsView(StaffView):
    def post(self, request):
        ser = s.SmsInput(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(services.import_sms(ser.validated_data['text']))


class StaffAdjustView(StaffView):
    """Give or take credit by hand (a goodwill refund, a correction). Always with a note, always recorded with who did it."""

    def post(self, request):
        ser = s.AdjustInput(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        user = get_object_or_404(User, pk=d['user_id'], is_active=True)
        entry, _ = ledger.post(user, d['amount'], CreditEntry.ADJUST, f'adjust:{uuid.uuid4().hex}', by=request.user, note=d['note'], floor=False)
        return Response(s.EntrySerializer(entry).data, status=201)
