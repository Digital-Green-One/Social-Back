"""Splitting a bill in a chat: the person who paid asks everyone else for an equal share, in whole cents, all or nothing."""
from datetime import timedelta
from decimal import Decimal

from django.test import override_settings
from django.utils import timezone

from apps.chat.payments import shares
from apps.fintech.direct import sales
from apps.fintech.models import Order
from apps.friends.models import Block
from apps.notifications.models import Notification

from .base import Base
from .test_fintech_direct_api import ON


class ShareMathTests(Base):
    def test_shares_add_up_to_the_total_in_whole_cents(self):
        mine, each = shares('100.00', 2, True)                  # three people share 100.00
        self.assertEqual((mine, each), (Decimal('33.33'), [Decimal('33.34'), Decimal('33.33')]))
        self.assertEqual(mine + sum(each), Decimal('100.00'))
        mine, each = shares('90', 3, False)                     # the payer is not sharing it: three people owe 30
        self.assertEqual((mine, each), (None, [Decimal('30.00')] * 3))
        self.assertEqual(sum(shares('0.10', 3, False)[1]), Decimal('0.10'))


@override_settings(**ON)
class SplitBillTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat, self.dan = (self.make_user(n) for n in ('amy', 'bob', 'cat', 'dan'))
        self.ca = self.client_for(self.amy)
        self.g = self.ca.post('/api/chat/groups/', {'name': 'Dinner', 'user_ids': [self.bob.pk, self.cat.pk, self.dan.pk]}, format='json').data['id']

    def split(self, **body):
        return self.ca.post(f'/api/chat/conversations/{self.g}/split-bill/', {'total': '1200', 'note': 'Dinner at Haji', **body}, format='json')

    def test_everyone_else_is_asked_for_an_equal_share_including_the_payer(self):
        r = self.split()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(len(r.data['cards']), 3)
        orders = Order.objects.filter(kind='request', seller=self.amy).order_by('buyer_id')
        self.assertEqual([str(o.amount) for o in orders], ['300.00'] * 3)             # 1200 / 4 people
        self.assertIn('Dinner at Haji', orders[0].title)
        self.assertEqual(Notification.objects.filter(verb='payment_request').count(), 3)

    def test_named_people_and_a_payer_who_is_not_sharing(self):
        r = self.split(payer_ids=[self.bob.pk, self.cat.pk], include_me=False)
        self.assertEqual([str(o.amount) for o in Order.objects.filter(kind='request').order_by('buyer_id')], ['600.00', '600.00'])
        self.assertEqual(len(r.data['cards']), 2)

    def test_all_or_nothing(self):
        Block.objects.create(blocker=self.cat, blocked=self.amy)
        r = self.split()
        self.assertEqual(r.status_code, 403)
        self.assertEqual(Order.objects.filter(kind='request').count(), 0)
        self.assertEqual(Notification.objects.filter(verb='payment_request').count(), 0)

    def test_validation(self):
        self.assertEqual(self.split(total='0').status_code, 400)
        self.assertEqual(self.split(payer_ids=[self.amy.pk]).status_code, 400)       # yourself is not "someone else"
        self.assertEqual(self.split(payer_ids=[self.make_user('eve').pk]).status_code, 400)     # not in the chat
        self.assertEqual(self.split(total='0.02', include_me=True).status_code, 400)    # a cent or less each
        self.assertEqual(Order.objects.filter(kind='request').count(), 0)


@override_settings(**ON)
class UnequalSplitTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = (self.make_user(n) for n in ('amy', 'bob', 'cat'))
        self.ca = self.client_for(self.amy)
        self.g = self.ca.post('/api/chat/groups/', {'name': 'Trip', 'user_ids': [self.bob.pk, self.cat.pk]}, format='json').data['id']

    def split(self, body):
        return self.ca.post(f'/api/chat/conversations/{self.g}/split-bill/', body, format='json')

    def test_each_person_is_asked_for_their_own_amount_and_no_total_is_needed(self):
        r = self.split({'note': 'Hotel', 'amounts': {str(self.bob.pk): '700.50', str(self.cat.pk): '300'}})
        self.assertEqual(r.status_code, 201, r.content)
        got = {o.buyer_id: str(o.amount) for o in Order.objects.filter(kind='request', seller=self.amy)}
        self.assertEqual(got, {self.bob.pk: '700.50', self.cat.pk: '300.00'})
        self.assertEqual(len(r.data['cards']), 2)

    def test_bad_unequal_splits_send_nothing(self):
        stranger = self.make_user('zed')
        for body in ({'amounts': {str(self.bob.pk): '0'}}, {'amounts': {str(stranger.pk): '10'}}, {'amounts': {'x': '10'}},
                     {'amounts': {str(self.bob.pk): '10', str(self.cat.pk): '-5'}}, {}):
            self.assertEqual(self.split(body).status_code, 400, body)
        self.assertFalse(Order.objects.filter(kind='request').exists())


class BillBase(Base):
    def setUp(self):
        self.amy, self.bob, self.cat, self.dan = (self.make_user(n) for n in ('amy', 'bob', 'cat', 'dan'))
        self.ca, self.cb, self.cd = self.client_for(self.amy), self.client_for(self.bob), self.client_for(self.dan)
        self.g = self.ca.post('/api/chat/groups/', {'name': 'Dinner', 'user_ids': [self.bob.pk, self.cat.pk]}, format='json').data['id']
        self.cards = self.ca.post(f'/api/chat/conversations/{self.g}/split-bill/', {'total': '900', 'note': 'Dinner'}, format='json').data['cards']
        self.bill = Order.objects.filter(kind='request').first().bill

    def get(self, client, bill=None, g=None):
        return client.get(f'/api/chat/conversations/{g or self.g}/bills/{bill or self.bill}/')



@override_settings(**ON)
class BillViewTests(BillBase):
    def test_every_share_of_one_split_carries_the_same_bill_and_a_one_off_request_has_none(self):
        self.assertEqual(len({o.bill for o in Order.objects.filter(kind='request')}), 1)
        self.assertTrue(self.bill)
        self.ca.post(f'/api/chat/conversations/{self.g}/payment-request/', {'amount': '50', 'payer_id': self.bob.pk}, format='json')
        self.assertEqual(Order.objects.filter(kind='request', bill='').count(), 1)

    def test_members_see_who_has_paid_and_the_totals_move_when_someone_pays(self):
        r = self.get(self.cb)
        self.assertEqual((r.status_code, r.data['asked'], r.data['collected'], r.data['paid_count'], r.data['count']), (200, '600.00', '0.00', 0, 2), r.content)
        self.assertEqual({p['user']['username']: p['status'] for p in r.data['people']}, {'bob': 'awaiting', 'cat': 'awaiting'})
        o = Order.objects.get(kind='request', buyer=self.bob)
        Order.objects.filter(pk=o.pk).update(status=Order.PAID)
        r = self.get(self.ca).data
        self.assertEqual((r['collected'], r['paid_count']), ('300.00', 1))
        self.assertEqual(r['title'], 'Dinner')

    def test_only_people_in_that_chat_and_only_that_chats_bills(self):
        self.assertEqual(self.get(self.cd).status_code, 404)                   # dan is not in the chat
        other = self.ca.post('/api/chat/groups/', {'name': 'Other', 'user_ids': [self.bob.pk]}, format='json').data['id']
        self.assertEqual(self.get(self.ca, g=other).status_code, 404)           # the bill belongs to the first chat
        self.assertEqual(self.get(self.ca, bill='nope').status_code, 404)




@override_settings(**ON)
class BillReminderTests(BillBase):
    def remind(self, client=None, bill=None):
        return (client or self.ca).post(f'/api/chat/conversations/{self.g}/bills/{bill or self.bill}/remind/')

    def test_the_requester_reminds_only_those_who_have_not_paid_and_not_again_for_a_while(self):
        Order.objects.filter(kind='request', buyer=self.bob).update(status=Order.PAID)
        r = self.remind()
        self.assertEqual((r.status_code, r.data['reminded']), (200, 1), r.content)
        self.assertEqual([n.recipient.username for n in Notification.objects.filter(verb='request_reminder')], ['cat'])
        self.assertEqual(self.remind().data['reminded'], 0)                              # too soon
        Order.objects.filter(kind='request').update(nudged_at=timezone.now() - timedelta(hours=7))
        self.assertEqual(self.remind().data['reminded'], 1)

    def test_a_person_who_owes_cannot_remind_and_a_missing_bill_is_404(self):
        self.assertEqual(self.remind(client=self.cb).data['reminded'], 0)
        self.assertFalse(Notification.objects.filter(verb='request_reminder').exists())
        self.assertEqual(self.remind(bill='nope').status_code, 404)

    def test_the_automatic_nudge_for_a_request_opens_the_chat_not_the_marketplace(self):
        Order.objects.filter(kind='request').update(created_at=timezone.now() - timedelta(hours=30))
        self.assertEqual(sales.remind_unclaimed(hours=24), 2)
        self.assertEqual(Notification.objects.filter(verb='request_reminder').count(), 2)
        self.assertFalse(Notification.objects.filter(verb='payment_reminder').exists())
