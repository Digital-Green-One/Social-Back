"""A payment request is a direct order between two people with no listing: the requester is paid, the payer pays or hands over cash, and it is
closed like a sale. It is not a sale: no delivery, and it counts for neither trust levels nor reviews."""
from decimal import Decimal

from django.test import override_settings
from rest_framework.exceptions import PermissionDenied
from rest_framework.exceptions import ValidationError

from apps.fintech.direct import dashboard, sales
from apps.fintech.models import Order
from apps.friends.models import Block
from apps.reviews import services as review_rules

from .base import Base
from .test_fintech_direct_api import ON


@override_settings(**ON)
class PaymentRequestTests(Base):
    def setUp(self):
        self.amy, self.bob = self.make_user('amy'), self.make_user('bob')
        self.ca, self.cb = self.client_for(self.amy), self.client_for(self.bob)

    def ask(self, amount='450', note='Lunch at Star'):
        return sales.request_payment(self.amy, self.bob, Decimal(amount), note)

    def test_the_requester_is_the_seller_and_the_payer_the_buyer(self):
        o = self.ask()
        self.assertEqual((o.kind, o.seller_id, o.buyer_id, o.status, o.title, o.amount, o.listing_id, o.task_id),
                         ('request', self.amy.pk, self.bob.pk, 'awaiting', 'Lunch at Star', Decimal('450.00'), None, None))
        d = self.cb.get(f'/api/fintech/direct/orders/{o.pk}/').data
        self.assertEqual((d['kind'], d['you'], d['seller']['username'], d['actions']['claim']), ('request', 'buyer', 'amy', True))
        self.assertTrue(d['handover_code'])
        self.assertEqual(self.ca.get(f'/api/fintech/direct/orders/{o.pk}/').data['actions']['handover'], True)

    def test_it_is_closed_with_the_payers_handover_code_and_tells_the_requester(self):
        o = self.ask()
        code = self.cb.get(f'/api/fintech/direct/orders/{o.pk}/').data['handover_code']
        r = self.ca.post(f'/api/fintech/direct/orders/{o.pk}/handover/', {'code': code}, format='json')
        self.assertEqual((r.status_code, r.data['status']), (200, 'paid'), r.content)
        from apps.notifications.models import Notification
        self.assertTrue(Notification.objects.filter(recipient=self.amy, verb='payment_request_paid').exists())

    def test_it_is_not_a_sale(self):
        o = self.ask()
        code = self.cb.get(f'/api/fintech/direct/orders/{o.pk}/').data['handover_code']
        self.ca.post(f'/api/fintech/direct/orders/{o.pk}/handover/', {'code': code}, format='json')
        self.assertEqual(dashboard.verified_sales(self.amy), 0)                        # no trust from paying friends back
        self.assertFalse(review_rules.settled_deal(self.amy, self.bob))                # and no verified-deal reviews
        d = self.ca.get(f'/api/fintech/direct/orders/{o.pk}/').data
        self.assertEqual((d['actions']['ship'], d['actions']['receive'], d['actions']['receipt']), (False, False, True))
        self.assertEqual(self.ca.post(f'/api/fintech/direct/orders/{o.pk}/ship/', {}, format='json').status_code, 400)
        rec = self.cb.get(f'/api/fintech/direct/orders/{o.pk}/receipt/').data
        self.assertEqual((rec['kind'], rec['delivery']), ('request', None))
        from apps.notifications.models import Notification
        self.assertFalse(Notification.objects.filter(verb='review_invite').exists())

    def test_rules(self):
        with self.assertRaises(ValidationError):
            sales.request_payment(self.amy, self.amy, Decimal('10'), '')
        for bad in ('0', '-5', '500001'):
            with self.assertRaises(ValidationError):
                sales.request_payment(self.amy, self.bob, Decimal(bad), '')
        Block.objects.create(blocker=self.bob, blocked=self.amy)
        with self.assertRaises(PermissionDenied):
            self.ask()
        with override_settings(FINTECH_DIRECT_ENABLED=False):
            Block.objects.all().delete()
            with self.assertRaises(Exception):
                self.ask()

    def test_a_blank_note_gets_a_plain_title(self):
        self.assertEqual(self.ask(note='  ').title, 'Payment request')
        self.assertEqual(Order.objects.filter(kind='request').count(), 1)


@override_settings(**ON)
class RequestNudgeTests(Base):
    def test_the_automatic_buyer_nudge_leaves_payment_requests_alone(self):
        from datetime import timedelta
        from django.utils import timezone
        from apps.fintech.direct import sales
        amy, bob = self.make_user('amy'), self.make_user('bob')
        o = sales.request_payment(amy, bob, 100, 'Lunch')
        Order.objects.filter(pk=o.pk).update(created_at=timezone.now() - timedelta(hours=30))
        self.assertEqual(sales.remind_unclaimed(hours=24), 0)
