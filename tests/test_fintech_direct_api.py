"""The HTTP side of paying a seller directly: who can see and do what."""
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.test import override_settings
from django.utils import timezone

from apps.fintech.models import Order, PaymentRecord

from .base import Base, png

ON = dict(FINTECH_ENABLED=True, FINTECH_DIRECT_ENABLED=True, FINTECH_MODE='practice', FINTECH_CURRENCY='BDT')


def sms(amount='5,000.00', phone='01712345678', trx='9G7A1B2C3D'):
    when = (timezone.now() + timedelta(minutes=1)).astimezone(ZoneInfo('Asia/Dhaka')).strftime('%d/%m/%Y %H:%M')
    return f'You have received Tk {amount} from {phone}. Fee Tk 0.00. Balance Tk 9,000.00. TrxID {trx} at {when}'


@override_settings(**ON)
class DirectApiTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))
        r = self.ca.post('/api/marketplace/listings/', {'title': 'Phone', 'price': '5000', 'currency': 'BDT', 'category': 'Electronics',
                                                         'condition': 'good', 'media': [png()]}, format='multipart')
        self.pid = r.data['id']

    def numbers(self):
        r = self.ca.put('/api/fintech/direct/seller/', {'bkash_number': '+8801811111111'}, format='json')
        self.assertEqual((r.status_code, r.data['bkash_number']), (200, '01811111111'))

    def pay(self, client=None):
        return (client or self.cb).post(f'/api/fintech/direct/listings/{self.pid}/pay/', {}, format='json')

    def test_off_by_default_and_the_page_says_so(self):
        with override_settings(FINTECH_ENABLED=False):
            self.assertEqual(self.cb.get(f'/api/fintech/direct/listings/{self.pid}/').data['enabled'], False)
            self.assertEqual(self.cb.put('/api/fintech/direct/seller/', {'bkash_number': '01811111111'}, format='json').status_code, 400)

    def test_login_is_required(self):
        self.assertEqual(self.client.get(f'/api/fintech/direct/listings/{self.pid}/').status_code, 401)
        self.assertEqual(self.client.post('/api/fintech/direct/orders/1/claim/', {}, format='json').status_code, 401)

    def test_the_options_say_whether_direct_payment_is_on(self):
        self.assertEqual(self.cb.get('/api/marketplace/options/').data['direct_enabled'], True)
        with override_settings(FINTECH_DIRECT_ENABLED=False):
            self.assertEqual(self.cb.get('/api/marketplace/options/').data['direct_enabled'], False)

    def test_a_seller_with_no_numbers_can_still_be_paid_in_cash(self):
        d = self.cb.get(f'/api/fintech/direct/listings/{self.pid}/').data
        self.assertEqual((d['can_pay'], d['seller_ready']), (True, False))             # no number to send to, but a handover code is enough
        r = self.pay()
        self.assertEqual((r.status_code, r.data['pay_to']['bkash'], r.data['pay_to']['nagad']), (201, '', ''))

    def test_the_whole_flow_over_http(self):
        self.numbers()
        d = self.cb.get(f'/api/fintech/direct/listings/{self.pid}/').data
        self.assertEqual((d['can_pay'], d['amount']), (True, '5000.00'))
        r = self.pay()
        self.assertEqual(r.status_code, 201, r.content)
        oid = r.data['id']
        self.assertEqual((r.data['status'], r.data['pay_to']['bkash'], r.data['pay_to']['amount']), ('awaiting', '01811111111', '5000.00'))
        self.assertEqual(r.data['actions'], {'claim': True, 'cancel': True, 'confirm': False, 'handover': False, 'refund': False, 'ship': False, 'receive': False, 'receipt': False, 'report': False})
        c = self.cb.post(f'/api/fintech/direct/orders/{oid}/claim/', {'trx_id': '9g7a1b2c3d', 'sender_phone': '01712345678'}, format='json')
        self.assertEqual((c.status_code, c.data['claim_state'], c.data['status']), (200, 'NOT_RECEIVED', 'awaiting'))
        s = self.ca.post('/api/fintech/direct/seller/sms/', {'text': sms()}, format='json')
        self.assertEqual((s.status_code, s.data['auto_applied']), (200, 1))
        d = self.cb.get(f'/api/fintech/direct/orders/{oid}/').data
        self.assertEqual((d['status'], d['evidence'], d['claim_state'], d['pay_to']), ('paid', 'PAYMENT_RECORD', 'CONFIRMED', None))
        self.assertEqual(self.cb.get(f'/api/marketplace/listings/{self.pid}/').data['deal']['bought_by_me'], True)

    def test_the_seller_sees_the_orders_and_can_confirm_by_hand(self):
        self.numbers()
        oid = self.pay().data['id']
        d = self.ca.get(f'/api/fintech/direct/listings/{self.pid}/').data
        self.assertEqual((d['is_seller'], len(d['orders']), d['orders'][0]['actions']['confirm']), (True, 1, True))
        self.assertEqual(self.cb.post(f'/api/fintech/direct/orders/{oid}/confirm/').status_code, 403)
        r = self.ca.post(f'/api/fintech/direct/orders/{oid}/confirm/')
        self.assertEqual((r.status_code, r.data['status'], r.data['evidence']), (200, 'paid', 'SELLER_CONFIRMED'))

    def test_a_stranger_cannot_see_or_touch_an_order(self):
        self.numbers()
        oid = self.pay().data['id']
        self.assertEqual(self.cc.get(f'/api/fintech/direct/orders/{oid}/').status_code, 404)
        self.assertEqual(self.cc.post(f'/api/fintech/direct/orders/{oid}/claim/', {'trx_id': 'ABC12345', 'sender_phone': '01711111111'}, format='json').status_code, 404)
        self.assertEqual(self.cc.post(f'/api/fintech/direct/orders/{oid}/confirm/').status_code, 404)

    def test_the_seller_cannot_claim_for_the_buyer_and_the_buyer_can_cancel(self):
        self.numbers()
        oid = self.pay().data['id']
        self.assertEqual(self.ca.post(f'/api/fintech/direct/orders/{oid}/claim/', {'trx_id': 'ABC12345', 'sender_phone': '01711111111'}, format='json').status_code, 403)
        self.assertEqual(self.cb.post(f'/api/fintech/direct/orders/{oid}/cancel/').data['status'], 'cancelled')

    def test_pasting_without_numbers_or_with_nothing_is_refused(self):
        self.assertEqual(self.ca.post('/api/fintech/direct/seller/sms/', {'text': sms()}, format='json').status_code, 400)
        self.numbers()
        self.assertEqual(self.ca.post('/api/fintech/direct/seller/sms/', {'text': ' \n '}, format='json').status_code, 400)
        self.assertEqual(self.ca.post('/api/fintech/direct/seller/sms/', {'text': '\n\n'.join(f'm{i}' for i in range(51))}, format='json').status_code, 400)

    def test_wallet_endpoints_do_not_touch_direct_orders(self):
        self.numbers()
        oid = self.pay().data['id']
        self.assertEqual(self.cb.get(f'/api/fintech/orders/{oid}/').status_code, 404)
        self.assertEqual(self.cb.post(f'/api/fintech/orders/{oid}/cancel/', {}, format='json').status_code, 404)
        self.assertEqual(self.cb.get('/api/fintech/orders/').data['results'], [])
        staff = self.client_for(self.make_user('boss', is_staff=True))
        self.assertEqual(staff.post(f'/api/fintech/admin/orders/{oid}/resolve/', {'outcome': 'refund', 'note': 'x'}, format='json').status_code, 404)

    def test_a_currency_with_direct_orders_cannot_change(self):
        self.numbers()
        self.pay()
        r = self.ca.patch(f'/api/marketplace/listings/{self.pid}/', {'currency': 'USD'}, format='json')
        self.assertEqual(r.status_code, 400)
