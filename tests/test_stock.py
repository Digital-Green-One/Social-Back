"""A listing can have several to sell: each settled payment takes one, the last one sells the listing, a refund puts one back."""
from django.test import override_settings

from apps.fintech.direct import sales
from apps.marketplace.models import Listing, Offer

from .base import png
from .test_fintech_direct import ON, DirectCase


@override_settings(**ON)
class StockTests(DirectCase):
    def setUp(self):
        super().setUp()
        self.patch({'quantity': 2})

    def patch(self, body, code=200):
        r = self.ca.patch(f'/api/marketplace/listings/{self.lid}/', body, format='json')
        self.assertEqual(r.status_code, code, r.content)
        return r.data

    def listing(self, lid=None):
        return Listing.objects.get(post_id=lid or self.lid)

    def state(self):
        li = self.listing()
        return li.status, li.quantity, li.sold_to

    def pay(self, buyer):
        o = sales.confirm_by_seller(self.place(buyer), self.amy)
        o.refresh_from_db()
        return o

    def test_each_payment_takes_one_and_the_last_one_sells_it(self):
        waiting = self.place(self.cat)
        Offer.objects.create(listing=self.listing(), buyer=self.cat, amount=4000)
        self.pay(self.bob)
        waiting.refresh_from_db()
        self.assertEqual((self.state(), waiting.status), (('available', 1, None), 'awaiting'))
        self.assertEqual(self.listing().offers.get().status, 'pending')
        self.assertNotIn('sold_to_you', self.verbs(self.bob))
        self.assertIn('payment_confirmed', self.verbs(self.bob))
        sales.confirm_by_seller(waiting, self.amy)
        self.assertEqual(self.state(), ('sold', 0, self.cat))
        self.assertEqual(self.listing().offers.get().status, 'closed')

    def test_the_last_one_closes_other_open_orders(self):
        self.patch({'quantity': 1})
        waiting = self.place(self.cat)
        self.pay(self.bob)
        waiting.refresh_from_db()
        self.assertEqual(waiting.status, 'cancelled')

    def test_a_refund_puts_back_exactly_what_was_taken(self):
        first, _ = self.pay(self.bob), self.pay(self.cat)
        sales.refund(first, self.amy)
        self.assertEqual(self.state(), ('available', 1, None))
        sales.refund(first, self.amy)                                   # twice is once
        self.assertEqual(self.listing().quantity, 1)

    def test_money_that_arrives_after_the_stock_is_gone_takes_and_restores_nothing(self):
        late = self.place(self.bob)
        self.patch({'status': 'sold'})
        self.assertEqual(self.state(), ('sold', 0, None))
        sales.confirm_by_seller(late, self.amy)
        sales.refund(late, self.amy)
        self.assertEqual(self.state(), ('sold', 0, None))

    def test_a_listing_closed_by_hand_is_not_reopened_by_a_refund(self):
        o = self.pay(self.bob)
        self.patch({'status': 'sold', 'sold_to': None})
        sales.refund(o, self.amy)
        self.assertEqual(self.state(), ('sold', 0, None))

    def test_a_buyer_of_an_earlier_one_is_a_verified_buyer(self):
        self.pay(self.bob)
        r = self.client_for(self.bob).get(f'/api/users/{self.amy.username}/reviews/')
        self.assertTrue(r.data['can_review'])

    def test_the_seller_sets_how_many_are_left(self):
        for bad in (0, -1, 10000, 'x'):
            self.patch({'quantity': bad}, 400)
        self.assertEqual(self.patch({'quantity': 7})['listing']['quantity'], 7)
        self.patch({'title': 'Renamed'})
        self.assertEqual(self.listing().quantity, 7)                     # not sent: not touched
        self.patch({'status': 'sold'})
        self.patch({'quantity': 3}, 400)                                 # sold means none left
        self.assertEqual(self.patch({'status': 'available'})['listing']['quantity'], 1)

    def test_a_new_listing_has_one_unless_the_seller_says_more(self):
        self.assertEqual(self.listing(self.sell()).quantity, 1)
        r = self.ca.post('/api/marketplace/listings/', {'title': 'Mug', 'price': '100', 'currency': 'BDT', 'category': 'Other', 'condition': 'new',
                                                        'quantity': '12', 'media': [png()]}, format='multipart')
        self.assertEqual(r.data['listing']['quantity'], 12)
