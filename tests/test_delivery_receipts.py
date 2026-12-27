"""After a sale: the seller says it was sent, the buyer says it arrived, both can open a receipt, and the seller gets a monthly statement."""
from datetime import timedelta

from django.test import override_settings
from django.utils import timezone

from apps.fintech.models import Order
from apps.notifications.models import Notification

from .base import Base, png
from .test_fintech_direct_api import ON


@override_settings(**ON)
class DeliveryTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))

    def sale(self, settle=True, title='Bike', price='3000'):
        pid = self.ca.post('/api/marketplace/listings/', {'title': title, 'price': price, 'currency': 'BDT', 'category': 'Sports', 'condition': 'good',
                                                           'media': [png()]}, format='multipart').data['id']
        o = self.cb.post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json').data
        if settle:
            self.ca.post(f'/api/fintech/direct/orders/{o["id"]}/handover/', {'code': o['handover_code']}, format='json')
        return o['id']

    def url(self, oid, what):
        return f'/api/fintech/direct/orders/{oid}/{what}/'

    # ---- where to send it
    ADDRESS = {'name': 'Bob B', 'phone': '+88 01711-111111', 'address': 'House 5, Road 2, Dhanmondi, Dhaka'}

    def test_the_buyer_gives_an_address_and_only_the_two_of_them_see_it(self):
        oid = self.sale(settle=False)
        self.assertIsNone(self.ca.get(f'/api/fintech/direct/orders/{oid}/').data['delivery'])
        r = self.cb.post(self.url(oid, 'address'), self.ADDRESS, format='json')
        want = {**self.ADDRESS, 'phone': '01711111111'}
        self.assertEqual((r.status_code, r.data['delivery']), (200, want), r.content)
        self.assertEqual(self.ca.get(f'/api/fintech/direct/orders/{oid}/').data['delivery'], want)
        self.assertEqual(self.cc.get(f'/api/fintech/direct/orders/{oid}/').status_code, 404)
        self.assertEqual(self.cc.post(self.url(oid, 'address'), self.ADDRESS, format='json').status_code, 404)
        self.assertEqual(self.ca.post(self.url(oid, 'address'), self.ADDRESS, format='json').status_code, 403)       # not the seller's to change
        self.assertFalse(self.ca.get(f'/api/fintech/direct/orders/{oid}/').data['actions']['address'])
        self.assertNotIn('Dhanmondi', str(self.ca.get('/api/notifications/').data))

    def test_a_half_filled_address_is_refused_and_blank_removes_it(self):
        oid = self.sale()
        for bad in ({**self.ADDRESS, 'phone': '123'}, {**self.ADDRESS, 'name': ' '}, {**self.ADDRESS, 'address': ''}, {'phone': '01711111111'}):
            self.assertEqual(self.cb.post(self.url(oid, 'address'), bad, format='json').status_code, 400, bad)
        self.cb.post(self.url(oid, 'address'), self.ADDRESS, format='json')
        r = self.cb.post(self.url(oid, 'address'), {}, format='json')
        self.assertEqual((r.data['delivery'], Order.objects.get(pk=oid).delivery_phone), (None, ''))

    def test_the_last_address_is_remembered_for_its_owner_only(self):
        last = lambda c: c.get('/api/fintech/direct/address/').data['address']
        self.assertIsNone(last(self.cb))
        oid = self.sale()
        self.cb.post(self.url(oid, 'address'), self.ADDRESS, format='json')
        self.assertEqual(last(self.cb), {**self.ADDRESS, 'phone': '01711111111'})
        self.assertEqual((last(self.ca), last(self.cc)), (None, None))          # the seller does not get it from here

    def test_the_address_is_fixed_once_sent_and_hidden_once_the_deal_is_off(self):
        sent = self.sale()
        self.cb.post(self.url(sent, 'address'), self.ADDRESS, format='json')
        self.ca.post(self.url(sent, 'ship'), {}, format='json')
        self.assertEqual(self.cb.post(self.url(sent, 'address'), {}, format='json').status_code, 400)
        self.ca.post(self.url(sent, 'refund'))
        self.assertIsNone(self.ca.get(f'/api/fintech/direct/orders/{sent}/').data['delivery'])
        dropped = self.sale(settle=False, title='Lamp')
        self.cb.post(self.url(dropped, 'address'), self.ADDRESS, format='json')
        self.cb.post(self.url(dropped, 'cancel'))
        self.assertIsNone(self.ca.get(f'/api/fintech/direct/orders/{dropped}/').data['delivery'])
        self.assertEqual(self.cb.post(self.url(dropped, 'address'), self.ADDRESS, format='json').status_code, 400)

    # ---- delivery
    def test_the_seller_records_it_was_sent_and_the_buyer_is_told(self):
        oid = self.sale()
        r = self.ca.post(self.url(oid, 'ship'), {'courier': 'Pathao', 'tracking_id': 'PT-123'}, format='json')
        self.assertEqual((r.status_code, r.data['courier'], r.data['tracking_id']), (200, 'Pathao', 'PT-123'), r.content)
        self.assertIsNotNone(r.data['shipped_at'])
        self.assertTrue(Notification.objects.filter(recipient=self.bob, verb='order_shipped').exists())
        self.assertTrue(self.cb.get(f'/api/fintech/direct/orders/{oid}/').data['actions']['receive'])

    def test_courier_and_tracking_are_optional_and_can_be_corrected_without_a_second_notice(self):
        oid = self.sale()
        self.assertEqual(self.ca.post(self.url(oid, 'ship'), {}, format='json').status_code, 200)
        first = self.cb.get(f'/api/fintech/direct/orders/{oid}/').data['shipped_at']
        r = self.ca.post(self.url(oid, 'ship'), {'courier': 'RedX', 'tracking_id': 'RX9'}, format='json')
        self.assertEqual((r.data['courier'], r.data['shipped_at']), ('RedX', first))             # the first "sent" time stays
        self.assertEqual(Notification.objects.filter(recipient=self.bob, verb='order_shipped').count(), 1)

    def test_the_buyer_confirms_receipt_once_and_the_seller_is_told(self):
        oid = self.sale()
        self.ca.post(self.url(oid, 'ship'), {}, format='json')
        r = self.cb.post(self.url(oid, 'receive'))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNotNone(r.data['received_at'])
        self.assertEqual(self.cb.post(self.url(oid, 'receive')).data['received_at'], r.data['received_at'])     # idempotent
        self.assertEqual(Notification.objects.filter(recipient=self.amy, verb='order_received').count(), 1)
        self.assertFalse(self.ca.get(f'/api/fintech/direct/orders/{oid}/').data['actions']['ship'])          # nothing left to record
        self.assertEqual(self.ca.post(self.url(oid, 'ship'), {}, format='json').status_code, 400)

    def test_only_the_right_person_and_only_after_the_sale_is_settled(self):
        waiting = self.sale(settle=False)
        self.assertEqual(self.ca.post(self.url(waiting, 'ship'), {}, format='json').status_code, 400)       # not settled yet
        self.assertEqual(self.cb.post(self.url(waiting, 'receive')).status_code, 400)
        oid = self.sale(title='Lamp', price='90')
        self.assertEqual(self.cb.post(self.url(oid, 'ship'), {}, format='json').status_code, 403)         # the buyer cannot say it was sent
        self.assertEqual(self.ca.post(self.url(oid, 'receive')).status_code, 403)                         # the seller cannot say it arrived
        self.assertEqual(self.cc.post(self.url(oid, 'ship'), {}, format='json').status_code, 404)          # a stranger sees nothing

    def test_a_job_has_no_delivery(self):
        self.bob.city, self.bob.available_now = 'Dhaka', True
        self.bob.save()
        tid = self.ca.post('/api/marketplace/tasks/', {'title': 'Carry', 'budget': '500', 'city': 'Dhaka'}, format='json').data['id']
        self.cb.post(f'/api/marketplace/tasks/{tid}/bids/', {'amount': '400'}, format='json')
        from apps.marketplace.models import Bid
        o = self.ca.post(f'/api/marketplace/bids/{Bid.objects.get(task_id=tid).pk}/accept/').data['order']
        self.cb.post(self.url(o['id'], 'confirm'))
        self.assertEqual(self.cb.post(self.url(o['id'], 'ship'), {}, format='json').status_code, 400)
        self.assertFalse(self.cb.get(f'/api/fintech/direct/orders/{o["id"]}/').data['actions']['ship'])

    # ---- receipts
    def test_a_receipt_for_either_person_once_the_deal_is_done(self):
        waiting = self.sale(settle=False)
        self.assertEqual(self.cb.get(self.url(waiting, 'receipt')).status_code, 400)
        oid = self.sale(title='Lamp', price='90')
        self.ca.post(self.url(oid, 'ship'), {'courier': 'Pathao'}, format='json')
        for c in (self.ca, self.cb):
            d = c.get(self.url(oid, 'receipt')).data
            self.assertEqual((d['item'], d['amount'], d['currency'], d['status'], d['kind']), ('Lamp', '90.00', 'BDT', 'paid', 'sale'))
            self.assertEqual((d['buyer']['username'], d['seller']['username'], d['delivery']['courier']), ('bob', 'amy', 'Pathao'))
            self.assertIn('handover code', d['verified_by'])
        self.assertEqual(self.cc.get(self.url(oid, 'receipt')).status_code, 404)
        self.assertEqual(self.client.get(self.url(oid, 'receipt')).status_code, 401)

    def test_a_refunded_sale_still_has_a_receipt_marked_refunded(self):
        oid = self.sale()
        self.ca.post(self.url(oid, 'refund'))
        d = self.cb.get(self.url(oid, 'receipt')).data
        self.assertEqual(d['status'], 'refunded')
        self.assertIsNotNone(d['refunded_at'])

    # ---- the monthly statement
    def test_the_statement_lists_the_months_sales_and_totals_and_leaves_out_other_months_and_refunds(self):
        a, b, c = self.sale(title='A', price='100'), self.sale(title='B', price='250'), self.sale(title='C', price='999')
        self.ca.post(self.url(c, 'refund'))
        old = self.sale(title='Old', price='5000')
        Order.objects.filter(pk=old).update(paid_at=timezone.now() - timedelta(days=70))
        d = self.ca.get('/api/fintech/direct/seller/statement/').data
        self.assertEqual([r['item'] for r in d['rows']], ['A', 'B', 'C'])
        self.assertEqual(d['totals'], [{'currency': 'BDT', 'sales': '350.00', 'count': 2, 'refunded': '999.00', 'refunded_count': 1}])
        self.assertEqual(len(d['months']), 2)                                                   # this month and the one with the old sale
        older = self.ca.get(f'/api/fintech/direct/seller/statement/?month={d["months"][1]}').data
        self.assertEqual([r['item'] for r in older['rows']], ['Old'])

    def test_a_statement_is_private_and_a_bad_month_is_refused(self):
        self.sale()
        self.assertEqual(self.cb.get('/api/fintech/direct/seller/statement/').data['rows'], [])       # bob bought; he sold nothing
        self.assertEqual(self.ca.get('/api/fintech/direct/seller/statement/?month=12-2026').status_code, 400)
        self.assertEqual(self.ca.get('/api/fintech/direct/seller/statement/?month=2026-13').status_code, 400)
        self.assertEqual(self.client.get('/api/fintech/direct/seller/statement/').status_code, 401)
