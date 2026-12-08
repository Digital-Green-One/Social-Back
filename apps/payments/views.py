import json
import logging

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.marketplace.models import Listing
from apps.marketplace.views import listing_posts

from . import client as pay_client
from . import serializers as s
from . import services
from .models import Payment, PaymentProfile

log = logging.getLogger('apps.payments')


def _payment_for(request, pk):
    """A payment is visible to its buyer and its seller, nobody else (a stranger gets the same 404 as a missing id)."""
    p = Payment.objects.select_related('listing__post__author', 'buyer').filter(pk=pk).first()
    if p is None or request.user.pk not in (p.buyer_id, p.listing.post.author_id):
        raise NotFound()
    return p


class SellerProfileView(APIView):
    """GET / PUT the numbers buyers pay to."""

    def get(self, request):
        p = PaymentProfile.objects.filter(user=request.user).first()
        return Response({'enabled': services.enabled(), **(s.ProfileSerializer(p).data if p else {'bkash_number': '', 'nagad_number': ''})})

    def put(self, request):
        ser = s.SellerNumbersInput(data=request.data)
        ser.is_valid(raise_exception=True)
        p = services.set_seller_numbers(request.user, ser.validated_data['bkash_number'], ser.validated_data['nagad_number'])
        return Response({'enabled': True, **s.ProfileSerializer(p).data})


class SellerSmsView(APIView):
    def post(self, request):
        ser = s.SmsInput(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(services.import_sms(request.user, ser.validated_data['text']))


class ListingPaymentsView(APIView):
    """GET: what the listing page needs. The buyer sees their own payment; the seller sees every payment on the listing."""

    def get(self, request, post_id):
        post = get_object_or_404(listing_posts(request.user).select_related('listing', 'author'), pk=post_id)
        listing, seller = post.listing, post.author
        base = {'enabled': services.enabled(), 'currency': settings.PAY_CURRENCY}
        if not services.enabled():
            return Response({**base, 'can_pay': False, 'payments': []})
        if seller.pk == request.user.pk:
            qs = Payment.objects.filter(listing=listing).select_related('listing', 'buyer').order_by('-id')[:20]
            has_profile = PaymentProfile.objects.filter(user=seller, linked_at__isnull=False).exists()
            return Response({**base, 'can_pay': False, 'is_seller': True, 'seller_ready': has_profile, 'payments': s.PaymentSerializer(qs, many=True).data})
        mine = Payment.objects.filter(listing=listing, buyer=request.user).exclude(status=Payment.CANCELLED).select_related('listing', 'buyer').first()
        if mine is not None and mine.status == Payment.PENDING:
            try:
                mine = services.refresh(mine)
            except Exception:       # the status is a convenience here; the page must still load when the service is slow
                log.info('refresh failed for payment %s', mine.pk, exc_info=True)
        ready = PaymentProfile.objects.filter(user=seller, linked_at__isnull=False).exists()
        can_pay = (listing.status == Listing.AVAILABLE and listing.currency == settings.PAY_CURRENCY and ready)
        return Response({**base, 'can_pay': can_pay, 'is_seller': False, 'seller_ready': ready,
                         'payments': [s.PaymentSerializer(mine).data] if mine else []})


class CheckoutView(APIView):
    def post(self, request, post_id):
        post = get_object_or_404(listing_posts(request.user).select_related('listing', 'author'), pk=post_id)
        payment = services.checkout(post.listing, request.user)
        return Response(s.PaymentSerializer(payment).data, status=201)


class PaymentDetailView(APIView):
    def get(self, request, pk):
        p = _payment_for(request, pk)
        if p.status == Payment.PENDING:
            p = services.refresh(p)
        return Response(s.PaymentSerializer(p).data)


class ClaimView(APIView):
    def post(self, request, pk):
        p = _payment_for(request, pk)
        ser = s.ClaimInput(data=request.data)
        ser.is_valid(raise_exception=True)
        p = services.claim(p, request.user, ser.validated_data['trx_id'], ser.validated_data['sender_phone'])
        return Response(s.PaymentSerializer(p).data)


class ConfirmView(APIView):
    def post(self, request, pk):
        p = _payment_for(request, pk)
        return Response(s.PaymentSerializer(services.confirm_by_seller(p, request.user)).data)


@csrf_exempt
def webhook(request):
    """The payments service's signed events (order.paid, order.payment_reversed). No login: the signature over the raw bytes is the
    credential. A bad signature answers 401 with nothing else; everything verified answers 200 so the service stops retrying."""
    if request.method != 'POST':
        return JsonResponse({'detail': 'POST only.'}, status=405)
    body = request.body
    if not pay_client.verify_webhook(settings.PAY_WEBHOOK_SECRET, body, request.headers.get('X-PayMatch-Signature')):
        return JsonResponse({'detail': 'Bad signature.'}, status=401)
    try:
        event = json.loads(body)
    except ValueError:
        return JsonResponse({'detail': 'Not JSON.'}, status=400)
    event.setdefault('id', request.headers.get('X-PayMatch-Event-Id', ''))
    result = services.handle_event(event)
    log.info('payments webhook %s -> %s', event.get('type'), result)
    return JsonResponse({'result': result})
