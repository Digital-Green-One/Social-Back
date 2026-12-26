"""Direct sales can be undone: the seller records that they paid the buyer back (Hubbly holds no money, so the refund itself happens outside),
the buyer finds their orders on one page, and staff can record a reversed credit top-up."""
from django.test import override_settings

from apps.credits import ledger
from apps.credits.models import TopUp
from apps.fintech.models import Order
from apps.marketplace.models import Listing, Offer
from apps.notifications.models import Notification

from .base import Base, png
from .test_credits import ON as CREDITS_ON
from .test_fintech_direct_api import ON, sms


@override_settings(**ON)
class RefundTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))
        self.ca.put('/api/fintech/direct/seller/', {'bkash_number': '01811111111'}, format='json')

    def sell(self, title='Phone', price='5000'):
        r = self.ca.post('/api/marketplace/listings/', {'title': title, 'price': price, 'currency': 'BDT', 'category': 'Electronics',
                                                         'condition': 'good', 'media': [png()]}, format='multipart')
        return r.data['id']

    def paid_order(self, client=None, trx='9G7A1B2C3D'):
        pid = self.sell()
        r = (client or self.cb).post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json')
        oid = r.data['id']
        (client or self.cb).post(f'/api/fintech/direct/orders/{oid}/claim/', {'trx_id': trx, 'sender_phone': '01712345678'}, format='json')
        self.ca.post('/api/fintech/direct/seller/sms/', {'text': sms('5,000.00', '01712345678', trx)}, format='json')
        self.assertEqual(Order.objects.get(pk=oid).status, 'paid')
        return pid, oid

    def refund(self, oid, client=None):
        return (client or self.ca).post(f'/api/fintech/direct/orders/{oid}/refund/')

    def test_a_refund_undoes_the_sale_everywhere(self):
        pid, oid = self.paid_order()
        self.assertEqual(Listing.objects.get(post_id=pid).sold_to, self.bob)
        r = self.refund(oid)
        self.assertEqual((r.status_code, r.data['status']), (200, 'refunded'), r.content)
        self.assertIsNotNone(r.data['refunded_at'])
        li = Listing.objects.get(post_id=pid)
        self.assertEqual((li.status, li.sold_to), ('available', None))              # for sale again, and no longer bob's "verified purchase"
        self.assertTrue(Notification.objects.filter(recipient=self.bob, actor=self.amy, verb='payment_refunded').exists())

    def test_the_seller_is_offered_the_refund_only_on_a_paid_order(self):
        pid, oid = self.paid_order()
        self.assertTrue(self.ca.get(f'/api/fintech/direct/orders/{oid}/').data['actions']['refund'])
        self.assertFalse(self.cb.get(f'/api/fintech/direct/orders/{oid}/').data['actions']['refund'])
        self.refund(oid)
        self.assertFalse(self.ca.get(f'/api/fintech/direct/orders/{oid}/').data['actions']['refund'])

    def test_only_the_seller_can_refund_and_only_a_paid_order(self):
        pid, oid = self.paid_order()
        self.assertEqual(self.refund(oid, self.cb).status_code, 403)                  # the buyer cannot refund themselves
        self.assertEqual(self.refund(oid, self.cc).status_code, 404)                  # a stranger does not even see it
        self.assertEqual(self.client.post(f'/api/fintech/direct/orders/{oid}/refund/').status_code, 401)
        self.assertEqual(Order.objects.get(pk=oid).status, 'paid')
        waiting = self.cc.post(f'/api/fintech/direct/listings/{self.sell("Bike", "100")}/pay/', {}, format='json').data['id']
        self.assertEqual(self.refund(waiting).status_code, 400)                       # nothing was paid

    def test_a_refund_is_recorded_once(self):
        pid, oid = self.paid_order()
        self.refund(oid)
        self.assertEqual(self.refund(oid).data['status'], 'refunded')
        self.assertEqual(Notification.objects.filter(verb='payment_refunded').count(), 1)

    def test_the_buyer_can_buy_again_after_a_refund_and_the_totals_drop_it(self):
        pid, oid = self.paid_order()
        self.refund(oid)
        r = self.cb.post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        d = self.ca.get('/api/fintech/direct/seller/summary/').data
        self.assertEqual((d['totals'], d['sales']), ([], []))

    def test_a_listing_sold_to_someone_else_stays_sold(self):
        pid, oid = self.paid_order()
        Offer.objects.create(listing=Listing.objects.get(post_id=pid), buyer=self.cat, amount=4000, status=Offer.CLOSED)      # cat dealt with amy too
        r = self.ca.patch(f'/api/marketplace/listings/{pid}/', {'status': 'sold', 'sold_to': self.cat.pk}, format='json')     # sold to another buyer in person
        self.assertEqual(r.status_code, 200, r.content)
        self.refund(oid)
        li = Listing.objects.get(post_id=pid)
        self.assertEqual((li.status, li.sold_to), ('sold', self.cat))

    def test_off_when_payments_are_off(self):
        pid, oid = self.paid_order()
        with override_settings(FINTECH_ENABLED=False):
            self.assertEqual(self.refund(oid).status_code, 400)

    def test_my_purchases_lists_only_my_real_orders(self):
        pid, oid = self.paid_order()
        Order.objects.create(title='Play', buyer=self.bob, seller=self.amy, amount=1, funding='wallet', practice=True, status='funded', request_key='k:1')
        rows = self.cb.get('/api/fintech/direct/purchases/').data['results']
        self.assertEqual([(r['id'], r['status'], r['you']) for r in rows], [(oid, 'paid', 'buyer')])
        self.assertEqual(self.cc.get('/api/fintech/direct/purchases/').data['results'], [])
        self.assertEqual(self.client.get('/api/fintech/direct/purchases/').status_code, 401)
        self.refund(oid)
        self.assertEqual(self.cb.get('/api/fintech/direct/purchases/').data['results'][0]['status'], 'refunded')


@override_settings(**CREDITS_ON)
class ReverseTopUpTests(Base):
    def setUp(self):
        self.amy, self.staff = self.make_user('amy'), self.make_user('staff', is_staff=True)
        self.ca, self.cs = self.client_for(self.amy), self.client_for(self.staff)

    def paid(self, amount=500):
        t = TopUp.objects.create(user=self.amy, amount=amount, status='paid')
        ledger.post(self.amy, amount, 'topup', f'topup:{t.ref}')
        return t

    def test_staff_reverse_a_paid_topup_and_the_credit_comes_back_even_if_spent(self):
        t = self.paid()
        ledger.post(self.amy, -300, 'spend', 'spend:x')
        r = self.cs.post(f'/api/credits/admin/topups/{t.pk}/reverse/')
        self.assertEqual((r.status_code, r.data['status']), (200, 'reversed'), r.content)
        self.assertEqual(ledger.balance(self.amy), -300)                              # 200 left minus the 500 taken back
        self.assertTrue(Notification.objects.filter(recipient=self.amy, verb='credits_reversed').exists())
        self.assertEqual(ledger.mismatches(), [])

    def test_only_staff_and_only_a_paid_topup(self):
        t = self.paid()
        self.assertEqual(self.ca.post(f'/api/credits/admin/topups/{t.pk}/reverse/').status_code, 403)
        pending = TopUp.objects.create(user=self.amy, amount=100)
        self.assertEqual(self.cs.post(f'/api/credits/admin/topups/{pending.pk}/reverse/').status_code, 400)
        self.assertEqual(self.cs.post(f'/api/credits/admin/topups/{t.pk}/reverse/').status_code, 200)
        self.assertEqual(self.cs.post(f'/api/credits/admin/topups/{t.pk}/reverse/').status_code, 400)   # not twice
        self.assertEqual(ledger.balance(self.amy), 0)
