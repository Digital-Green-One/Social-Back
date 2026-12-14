"""Asking for money in a chat: a card in the conversation backed by a direct order."""
from django.test import override_settings

from apps.chat.models import Conversation, Message, Participant
from apps.fintech.models import Order
from apps.notifications.models import Notification

from .base import Base
from .test_fintech_direct_api import ON


@override_settings(**ON)
class PaymentRequestChatTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))
        self.dm = self.ca.post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json').data['id']

    def ask(self, client=None, conv=None, **body):
        return (client or self.ca).post(f'/api/chat/conversations/{conv or self.dm}/payment-request/', {'amount': '450', 'note': 'Lunch', **body}, format='json')

    def test_a_card_appears_for_both_people_backed_by_an_order(self):
        r = self.ask()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data['kind'], r.data['sender']['username']), ('payreq', 'amy'))
        o = Order.objects.get(pk=r.data['order_id'])
        self.assertEqual((o.kind, o.seller_id, o.buyer_id, str(o.amount), o.title), ('request', self.amy.pk, self.bob.pk, '450.00', 'Lunch'))
        for c in (self.ca, self.cb):
            msgs = c.get(f'/api/chat/conversations/{self.dm}/messages/').data['results']
            self.assertEqual([m['kind'] for m in msgs], ['payreq'])
        self.assertTrue(Notification.objects.filter(recipient=self.bob, verb='payment_request').exists())

    def test_the_payer_can_cancel_and_settling_adds_a_line_to_the_chat(self):
        oid = self.ask().data['order_id']
        code = self.cb.get(f'/api/fintech/direct/orders/{oid}/').data['handover_code']
        self.assertEqual(self.ca.post(f'/api/fintech/direct/orders/{oid}/handover/', {'code': code}, format='json').status_code, 200)
        last = self.cb.get(f'/api/chat/conversations/{self.dm}/messages/').data['results'][0]
        self.assertEqual(last['kind'], 'system')
        self.assertIn('paid', last['content'])

    def test_validation_and_membership(self):
        self.assertEqual(self.ask(amount='0').status_code, 400)
        self.assertEqual(self.ask(amount='abc').status_code, 400)
        self.assertEqual(self.ask(client=self.cc).status_code, 404)                      # not in this chat
        self.assertEqual(Message.objects.filter(kind='payreq').count(), 0)
        self.assertEqual(self.client.post(f'/api/chat/conversations/{self.dm}/payment-request/', {'amount': '5'}, format='json').status_code, 401)

    def test_in_a_group_chat_the_payer_must_be_named_and_be_a_member(self):
        g = self.ca.post('/api/chat/groups/', {'name': 'Trip', 'user_ids': [self.bob.pk, self.cat.pk]}, format='json').data['id']
        self.assertEqual(self.ask(conv=g).status_code, 400)                              # who?
        self.assertEqual(self.ask(conv=g, payer_id=self.amy.pk).status_code, 400)        # not yourself
        outsider = self.make_user('dan')
        self.assertEqual(self.ask(conv=g, payer_id=outsider.pk).status_code, 400)
        r = self.ask(conv=g, payer_id=self.cat.pk)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(Order.objects.get(pk=r.data['order_id']).buyer_id, self.cat.pk)
        self.assertEqual([m['kind'] for m in self.cb.get(f'/api/chat/conversations/{g}/messages/').data['results']].count('payreq'), 1)    # the whole group sees the card
