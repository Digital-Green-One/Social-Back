import logging
import random
import uuid

from django.http import HttpResponseRedirect, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Q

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

from apps.fintech import providers
from apps.fintech.providers import ProviderError

from . import ledger, services
from . import serializers as s
from .models import CreditAccount, CreditEntry, TopUp

log = logging.getLogger('apps.credits')


def _config():
    return {'sms': services.sms_route(), 'gateways': services.gateways(), 'practice': not providers.live(),
            'topup': {'min': settings.CREDITS_TOPUP_MIN, 'max': settings.CREDITS_TOPUP_MAX, 'max_balance': settings.CREDITS_MAX_BALANCE},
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
        d = ser.validated_data
        if d['method'] == 'gateway':
            t = services.start_gateway_topup(request.user, d['amount'], d['provider'])
        else:
            t = services.start_topup(request.user, d['amount'])
        return Response(s.TopUpSerializer(t).data, status=201)


def _mine(request, pk):
    t = TopUp.objects.select_related('user').filter(pk=pk).first()
    if t is None or t.user_id != request.user.pk:
        raise NotFound()
    return t


class TopUpDetailView(APIView):
    def get(self, request, pk):
        return Response(s.TopUpSerializer(services.refresh(_mine(request, pk))).data)


class TopUpCancelView(APIView):
    def post(self, request, pk):
        return Response(s.TopUpSerializer(services.cancel(_mine(request, pk), request.user)).data)


class PracticePayView(APIView):
    """Practice mode only: play the person paying (or failing to pay) at the practice gateway."""

    def post(self, request, pk):
        t = _mine(request, pk)
        ser = s.PracticeInput(data=request.data)
        ser.is_valid(raise_exception=True)
        if providers.live() or t.method != TopUp.VIA_GATEWAY or t.status != TopUp.PENDING or not providers.REGISTRY[t.provider].practice_only:
            raise NotFound()
        providers.get(t.provider).simulate(t, ser.validated_data['outcome'])
        return Response(s.TopUpSerializer(services.refresh(t)).data)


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


class TaskBoostView(APIView):
    """GET: can I boost this task and what would it cost; POST: boost it. Only the poster."""

    def _task(self, request, pk):
        from apps.marketplace import tasks as task_rules
        t = get_object_or_404(task_rules.visible(request.user), pk=pk)
        if t.poster_id != request.user.pk:
            raise PermissionDenied('Only the person who posted this task can boost it.')
        return t

    def get(self, request, pk):
        t = self._task(request, pk)
        if not services.enabled():
            return Response({'enabled': False})
        return Response({'enabled': True, 'balance': ledger.balance(request.user), **_config(), **services.task_boost_status(t), 'can_boost': t.status == 'open'})

    def post(self, request, pk):
        t = self._task(request, pk)
        ser = s.BoostInput(data=request.data)
        ser.is_valid(raise_exception=True)
        t = services.buy_task_boost(request.user, t, ser.validated_data['days'], ser.validated_data['request_id'])
        return Response({'balance': ledger.balance(request.user), **services.task_boost_status(t)}, status=201)


class SponsoredTasksView(APIView):
    """A few open tasks people paid to boost, picked at random (`?city=` narrows it), built from the usual task visibility rules."""

    def get(self, request):
        from apps.marketplace import tasks as task_rules
        from apps.marketplace.task_api import TaskSerializer, _my_bids, _with_context
        if not services.enabled():
            return Response({'results': []})
        qs = task_rules.visible(request.user).filter(status='open', boosted_until__gt=timezone.now())
        if request.query_params.get('city'):
            qs = qs.filter(city=request.query_params['city'])
        ids = list(qs.order_by().values_list('pk', flat=True)[:200])
        picked = random.sample(ids, min(settings.SPONSORED_COUNT, len(ids)))
        rows = list(_with_context(request, task_rules.visible(request.user).filter(pk__in=picked)))
        return Response({'results': TaskSerializer(rows, many=True, context={'request': request, 'my_bids': _my_bids(request, rows)}).data})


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


class StaffTopUpRefundView(StaffView):
    def post(self, request, pk):
        t = get_object_or_404(TopUp.objects.select_related('user'), pk=pk)
        return Response(s.TopUpSerializer(services.refund_topup(t, request.user)).data)


class StaffTopUpReverseView(StaffView):
    def post(self, request, pk):
        t = get_object_or_404(TopUp.objects.select_related('user'), pk=pk)
        return Response(s.TopUpSerializer(services.reverse_topup(t, request.user)).data)


class StaffSmsKeyView(StaffView):
    """The key the platform's own phone uses to forward its payment messages (so credit top-ups need nobody to paste). Same shape as a seller's."""

    def _status(self, key=None):
        from apps.fintech.models import SmsKey
        k = SmsKey.objects.filter(user=services.platform()).first()
        out = {'enabled': services.enabled(), 'has_key': k is not None, 'hint': k.hint if k else '', 'created_at': k.created_at if k else None,
               'last_used_at': k.last_used_at if k else None, 'hook_url': f'{settings.API_PUBLIC_URL}/api/fintech/direct/sms-hook/',
               'header': 'X-Hubbly-Key', 'senders': settings.FINTECH_SMS_SENDERS}
        if key:
            out['key'] = key
        return out

    def get(self, request):
        return Response(self._status())

    def post(self, request):
        from apps.fintech.direct import keys
        services.require_enabled()
        return Response(self._status(keys.create(services.platform())), status=201)

    def delete(self, request):
        from apps.fintech.direct import keys
        keys.revoke(services.platform())
        return Response(self._status())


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


# ---- the gateway's own calls (no sign-in: they come from the gateway and the person's browser coming back) --------------------------
def _find(key: str):
    return TopUp.objects.filter(method=TopUp.VIA_GATEWAY).filter(Q(ref=key) | Q(provider_ref=key)).first()


@csrf_exempt
def gateway_return(request, ref, outcome):
    """The person's browser coming back from the gateway's page (it POSTs here from another site, so no cookie or token is involved). Nothing
    in the request is believed: we ask the gateway what happened, then send the person on to their Credits page."""
    t = _find(ref)
    if t is not None:
        try:
            services.settle_gateway(t)
        except Exception:
            log.info('gateway return check failed for top-up %s', t.pk, exc_info=True)       # the Credits page asks again
    return HttpResponseRedirect(f'{settings.FRONTEND_URL}/credits?topup={ref}', status=303)


@csrf_exempt
def gateway_ipn(request, provider):
    """The gateway's server-to-server notice. It only names a payment; whether it happened is decided by asking the gateway."""
    if request.method != 'POST':
        return JsonResponse({'detail': 'POST only.'}, status=405)
    try:
        prov = providers.get(provider)
        if prov.practice_only:
            return JsonResponse({'detail': 'Unknown provider.'}, status=404)
        _, key = prov.parse_webhook(request.body, request.headers)
    except ProviderError:
        return JsonResponse({'detail': 'Bad event.'}, status=400)
    except Exception:
        return JsonResponse({'detail': 'Unknown provider.'}, status=404)
    t = _find(key)
    if t is None:
        return JsonResponse({'result': 'unknown'})
    try:
        services.settle_gateway(t)
    except Exception:
        return JsonResponse({'detail': 'Try again.'}, status=503)        # not acknowledged: the gateway sends it again
    return JsonResponse({'result': 'ok'})
