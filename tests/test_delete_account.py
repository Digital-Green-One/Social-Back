"""Deleting an account that has bought, sold or topped up: the person goes, the other side's records stay, without their name."""
from django.test import override_settings

from apps.accounts.models import User
from apps.chat.models import Message
from apps.credits import ledger
from apps.credits.models import CreditEntry
from apps.fintech.direct import sales
from apps.fintech.models import Order
from apps.posts.models import Post

from .test_fintech_direct import ON, DirectCase


@override_settings(**ON)
class DeleteAccountTests(DirectCase):
    def leave(self, user, code=204):
        r = self.client_for(user).delete('/api/users/me/', {'password': 'pass-12345-xyz'}, format='json')
        self.assertEqual(r.status_code, code, r.content)
        return r

    def order(self, client, oid):
        return client.get(f'/api/fintech/direct/orders/{oid}/').data

    def test_a_buyer_leaves(self):
        o = self.place()
        Order.objects.filter(pk=o.pk).update(delivery_name='Bob B', delivery_phone='01711111111', delivery_address='House 5', claimed_phone='01711111111')
        sales.confirm_by_seller(o, self.amy)
        self.leave(self.bob)
        self.assertFalse(User.objects.filter(pk=self.bob.pk).exists())
        o.refresh_from_db()
        self.assertEqual((o.status, o.buyer.full_name, o.buyer.is_active), ('paid', 'Deleted user', False))
        self.assertEqual((o.delivery_name, o.delivery_phone, o.delivery_address, o.claimed_phone), ('', '', '', ''))
        self.assertEqual(self.order(self.ca, o.pk)['buyer']['full_name'], 'Deleted user')
        self.assertEqual(self.ca.get('/api/fintech/direct/seller/summary/').data['totals'][0]['count'], 1)       # the seller's books still add up
        self.assertEqual(self.ca.get(f'/api/fintech/direct/orders/{o.pk}/receipt/').status_code, 200)

    def test_a_seller_leaves(self):
        paid = sales.confirm_by_seller(self.place(), self.amy)
        lid2 = self.sell(title='Watch')
        open_, claimed = self.place(self.cat, lid2), self.place(self.bob, lid2)
        Order.objects.filter(pk=claimed.pk).update(claimed_trx_id='9K4XYZ12AB')
        self.leave(self.amy)
        self.assertFalse(Post.objects.filter(author_id=self.amy.pk).exists())
        states = {o.pk: o.status for o in Order.objects.all()}
        self.assertEqual(states, {paid.pk: 'paid', open_.pk: 'cancelled', claimed.pk: 'awaiting'})      # someone who says they paid can still tell staff
        cb = self.client_for(self.bob)
        self.assertTrue(self.order(cb, claimed.pk)['actions']['report'])
        self.assertEqual(len(cb.get('/api/fintech/direct/purchases/').data['results']), 2)

    def test_two_people_who_leave_stay_two_people(self):
        for u in (self.bob, self.cat):
            self.place(u)
            self.leave(u)
        self.assertEqual(Order.objects.values('buyer').distinct().count(), 2)

    def test_not_while_staff_look_at_a_problem(self):
        o = sales.confirm_by_seller(self.place(), self.amy)
        self.client_for(self.bob).post(f'/api/fintech/direct/orders/{o.pk}/report/', {'reason': 'item_not_received'}, format='json')
        self.assertIn('Staff', str(self.leave(self.amy, 400).data))
        self.assertTrue(User.objects.filter(pk=self.amy.pk, is_active=True).exists())

    def test_someone_with_credit(self):
        ledger.post(self.bob, 100, CreditEntry.TOPUP, 'test:1')
        self.leave(self.bob)
        self.assertEqual((CreditEntry.objects.get().user.full_name, ledger.mismatches()), ('Deleted user', []))

    def test_someone_with_no_orders_leaves_nothing(self):
        before = User.objects.count()
        self.leave(self.cat)
        self.assertEqual(User.objects.count(), before - 1)
