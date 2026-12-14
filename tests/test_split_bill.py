"""Splitting a bill in a chat: the person who paid asks everyone else for an equal share, in whole cents, all or nothing."""
from decimal import Decimal

from django.test import override_settings

from apps.chat.payments import shares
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
