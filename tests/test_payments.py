"""Paying for a listing through the payments service (PayMatch). The service is faked here; its own tests cover its side, and
test_client_* below talk to a real local HTTP server to prove the request signing and the failure mapping."""
import hashlib
import hmac
import json
import re
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.friends.services import block_user
from apps.marketplace.models import Listing, Offer
from apps.notifications.models import Notification
from apps.payments import client as pay_client
from apps.payments.client import PayClient, PayError, sign, verify_webhook
from apps.payments.models import Payment, PaymentProfile, WebhookReceipt
from apps.posts.models import SavedPost

from .base import Base, png

SECRET = 'whsec_test_secret'


class FakePay:
    """Stands in for PayClient. `records` is the set of TrxIDs the seller's payment messages contain."""

    def __init__(self):
        self.calls, self.orders, self.records, self.cancelled = [], {}, set(), []
        self.fail = None                   # a PayError to raise on the next call

    def _enter(self, name, *args):
        self.calls.append((name, *args))
        if self.fail is not None:
            e, self.fail = self.fail, None
            raise e

    def link_seller(self, seller_id, name, bkash='', nagad=''):
        self._enter('link_seller', seller_id, name, bkash, nagad)
        return {'external_id': str(seller_id)}

    def create_order(self, seller_id, ref, buyer_id, buyer_name, title, amount):
        self._enter('create_order', seller_id, ref, buyer_id, buyer_name, title, amount)
        o = self.orders.setdefault(ref, {'ref': ref, 'payment_status': 'UNPAID', 'claimed_trx_id': '', 'claim_state': 'NONE', 'evidence': '',
                                         'amount_due': str(amount), 'pay_to': {'bkash': '01711111111', 'nagad': ''}, 'reference': 'PM-1001'})
        return dict(o)

    def order(self, seller_id, ref):
        self._enter('order', seller_id, ref)
        return dict(self.orders[ref])

    def claim(self, seller_id, ref, trx_id, sender_phone):
        self._enter('claim', seller_id, ref, trx_id, sender_phone)
        o = self.orders[ref]
        o['claimed_trx_id'] = trx_id
        self._settle(o)
        return dict(o)

    def confirm(self, seller_id, ref):
        self._enter('confirm', seller_id, ref)
        o = self.orders[ref]
        o.update(payment_status='PAID', claim_state='CONFIRMED', evidence='SELLER_CONFIRMED')
        return dict(o)

    def cancel(self, seller_id, ref):
        self._enter('cancel', seller_id, ref)
        self.cancelled.append(ref)
        return {}

    def sms(self, seller_id, messages):
        self._enter('sms', seller_id, messages)
        for m in messages:
            self.records.update(re.findall(r'TrxID (\w+)', m))
        for o in self.orders.values():
            self._settle(o)
        return {'created': len(messages), 'auto_applied': 0}

    def _settle(self, o):
        if o['claimed_trx_id'] in self.records:
            o.update(payment_status='PAID', claim_state='CONFIRMED', evidence='PAYMENT_RECORD')
        elif o['claimed_trx_id']:
            o['claim_state'] = 'NOT_RECEIVED'

    def names(self):
        return [c[0] for c in self.calls]


def signed(body: dict, secret=SECRET, ts=None):
    raw = json.dumps(body, sort_keys=True, separators=(',', ':')).encode()
    ts = int(time.time()) if ts is None else ts
    return raw, f't={ts},v1=' + hmac.new(secret.encode(), f'{ts}.'.encode() + raw, hashlib.sha256).hexdigest()


@override_settings(PAYMENTS_ENABLED=True, PAY_WEBHOOK_SECRET=SECRET, PAY_CURRENCY='BDT', PAY_URL='http://pay.test', PAY_KEY_ID='pk_x', PAY_SECRET='psk_x')
class PayCase(Base):
    def setUp(self):
        self.fake = FakePay()
        p = mock.patch('apps.payments.client.get_client', return_value=self.fake)
        p.start()
        self.addCleanup(p.stop)
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))
        self.listing = self.sell()
        self.lid = self.listing['id']

    def sell(self, price='5000', currency='BDT', title='Phone'):
        r = self.ca.post('/api/marketplace/listings/', {'title': title, 'price': price, 'currency': currency, 'category': 'Electronics',
                                                       'condition': 'good', 'media': [png()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def seller_ready(self):
        return self.ca.put('/api/payments/seller/', {'bkash_number': '01711111111'}, format='json')

    def checkout(self, client=None, lid=None):
        return (client or self.cb).post(f'/api/payments/listings/{lid or self.lid}/checkout/')

    def ready_checkout(self, client=None):
        self.assertEqual(self.seller_ready().status_code, 200)
        r = self.checkout(client)
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def claim(self, pid, trx='ABC1234XYZ', phone='01822222222', client=None):
        return (client or self.cb).post(f'/api/payments/{pid}/claim/', {'trx_id': trx, 'sender_phone': phone}, format='json')

    def event(self, kind, ref, **data):
        return {'id': f'evt-{kind}-{ref}-{len(data)}', 'type': kind, 'created': '2026-12-08T10:00:00Z', 'data': {'external_ref': ref, **data}}

    def post_event(self, body, **kw):
        raw, header = signed(body, **kw)
        return self.client.post('/api/payments/webhook/', raw, content_type='application/json', HTTP_X_PAYMATCH_SIGNATURE=header)

    def paid_event(self, payment, eid='e1', amount=None, **extra):
        return {'id': eid, 'type': 'order.paid', 'created': 'x',
                'data': {'external_ref': payment if isinstance(payment, str) else payment['ref'] if isinstance(payment, dict) else payment.ref, 'amount': amount or '5000.00',
                         'trx_id': 'ABC1234XYZ', 'evidence': 'PAYMENT_RECORD', **extra}}


# ------------------------------------------------------------------------------------------------------------------ off
class DisabledTests(Base):
    def setUp(self):
        self.amy, self.bob = self.make_user('amy'), self.make_user('bob')
        self.ca, self.cb = self.client_for(self.amy), self.client_for(self.bob)
        r = self.ca.post('/api/marketplace/listings/', {'title': 'Phone', 'price': '5000', 'currency': 'BDT', 'category': 'Electronics',
                                                       'media': [png()]}, format='multipart')
        self.lid = r.data['id']

    def test_nothing_is_on_without_credentials(self):
        self.assertEqual(self.ca.get('/api/payments/seller/').data['enabled'], False)
        self.assertEqual(self.ca.put('/api/payments/seller/', {'bkash_number': '01711111111'}, format='json').status_code, 400)
        self.assertEqual(self.cb.post(f'/api/payments/listings/{self.lid}/checkout/').status_code, 400)
        d = self.cb.get(f'/api/payments/listings/{self.lid}/').data
        self.assertEqual((d['enabled'], d['can_pay'], d['payments']), (False, False, []))

    def test_the_webhook_refuses_everything_when_no_secret_is_configured(self):
        raw, header = signed({'id': 'x', 'type': 'order.paid', 'data': {}}, secret='')
        r = self.client.post('/api/payments/webhook/', raw, content_type='application/json', HTTP_X_PAYMATCH_SIGNATURE=header)
        self.assertEqual(r.status_code, 401)

    def test_the_test_run_never_talks_to_a_payments_service_by_accident(self):
        from django.conf import settings
        self.assertFalse(settings.PAYMENTS_ENABLED)


# ------------------------------------------------------------------------------------------------------------------ seller
class SellerSetupTests(PayCase):
    def test_numbers_are_normalised_and_the_seller_is_linked(self):
        r = self.ca.put('/api/payments/seller/', {'bkash_number': '+880 1711-111111', 'nagad_number': '8801911222333'}, format='json')
        self.assertEqual((r.status_code, r.data['bkash_number'], r.data['nagad_number']), (200, '01711111111', '01911222333'))
        self.assertEqual(self.fake.calls[0], ('link_seller', self.amy.pk, 'Amy', '01711111111', '01911222333'))
        self.assertEqual(self.ca.get('/api/payments/seller/').data['bkash_number'], '01711111111')
        self.assertTrue(PaymentProfile.objects.get(user=self.amy).linked_at)

    def test_one_number_is_enough_and_the_other_can_be_cleared(self):
        self.seller_ready()
        r = self.ca.put('/api/payments/seller/', {'nagad_number': '01911222333'}, format='json')
        self.assertEqual((r.data['bkash_number'], r.data['nagad_number']), ('', '01911222333'))

    def test_a_bad_number_or_no_number_is_refused_before_calling_the_service(self):
        for body in ({'bkash_number': '12345'}, {'bkash_number': '01211111111'}, {}, {'bkash_number': 'abc'}):
            r = self.ca.put('/api/payments/seller/', body, format='json')
            self.assertEqual(r.status_code, 400, body)
        self.assertEqual(self.fake.calls, [])
        self.assertFalse(PaymentProfile.objects.exists())

    def test_when_the_service_is_down_nothing_is_saved_and_the_answer_is_503(self):
        self.fake.fail = PayError('down', 'PAY_UNAVAILABLE', 503)
        r = self.ca.put('/api/payments/seller/', {'bkash_number': '01711111111'}, format='json')
        self.assertEqual(r.status_code, 503)
        self.assertFalse(PaymentProfile.objects.exists())

    def test_a_refusal_from_the_service_is_shown_in_its_own_words(self):
        self.fake.fail = PayError('That number is already linked to another seller.', 'NUMBER_TAKEN', 409)
        r = self.ca.put('/api/payments/seller/', {'bkash_number': '01711111111'}, format='json')
        self.assertEqual((r.status_code, r.data['detail']), (409, 'That number is already linked to another seller.'))

    def test_login_is_required(self):
        self.assertEqual(self.client.get('/api/payments/seller/').status_code, 401)
        self.assertEqual(self.client.post(f'/api/payments/listings/{self.lid}/checkout/').status_code, 401)


# ------------------------------------------------------------------------------------------------------------------ checkout
class CheckoutTests(PayCase):
    def test_a_buyer_gets_an_order_and_the_payment_instructions(self):
        d = self.ready_checkout()
        self.assertEqual((d['status'], d['amount'], d['currency'], d['buyer']['username']), ('pending', '5000.00', 'BDT', 'bob'))
        self.assertTrue(d['instructions']['pay_to']['bkash'] and d['instructions']['reference'])
        name, seller_id, ref, buyer_id, buyer_name, title, amount = self.fake.calls[-1]
        self.assertEqual((name, seller_id, buyer_id, buyer_name, title, amount), ('create_order', self.amy.pk, self.bob.pk, 'Bob', 'Phone', Decimal('5000.00')))
        self.assertTrue(ref.startswith('hp_') and ref == Payment.objects.get().ref)

    def test_asking_again_returns_the_same_payment(self):
        first = self.ready_checkout()
        second = self.checkout()
        self.assertEqual(first['id'], second.data['id'])
        self.assertEqual(Payment.objects.count(), 1)

    def test_two_buyers_can_each_have_an_open_payment(self):
        self.ready_checkout()
        self.assertEqual(self.checkout(self.cc).status_code, 201)
        self.assertEqual(Payment.objects.filter(status='pending').count(), 2)

    def test_the_accepted_offer_is_what_the_buyer_owes(self):
        self.cb.post(f'/api/marketplace/listings/{self.lid}/offers/', {'amount': '4200'}, format='json')
        offer = Offer.objects.get()
        self.ca.patch(f'/api/marketplace/offers/{offer.pk}/', {'action': 'accept'}, format='json')
        self.assertEqual(Offer.objects.get().status, 'accepted')
        d = self.ready_checkout()
        self.assertEqual(d['amount'], '4200.00')

    def test_a_pending_offer_is_not_a_price(self):
        self.cb.post(f'/api/marketplace/listings/{self.lid}/offers/', {'amount': '4200'}, format='json')
        self.assertEqual(self.ready_checkout()['amount'], '5000.00')

    def test_a_new_price_cancels_the_old_order_and_opens_a_new_one(self):
        old = self.ready_checkout()
        self.assertEqual(self.ca.patch(f'/api/marketplace/listings/{self.lid}/', {'price': '4500'}, format='json').status_code, 200)
        new = self.checkout().data
        self.assertNotEqual(old['id'], new['id'])
        self.assertEqual(new['amount'], '4500.00')
        self.assertEqual(Payment.objects.get(pk=old['id']).status, 'cancelled')
        self.assertEqual(self.fake.cancelled, [Payment.objects.get(pk=old['id']).ref])

    def test_you_cannot_pay_for_your_own_listing(self):
        self.seller_ready()
        self.assertEqual(self.checkout(self.ca).status_code, 400)

    def test_a_sold_listing_cannot_be_paid_for(self):
        self.seller_ready()
        self.ca.patch(f'/api/marketplace/listings/{self.lid}/', {'status': 'sold'}, format='json')
        r = self.checkout()
        self.assertEqual((r.status_code, 'sold' in r.data['detail']), (400, True))

    def test_only_listings_in_the_payment_currency_can_be_paid_for(self):
        other = self.sell(currency='USD', title='Laptop')
        self.seller_ready()
        r = self.checkout(lid=other['id'])
        self.assertEqual(r.status_code, 400)
        self.assertIn('BDT', r.data['detail'])
        self.assertEqual(self.fake.names(), ['link_seller'])

    def test_a_listing_with_no_price_cannot_be_paid_for(self):
        free = self.sell(price='0', title='Free chair')
        self.seller_ready()
        self.assertEqual(self.checkout(lid=free['id']).status_code, 400)

    def test_the_seller_must_have_set_up_payments(self):
        r = self.checkout()
        self.assertEqual((r.status_code, 'set up' in r.data['detail']), (400, True))
        self.assertEqual(self.fake.calls, [])

    def test_a_blocked_pair_cannot_start_a_payment(self):
        self.seller_ready()
        block_user(self.amy, self.bob)
        self.assertIn(self.checkout().status_code, (403, 404))
        self.assertFalse(Payment.objects.exists())

    def test_when_the_service_is_down_there_is_no_leftover_payment(self):
        self.seller_ready()
        self.fake.fail = PayError('down', 'PAY_UNAVAILABLE', 503)
        r = self.checkout()
        self.assertEqual(r.status_code, 503)
        self.assertFalse(Payment.objects.exists())
        self.assertEqual(self.checkout().status_code, 201)               # and the retry works

    def test_the_database_allows_one_live_payment_per_buyer_and_listing(self):
        self.ready_checkout()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Payment.objects.create(listing=Listing.objects.get(), buyer=self.bob, amount=Decimal('5000'))
        Payment.objects.filter(buyer=self.bob).update(status='cancelled')
        Payment.objects.create(listing=Listing.objects.get(), buyer=self.bob, amount=Decimal('5000'))      # a cancelled one does not block


# ------------------------------------------------------------------------------------------------------------------ claim
class ClaimTests(PayCase):
    def test_a_claim_with_no_record_yet_waits(self):
        p = self.ready_checkout()
        d = self.claim(p['id']).data
        self.assertEqual((d['status'], d['trx_id'], d['claim_state']), ('pending', 'ABC1234XYZ', 'NOT_RECEIVED'))
        self.assertEqual(Listing.objects.get().status, 'available')
        self.assertEqual(self.fake.calls[-1], ('claim', self.amy.pk, Payment.objects.get().ref, 'ABC1234XYZ', '01822222222'))

    def test_a_claim_the_payment_record_backs_completes_the_sale(self):
        self.fake.records.add('ABC1234XYZ')
        p = self.ready_checkout()
        d = self.claim(p['id']).data
        self.assertEqual((d['status'], d['evidence'], bool(d['paid_at'])), ('paid', 'PAYMENT_RECORD', True))
        listing = Listing.objects.get()
        self.assertEqual((listing.status, listing.sold_to_id), ('sold', self.bob.pk))

    def test_the_sale_tells_everyone_who_needs_to_know_and_tidies_up(self):
        SavedPost.objects.create(user=self.cat, post_id=self.lid)
        self.cc.post(f'/api/marketplace/listings/{self.lid}/offers/', {'amount': '4000'}, format='json')
        self.ready_checkout(self.cb)
        other = self.checkout(self.cc).data
        self.fake.records.add('ABC1234XYZ')
        self.claim(Payment.objects.get(buyer=self.bob).pk)
        def verbs(u):
            return set(Notification.objects.filter(recipient=u).values_list('verb', flat=True))

        self.assertTrue({'payment_received'} <= verbs(self.amy))
        self.assertTrue({'payment_confirmed', 'sold_to_you'} <= verbs(self.bob))
        self.assertIn('listing_sold', verbs(self.cat))
        self.assertEqual(Offer.objects.get().status, 'closed')
        self.assertEqual(Payment.objects.get(pk=other['id']).status, 'cancelled')       # the other buyer's open order is not needed now
        self.assertIn(Payment.objects.get(pk=other['id']).ref, self.fake.cancelled)

    def test_only_the_buyer_can_claim(self):
        p = self.ready_checkout()
        self.assertEqual(self.claim(p['id'], client=self.cc).status_code, 404)       # a stranger cannot even see it
        self.assertEqual(self.claim(p['id'], client=self.ca).status_code, 403)       # the seller can see it, but the claim is the buyer's word

    def test_bad_input_is_refused_before_calling_the_service(self):
        p = self.ready_checkout()
        calls = len(self.fake.calls)
        self.assertEqual(self.claim(p['id'], phone='12345').status_code, 400)
        self.assertEqual(self.cb.post(f'/api/payments/{p["id"]}/claim/', {'trx_id': ''}, format='json').status_code, 400)
        self.assertEqual(len(self.fake.calls), calls)

    def test_a_refusal_from_the_service_reaches_the_buyer(self):
        p = self.ready_checkout()
        self.fake.fail = PayError('Too many different transaction ids were tried for this order.', 'TOO_MANY_CLAIMS', 429)
        r = self.claim(p['id'])
        self.assertEqual((r.status_code, r.data['detail'][:8]), (429, 'Too many'))

    def test_a_paid_payment_cannot_be_claimed_again(self):
        self.fake.records.add('ABC1234XYZ')
        p = self.ready_checkout()
        self.claim(p['id'])
        self.assertEqual(self.claim(p['id']).status_code, 400)

    def test_reading_the_payment_catches_up_with_the_service(self):
        p = self.ready_checkout()
        self.claim(p['id'])
        self.fake.orders[Payment.objects.get().ref].update(payment_status='PAID', evidence='PAYMENT_RECORD')      # the webhook is late
        d = self.cb.get(f'/api/payments/{p["id"]}/').data
        self.assertEqual((d['status'], d['evidence']), ('paid', 'PAYMENT_RECORD'))
        self.assertEqual(Listing.objects.get().status, 'sold')

    def test_the_listing_page_still_loads_when_the_service_is_slow(self):
        self.ready_checkout()
        self.fake.fail = PayError('down', 'PAY_UNAVAILABLE', 503)
        r = self.cb.get(f'/api/payments/listings/{self.lid}/')
        self.assertEqual((r.status_code, len(r.data['payments'])), (200, 1))


# ------------------------------------------------------------------------------------------------------------------ the seller's side
class SellerActionTests(PayCase):
    def test_pasting_the_payment_message_settles_a_waiting_claim(self):
        p = self.ready_checkout()
        self.claim(p['id'])
        r = self.ca.post('/api/payments/seller/sms/', {'text': 'You have received Tk 5,000.00 from 01822222222. TrxID ABC1234XYZ at 08/12/2026'}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        d = self.cb.get(f'/api/payments/{p["id"]}/').data
        self.assertEqual((d['status'], d['evidence']), ('paid', 'PAYMENT_RECORD'))
        self.assertEqual(Listing.objects.get().sold_to_id, self.bob.pk)

    def test_several_messages_are_split_on_blank_lines(self):
        self.seller_ready()
        self.ca.post('/api/payments/seller/sms/', {'text': 'one TrxID AAA111\n\ntwo TrxID BBB222\n\n\nthree TrxID CCC333'}, format='json')
        self.assertEqual(len(self.fake.calls[-1][2]), 3)

    def test_empty_oversized_or_unlinked_pastes_are_refused(self):
        self.assertEqual(self.ca.post('/api/payments/seller/sms/', {'text': 'x TrxID AAA111'}, format='json').status_code, 400)   # not set up
        self.seller_ready()
        self.assertEqual(self.ca.post('/api/payments/seller/sms/', {'text': '  \n\n '}, format='json').status_code, 400)
        self.assertEqual(self.ca.post('/api/payments/seller/sms/', {'text': '\n\n'.join(f'm{i}' for i in range(51))}, format='json').status_code, 400)

    def test_the_seller_can_confirm_a_payment_they_saw_and_it_is_labelled_so(self):
        p = self.ready_checkout()
        d = self.ca.post(f'/api/payments/{p["id"]}/confirm/').data
        self.assertEqual((d['status'], d['evidence']), ('paid', 'SELLER_CONFIRMED'))
        self.assertEqual(Listing.objects.get().sold_to_id, self.bob.pk)

    def test_the_buyer_cannot_confirm_their_own_payment(self):
        p = self.ready_checkout()
        self.assertEqual(self.cb.post(f'/api/payments/{p["id"]}/confirm/').status_code, 403)
        self.assertEqual(Payment.objects.get().status, 'pending')

    def test_a_stranger_sees_nothing(self):
        p = self.ready_checkout()
        for call in (lambda: self.cc.get(f'/api/payments/{p["id"]}/'), lambda: self.cc.post(f'/api/payments/{p["id"]}/confirm/')):
            self.assertEqual(call().status_code, 404)

    def test_the_listing_page_shows_the_seller_every_payment_and_a_buyer_only_their_own(self):
        self.ready_checkout(self.cb)
        self.checkout(self.cc)
        seller_view = self.ca.get(f'/api/payments/listings/{self.lid}/').data
        self.assertEqual((seller_view['is_seller'], len(seller_view['payments']), seller_view['seller_ready']), (True, 2, True))
        buyer_view = self.cb.get(f'/api/payments/listings/{self.lid}/').data
        self.assertEqual((buyer_view['can_pay'], [x['buyer']['username'] for x in buyer_view['payments']]), (True, ['bob']))

    def test_the_sellers_payment_list_runs_a_constant_number_of_queries(self):
        self.seller_ready()
        listing = Listing.objects.get()

        def count():
            with CaptureQueriesContext(connection) as ctx:
                r = self.ca.get(f'/api/payments/listings/{self.lid}/')
            self.assertEqual(r.status_code, 200)
            return len(ctx), len(r.data['payments'])
        Payment.objects.create(listing=listing, buyer=self.bob, amount=Decimal('5000'))
        one = count()
        for i in range(4):
            Payment.objects.create(listing=listing, buyer=self.make_user(f'buyer{i}'), amount=Decimal('5000'))
        many = count()
        self.assertEqual((one[1], many[1]), (1, 5))
        self.assertEqual(one[0], many[0])

    def test_can_pay_is_false_when_it_would_be_refused(self):
        self.assertFalse(self.cb.get(f'/api/payments/listings/{self.lid}/').data['can_pay'])           # seller not set up
        self.seller_ready()
        self.assertTrue(self.cb.get(f'/api/payments/listings/{self.lid}/').data['can_pay'])
        usd = self.sell(currency='USD', title='Laptop')
        self.assertFalse(self.cb.get(f'/api/payments/listings/{usd["id"]}/').data['can_pay'])


# ------------------------------------------------------------------------------------------------------------------ webhook
class WebhookTests(PayCase):
    def setUp(self):
        super().setUp()
        self.p = self.ready_checkout()
        self.payment = Payment.objects.get()

    def test_a_signed_paid_event_completes_the_sale(self):
        r = self.post_event(self.paid_event(self.payment))
        self.assertEqual((r.status_code, r.json()['result']), (200, 'paid'))
        self.payment.refresh_from_db()
        self.assertEqual((self.payment.status, self.payment.evidence, self.payment.trx_id), ('paid', 'PAYMENT_RECORD', 'ABC1234XYZ'))
        self.assertEqual(Listing.objects.get().sold_to_id, self.bob.pk)

    def test_a_gateway_event_is_labelled_as_such(self):
        self.post_event(self.paid_event(self.payment, evidence='GATEWAY'))
        self.assertEqual(Payment.objects.get().evidence, 'GATEWAY')

    def test_a_redelivery_does_nothing_the_second_time(self):
        self.post_event(self.paid_event(self.payment))
        n = Notification.objects.count()
        r = self.post_event(self.paid_event(self.payment))
        self.assertEqual(r.json()['result'], 'duplicate')
        self.assertEqual((Notification.objects.count(), WebhookReceipt.objects.count()), (n, 1))

    def test_the_same_payment_under_a_new_event_id_is_idempotent_too(self):
        self.post_event(self.paid_event(self.payment, eid='e1'))
        n = Notification.objects.count()
        self.assertEqual(self.post_event(self.paid_event(self.payment, eid='e2')).json()['result'], 'paid')
        self.assertEqual(Notification.objects.count(), n)

    def test_the_event_id_header_is_used_when_the_body_has_none(self):
        body = self.paid_event(self.payment)
        del body['id']
        raw, header = signed(body)
        r = self.client.post('/api/payments/webhook/', raw, content_type='application/json', HTTP_X_PAYMATCH_SIGNATURE=header, HTTP_X_PAYMATCH_EVENT_ID='hdr-1')
        self.assertEqual(r.json()['result'], 'paid')
        self.assertTrue(WebhookReceipt.objects.filter(event_id='hdr-1').exists())

    def test_a_bad_signature_changes_nothing(self):
        body = self.paid_event(self.payment)
        raw, header = signed(body, secret='someone-elses-secret')
        r = self.client.post('/api/payments/webhook/', raw, content_type='application/json', HTTP_X_PAYMATCH_SIGNATURE=header)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(Payment.objects.get().status, 'pending')
        self.assertFalse(WebhookReceipt.objects.exists())

    def test_a_tampered_body_is_refused(self):
        raw, header = signed(self.paid_event(self.payment))
        r = self.client.post('/api/payments/webhook/', raw.replace(b'5000.00', b'1.00'), content_type='application/json', HTTP_X_PAYMATCH_SIGNATURE=header)
        self.assertEqual(r.status_code, 401)

    def test_a_missing_or_malformed_header_is_refused(self):
        raw, _ = signed(self.paid_event(self.payment))
        for h in ({}, {'HTTP_X_PAYMATCH_SIGNATURE': ''}, {'HTTP_X_PAYMATCH_SIGNATURE': 'garbage'}, {'HTTP_X_PAYMATCH_SIGNATURE': 't=abc,v1=00'}):
            self.assertEqual(self.client.post('/api/payments/webhook/', raw, content_type='application/json', **h).status_code, 401, h)

    def test_an_old_signature_is_a_replay(self):
        r = self.post_event(self.paid_event(self.payment), ts=int(time.time()) - 3600)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(Payment.objects.get().status, 'pending')

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get('/api/payments/webhook/').status_code, 405)

    def test_a_paid_event_for_a_different_amount_does_not_complete_the_sale(self):
        r = self.post_event(self.paid_event(self.payment, amount='4999.00'))
        self.assertEqual(r.json()['result'], 'amount_mismatch')
        self.assertEqual((Payment.objects.get().status, Listing.objects.get().status), ('pending', 'available'))

    def test_an_event_for_an_unknown_order_or_type_is_acknowledged_and_ignored(self):
        self.assertEqual(self.post_event(self.paid_event('hp_nope', eid='u1')).json()['result'], 'unknown')
        self.assertEqual(self.post_event({'id': 'u2', 'type': 'payment.matched', 'data': {}}).json()['result'], 'ignored')
        self.assertEqual(Payment.objects.get().status, 'pending')

    def test_a_reversal_marks_the_payment_and_tells_the_seller(self):
        self.post_event(self.paid_event(self.payment))
        r = self.post_event({'id': 'r1', 'type': 'order.payment_reversed', 'data': {'external_ref': self.payment.ref, 'amount': '5000.00'}})
        self.assertEqual(r.json()['result'], 'reversed')
        self.assertEqual(Payment.objects.get().status, 'reversed')
        self.assertTrue(Notification.objects.filter(recipient=self.amy, verb='payment_reversed').exists())

    def test_a_reversal_of_an_unpaid_payment_does_nothing(self):
        self.post_event({'id': 'r1', 'type': 'order.payment_reversed', 'data': {'external_ref': self.payment.ref, 'amount': '5000.00'}})
        self.assertEqual(Payment.objects.get().status, 'pending')
        self.assertFalse(Notification.objects.filter(verb='payment_reversed').exists())

    def test_after_a_reversal_the_buyer_can_start_over(self):
        self.post_event(self.paid_event(self.payment))
        self.post_event({'id': 'r1', 'type': 'order.payment_reversed', 'data': {'external_ref': self.payment.ref, 'amount': '5000.00'}})
        self.ca.patch(f'/api/marketplace/listings/{self.lid}/', {'status': 'available'}, format='json')      # the seller puts it back on sale
        self.assertEqual(self.checkout().status_code, 201)
        self.assertEqual(Payment.objects.count(), 2)

    def test_when_the_listing_was_already_sold_to_someone_else_the_seller_is_still_told(self):
        self.ca.patch(f'/api/marketplace/listings/{self.lid}/', {'status': 'sold', 'sold_to': None}, format='json')
        self.post_event(self.paid_event(self.payment))
        self.assertEqual(Payment.objects.get().status, 'paid')
        self.assertIsNone(Listing.objects.get().sold_to_id)                 # the sale record is not rewritten behind the seller's back
        self.assertTrue(Notification.objects.filter(recipient=self.amy, verb='payment_received').exists())

    def test_an_event_that_crashed_is_retried_not_dropped(self):
        with mock.patch('apps.payments.services.mark_paid', side_effect=RuntimeError('boom')), self.assertRaises(RuntimeError):
            self.post_event(self.paid_event(self.payment))
        self.assertFalse(WebhookReceipt.objects.exists())
        self.assertEqual(self.post_event(self.paid_event(self.payment)).json()['result'], 'paid')

    def test_a_signed_body_that_is_not_json_is_a_400(self):
        ts = int(time.time())
        raw = b'not json'
        header = f't={ts},v1=' + hmac.new(SECRET.encode(), f'{ts}.'.encode() + raw, hashlib.sha256).hexdigest()
        self.assertEqual(self.client.post('/api/payments/webhook/', raw, content_type='application/json', HTTP_X_PAYMATCH_SIGNATURE=header).status_code, 400)


# ------------------------------------------------------------------------------------------------------------------ the client
class VerifyWebhookTests(SimpleTestCase):
    def test_accepts_a_good_signature_and_rejects_the_rest(self):
        raw, header = signed({'a': 1}, ts=1000)
        self.assertTrue(verify_webhook(SECRET, raw, header, now=1100))
        self.assertFalse(verify_webhook(SECRET, raw, header, now=1000 + 301))
        self.assertFalse(verify_webhook(SECRET, raw + b' ', header, now=1100))
        self.assertFalse(verify_webhook('other', raw, header, now=1100))
        self.assertFalse(verify_webhook(SECRET, raw, None, now=1100))
        self.assertFalse(verify_webhook('', raw, header, now=1100))

    def test_any_one_of_several_signatures_may_match(self):            # a secret rotation sends two
        raw, header = signed({'a': 1}, ts=1000)
        self.assertTrue(verify_webhook(SECRET, raw, header + ',v1=' + '0' * 64, now=1000))
        self.assertTrue(verify_webhook(SECRET, raw, 't=1000,v1=' + '0' * 64 + ',' + header.split(',')[1], now=1000))


class _Handler(BaseHTTPRequestHandler):
    seen, status, reply = [], 200, {}

    def _go(self):
        n = int(self.headers.get('Content-Length') or 0)
        _Handler.seen.append((self.command, self.path, self.rfile.read(n), dict(self.headers)))
        out = json.dumps(_Handler.reply).encode()
        self.send_response(_Handler.status)
        self.send_header('Content-Length', str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = _go

    def log_message(self, *a):
        pass


class ClientTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.server = HTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        super().tearDownClass()

    def setUp(self):
        _Handler.seen, _Handler.status, _Handler.reply = [], 200, {'ok': True}
        self.c = PayClient(self.url, 'pk_abc', 'psk_secret', timeout=2)

    def test_every_request_is_signed_over_the_method_path_and_body(self):
        self.c.create_order(7, 'hp_1', 9, 'Bob', 'Phone', Decimal('5000.00'))
        method, path, body, h = _Handler.seen[0]
        self.assertEqual((method, path), ('POST', '/api/partners/v1/sellers/7/orders/'))
        self.assertEqual(json.loads(body), {'ref': 'hp_1', 'buyer': {'id': '9', 'name': 'Bob'}, 'title': 'Phone', 'amount': '5000.00'})
        self.assertEqual(h['X-Partner-Key'], 'pk_abc')
        self.assertEqual(h['X-Partner-Signature'], sign('psk_secret', h['X-Partner-Timestamp'], 'POST', path, body))
        self.assertLess(abs(int(h['X-Partner-Timestamp']) - time.time()), 5)

    def test_a_get_is_signed_over_an_empty_body(self):
        self.c.order(7, 'hp_1')
        method, path, body, h = _Handler.seen[0]
        self.assertEqual((method, body), ('GET', b''))
        self.assertEqual(h['X-Partner-Signature'], sign('psk_secret', h['X-Partner-Timestamp'], 'GET', path, b''))

    def test_the_signature_depends_on_every_part(self):
        base = sign('s', 1, 'POST', '/a', b'x')
        for other in (sign('t', 1, 'POST', '/a', b'x'), sign('s', 2, 'POST', '/a', b'x'), sign('s', 1, 'PUT', '/a', b'x'),
                      sign('s', 1, 'POST', '/b', b'x'), sign('s', 1, 'POST', '/a', b'y')):
            self.assertNotEqual(base, other)

    def test_a_4xx_becomes_a_pay_error_with_the_service_words_and_code(self):
        _Handler.status, _Handler.reply = 409, {'detail': 'Already used.', 'code': 'REF_REUSED'}
        with self.assertRaises(PayError) as cm:
            self.c.create_order(7, 'hp_1', 9, 'Bob', 'Phone', 1)
        self.assertEqual((cm.exception.message, cm.exception.code, cm.exception.status), ('Already used.', 'REF_REUSED', 409))

    def test_a_5xx_is_reported_as_unavailable(self):
        _Handler.status = 502
        with self.assertLogs('apps.payments', 'WARNING'), self.assertRaises(PayError) as cm:
            self.c.order(7, 'hp_1')
        self.assertEqual((cm.exception.code, cm.exception.status), ('PAY_UNAVAILABLE', 503))

    def test_an_unreachable_service_is_reported_as_unavailable(self):
        dead = PayClient('http://127.0.0.1:9', 'pk', 's', timeout=1)
        with self.assertLogs('apps.payments', 'WARNING'), self.assertRaises(PayError) as cm:
            dead.order(7, 'hp_1')
        self.assertEqual((cm.exception.code, cm.exception.status), ('PAY_UNAVAILABLE', 503))

    def test_get_client_reads_the_settings(self):
        with override_settings(PAY_URL='http://x.test/', PAY_KEY_ID='pk_1', PAY_SECRET='psk_1', PAY_TIMEOUT=3):
            c = pay_client.get_client()
        self.assertEqual((c.url, c.key_id, c.secret, c.timeout), ('http://x.test', 'pk_1', 'psk_1', 3))
