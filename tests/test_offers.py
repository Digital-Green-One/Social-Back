"""Offers, marking a listing sold to a chosen buyer, verified-purchase reviews, and the seller's stats."""
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.friends.services import block_user
from apps.marketplace.models import Listing, Offer
from apps.notifications.models import Notification

from .base import Base, png


class DealCase(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))
        self.listing = self.sell(self.ca)
        self.lid = self.listing['id']

    def sell(self, client, title='Road bike', price='100'):
        r = client.post('/api/marketplace/listings/', {'title': title, 'price': price, 'category': 'Sports', 'condition': 'good',
                                                       'description': 'Great', 'media': [png()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def offer(self, client, amount='80', message='', lid=None):
        return client.post(f'/api/marketplace/listings/{lid or self.lid}/offers/', {'amount': amount, 'message': message}, format='json')

    def patch(self, client, **body):
        return client.patch(f'/api/marketplace/listings/{self.lid}/', body, format='json')

    def chat(self, client, other, text='hi'):
        conv = client.post('/api/chat/conversations/', {'user_id': other.pk}, format='json').data
        client.post(f'/api/chat/conversations/{conv["id"]}/messages/', {'content': text}, format='json')


class MakingOffersTests(DealCase):
    def test_a_buyer_makes_an_offer_and_the_seller_is_told(self):
        r = self.offer(self.cb, '80.50', 'Can you do 80?')
        self.assertEqual((r.status_code, r.data['status'], r.data['amount'], r.data['message']), (201, 'pending', '80.50', 'Can you do 80?'))
        self.assertEqual((r.data['buyer']['username'], r.data['currency'], r.data['listing_id']), ('bob', 'USD', self.lid))
        n = Notification.objects.get(recipient=self.amy, verb='offer_received')
        self.assertEqual((n.message, n.post_id), ('Bob made an offer on your listing', self.lid))

    def test_offering_again_changes_the_pending_offer_rather_than_adding_one(self):
        first = self.offer(self.cb, '80')
        second = self.offer(self.cb, '90', 'ok 90')
        self.assertEqual((second.status_code, second.data['id'], second.data['amount']), (200, first.data['id'], '90.00'))
        self.assertEqual(Offer.objects.count(), 1)

    def test_after_a_decline_the_buyer_can_offer_again(self):
        first = self.offer(self.cb, '50')
        self.ca.patch(f'/api/marketplace/offers/{first.data["id"]}/', {'action': 'decline'}, format='json')
        again = self.offer(self.cb, '70')
        self.assertEqual((again.status_code, again.data['status']), (201, 'pending'))
        self.assertEqual(Offer.objects.filter(buyer=self.bob).count(), 2)

    def test_what_is_refused(self):
        self.assertEqual(self.offer(self.ca).status_code, 400, 'not on your own listing')
        for bad in ('0', '-5', 'abc', '99999999999999'):
            self.assertEqual(self.offer(self.cb, bad).status_code, 400, bad)
        self.assertEqual(self.offer(self.cb, '10', 'x' * 501).status_code, 400)
        self.assertEqual(self.offer(self.cb, '10', lid=999999).status_code, 404)
        self.patch(self.ca, status='sold')
        self.assertEqual(self.offer(self.cb).status_code, 400, 'not on a sold listing')

    def test_blocked_people_cannot_see_the_listing_or_offer_on_it(self):
        block_user(self.amy, self.bob)
        self.assertEqual(self.offer(self.cb).status_code, 404)

    def test_it_needs_a_login(self):
        from rest_framework.test import APIClient
        self.assertEqual(APIClient().post(f'/api/marketplace/listings/{self.lid}/offers/', {'amount': '5'}, format='json').status_code, 401)


class SeeingOffersTests(DealCase):
    def test_the_seller_sees_all_offers_a_buyer_only_their_own_a_stranger_none(self):
        self.offer(self.cb, '80')
        self.offer(self.cc, '70')
        url = f'/api/marketplace/listings/{self.lid}/offers/'
        self.assertEqual(sorted(o['buyer']['username'] for o in self.ca.get(url).data['results']), ['bob', 'cat'])
        self.assertEqual([o['buyer']['username'] for o in self.cb.get(url).data['results']], ['bob'])
        dan = self.client_for(self.make_user('dan'))
        self.assertEqual(dan.get(url).data['results'], [])

    def test_the_listing_page_carries_the_viewers_deal_state(self):
        self.offer(self.cb, '80')
        buyer_view = self.cb.get(f'/api/marketplace/listings/{self.lid}/').data['deal']
        self.assertEqual((buyer_view['my_offer']['amount'], buyer_view['pending_offers'], buyer_view['sold_to']), ('80.00', 0, None))
        seller_view = self.ca.get(f'/api/marketplace/listings/{self.lid}/').data['deal']
        self.assertEqual((seller_view['my_offer'], seller_view['pending_offers']), (None, 1))


class AnsweringOffersTests(DealCase):
    def answer(self, client, offer_id, action):
        return client.patch(f'/api/marketplace/offers/{offer_id}/', {'action': action}, format='json')

    def test_the_seller_accepts_or_declines_and_the_buyer_is_told(self):
        o1, o2 = self.offer(self.cb, '80').data['id'], self.offer(self.cc, '60').data['id']
        r = self.answer(self.ca, o1, 'accept')
        self.assertEqual((r.status_code, r.data['status']), (200, 'accepted'))
        self.assertEqual(self.answer(self.ca, o2, 'decline').data['status'], 'declined')
        self.assertEqual(Notification.objects.get(recipient=self.bob, verb='offer_accepted').message, 'Amy accepted your offer')
        self.assertEqual(Notification.objects.filter(recipient=self.cat, verb='offer_declined').count(), 1)

    def test_only_the_right_person_can_do_each_thing(self):
        oid = self.offer(self.cb, '80').data['id']
        self.assertEqual(self.answer(self.cb, oid, 'accept').status_code, 403, 'a buyer cannot accept their own offer')
        self.assertEqual(self.answer(self.ca, oid, 'withdraw').status_code, 403, 'the seller cannot withdraw for the buyer')
        self.assertEqual(self.answer(self.cc, oid, 'accept').status_code, 404, 'a stranger does not even see it')
        self.assertEqual(self.answer(self.ca, oid, 'bogus').status_code, 400)

    def test_an_answered_offer_cannot_be_answered_again(self):
        oid = self.offer(self.cb, '80').data['id']
        self.answer(self.ca, oid, 'decline')
        self.assertEqual(self.answer(self.ca, oid, 'accept').status_code, 400)

    def test_the_buyer_can_withdraw_a_pending_or_accepted_offer(self):
        oid = self.offer(self.cb, '80').data['id']
        self.assertEqual(self.answer(self.cb, oid, 'withdraw').data['status'], 'withdrawn')
        self.assertEqual(self.answer(self.cb, oid, 'withdraw').status_code, 400)
        oid = self.offer(self.cb, '75').data['id']
        self.answer(self.ca, oid, 'accept')
        self.assertEqual(self.answer(self.cb, oid, 'withdraw').data['status'], 'withdrawn')

    def test_a_block_hides_the_offer_from_both(self):
        oid = self.offer(self.cb, '80').data['id']
        block_user(self.bob, self.amy)
        self.assertEqual(self.answer(self.ca, oid, 'accept').status_code, 404)
        self.assertEqual(self.answer(self.cb, oid, 'withdraw').status_code, 404)


class SellingToABuyerTests(DealCase):
    def test_the_seller_names_a_buyer_who_made_an_offer(self):
        self.offer(self.cb, '80')
        r = self.patch(self.ca, status='sold', sold_to=self.bob.pk)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.data['listing']['status'], r.data['deal']['sold_to']['username']), ('sold', 'bob'))
        self.assertEqual(Listing.objects.get(post_id=self.lid).sold_to, self.bob)
        self.assertEqual(Notification.objects.get(recipient=self.bob, verb='sold_to_you').message, 'Amy marked a listing as sold to you')

    def test_a_buyer_can_be_someone_who_only_messaged(self):
        self.chat(self.cc, self.amy, 'is it still there?')
        self.assertEqual(self.patch(self.ca, status='sold', sold_to=self.cat.pk).status_code, 200)

    def test_naming_someone_who_never_dealt_with_the_seller_is_refused(self):
        r = self.patch(self.ca, status='sold', sold_to=self.cat.pk)
        self.assertEqual(r.status_code, 400)
        self.assertIn('sold_to', r.data)
        self.assertEqual(Listing.objects.get(post_id=self.lid).status, 'available', 'a refused change leaves the listing alone')

    def test_other_invalid_buyers(self):
        self.offer(self.cb, '80')
        for who in (self.amy.pk, 999999):
            self.assertEqual(self.patch(self.ca, status='sold', sold_to=who).status_code, 400, who)
        self.assertEqual(self.patch(self.ca, sold_to=self.bob.pk).status_code, 400, 'a buyer needs status sold')
        block_user(self.amy, self.bob)
        self.assertEqual(self.patch(self.ca, status='sold', sold_to=self.bob.pk).status_code, 400)

    def test_sold_elsewhere_has_no_buyer(self):
        r = self.patch(self.ca, status='sold', sold_to=None)
        self.assertEqual((r.status_code, r.data['deal']['sold_to']), (200, None))

    def test_pending_offers_close_and_saved_listing_watchers_are_told_except_the_buyer(self):
        self.offer(self.cb, '80')
        self.offer(self.cc, '70')
        self.cb.post(f'/api/posts/{self.lid}/save/')
        self.cc.post(f'/api/posts/{self.lid}/save/')
        self.patch(self.ca, status='sold', sold_to=self.bob.pk)
        self.assertEqual(set(Offer.objects.values_list('status', flat=True)), {'closed'})
        self.assertEqual(Notification.objects.filter(verb='listing_sold').values_list('recipient__username', flat=True).get(), 'cat')

    def test_putting_it_back_on_sale_forgets_the_buyer(self):
        self.offer(self.cb, '80')
        self.patch(self.ca, status='sold', sold_to=self.bob.pk)
        r = self.patch(self.ca, status='available')
        self.assertEqual((r.data['listing']['status'], r.data['deal']['sold_to']), ('available', None))

    def test_only_the_seller_and_the_buyer_learn_who_bought(self):
        self.offer(self.cb, '80')
        self.patch(self.ca, status='sold', sold_to=self.bob.pk)
        self.assertTrue(self.cb.get(f'/api/marketplace/listings/{self.lid}/').data['deal']['bought_by_me'])
        deal = self.cc.get(f'/api/marketplace/listings/{self.lid}/').data['deal']
        self.assertEqual((deal['bought_by_me'], deal['sold_to']), (False, None))

    def test_buyer_candidates_are_for_the_seller_only(self):
        self.offer(self.cb, '80')
        self.chat(self.cc, self.amy)
        names = [u['username'] for u in self.ca.get(f'/api/marketplace/listings/{self.lid}/buyers/').data['results']]
        self.assertEqual(names, ['bob'], 'people who made an offer or messaged about this listing; a plain chat does not name it')
        self.assertEqual(self.cb.get(f'/api/marketplace/listings/{self.lid}/buyers/').status_code, 403)


class VerifiedPurchaseReviewTests(DealCase):
    def review(self, client, rating=5):
        return client.put(f'/api/users/{self.amy.username}/reviews/mine/', {'rating': rating, 'comment': 'great', 'listing_id': self.lid}, format='json')

    def test_a_buyer_the_seller_named_can_review_without_any_chat(self):
        self.assertEqual(self.review(self.cb).status_code, 403, 'a stranger still cannot')
        self.offer(self.cb, '80')
        self.patch(self.ca, status='sold', sold_to=self.bob.pk)
        r = self.review(self.cb)
        self.assertEqual((r.status_code, r.data['verified_purchase']), (201, True))
        listed = self.cc.get(f'/api/users/{self.amy.username}/reviews/').data
        self.assertEqual([x['verified_purchase'] for x in listed['results']], [True])

    def test_a_review_from_a_chat_is_not_marked_verified(self):
        self.chat(self.cb, self.amy)
        self.chat(self.ca, self.bob)
        r = self.review(self.cb)
        self.assertEqual((r.status_code, r.data['verified_purchase']), (201, False))

    def test_the_review_list_stays_a_constant_number_of_queries(self):
        def total():
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(self.cc.get(f'/api/users/{self.amy.username}/reviews/').status_code, 200)
            return len(ctx)
        self.offer(self.cb, '80')
        self.patch(self.ca, status='sold', sold_to=self.bob.pk)
        self.review(self.cb)
        few = total()
        for i in range(6):
            u = self.make_user(f'r{i}')
            self.chat(self.client_for(u), self.amy)
            self.chat(self.ca, u)
            self.review(self.client_for(u))
        self.assertLessEqual(total(), few + 1)


class SellerStatsTests(DealCase):
    def test_views_count_everyone_but_the_seller(self):
        for client in (self.cb, self.cb, self.cc, self.ca):
            client.get(f'/api/marketplace/listings/{self.lid}/')
        self.assertEqual(Listing.objects.get(post_id=self.lid).view_count, 3)

    def test_the_dashboard_totals_and_rows(self):
        second = self.sell(self.ca, 'Helmet', '20')
        for client in (self.cb, self.cc):
            client.get(f'/api/marketplace/listings/{self.lid}/')
        self.cb.post(f'/api/posts/{self.lid}/save/')
        self.cb.post(f'/api/posts/{self.lid}/comments/', {'content': 'nice'}, format='json')
        self.offer(self.cb, '80')
        conv = self.cc.post('/api/chat/conversations/', {'user_id': self.amy.pk}, format='json').data
        self.cc.post(f'/api/chat/conversations/{conv["id"]}/messages/', {'content': 'about the bike', 'post_id': self.lid}, format='json')
        self.cb.post(f'/api/users/{self.amy.username}/follow/')
        self.patch(self.ca, status='sold', sold_to=self.bob.pk)
        data = self.ca.get('/api/marketplace/stats/').data
        self.assertEqual(data['totals'], {'listings_available': 1, 'listings_sold': 1, 'views': 2, 'saves': 1, 'enquiries': 1,
                                          'offers_pending': 0, 'followers': 1})
        by_id = {row['id']: row for row in data['listings']}
        bike = by_id[self.lid]
        self.assertEqual((bike['title'], bike['status'], bike['views'], bike['saves'], bike['comments'], bike['enquiries'], bike['offers'], bike['sold_to']),
                         ('Road bike', 'sold', 2, 1, 1, 1, 1, True))
        self.assertEqual((by_id[second['id']]['views'], by_id[second['id']]['status']), (0, 'available'))
        self.assertEqual([row['id'] for row in data['listings']], [second['id'], self.lid], 'newest first')

    def test_it_shows_only_my_own_listings_and_costs_the_same_however_many(self):
        self.sell(self.cb, 'Not amy')

        def total():
            with CaptureQueriesContext(connection) as ctx:
                data = self.ca.get('/api/marketplace/stats/').data
            return len(ctx), data
        few, data = total()
        self.assertEqual([r['title'] for r in data['listings']], ['Road bike'])
        for i in range(8):
            self.sell(self.ca, f'Item {i}')
        many, data = total()
        self.assertEqual(len(data['listings']), 9)
        self.assertEqual(many, few, 'one statement per number, not per listing')


class ListingCurrencyTests(DealCase):
    def make(self, **extra):
        return self.ca.post('/api/marketplace/listings/', {'title': 'Phone', 'price': '5000', 'category': 'Electronics', 'condition': 'good',
                                                          'media': [png()], **extra}, format='multipart')

    def test_a_listing_defaults_to_the_site_currency_and_can_be_priced_in_another(self):
        self.assertEqual(self.listing['listing']['currency'], 'USD')
        with self.settings(DEFAULT_CURRENCY='BDT'):
            self.assertEqual(self.make().data['listing']['currency'], 'BDT')
        self.assertEqual(self.make(currency='GBP').data['listing']['currency'], 'GBP')

    def test_an_unknown_currency_is_refused(self):
        r = self.make(currency='XYZ')
        self.assertEqual(r.status_code, 400)
        self.assertIn('currency', r.data)

    def test_the_options_list_the_currencies(self):
        o = self.ca.get('/api/marketplace/options/').data
        self.assertEqual((o['currencies'], o['default_currency']), (Listing.CURRENCIES, 'USD'))

    def test_the_seller_can_change_the_currency_until_someone_has_offered(self):
        self.assertEqual(self.patch(self.ca, currency='BDT').data['listing']['currency'], 'BDT')
        self.offer(self.cb, '80')
        r = self.patch(self.ca, currency='EUR')
        self.assertEqual(r.status_code, 400)
        self.assertIn('currency', r.data)
        self.assertEqual(self.patch(self.ca, currency='BDT', price='120').status_code, 200)   # naming the same currency is not a change
