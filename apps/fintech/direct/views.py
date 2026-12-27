from django.conf import settings
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import NotFound
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.fintech.models import Order
from apps.marketplace import offers as offer_rules
from apps.marketplace.views import listing_posts

from apps.core.throttles import KeyedThrottle
from apps.fintech.models import SmsKey

from . import claims, dashboard, delivery, engine, keys, receipts, reports, sales
from .serializers import AddressInput, ClaimInput, HandoverInput, PayInput, ShipInput, OrderReportSerializer, ReportInput, ResolveReportInput, DirectOrderSerializer, SellerNumbersInput, SmsInput


def _ser(request, orders, many=False):
    """The claim state of an order is a statement about ITS buyer's payment, computed from ITS seller's records only; both parties see it."""
    items = list(orders) if many else [orders]
    states = {}
    for seller_id in {o.seller_id for o in items}:
        mine = [o for o in items if o.seller_id == seller_id]
        states.update(claims.claim_states(seller_id, mine))
    return DirectOrderSerializer(orders, many=many, context={'request': request, 'states': states}).data


def _order_for(request, pk):
    """Visible to its buyer and its seller, nobody else (a stranger gets the same 404 as a missing id)."""
    o = Order.objects.select_related('buyer', 'seller', 'listing__post').filter(pk=pk, funding=Order.DIRECT).first()
    if o is None or request.user.pk not in (o.buyer_id, o.seller_id):
        raise NotFound()
    return o


class SellerView(APIView):
    """GET / PUT the numbers buyers pay to."""

    def get(self, request):
        return Response({'enabled': sales.enabled(), 'bkash_number': sales.seller_numbers(request.user)['bkash'],
                         'nagad_number': sales.seller_numbers(request.user)['nagad']})

    def put(self, request):
        ser = SellerNumbersInput(data=request.data)
        ser.is_valid(raise_exception=True)
        p = sales.set_numbers(request.user, ser.validated_data['bkash_number'], ser.validated_data['nagad_number'])
        return Response({'enabled': True, 'bkash_number': p.bkash_number, 'nagad_number': p.nagad_number})


class SummaryView(APIView):
    """The seller's money page: totals, payments waiting for their message, recent sales and unmatched payment messages."""

    def get(self, request):
        waiting, sold = dashboard.waiting(request.user), dashboard.recent_sales(request.user)
        ctx = {'request': request, 'states': sales.states(request.user, waiting + sold)}
        return Response({**dashboard.summary(request.user),
                         'waiting': DirectOrderSerializer(waiting, many=True, context=ctx).data,
                         'sales': DirectOrderSerializer(sold, many=True, context=ctx).data})


class SellerSmsView(APIView):
    def post(self, request):
        ser = SmsInput(data=request.data)
        ser.is_valid(raise_exception=True)
        return Response(sales.import_sms(request.user, ser.validated_data['text']))


class ListingView(APIView):
    """What the listing page needs. The buyer sees their own order; the seller sees the orders on the listing (with claim states)."""

    def get(self, request, post_id):
        post = get_object_or_404(listing_posts(request.user).select_related('listing', 'author'), pk=post_id)
        listing, seller = post.listing, post.author
        base = {'enabled': sales.enabled(), 'currency': settings.FINTECH_CURRENCY}
        if not sales.enabled():
            return Response({**base, 'can_pay': False, 'orders': []})
        nums = sales.seller_numbers(seller)
        ready = bool(nums['bkash'] or nums['nagad'])
        if seller.pk == request.user.pk:
            qs = (Order.objects.filter(listing=listing, funding=Order.DIRECT).exclude(status=Order.CANCELLED)
                  .select_related('buyer', 'seller', 'listing__post').order_by('-id')[:20])
            return Response({**base, 'can_pay': False, 'is_seller': True, 'seller_ready': ready, 'orders': _ser(request, qs, many=True)})
        why = sales.refusal(listing, request.user)
        mine = (Order.objects.filter(listing=listing, buyer=request.user, funding=Order.DIRECT, status__in=[Order.AWAITING, Order.PAID])
                .select_related('buyer', 'seller', 'listing__post').first())
        return Response({**base, 'can_pay': why is None, 'reason': why, 'is_seller': False, 'seller_ready': ready,
                         'amount': str(offer_rules.agreed_price(listing, request.user)), 'orders': [_ser(request, mine)] if mine else []})


class PayView(APIView):
    def post(self, request, post_id):
        post = get_object_or_404(listing_posts(request.user).select_related('listing', 'author'), pk=post_id)
        ser = PayInput(data=request.data)
        ser.is_valid(raise_exception=True)
        o = sales.place(post.listing, request.user, ser.validated_data['quantity'])
        return Response(_ser(request, Order.objects.select_related('buyer', 'seller', 'listing__post').get(pk=o.pk)), status=201)


class OrderDetailView(APIView):
    def get(self, request, pk):
        return Response(_ser(request, _order_for(request, pk)))


class ClaimView(APIView):
    def post(self, request, pk):
        o = _order_for(request, pk)
        ser = ClaimInput(data=request.data)
        ser.is_valid(raise_exception=True)
        o = sales.claim(o, request.user, ser.validated_data['trx_id'], ser.validated_data['sender_phone'])
        return Response(_ser(request, _order_for(request, o.pk)))


class ConfirmView(APIView):
    def post(self, request, pk):
        o = sales.confirm_by_seller(_order_for(request, pk), request.user)
        return Response(_ser(request, _order_for(request, o.pk)))


class HandoverView(APIView):
    """The seller types the code the buyer read out at the handover."""

    def post(self, request, pk):
        ser = HandoverInput(data=request.data)
        ser.is_valid(raise_exception=True)
        o = sales.confirm_with_code(_order_for(request, pk), request.user, ser.validated_data['code'])
        return Response(_ser(request, _order_for(request, o.pk)))


class AddressView(APIView):
    """The buyer says where to send it (all blank removes it)."""

    def post(self, request, pk):
        ser = AddressInput(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        o = delivery.set_address(_order_for(request, pk), request.user, d['name'], d['phone'], d['address'])
        return Response(_ser(request, _order_for(request, o.pk)))


class LastAddressView(APIView):
    def get(self, request):
        return Response({'address': delivery.last_address(request.user)})


class ShipView(APIView):
    """The seller records that a settled sale was sent (courier and tracking number are optional)."""

    def post(self, request, pk):
        ser = ShipInput(data=request.data)
        ser.is_valid(raise_exception=True)
        o = delivery.ship(_order_for(request, pk), request.user, ser.validated_data['courier'], ser.validated_data['tracking_id'])
        return Response(_ser(request, _order_for(request, o.pk)))


class ReceiveView(APIView):
    def post(self, request, pk):
        o = delivery.receive(_order_for(request, pk), request.user)
        return Response(_ser(request, _order_for(request, o.pk)))


class ReceiptView(APIView):
    """A receipt for a completed deal, for either person on it."""

    def get(self, request, pk):
        return Response(receipts.receipt(_order_for(request, pk)))


class StatementView(APIView):
    """The seller's settled direct sales in a month, with totals (`?month=2026-12`; this month by default)."""

    def get(self, request):
        return Response(receipts.statement(request.user, request.query_params.get('month')))


class RefundView(APIView):
    def post(self, request, pk):
        o = sales.refund(_order_for(request, pk), request.user)
        return Response(_ser(request, o))


class ReportView(APIView):
    """Either person on a direct order says something is wrong. Staff read it; nothing about the order changes (Hubbly holds no money)."""

    def post(self, request, pk):
        ser = ReportInput(data=request.data)
        ser.is_valid(raise_exception=True)
        r = reports.open_report(_order_for(request, pk), request.user, ser.validated_data['reason'], ser.validated_data['details'])
        return Response(OrderReportSerializer(r).data, status=201)


class StaffReportsView(APIView):
    permission_classes = [IsAdminUser]

    def get(self, request):
        from apps.fintech.models import OrderReport
        qs = OrderReport.objects.select_related('order__buyer', 'order__seller', 'order__listing', 'reporter', 'resolved_by')
        qs = qs.filter(resolved=request.query_params.get('status') == 'resolved').order_by('-id')[:100]
        items = list(qs)
        parties = {o.pk for r in items for o in (r.order.buyer, r.order.seller)}
        return Response({'results': OrderReportSerializer(items, many=True, context={'against': reports.against_counts(parties)}).data})


class StaffReportResolveView(APIView):
    permission_classes = [IsAdminUser]

    def post(self, request, pk):
        from django.shortcuts import get_object_or_404 as g
        from apps.fintech.models import OrderReport
        ser = ResolveReportInput(data=request.data)
        ser.is_valid(raise_exception=True)
        r = reports.resolve(g(OrderReport, pk=pk), request.user, ser.validated_data['note'])
        return Response(OrderReportSerializer(r).data)


class PurchasesView(APIView):
    """The buyer's own real purchases (newest 50), whatever their state, so a buyer finds an order without hunting for the listing."""

    def get(self, request):
        qs = list(Order.objects.filter(buyer=request.user, funding=Order.DIRECT, practice=False).select_related('buyer', 'seller', 'listing')[:50])
        return Response({'results': _ser(request, qs, many=True)})


class CancelView(APIView):
    def post(self, request, pk):
        o = sales.cancel(_order_for(request, pk), request.user)
        return Response(_ser(request, _order_for(request, o.pk)))


class SalesCsvView(APIView):
    """The seller's paid and refunded direct sales as a spreadsheet file (their own accounting). Only their own orders."""

    def get(self, request):
        import csv
        from django.http import HttpResponse
        resp = HttpResponse(content_type='text/csv; charset=utf-8')
        resp['Content-Disposition'] = 'attachment; filename="hubbly-sales.csv"'
        w = csv.writer(resp)
        w.writerow(dashboard.CSV_HEADER)
        w.writerows(dashboard.sales_rows(request.user))
        return resp


class SmsKeyView(APIView):
    """The seller's key for the SMS hook: see whether they have one, make (or replace) it, revoke it. The key is returned once, on creation."""

    def _status(self, user, key=None):
        k = SmsKey.objects.filter(user=user).first()
        out = {'enabled': sales.enabled(), 'has_key': k is not None, 'hint': k.hint if k else '', 'created_at': k.created_at if k else None,
               'last_used_at': k.last_used_at if k else None, 'hook_url': f'{settings.API_PUBLIC_URL}/api/fintech/direct/sms-hook/',
               'header': 'X-Hubbly-Key', 'senders': settings.FINTECH_SMS_SENDERS}
        if key:
            out['key'] = key
        return out

    def get(self, request):
        return Response(self._status(request.user))

    def post(self, request):
        sales.require_enabled()
        return Response(self._status(request.user, keys.create(request.user)), status=201)

    def delete(self, request):
        keys.revoke(request.user)
        return Response(self._status(request.user))


class SmsHookView(APIView):
    """The seller's phone forwards each payment SMS here. No sign-in: the key (header X-Hubbly-Key, never the URL, so it stays out of logs)
    says whose phone it is. A phone forwards EVERY message (codes, offers), so anything that is not a payment is a quiet 200."""
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [KeyedThrottle]

    FIELDS_TEXT = ('text', 'message', 'msg', 'body', 'content')
    FIELDS_SENDER = ('sender', 'from', 'address', 'originating_address')

    @staticmethod
    def _first(data, names) -> str:
        for n in names:
            v = data.get(n)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return ''

    def post(self, request):
        k = keys.authenticate(request.headers.get('X-Hubbly-Key', ''))
        if k is None:
            return Response({'detail': 'Invalid key.'}, status=401)      # the same answer for missing, wrong and revoked
        data = request.data if hasattr(request.data, 'get') else {}
        text = self._first(data, self.FIELDS_TEXT)[:20000]
        sender = self._first(data, self.FIELDS_SENDER)[:40]
        handler = engine.forward_handler(k.user) or sales.import_forwarded
        return Response(handler(k.user, text, sender) if handler is sales.import_forwarded else handler(text, sender))
