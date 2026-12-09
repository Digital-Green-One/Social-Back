"""A problem with a direct order: either person can report it, staff read the evidence and record what they found. Hubbly holds no money, so a report
never changes the order. Also the chat listing card says whether it can be paid."""
from django.test import override_settings

from apps.chat.models import Message
from apps.fintech.models import Order, OrderReport
from apps.notifications.models import Notification

from .base import Base, png
from .test_fintech_direct_api import ON, sms


@override_settings(**ON)
class OrderReportTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.staff = self.make_user('staff', is_staff=True)
        self.ca, self.cb, self.cc, self.cs = (self.client_for(u) for u in (self.amy, self.bob, self.cat, self.staff))
        self.ca.put('/api/fintech/direct/seller/', {'bkash_number': '01811111111'}, format='json')

    def paid_order(self, trx='9G7A1B2C3D'):
        pid = self.ca.post('/api/marketplace/listings/', {'title': 'Phone', 'price': '5000', 'currency': 'BDT', 'category': 'Electronics',
                                                           'condition': 'good', 'media': [png()]}, format='multipart').data['id']
        oid = self.cb.post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json').data['id']
        self.cb.post(f'/api/fintech/direct/orders/{oid}/claim/', {'trx_id': trx, 'sender_phone': '01712345678'}, format='json')
        self.ca.post('/api/fintech/direct/seller/sms/', {'text': sms('5,000.00', '01712345678', trx)}, format='json')
        return pid, oid

    def report(self, oid, client=None, reason='item_not_received', details=''):
        return (client or self.cb).post(f'/api/fintech/direct/orders/{oid}/report/', {'reason': reason, 'details': details}, format='json')

    # --- raising one
    def test_the_buyer_can_report_and_the_seller_is_told(self):
        pid, oid = self.paid_order()
        r = self.report(oid, details='Nothing arrived')
        self.assertEqual((r.status_code, r.data['reason'], r.data['resolved']), (201, 'item_not_received', False), r.content)
        self.assertTrue(Notification.objects.filter(recipient=self.amy, actor=self.bob, verb='order_reported').exists())
        self.assertEqual(Order.objects.get(pk=oid).status, 'paid')             # a report never changes the order

    def test_the_seller_can_report_too_and_the_buyer_is_told(self):
        pid, oid = self.paid_order()
        self.report(oid, self.ca, 'other', 'The buyer is not answering')
        self.assertTrue(Notification.objects.filter(recipient=self.bob, actor=self.amy, verb='order_reported').exists())

    def test_strangers_and_anonymous_cannot(self):
        pid, oid = self.paid_order()
        self.assertEqual(self.report(oid, self.cc).status_code, 404)
        self.assertEqual(self.client.post(f'/api/fintech/direct/orders/{oid}/report/', {'reason': 'other'}, format='json').status_code, 401)
        self.assertEqual(OrderReport.objects.count(), 0)

    def test_the_reason_must_be_valid_and_other_needs_words(self):
        pid, oid = self.paid_order()
        self.assertEqual(self.report(oid, reason='nope').status_code, 400)
        self.assertEqual(self.report(oid, reason='other', details='  ').status_code, 400)
        self.assertEqual(self.report(oid, reason='other', details='x' * 600).status_code, 400)
        self.assertEqual(OrderReport.objects.count(), 0)

    def test_one_open_report_per_person_per_order_and_a_new_one_after_it_is_resolved(self):
        pid, oid = self.paid_order()
        rid = self.report(oid).data['id']
        self.assertEqual(self.report(oid).status_code, 400)
        self.cs.post(f'/api/fintech/direct/admin/reports/{rid}/resolve/', {'note': 'Spoke to the seller'}, format='json')
        self.assertEqual(self.report(oid).status_code, 201)

    def test_a_cancelled_order_has_nothing_to_report_and_actions_say_when_you_can(self):
        pid = self.ca.post('/api/marketplace/listings/', {'title': 'Bike', 'price': '100', 'currency': 'BDT', 'category': 'Sports',
                                                           'condition': 'good', 'media': [png()]}, format='multipart').data['id']
        oid = self.cb.post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json').data['id']
        self.assertFalse(self.cb.get(f'/api/fintech/direct/orders/{oid}/').data['actions']['report'])      # nothing paid or claimed yet
        self.cb.post(f'/api/fintech/direct/orders/{oid}/cancel/')
        self.assertEqual(self.report(oid).status_code, 400)
        pid2, paid = self.paid_order('AA11BB22CC')
        self.assertTrue(self.cb.get(f'/api/fintech/direct/orders/{paid}/').data['actions']['report'])

    def test_a_refunded_order_can_still_be_reported(self):
        pid, oid = self.paid_order()
        self.ca.post(f'/api/fintech/direct/orders/{oid}/refund/')
        self.assertEqual(self.report(oid, reason='refund_not_received').status_code, 201)

    # --- staff
    def test_staff_see_the_evidence_and_how_many_reports_the_other_person_has_had(self):
        pid, oid = self.paid_order()
        self.report(oid, details='Nothing arrived')
        pid2, oid2 = self.paid_order('DD33EE44FF')
        self.report(oid2, self.cb, 'item_not_as_described', 'Not as pictured')
        rows = self.cs.get('/api/fintech/direct/admin/reports/').data['results']
        self.assertEqual(len(rows), 2)
        r = rows[0]
        self.assertEqual((r['order']['evidence'], r['order']['status'], r['order']['trx_id'], r['against']['user']['username'], r['against']['reports']),
                         ('PAYMENT_RECORD', 'paid', 'DD33EE44FF', 'amy', 2))
        self.assertEqual((r['order']['buyer']['username'], r['order']['seller']['username'], r['reporter']['username']), ('bob', 'amy', 'bob'))

    def test_only_staff_see_or_resolve(self):
        pid, oid = self.paid_order()
        rid = self.report(oid).data['id']
        for c in (self.ca, self.cb, self.cc):
            self.assertEqual(c.get('/api/fintech/direct/admin/reports/').status_code, 403)
            self.assertEqual(c.post(f'/api/fintech/direct/admin/reports/{rid}/resolve/', {'note': 'x'}, format='json').status_code, 403)
        self.assertEqual(self.client.get('/api/fintech/direct/admin/reports/').status_code, 401)

    def test_resolving_needs_a_note_records_who_and_tells_the_reporter_once(self):
        pid, oid = self.paid_order()
        rid = self.report(oid).data['id']
        self.assertEqual(self.cs.post(f'/api/fintech/direct/admin/reports/{rid}/resolve/', {'note': '  '}, format='json').status_code, 400)
        r = self.cs.post(f'/api/fintech/direct/admin/reports/{rid}/resolve/', {'note': 'The seller agreed to ship today'}, format='json')
        self.assertEqual((r.status_code, r.data['resolved'], r.data['resolved_by']['username']), (200, True, 'staff'), r.content)
        self.assertTrue(Notification.objects.filter(recipient=self.bob, actor=self.staff, verb='order_report_resolved').exists())
        self.assertEqual(self.cs.post(f'/api/fintech/direct/admin/reports/{rid}/resolve/', {'note': 'again'}, format='json').status_code, 400)
        self.assertEqual(Notification.objects.filter(verb='order_report_resolved').count(), 1)
        self.assertEqual(self.cs.get('/api/fintech/direct/admin/reports/').data['results'], [])
        self.assertEqual(len(self.cs.get('/api/fintech/direct/admin/reports/?status=resolved').data['results']), 1)

    def test_off_when_payments_are_off(self):
        pid, oid = self.paid_order()
        with override_settings(FINTECH_ENABLED=False):
            self.assertEqual(self.report(oid).status_code, 400)

    # --- the chat listing card
    def test_the_chat_card_says_whether_it_can_be_paid_and_who_sells_it(self):
        pid = self.ca.post('/api/marketplace/listings/', {'title': 'Bike', 'price': '100', 'currency': 'BDT', 'category': 'Sports',
                                                           'condition': 'good', 'media': [png()]}, format='multipart').data['id']
        conv = self.cb.post('/api/chat/conversations/', {'user_id': self.amy.pk}, format='json').data['id']
        m = self.cb.post(f'/api/chat/conversations/{conv}/messages/', {'content': 'Still there?', 'post_id': pid}, format='json')
        self.assertEqual(m.status_code, 201, m.content)
        card = self.ca.get(f'/api/chat/conversations/{conv}/messages/').data['results'][0]['about']
        self.assertEqual((card['pay'], card['seller_id']), (True, self.amy.pk))
        with override_settings(FINTECH_DIRECT_ENABLED=False):
            self.assertFalse(self.ca.get(f'/api/chat/conversations/{conv}/messages/').data['results'][0]['about']['pay'])
        with override_settings(FINTECH_CURRENCY='USD'):                    # a listing in another currency cannot be paid here
            self.assertFalse(self.ca.get(f'/api/chat/conversations/{conv}/messages/').data['results'][0]['about']['pay'])
