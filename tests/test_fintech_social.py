"""Where the social app and the fintech layer meet: payment events appear in the chat the two people already have, a seller's verified sales are a
public trust signal on their profile, and unclaimed orders do not hold a listing forever."""
from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from apps.chat.models import Conversation, Message
from apps.fintech.direct import sales
from apps.fintech.models import Order
from apps.friends.services import block_user
from apps.notifications.models import Notification

from .base import Base, png
from .test_fintech_direct_api import ON, sms


@override_settings(**ON)
class SocialFintechTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))
        self.ca.put('/api/fintech/direct/seller/', {'bkash_number': '01811111111'}, format='json')

    def sell(self, title='Phone', price='5000'):
        return self.ca.post('/api/marketplace/listings/', {'title': title, 'price': price, 'currency': 'BDT', 'category': 'Electronics',
                                                            'condition': 'good', 'media': [png()]}, format='multipart').data['id']

    def order(self, client=None, trx='9G7A1B2C3D', claim=True, title='Phone', price='5000'):
        pid = self.sell(title, price)
        r = (client or self.cb).post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json')
        if claim:
            (client or self.cb).post(f'/api/fintech/direct/orders/{r.data["id"]}/claim/', {'trx_id': trx, 'sender_phone': '01712345678'}, format='json')
        return pid, r.data['id']

    def chat(self, a=None, b=None):
        return (a or self.cb).post('/api/chat/conversations/', {'user_id': (b or self.amy).pk}, format='json').data['id']

    def paste(self, trx='9G7A1B2C3D', amount='5,000.00'):
        self.ca.post('/api/fintech/direct/seller/sms/', {'text': sms(amount, '01712345678', trx)}, format='json')

    def notices(self, conv):
        return list(Message.objects.filter(conversation_id=conv, kind='system').order_by('id').values_list('content', flat=True))

    # --- chat
    def test_a_payment_shows_up_in_the_chat_they_already_have(self):
        conv = self.chat()
        self.order()
        self.paste()
        n = self.notices(conv)
        self.assertEqual(len(n), 1)
        self.assertIn('BDT 5,000.00', n[0])
        self.assertIn('“Phone”', n[0])
        self.assertIn('verified against the seller', n[0])

    def test_confirming_by_hand_says_so_in_the_chat(self):
        conv = self.chat()
        _, oid = self.order()
        self.ca.post(f'/api/fintech/direct/orders/{oid}/confirm/')
        self.assertIn('confirmed by the seller', self.notices(conv)[0])

    def test_a_refund_shows_up_too(self):
        conv = self.chat()
        _, oid = self.order()
        self.paste()
        self.ca.post(f'/api/fintech/direct/orders/{oid}/refund/')
        n = self.notices(conv)
        self.assertEqual(len(n), 2)
        self.assertIn('refunded the payment', n[1])

    def test_a_payment_never_opens_a_conversation(self):
        self.order()
        self.paste()
        self.assertEqual(Conversation.objects.count(), 0)

    def test_a_block_means_no_notice(self):
        conv = self.chat()
        self.order()
        block_user(self.amy, self.bob)
        # blocked people cannot even reach the listing flow the same way; the notice must not cross a block either way
        sales_orders = Order.objects.filter(status='awaiting')
        for o in sales_orders:
            sales._complete(Order.objects.select_related('buyer', 'seller', 'listing__post').get(pk=o.pk), 'SELLER_CONFIRMED')
        self.assertEqual(self.notices(conv), [])

    def test_other_people_in_other_chats_see_nothing(self):
        other = self.chat(self.cc, self.amy)
        self.order()
        self.paste()
        self.assertEqual(self.notices(other), [])

    # --- verified sales
    def verified(self, client=None):
        return (client or self.cb).get('/api/users/amy/').data['seller']['verified_sales']

    def test_only_sales_proved_by_a_payment_message_count_and_anyone_can_see_it(self):
        self.assertEqual(self.verified(), 0)
        _, oid = self.order()
        self.paste()
        self.assertEqual((self.verified(), self.verified(self.cc), self.verified(self.ca)), (1, 1, 1))
        _, by_hand = self.order(self.cc, trx='ZZ11YY22XX', title='Bike', price='300')
        self.ca.post(f'/api/fintech/direct/orders/{by_hand}/confirm/')
        self.assertEqual(self.verified(), 1)                              # the seller's word alone does not build trust

    def test_a_refunded_sale_stops_counting_and_one_buyer_counts_once(self):
        _, oid = self.order()
        self.paste()
        self.ca.post(f'/api/fintech/direct/orders/{oid}/refund/')
        self.assertEqual(self.verified(), 0)
        for i, (title, trx) in enumerate([('A', 'AA11BB22CC'), ('B', 'DD33EE44FF')]):
            self.order(self.cb, trx=trx, title=title, price='100')
            self.paste(trx, '100.00')
        self.assertEqual(self.verified(), 1)                              # two sales to the same buyer is one buyer

    def test_you_cannot_pay_your_own_listing_so_it_cannot_build_trust(self):
        pid = self.sell('Self', '100')
        r = self.ca.post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.verified(self.ca), 0)

    # --- expiry
    def age(self, oid, days):
        Order.objects.filter(pk=oid).update(created_at=timezone.now() - timedelta(days=days))

    def test_an_old_unclaimed_order_is_closed_and_the_buyer_told(self):
        _, oid = self.order(claim=False)
        self.age(oid, 4)
        self.assertEqual(sales.expire_unclaimed(), 1)
        self.assertEqual(Order.objects.get(pk=oid).status, 'cancelled')
        self.assertTrue(Notification.objects.filter(recipient=self.bob, verb='payment_expired').exists())
        self.assertEqual(sales.expire_unclaimed(), 0)                     # nothing left to do

    def test_a_claimed_a_recent_or_a_paid_order_is_never_closed(self):
        _, claimed = self.order(claim=True)
        self.age(claimed, 30)                                             # they said they paid: the seller decides, however old
        _, recent = self.order(self.cc, claim=False)
        _, paid = self.order(self.cb, trx='PP11QQ22RR', title='Paid', price='100')
        self.paste('PP11QQ22RR', '100.00')
        self.age(paid, 30)
        self.assertEqual(sales.expire_unclaimed(), 0)
        self.assertEqual(sorted(Order.objects.values_list('status', flat=True)), ['awaiting', 'awaiting', 'paid'])

    def test_expiry_can_be_switched_off_and_runs_from_the_command(self):
        _, oid = self.order(claim=False)
        self.age(oid, 10)
        with override_settings(FINTECH_DIRECT_EXPIRE_DAYS=0):
            self.assertEqual(sales.expire_unclaimed(), 0)
        out = StringIO()
        call_command('release_due_orders', stdout=out)
        self.assertIn('1 unpaid direct order(s) closed', out.getvalue())
        _, again = self.order(self.cc, claim=False)                       # the freed buyer slot works: a closed order does not block a new one
        self.assertEqual(Order.objects.get(pk=again).status, 'awaiting')


@override_settings(**ON)
class ReminderTests(SocialFintechTests):
    def test_an_unclaimed_order_gets_one_nudge_after_a_day_and_never_two(self):
        _, oid = self.order(claim=False)
        self.assertEqual(sales.remind_unclaimed(), 0)                       # too fresh
        self.age(oid, 1)
        self.assertEqual(sales.remind_unclaimed(), 1)
        n = Notification.objects.filter(recipient=self.bob, actor=self.amy, verb='payment_reminder')
        self.assertEqual(n.count(), 1)
        self.assertEqual(sales.remind_unclaimed(), 0)
        self.assertEqual(Order.objects.get(pk=oid).status, 'awaiting')      # a reminder never closes or changes the order

    def test_nobody_who_has_said_they_paid_or_has_paid_is_nudged(self):
        _, claimed = self.order(claim=True)
        self.age(claimed, 3)
        _, cancelled = self.order(self.cc, claim=False)
        self.age(cancelled, 3)
        self.cc.post(f'/api/fintech/direct/orders/{cancelled}/cancel/')
        self.assertEqual(sales.remind_unclaimed(), 0)

    def test_can_be_switched_off_and_runs_from_the_command(self):
        _, oid = self.order(claim=False)
        self.age(oid, 2)
        with override_settings(FINTECH_DIRECT_REMIND_HOURS=0):
            self.assertEqual(sales.remind_unclaimed(), 0)
        out = StringIO()
        call_command('release_due_orders', stdout=out)
        self.assertIn('1 buyer(s) reminded', out.getvalue())
