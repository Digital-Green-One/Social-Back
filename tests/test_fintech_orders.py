"""Buying with the wallet (escrow), disputes, deadlines and provider webhooks. The rule above all: PRACTICE MONEY HAS NO REAL-WORLD EFFECT."""
import hashlib
import hmac
import io
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.utils import timezone

from apps.fintech import ledger, orders, providers, services
from apps.fintech.models import Account, FintechProfile, Intent, Journal, Order, WebhookReceipt
from apps.fintech.providers import Provider, ProviderError, StartResult, VerifyResult
from apps.friends.services import block_user
from apps.marketplace.models import Listing
from apps.notifications.models import Notification

from .base import Base, png

D = Decimal
SECRET = 'whsec_fake_test'
ON = dict(FINTECH_ENABLED=True, FINTECH_MODE='practice', FINTECH_TOPUP_MIN=50, FINTECH_TOPUP_MAX=50000, FINTECH_MAX_BALANCE=200000, FINTECH_CURRENCY='BDT',
          FINTECH_FEE_PERCENT='2.0', FINTECH_SHIP_DAYS=7, FINTECH_RELEASE_DAYS=7, FINTECH_WEBHOOK_SECRET=SECRET)


@override_settings(**ON)
class OrderCase(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.staff = self.make_user('boss', is_staff=True)
        self.ca, self.cb, self.cc, self.cs = (self.client_for(u) for u in (self.amy, self.bob, self.cat, self.staff))
        self.lid = self.sell()

    def sell(self, price='5000', currency='BDT', title='Phone', client=None):
        r = (client or self.ca).post('/api/marketplace/listings/', {'title': title, 'price': price, 'currency': currency, 'category': 'Electronics',
                                                                   'condition': 'good', 'media': [png()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data['id']

    def optin(self, *users):
        for u in users:
            self.client_for(u).put('/api/fintech/profile/', {'practice': True}, format='json')

    def fund(self, user, amount='6000'):
        c = self.client_for(user)
        i = c.post('/api/fintech/topups/', {'amount': amount}, format='json').data
        self.assertEqual(c.post(f'/api/fintech/topups/{i["id"]}/practice/', {'outcome': 'success'}, format='json').data['status'], 'succeeded')

    def ready(self):
        self.optin(self.amy, self.bob)
        self.fund(self.bob)

    def buy(self, lid=None, rid='req-0000001', client=None):
        return (client or self.cb).post(f'/api/fintech/listings/{lid or self.lid}/buy/', {'request_id': rid}, format='json')

    def placed(self, **kw):
        r = self.buy(**kw)
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def act(self, order, action, client, **body):
        return client.post(f'/api/fintech/orders/{order["id"]}/{action}/', body, format='json')

    def bal(self, user):
        return ledger.balance(user)

    def verbs(self, user):
        return set(Notification.objects.filter(recipient=user).values_list('verb', flat=True))

    def assertBooks(self):
        self.assertEqual(ledger.mismatches(), [])


# ------------------------------------------------------------------------------------------------------------------ the fence
class PracticeFenceTests(OrderCase):
    def test_a_practice_order_never_touches_the_real_listing_or_reviews(self):
        self.ready()
        o = self.placed()
        self.act(o, 'ship', self.ca)
        self.act(o, 'confirm', self.cb)
        li = Listing.objects.get()
        self.assertEqual((li.status, li.sold_to_id), ('available', None))
        self.assertEqual(self.cb.get(f'/api/marketplace/listings/{self.lid}/').data['deal']['bought_by_me'], False)
        real = {'payment_received', 'payment_confirmed', 'sold_to_you', 'listing_sold', 'credits_added'}
        for u in (self.amy, self.bob):
            self.assertEqual(self.verbs(u) & real, set() if u == self.amy else {'credits_added'} & set())

    def test_the_messages_say_it_is_play_money(self):
        self.ready()
        o = self.placed()
        n = Notification.objects.get(recipient=self.amy, verb='fin_funded')
        self.assertIn('PRACTICE', n.message)
        self.assertIn('do not hand over goods', n.message)
        self.act(o, 'ship', self.ca)
        self.assertIn('practice', Notification.objects.get(recipient=self.bob, verb='fin_shipped').message)
        self.assertTrue(self.cb.get(f'/api/fintech/orders/{o["id"]}/').data['practice'])

    def test_both_people_must_have_switched_practice_on(self):
        self.fund(self.bob)
        r = self.buy()
        self.assertEqual(r.status_code, 400)
        self.assertIn('Switch on practice money', r.data['detail'])
        self.optin(self.bob)
        r = self.buy()
        self.assertIn('seller has not switched on', r.data['detail'])
        self.optin(self.amy)
        self.assertEqual(self.buy().status_code, 201)
        self.assertEqual(Order.objects.count(), 1)

    def test_switching_it_off_is_possible_and_the_page_knows(self):
        self.optin(self.amy)
        self.assertTrue(self.ca.get('/api/fintech/').data['practice'])
        self.ca.put('/api/fintech/profile/', {'practice': False}, format='json')
        self.assertFalse(self.ca.get('/api/fintech/').data['practice'])

    def test_real_money_mode_refuses_wallet_orders_until_a_custody_provider_exists(self):
        self.ready()
        with override_settings(FINTECH_MODE='live'):
            r = self.buy()
            self.assertEqual(r.status_code, 400)
            self.assertIn('licensed provider', r.data['detail'])
            self.assertFalse(self.cb.get(f'/api/fintech/listings/{self.lid}/').data['can_buy'])
        self.assertFalse(Order.objects.exists())

    def test_in_real_money_mode_only_a_provider_that_holds_the_funds_may_fund_a_wallet(self):
        class Gateway(Provider):             # pays Hubbly's own merchant account: custody is False
            name, custody = 'gw', False

            def start(self, intent):
                return StartResult('gw_1', 'https://pay.example/x')

        class Partner(Gateway):              # a licensed partner holding each person's money
            name, custody = 'partner', True

        with mock.patch.dict(providers.REGISTRY, {'gw': Gateway, 'partner': Partner}), override_settings(FINTECH_MODE='live'):
            r = self.cb.post('/api/fintech/topups/', {'amount': '100', 'provider': 'gw'}, format='json')
            self.assertEqual(r.status_code, 400)
            self.assertIn('does not hold your money', str(r.data))
            self.assertFalse(Intent.objects.exists())
            self.assertEqual(self.cb.post('/api/fintech/topups/', {'amount': '100', 'provider': 'partner'}, format='json').status_code, 201)
            self.assertTrue(providers.custody_available())
        self.assertFalse(providers.custody_available())


# ------------------------------------------------------------------------------------------------------------------ placing and refusals
class PlaceOrderTests(OrderCase):
    def test_buying_sets_the_money_aside_and_tells_the_seller(self):
        self.ready()
        o = self.placed()
        self.assertEqual((o['status'], o['amount'], o['practice'], o['you'], o['actions']), ('funded', '5000.00', True, 'buyer', ['cancel']))
        self.assertEqual((self.bal(self.bob), ledger.hold(Order.objects.get().ref).balance), (D('1000.00'), D('5000.00')))
        self.assertIn('fin_funded', self.verbs(self.amy))
        self.assertBooks()

    def test_not_enough_in_the_wallet_says_how_much_more_and_creates_nothing(self):
        self.optin(self.amy, self.bob)
        self.fund(self.bob, '1000')
        r = self.buy()
        self.assertEqual((r.status_code, r.data['shortfall']), (400, '4000.00'))
        self.assertEqual((Order.objects.count(), Journal.objects.filter(kind='order_fund').count(), self.bal(self.bob)), (0, 0, D('1000.00')))

    def test_a_double_click_buys_once(self):
        self.ready()
        a, b = self.placed(rid='click-00000001'), self.placed(rid='click-00000001')
        self.assertEqual((a['id'], Order.objects.count(), self.bal(self.bob)), (b['id'], 1, D('1000.00')))

    def test_a_request_id_is_required(self):
        self.ready()
        for rid in ('short', 'has spaces here', ''):
            self.assertEqual(self.buy(rid=rid).status_code, 400, rid)

    def test_only_one_order_can_be_in_progress_per_listing(self):
        self.optin(self.amy, self.bob, self.cat)
        self.fund(self.bob)
        self.fund(self.cat)
        o = self.placed()
        r = self.buy(client=self.cc, rid='req-0000002')
        self.assertEqual(r.status_code, 400)
        self.assertIn('already has an order', r.data['detail'])
        self.act(o, 'cancel', self.cb)
        self.assertEqual(self.buy(client=self.cc, rid='req-0000003').status_code, 201)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Order.objects.create(listing=Listing.objects.get(), title='x', buyer=self.bob, seller=self.amy, amount=D('1'), request_key='x:y')

    def test_refusals_are_the_same_as_for_any_purchase(self):
        self.ready()
        self.optin(self.amy)
        self.fund(self.amy)
        self.assertEqual(self.buy(client=self.ca).status_code, 400)                                  # your own listing
        usd = self.sell(currency='USD', title='Dollar')
        self.assertEqual(self.buy(lid=usd, rid='req-usd-0001').status_code, 400)
        self.ca.patch(f'/api/marketplace/listings/{self.lid}/', {'status': 'sold'}, format='json')
        self.assertIn('sold', self.buy().data['detail'])
        self.assertFalse(Order.objects.exists())

    def test_a_blocked_pair_cannot_trade(self):
        self.ready()
        block_user(self.amy, self.bob)
        self.assertIn(self.buy().status_code, (403, 404))
        self.assertFalse(Order.objects.exists())

    def test_the_accepted_offer_is_the_price_and_a_free_item_is_refused(self):
        self.ready()
        self.cb.post(f'/api/marketplace/listings/{self.lid}/offers/', {'amount': '4200'}, format='json')
        offer = self.cb.get(f'/api/marketplace/listings/{self.lid}/offers/').data['results'][0]
        self.ca.patch(f'/api/marketplace/offers/{offer["id"]}/', {'action': 'accept'}, format='json')
        self.assertEqual(self.placed()['amount'], '4200.00')
        free = self.sell(price='0', title='Free chair')
        self.assertEqual(self.buy(lid=free, rid='req-free-0001').status_code, 400)

    def test_the_listing_page_says_whether_you_can_buy_and_why_not(self):
        d = self.cb.get(f'/api/fintech/listings/{self.lid}/').data
        self.assertEqual((d['enabled'], d['can_buy'], d['practice'], d['amount'], d['order']), (True, False, True, '5000.00', None))
        self.assertIn('Switch on practice', d['reason'])
        self.ready()
        d = self.cb.get(f'/api/fintech/listings/{self.lid}/').data
        self.assertEqual((d['can_buy'], d['reason'], d['balance']), (True, None, '6000.00'))

    def test_off_means_off(self):
        with override_settings(FINTECH_ENABLED=False):
            self.assertEqual(self.cb.get(f'/api/fintech/listings/{self.lid}/').data, {'enabled': False})
            self.assertEqual(self.buy().status_code, 400)


# ------------------------------------------------------------------------------------------------------------------ the lifecycle
class LifecycleTests(OrderCase):
    def setUp(self):
        super().setUp()
        self.ready()
        self.o = self.placed()

    def test_ship_then_confirm_pays_the_seller_minus_the_fee(self):
        s = self.act(self.o, 'ship', self.ca).data
        self.assertEqual((s['status'], s['actions'], bool(s['shipped_at'])), ('shipped', ['cancel'], True))
        self.assertIn('fin_shipped', self.verbs(self.bob))
        self.assertEqual(self.cb.get(f'/api/fintech/orders/{self.o["id"]}/').data['actions'], ['confirm', 'dispute'])
        d = self.act(self.o, 'confirm', self.cb).data
        self.assertEqual((d['status'], d['fee']), ('released', '100.00'))
        self.assertEqual((self.bal(self.amy), ledger.fees().balance, ledger.hold(Order.objects.get().ref).balance), (D('4900.00'), D('100.00'), D('0')))
        self.assertIn('fin_released', self.verbs(self.amy))
        self.assertBooks()

    def test_the_fee_rounds_half_up_and_never_exceeds_the_amount(self):
        with override_settings(FINTECH_FEE_PERCENT='0.333'):
            self.assertEqual(orders.fee_for(D('1000')), D('3.33'))
            self.assertEqual(orders.fee_for(D('1.55')), D('0.01'))
            self.assertEqual(orders.fee_for(D('1.50')), D('0.00'))
        with override_settings(FINTECH_FEE_PERCENT='150'):
            self.assertEqual(orders.fee_for(D('1000')), D('1000'))

    def test_a_hundred_percent_fee_pays_the_seller_nothing_and_still_balances(self):
        with override_settings(FINTECH_FEE_PERCENT='100'):
            self.act(self.o, 'ship', self.ca)
            self.act(self.o, 'confirm', self.cb)
        self.assertEqual((self.bal(self.amy), ledger.fees().balance), (D('0'), D('5000.00')))
        self.assertBooks()

    def test_only_the_right_person_can_do_each_step(self):
        self.assertEqual(self.act(self.o, 'ship', self.cb).status_code, 403)
        self.assertEqual(self.act(self.o, 'confirm', self.cb).status_code, 400)           # not shipped yet
        self.assertEqual(self.act(self.o, 'ship', self.cc).status_code, 404)              # a stranger cannot even see it
        self.act(self.o, 'ship', self.ca)
        self.assertEqual(self.act(self.o, 'confirm', self.ca).status_code, 403)
        self.assertEqual(self.act(self.o, 'ship', self.ca).status_code, 400)              # not twice
        self.assertEqual(self.act(self.o, 'nonsense', self.ca).status_code, 404)

    def test_the_buyer_can_cancel_before_shipping_and_gets_everything_back(self):
        d = self.act(self.o, 'cancel', self.cb).data
        self.assertEqual((d['status'], self.bal(self.bob), self.bal(self.amy), ledger.fees().balance), ('refunded', D('6000.00'), D('0'), D('0')))
        self.assertIn('fin_refunded', self.verbs(self.amy))
        self.assertEqual(self.act(self.o, 'cancel', self.cb).status_code, 400)            # not twice
        self.assertBooks()

    def test_once_shipped_the_buyer_must_dispute_but_the_seller_can_still_refund(self):
        self.act(self.o, 'ship', self.ca)
        r = self.act(self.o, 'cancel', self.cb)
        self.assertEqual(r.status_code, 400)
        self.assertIn('dispute', r.data['detail'])
        self.assertEqual(self.act(self.o, 'cancel', self.ca).data['status'], 'refunded')
        self.assertEqual(self.bal(self.bob), D('6000.00'))
        self.assertBooks()

    def test_a_released_order_cannot_be_refunded_or_released_again(self):
        self.act(self.o, 'ship', self.ca)
        self.act(self.o, 'confirm', self.cb)
        for who, action in ((self.ca, 'cancel'), (self.cb, 'cancel'), (self.cb, 'confirm')):
            self.assertEqual(self.act(self.o, action, who).status_code, 400)
        self.assertEqual(self.bal(self.amy), D('4900.00'))

    def test_each_money_move_happens_once_even_if_replayed(self):
        self.act(self.o, 'ship', self.ca)
        row = Order.objects.get()
        orders.confirm(row, self.bob)
        before = Journal.objects.count()
        with self.assertRaises(Exception):
            orders.confirm(row, self.bob)
        self.assertEqual(Journal.objects.count(), before)
        _, made = ledger.post(f'order:{row.ref}:release', 'order_release', [(ledger.wallet(self.amy), D('1')), (ledger.fees(), D('-1'))])
        self.assertFalse(made)

    def test_the_orders_list_shows_each_person_their_own(self):
        d = self.cb.get('/api/fintech/orders/').data['results']
        self.assertEqual([(x['id'], x['you']) for x in d], [(self.o['id'], 'buyer')])
        self.assertEqual(self.ca.get('/api/fintech/orders/').data['results'][0]['you'], 'seller')
        self.assertEqual(self.cc.get('/api/fintech/orders/').data['results'], [])


# ------------------------------------------------------------------------------------------------------------------ disputes
class DisputeTests(OrderCase):
    def setUp(self):
        super().setUp()
        self.ready()
        self.o = self.placed()
        self.act(self.o, 'ship', self.ca)

    def dispute(self, client=None, reason='It arrived broken and the screen is cracked'):
        return self.act(self.o, 'dispute', client or self.cb, reason=reason)

    def test_a_dispute_freezes_the_money_and_tells_the_seller(self):
        d = self.dispute().data
        self.assertEqual((d['status'], d['actions'], d['dispute_reason'][:9]), ('disputed', [], 'It arrive'))
        self.assertIn('fin_disputed', self.verbs(self.amy))
        self.assertEqual((ledger.hold(Order.objects.get().ref).balance, self.act(self.o, 'confirm', self.cb).status_code), (D('5000.00'), 400))
        self.assertBooks()

    def test_a_dispute_needs_a_reason_the_buyer_and_a_shipped_order(self):
        self.assertEqual(self.dispute(reason='bad').status_code, 400)
        self.assertEqual(self.dispute(self.ca).status_code, 403)
        fresh = self.sell(title='Second')
        self.fund(self.bob)
        o2 = self.placed(lid=fresh, rid='req-0000009')
        self.assertEqual(self.act(o2, 'dispute', self.cb, reason='Not shipped yet at all, please').status_code, 400)

    def test_staff_decide_release_or_refund_with_a_recorded_reason(self):
        self.dispute()
        listed = self.cs.get('/api/fintech/admin/disputes/').data['results']
        self.assertEqual([x['id'] for x in listed], [self.o['id']])
        r = self.cs.post(f'/api/fintech/admin/orders/{self.o["id"]}/resolve/', {'outcome': 'refund', 'note': 'Photos show the damage'}, format='json')
        self.assertEqual((r.status_code, r.data['status'], r.data['resolution_note']), (200, 'refunded', 'Photos show the damage'))
        self.assertEqual((self.bal(self.bob), self.bal(self.amy)), (D('6000.00'), D('0')))
        self.assertEqual(Order.objects.get().resolved_by_id, self.staff.pk)
        self.assertTrue({'fin_refunded'} <= self.verbs(self.bob) and {'fin_refunded'} <= self.verbs(self.amy))
        self.assertBooks()

    def test_releasing_a_dispute_pays_the_seller_minus_the_fee(self):
        self.dispute()
        self.cs.post(f'/api/fintech/admin/orders/{self.o["id"]}/resolve/', {'outcome': 'release', 'note': 'Item was as described'}, format='json')
        self.assertEqual((self.bal(self.amy), ledger.fees().balance), (D('4900.00'), D('100.00')))
        self.assertBooks()

    def test_only_staff_resolve_and_only_disputes_and_with_a_reason(self):
        self.dispute()
        url = f'/api/fintech/admin/orders/{self.o["id"]}/resolve/'
        for c in (self.ca, self.cb, self.cc):
            self.assertEqual(c.post(url, {'outcome': 'refund', 'note': 'whatever I like'}, format='json').status_code, 403)
        self.assertEqual(self.cs.post(url, {'outcome': 'refund', 'note': 'no'}, format='json').status_code, 400)
        self.assertEqual(self.cs.post(url, {'outcome': 'steal', 'note': 'a reason here'}, format='json').status_code, 400)
        self.cs.post(url, {'outcome': 'refund', 'note': 'a good reason'}, format='json')
        self.assertEqual(self.cs.post(url, {'outcome': 'release', 'note': 'changed my mind'}, format='json').status_code, 400)
        self.assertEqual(self.cc.get('/api/fintech/admin/disputes/').status_code, 403)


# ------------------------------------------------------------------------------------------------------------------ deadlines
class DeadlineTests(OrderCase):
    def setUp(self):
        super().setUp()
        self.ready()
        self.o = self.placed()

    def late(self, days=1):
        Order.objects.update(deadline_at=timezone.now() - timedelta(days=days))

    def test_a_seller_who_never_ships_means_the_buyer_is_refunded_when_anyone_looks(self):
        self.late()
        d = self.cb.get(f'/api/fintech/orders/{self.o["id"]}/').data
        self.assertEqual((d['status'], self.bal(self.bob)), ('refunded', D('6000.00')))
        self.assertTrue({'fin_refunded'} <= self.verbs(self.bob))
        self.assertBooks()

    def test_a_buyer_who_never_answers_means_the_seller_is_paid(self):
        self.act(self.o, 'ship', self.ca)
        self.late()
        d = self.ca.get(f'/api/fintech/orders/{self.o["id"]}/').data
        self.assertEqual((d['status'], self.bal(self.amy), d['fee']), ('released', D('4900.00'), '100.00'))
        self.assertBooks()

    def test_a_dispute_stops_the_clock(self):
        self.act(self.o, 'ship', self.ca)
        self.act(self.o, 'dispute', self.cb, reason='It arrived broken, see the photos')
        Order.objects.update(deadline_at=timezone.now() - timedelta(days=30))
        self.assertEqual(self.ca.get(f'/api/fintech/orders/{self.o["id"]}/').data['status'], 'disputed')
        self.assertEqual(orders.apply_due(), 0)

    def test_nothing_happens_before_the_deadline(self):
        self.assertEqual(self.cb.get(f'/api/fintech/orders/{self.o["id"]}/').data['status'], 'funded')
        self.assertEqual(orders.apply_due(), 0)

    def test_the_command_settles_orders_nobody_opened_and_is_safe_to_repeat(self):
        self.late()
        out = io.StringIO()
        call_command('release_due_orders', stdout=out)
        self.assertIn('1 order(s) settled', out.getvalue())
        out = io.StringIO()
        call_command('release_due_orders', stdout=out)
        self.assertIn('0 order(s) settled', out.getvalue())
        self.assertEqual((Order.objects.get().status, self.bal(self.bob)), ('refunded', D('6000.00')))
        self.assertBooks()

    def test_the_orders_list_applies_due_deadlines_too(self):
        self.late()
        self.assertEqual(self.cb.get('/api/fintech/orders/').data['results'][0]['status'], 'refunded')


# ------------------------------------------------------------------------------------------------------------------ escrow checks
class EscrowCheckTests(OrderCase):
    def test_the_books_check_catches_money_missing_from_a_hold(self):
        self.ready()
        o = self.placed()
        self.assertEqual(ledger.mismatches(), [])
        h = ledger.hold(Order.objects.get().ref)
        Account.objects.filter(pk=h.pk).update(balance=D('4000'))
        self.assertIn('escrow', {m['problem'] for m in ledger.mismatches()})
        Account.objects.filter(pk=h.pk).update(balance=D('5000'))
        self.act(o, 'cancel', self.cb)
        Account.objects.filter(pk=h.pk).update(balance=D('5'))                      # a finished order must have an empty hold
        self.assertIn('escrow', {m['problem'] for m in ledger.mismatches()})

    def test_a_hold_can_never_go_negative(self):
        self.ready()
        self.placed()
        with self.assertRaises(ledger.InsufficientFunds):
            ledger.post('steal', 'x', [(ledger.hold(Order.objects.get().ref), D('-9999')), (ledger.fees(), D('9999'))])


# ------------------------------------------------------------------------------------------------------------------ webhooks
class WebhookTests(OrderCase):
    def setUp(self):
        super().setUp()
        self.i = self.cb.post('/api/fintech/topups/', {'amount': '500'}, format='json').data
        self.row = Intent.objects.get()

    def send(self, body=None, secret=SECRET, provider='fake'):
        body = body or {'id': 'evt-1', 'provider_ref': self.row.provider_ref}
        raw = json.dumps(body).encode()
        sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return self.client.post(f'/api/fintech/webhooks/{provider}/', raw, content_type='application/json', HTTP_X_FAKE_SIGNATURE=sig)

    def test_a_signed_event_makes_us_ask_the_provider_and_settle(self):
        providers.get('fake').simulate(self.row, 'success')
        r = self.send()
        self.assertEqual((r.status_code, r.json()['result']), (200, 'settled'))
        self.assertEqual((Intent.objects.get().status, self.bal(self.bob)), ('succeeded', D('500.00')))
        self.assertBooks()

    def test_the_payloads_own_claim_is_never_believed(self):
        r = self.send({'id': 'evt-2', 'provider_ref': self.row.provider_ref, 'status': 'paid', 'amount': '500.00'})
        self.assertEqual(r.json()['result'], 'settled')                                   # we asked; the provider says it is still open
        self.assertEqual((Intent.objects.get().status, self.bal(self.bob)), ('pending', D('0')))

    def test_a_replay_changes_nothing(self):
        providers.get('fake').simulate(self.row, 'success')
        self.send()
        self.assertEqual(self.send().json()['result'], 'duplicate')
        self.assertEqual((self.bal(self.bob), Journal.objects.count(), WebhookReceipt.objects.count()), (D('500.00'), 1, 1))

    def test_a_bad_or_missing_signature_changes_nothing(self):
        providers.get('fake').simulate(self.row, 'success')
        self.assertEqual(self.send(secret='someone-elses').status_code, 401)
        self.assertEqual(self.client.post('/api/fintech/webhooks/fake/', b'{}', content_type='application/json').status_code, 401)
        with override_settings(FINTECH_WEBHOOK_SECRET=''):
            self.assertEqual(self.send(secret='').status_code, 401)
        self.assertEqual((Intent.objects.get().status, self.bal(self.bob), WebhookReceipt.objects.count()), ('pending', D('0'), 0))

    def test_an_unknown_provider_or_payment_is_acknowledged_safely(self):
        self.assertEqual(self.send(provider='nope').status_code, 404)
        self.assertEqual(self.send({'id': 'evt-9', 'provider_ref': 'fk_missing'}).json()['result'], 'unknown')
        self.assertEqual(self.client.get('/api/fintech/webhooks/fake/').status_code, 405)

    def test_an_event_that_crashed_is_retried_not_dropped(self):
        providers.get('fake').simulate(self.row, 'success')
        with mock.patch('apps.fintech.services.settle', side_effect=RuntimeError('boom')):
            self.assertEqual(self.send().status_code, 503)
        self.assertFalse(WebhookReceipt.objects.exists())
        self.assertEqual(self.send().json()['result'], 'settled')
        self.assertEqual(self.bal(self.bob), D('500.00'))
