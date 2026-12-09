import json

from django.conf import settings
from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.marketplace.views import listing_posts

from . import ledger, orders, providers, services
from . import serializers as s
from .models import Account, Entry, FintechProfile, Intent, Order, WebhookReceipt
from .providers import ProviderError


def _mine(request, pk):
    i = Intent.objects.filter(pk=pk).first()
    if i is None or i.user_id != request.user.pk:
        raise NotFound()
    return i


class WalletView(APIView):
    """Everything the wallet page needs: balance, rules, recent history, and the payment in progress (settled first, so it is current)."""

    def get(self, request):
        if not services.enabled():
            return Response({'enabled': False})
        for i in Intent.objects.filter(user=request.user, status=Intent.PENDING)[:3]:
            try:
                services.settle(i)
            except Exception:          # a slow provider must not stop the page loading
                pass
        acct = ledger.wallet(request.user)
        entries = Entry.objects.filter(account=acct).select_related('journal')[:30]
        open_ = Intent.objects.filter(user=request.user, status=Intent.PENDING)[:3]
        return Response({'enabled': True, 'mode': settings.FINTECH_MODE, 'currency': acct.currency, 'balance': str(acct.balance),
                         'limits': {'min': settings.FINTECH_TOPUP_MIN, 'max': settings.FINTECH_TOPUP_MAX, 'max_balance': settings.FINTECH_MAX_BALANCE},
                         'practice': orders.opted_in(request.user), 'providers': providers.available(), 'entries': s.EntrySerializer(entries, many=True).data,
                         'open': s.IntentSerializer(open_, many=True).data})


class TopUpCreateView(APIView):
    def post(self, request):
        ser = s.TopUpInput(data=request.data)
        ser.is_valid(raise_exception=True)
        i = services.start_topup(request.user, ser.validated_data['amount'], ser.validated_data['provider'])
        return Response(s.IntentSerializer(i).data, status=201)


class TopUpDetailView(APIView):
    def get(self, request, pk):
        i = _mine(request, pk)
        return Response(s.IntentSerializer(services.settle(i)).data)


class TopUpCancelView(APIView):
    def post(self, request, pk):
        return Response(s.IntentSerializer(services.cancel(_mine(request, pk), request.user)).data)


class PracticePayView(APIView):
    """Practice mode only: play the person at the provider's checkout, paying or failing. Then settle exactly as a real payment would."""

    def post(self, request, pk):
        if not services.enabled() or settings.FINTECH_MODE != 'practice':
            raise PermissionDenied('Practice payments are not available.')
        i = _mine(request, pk)
        ser = s.PracticeInput(data=request.data)
        ser.is_valid(raise_exception=True)
        provider = providers.get(i.provider)
        if not provider.practice_only:
            raise PermissionDenied('This payment is not a practice payment.')
        provider.simulate(i, ser.validated_data['outcome'])
        return Response(s.IntentSerializer(services.settle(i)).data)


class StaffSummaryView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        wallets = Account.objects.filter(kind=Account.WALLET)
        agg = wallets.aggregate(total=Sum('balance'), n=Count('pk'))
        problems = ledger.mismatches()
        return Response({'enabled': services.enabled(), 'mode': settings.FINTECH_MODE, 'wallets_total': str(ledger.q(agg['total'] or 0)), 'wallets': agg['n'],
                         'pending_intents': Intent.objects.filter(status=Intent.PENDING).count(), 'books_ok': not problems, 'problems': problems[:20]})


# ---- practice opt-in and orders ----------------------------------------------------------------------------------------------------
class ProfileView(APIView):
    def put(self, request):
        ser = s.ProfileInput(data=request.data)
        ser.is_valid(raise_exception=True)
        p = orders.set_practice(request.user, ser.validated_data['practice'])
        return Response({'practice': p.practice})


class ListingBuyView(APIView):
    """GET: can I buy this with the wallet (and if not, why). POST: buy it."""

    def _listing(self, request, post_id):
        return get_object_or_404(listing_posts(request.user).select_related('listing', 'author'), pk=post_id).listing

    def get(self, request, post_id):
        listing = self._listing(request, post_id)
        if not services.enabled():
            return Response({'enabled': False})
        why = orders.refusal(listing, request.user)
        mine = Order.objects.filter(listing=listing, funding=Order.WALLET).filter(Q(buyer=request.user) | Q(seller=request.user)).select_related('buyer', 'seller', 'listing').first()
        if mine is not None:
            orders.apply_deadline(mine)
            mine.refresh_from_db()
        from apps.marketplace import offers as offer_rules
        return Response({'enabled': True, 'practice': orders.practice_mode(), 'can_buy': why is None, 'reason': why, 'currency': settings.FINTECH_CURRENCY,
                         'amount': str(ledger.q(offer_rules.agreed_price(listing, request.user))), 'balance': str(ledger.balance(request.user)),
                         'order': s.OrderSerializer(mine, context={'request': request}).data if mine else None})

    def post(self, request, post_id):
        listing = self._listing(request, post_id)
        ser = s.BuyInput(data=request.data)
        ser.is_valid(raise_exception=True)
        o = orders.place(request.user, listing, ser.validated_data['request_id'])
        return Response(s.OrderSerializer(o, context={'request': request}).data, status=201)


def _order_for(request, pk):
    o = Order.objects.select_related('buyer', 'seller', 'listing__post').filter(pk=pk, funding=Order.WALLET).first()   # direct orders have their own endpoints
    if o is None or (request.user.pk not in (o.buyer_id, o.seller_id) and not request.user.is_staff):
        raise NotFound()
    return o


class OrderListView(APIView):
    def get(self, request):
        orders.apply_due(Order.objects.filter(Q(buyer=request.user) | Q(seller=request.user)))
        qs = Order.objects.filter(funding=Order.WALLET).filter(Q(buyer=request.user) | Q(seller=request.user)).select_related('buyer', 'seller', 'listing')[:50]
        return Response({'results': s.OrderSerializer(qs, many=True, context={'request': request}).data})


class OrderDetailView(APIView):
    def get(self, request, pk):
        o = orders.apply_deadline(_order_for(request, pk))
        return Response(s.OrderSerializer(Order.objects.select_related('buyer', 'seller', 'listing').get(pk=o.pk), context={'request': request}).data)


class OrderActionView(APIView):
    ACTIONS = {'ship': orders.ship, 'confirm': orders.confirm, 'cancel': orders.cancel}

    def post(self, request, pk, action):
        if action not in (*self.ACTIONS, 'dispute'):
            raise NotFound()
        o = _order_for(request, pk)
        if action == 'dispute':
            ser = s.DisputeInput(data=request.data)
            ser.is_valid(raise_exception=True)
            o = orders.dispute(o, request.user, ser.validated_data['reason'])
        else:
            o = self.ACTIONS[action](o, request.user)
        return Response(s.OrderSerializer(Order.objects.select_related('buyer', 'seller', 'listing').get(pk=o.pk), context={'request': request}).data)


class StaffDisputesView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        qs = Order.objects.filter(status=Order.DISPUTED).select_related('buyer', 'seller', 'listing').order_by('id')[:100]
        return Response({'results': s.OrderSerializer(qs, many=True, context={'request': request}).data})


class StaffResolveView(APIView):
    permission_classes = [IsAdminUser]

    def post(self, request, pk):
        ser = s.ResolveInput(data=request.data)
        ser.is_valid(raise_exception=True)
        o = orders.resolve(get_object_or_404(Order, pk=pk, funding=Order.WALLET), request.user, ser.validated_data['outcome'], ser.validated_data['note'])
        return Response(s.OrderSerializer(Order.objects.select_related('buyer', 'seller', 'listing').get(pk=o.pk), context={'request': request}).data)


@csrf_exempt
def webhook(request, provider):
    """A provider's signed event. The signature only proves who is calling; the payload's own status and amount are never believed: we
    look the payment up and ask the provider (server to server) what really happened. The receipt is written after success, so an event
    that crashed is retried instead of being dropped."""
    if request.method != 'POST':
        return JsonResponse({'detail': 'POST only.'}, status=405)
    try:
        prov = providers.get(provider)
        if not (prov.practice_only or prov.custody):
            return JsonResponse({'detail': 'Unknown provider.'}, status=404)        # a gateway's events belong to credits, not to a wallet
        event_id, provider_ref = prov.parse_webhook(request.body, request.headers)
    except ProviderError:
        return JsonResponse({'detail': 'Bad signature.'}, status=401)
    except Exception:
        return JsonResponse({'detail': 'Unknown provider.'}, status=404)
    if WebhookReceipt.objects.filter(provider=provider, event_id=event_id).exists():
        return JsonResponse({'result': 'duplicate'})
    intent = Intent.objects.filter(provider=provider, provider_ref=provider_ref).first()
    result = 'unknown'
    if intent is not None:
        try:
            services.settle(intent)
            result = 'settled'
        except Exception:
            return JsonResponse({'detail': 'Try again.'}, status=503)       # not acknowledged: the provider retries
    WebhookReceipt.objects.get_or_create(provider=provider, event_id=event_id)
    return JsonResponse({'result': result})
