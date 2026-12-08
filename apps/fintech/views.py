from django.conf import settings
from django.db.models import Count, Sum
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from . import ledger, providers, services
from . import serializers as s
from .models import Account, Entry, Intent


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
                         'providers': providers.available(), 'entries': s.EntrySerializer(entries, many=True).data,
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
