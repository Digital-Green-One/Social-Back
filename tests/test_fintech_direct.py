"""Paying a seller directly with real money: claims, the seller's payment records, matching, settling. Service-level (the HTTP layer has its
own tests). The rules above all: a claim never settles anything alone; one payment pays one order, once; only the seller's own records
count; and, unlike practice money, a settled direct order really sells the listing."""
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.test import override_settings
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from apps.fintech import ledger
from apps.fintech.direct import claims, engine, sales
from apps.fintech.models import FintechProfile, Order, PaymentRecord
from apps.marketplace.models import Listing
from apps.notifications.models import Notification

from .base import Base, png

D = Decimal
ON = dict(FINTECH_ENABLED=True, FINTECH_DIRECT_ENABLED=True, FINTECH_MODE='practice', FINTECH_CURRENCY='BDT')


def dhaka(delta=timedelta(minutes=1)) -> str:
    """A message time on the phone's clock (Bangladesh time), shortly after the order was placed."""
    return (timezone.now() + delta).astimezone(ZoneInfo('Asia/Dhaka')).strftime('%d/%m/%Y %H:%M')


def sms(amount='5,000.00', phone='01712345678', trx='9G7A1B2C3D', when=None):
    when = when or dhaka()
    return f'You have received Tk {amount} from {phone}. Fee Tk 0.00. Balance Tk 9,000.00. TrxID {trx} at {when}'


@override_settings(**ON)
class DirectCase(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca = self.client_for(self.amy)
        self.lid = self.sell()
        sales.set_numbers(self.amy, '01811111111', '')

    def sell(self, price='5000', title='Phone'):
        r = self.ca.post('/api/marketplace/listings/', {'title': title, 'price': price, 'currency': 'BDT', 'category': 'Electronics',
                                                         'condition': 'good', 'media': [png()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data['id']

    def listing(self, lid=None):
        return Listing.objects.get(pk=lid or self.lid)

    def place(self, buyer=None, lid=None):
        return sales.place(self.listing(lid), buyer or self.bob)

    def verbs(self, user):
        return set(Notification.objects.filter(recipient=user).values_list('verb', flat=True))


class SetupTests(DirectCase):
    def test_numbers_are_normalised_and_checked(self):
        p = sales.set_numbers(self.amy, '+88 01711-222333', '8801911222333')
        self.assertEqual((p.bkash_number, p.nagad_number), ('01711222333', '01911222333'))
        for bad in ('12345', '0171122233', 'abc'):
            with self.assertRaises(serializers.ValidationError):
                sales.set_numbers(self.amy, bad, '')
        with self.assertRaises(serializers.ValidationError):
            sales.set_numbers(self.amy, '', '')

    @override_settings(FINTECH_DIRECT_ENABLED=False)
    def test_it_can_be_switched_off(self):
        with self.assertRaises(serializers.ValidationError):
            self.place()

    def test_cannot_pay_your_own_listing_a_sold_one_or_one_without_numbers(self):
        with self.assertRaises(serializers.ValidationError):
            sales.place(self.listing(), self.amy)
        FintechProfile.objects.filter(user=self.amy).update(bkash_number='', nagad_number='')
        with self.assertRaises(serializers.ValidationError) as c:
            self.place()
        self.assertIn('not set up payments', str(c.exception.detail))

    def test_the_price_is_the_agreed_price_and_placing_twice_is_one_order(self):
        a = self.place()
        self.assertEqual((a.amount, a.status, a.funding, a.practice), (D('5000.00'), 'awaiting', 'direct', False))
        self.assertEqual(self.place().pk, a.pk)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(sales.pay_to(a)['bkash'], '01811111111')


class ClaimTests(DirectCase):
    def test_claim_is_checked_and_capped(self):
        o = self.place()
        with self.assertRaises(PermissionDenied):
            sales.claim(o, self.cat, 'AAAA1111', '01711111111')
        with self.assertRaises(serializers.ValidationError):
            sales.claim(o, self.bob, 'x', '01711111111')
        with self.assertRaises(serializers.ValidationError):
            sales.claim(o, self.bob, 'AAAA1111', '123')
        sales.claim(o, self.bob, 'aaaa1111', '+8801711111111')
        o.refresh_from_db()
        self.assertEqual((o.claimed_trx_id, o.claimed_phone, o.claim_changes), ('AAAA1111', '01711111111', 0))
        sales.claim(o, self.bob, 'AAAA1111', '01711111111')                      # same claim again: not a change
        for i in range(3):
            sales.claim(o, self.bob, f'BBBB000{i}', '01711111111')
        with self.assertRaises(serializers.ValidationError) as c:
            sales.claim(o, self.bob, 'CCCC0000', '01711111111')
        self.assertIn('too many times', str(c.exception.detail))

    def test_a_claim_alone_never_settles_anything(self):
        o = self.place()
        sales.claim(o, self.bob, 'AAAA1111', '01711111111')
        o.refresh_from_db()
        self.assertEqual(o.status, 'awaiting')
        self.assertEqual(self.listing().status, 'available')
        o.refresh_from_db()
        self.assertEqual(sales.states(self.amy, [o])[o.pk], claims.NOT_RECEIVED)


class SettleTests(DirectCase):
    def test_claim_then_the_seller_pastes_the_sms_settles_and_sells(self):
        o = self.place()
        sales.claim(o, self.bob, '9G7A1B2C3D', '01712345678')
        s = sales.import_sms(self.amy, sms())
        self.assertEqual((s['created'], s['auto_applied']), (1, 1))
        o.refresh_from_db()
        self.assertEqual((o.status, o.evidence), ('paid', 'PAYMENT_RECORD'))
        rec = PaymentRecord.objects.get()
        self.assertEqual((rec.seller, rec.settled_ref, rec.amount, rec.provider), (self.amy, o.ref, D('5000.00'), 'BKASH'))
        li = self.listing()
        self.assertEqual((li.status, li.sold_to), ('sold', self.bob))
        self.assertEqual(sales.states(self.amy, [o])[o.pk], claims.CONFIRMED)
        self.assertEqual(self.verbs(self.amy) & {'payment_received'}, {'payment_received'})
        self.assertEqual(self.verbs(self.bob) & {'payment_confirmed', 'sold_to_you'}, {'payment_confirmed', 'sold_to_you'})

    def test_the_sms_first_then_the_claim_also_settles(self):
        o = self.place()
        sales.import_sms(self.amy, sms())
        self.assertEqual(Order.objects.get(pk=o.pk).status, 'awaiting')
        sales.claim(o, self.bob, '9G7A1B2C3D', '01712345678')
        self.assertEqual(Order.objects.get(pk=o.pk).status, 'paid')

    def test_pasting_the_same_message_twice_counts_once(self):
        sales.import_sms(self.amy, sms())
        s = sales.import_sms(self.amy, sms())
        self.assertEqual((s['created'], s['duplicates']), (0, 1))
        self.assertEqual(PaymentRecord.objects.count(), 1)

    def test_a_wrong_amount_does_not_settle(self):
        o = self.place()
        sales.claim(o, self.bob, '9G7A1B2C3D', '01712345678')
        sales.import_sms(self.amy, sms(amount='4,000.00'))
        o.refresh_from_db()
        self.assertEqual(o.status, 'awaiting')
        self.assertEqual(sales.states(self.amy, [o])[o.pk], claims.AMOUNT_MISMATCH)

    def test_a_payment_from_someone_else_is_flagged_not_settled(self):
        o = self.place()
        sales.claim(o, self.bob, '9G7A1B2C3D', '01799999999')
        sales.import_sms(self.amy, sms(phone='01712345678'))
        o.refresh_from_db()
        self.assertEqual(o.status, 'awaiting')
        self.assertEqual(sales.states(self.amy, [o])[o.pk], claims.OTHER_PAYER)

    def test_one_payment_pays_only_one_order(self):
        lid2 = self.sell(title='Watch')
        a, b = self.place(self.bob), self.place(self.cat, lid2)
        for o in (a, b):
            sales.claim(o, o.buyer, '9G7A1B2C3D', '01712345678')
        sales.import_sms(self.amy, sms())
        statuses = sorted(Order.objects.values_list('status', flat=True))
        self.assertEqual(statuses.count('paid') + statuses.count('awaiting'), 2)
        self.assertLessEqual(statuses.count('paid'), 1)

    def test_only_the_sellers_own_records_count(self):
        """Another seller's SMS can never settle my order, even with the right TrxID."""
        lid2 = self.sell(title='Watch')
        sales.set_numbers(self.cat, '01833333333', '')
        o = self.place(self.bob)
        sales.claim(o, self.bob, '9G7A1B2C3D', '01712345678')
        sales.import_sms(self.cat, sms())
        o.refresh_from_db()
        self.assertEqual(o.status, 'awaiting')
        self.assertEqual(sales.states(self.amy, [o])[o.pk], claims.NOT_RECEIVED)

    def test_a_used_payment_is_flagged_on_a_later_claim(self):
        o1 = self.place(self.bob)
        sales.claim(o1, self.bob, '9G7A1B2C3D', '01712345678')
        sales.import_sms(self.amy, sms())
        lid2 = self.sell(title='Watch')
        o2 = self.place(self.cat, lid2)
        sales.claim(o2, self.cat, '9G7A1B2C3D', '01712345678')
        o2.refresh_from_db()
        self.assertEqual(o2.status, 'awaiting')
        self.assertIn(sales.states(self.amy, [o2])[o2.pk], (claims.USED_BY_OTHER, claims.DUPLICATE_CLAIM))

    def test_a_payment_older_than_the_order_is_never_settled_automatically(self):
        """Replaying an old real payment against a new order is the obvious trick: it needs the seller's eyes."""
        o = self.place()
        sales.claim(o, self.bob, '9G7A1B2C3D', '01712345678')
        s = sales.import_sms(self.amy, sms(when=dhaka(-timedelta(days=4))))
        o.refresh_from_db()
        self.assertEqual((o.status, s['auto_applied']), ('awaiting', 0))

    def test_a_message_that_cannot_be_read_is_shown_back_not_dropped(self):
        s = sales.import_sms(self.amy, 'hello there, your parcel is on the way')
        self.assertEqual(s['created'], 0)
        self.assertEqual(s['unparsed'] + s['ignored'], 1)

    def test_money_you_sent_is_ignored(self):
        s = sales.import_sms(self.amy, 'You have sent Tk 500.00 to 01712345678. TrxID ZZ99887766 at 05/12/2026 14:32')
        self.assertEqual((s['created'], s['ignored']), (0, 1))

    def test_a_seller_needs_numbers_to_import(self):
        with self.assertRaises(serializers.ValidationError):
            sales.import_sms(self.bob, sms())

    def test_time_without_a_zone_is_read_as_dhaka(self):
        sales.import_sms(self.amy, sms(when='05/12/2026 14:32'))
        r = PaymentRecord.objects.get()
        self.assertEqual((r.received_at.hour, r.received_at.minute), (8, 32))     # 14:32 in UTC+6 is 08:32 UTC
        self.assertFalse(r.time_inferred)


class SellerConfirmTests(DirectCase):
    def test_the_seller_can_confirm_and_it_is_recorded_as_their_word(self):
        o = self.place()
        with self.assertRaises(PermissionDenied):
            sales.confirm_by_seller(o, self.bob)
        sales.confirm_by_seller(o, self.amy)
        o.refresh_from_db()
        self.assertEqual((o.status, o.evidence), ('paid', 'SELLER_CONFIRMED'))
        self.assertEqual(self.listing().sold_to, self.bob)
        self.assertEqual(PaymentRecord.objects.count(), 0)
        with self.assertRaises(serializers.ValidationError):
            sales.confirm_by_seller(o, self.amy)

    def test_settling_one_order_closes_the_other_buyers_open_orders(self):
        a, b = self.place(self.bob), self.place(self.cat)
        sales.confirm_by_seller(a, self.amy)
        b.refresh_from_db()
        self.assertEqual(b.status, 'cancelled')

    def test_the_buyer_can_cancel_only_while_waiting(self):
        o = self.place()
        with self.assertRaises(PermissionDenied):
            sales.cancel(o, self.cat)
        sales.cancel(o, self.bob)
        self.assertEqual(Order.objects.get(pk=o.pk).status, 'cancelled')
        again = self.place()                                  # a cancelled order does not block a new one
        self.assertNotEqual(again.pk, o.pk)

    def test_a_renegotiated_price_starts_a_fresh_order(self):
        o = self.place()
        Listing.objects.filter(pk=self.lid).update(price=D('4500'))
        n = self.place()
        self.assertNotEqual(n.pk, o.pk)
        self.assertEqual(n.amount, D('4500.00'))
        self.assertEqual(Order.objects.get(pk=o.pk).status, 'cancelled')


class IsolationTests(DirectCase):
    def test_direct_orders_never_touch_the_wallet_ledger(self):
        o = self.place()
        sales.claim(o, self.bob, '9G7A1B2C3D', '01712345678')
        sales.import_sms(self.amy, sms())
        self.assertEqual(ledger.mismatches(), [])
        self.assertEqual(ledger.balance(self.bob), 0)
        self.assertEqual(ledger.balance(self.amy), 0)

    def test_database_refuses_a_second_live_direct_order_for_the_same_buyer(self):
        o = self.place()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Order.objects.create(listing=o.listing, title='x', buyer=o.buyer, seller=o.seller, amount=D('1'), funding='direct', practice=False,
                                 status='awaiting', request_key='dup:1')

    def test_database_refuses_a_second_record_for_the_same_payment(self):
        sales.import_sms(self.amy, sms())
        r = PaymentRecord.objects.get()
        with self.assertRaises(IntegrityError), transaction.atomic():
            PaymentRecord.objects.create(seller=self.amy, provider=r.provider, trx_id=r.trx_id, amount=D('1'), received_at=r.received_at)

    def test_a_practice_order_does_not_block_a_real_one(self):
        Order.objects.create(listing=self.listing(), title='Phone', buyer=self.cat, seller=self.amy, amount=D('5000'), practice=True, status='funded',
                             request_key='p:1')
        self.assertEqual(self.place().status, 'awaiting')
