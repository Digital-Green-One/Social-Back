"""Trust features for the marketplace: verified-interaction seller reviews, listing-aware chat, and
alerts to people who saved a listing."""
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.notifications.models import Notification
from apps.reviews.models import Review

from .base import Base, png


class TrustBase(Base):
    def setUp(self):
        self.seller, self.buyer, self.other = self.make_user('seller'), self.make_user('buyer'), self.make_user('other')
        self.cs, self.cb, self.co = (self.client_for(u) for u in (self.seller, self.buyer, self.other))

    def sell(self, price='100', **kw):
        r = self.cs.post('/api/marketplace/listings/', {'title': 'Road bike', 'price': price, 'category': 'Sports',
                                                         'condition': 'good', 'description': 'Great', 'media': [png()], **kw},
                         format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def chat(self, a_client, b_user, a_says='hi', b_client=None, b_says=None, conv=None):
        """Open a conversation; optionally have the other side reply (making it a two-way exchange)."""
        c = conv or a_client.post('/api/chat/conversations/', {'user_id': b_user.pk}, format='json').data['id']
        a_client.post(f'/api/chat/conversations/{c}/messages/', {'content': a_says}, format='json')
        if b_client and b_says:
            b_client.post(f'/api/chat/conversations/{c}/messages/', {'content': b_says}, format='json')
        return c

    def review(self, client=None, rating=5, **kw):
        return (client or self.cb).put('/api/users/seller/reviews/mine/', {'rating': rating, **kw}, format='json')


class ReviewTests(TrustBase):
    def test_must_have_a_two_way_conversation_before_reviewing(self):
        self.assertEqual(self.review().status_code, 403)                       # strangers
        c = self.chat(self.cb, self.seller)                                     # buyer wrote, seller silent
        self.assertEqual(self.review().status_code, 403)
        self.assertFalse(self.cb.get('/api/users/seller/reviews/').data['can_review'])
        self.chat(self.cs, self.buyer, 'yes it is available', conv=c)           # seller replied
        self.assertEqual(self.review().status_code, 201)
        self.assertTrue(self.cb.get('/api/users/seller/reviews/').data['can_review'])
        # a third party who talked to nobody still cannot
        self.assertEqual(self.review(self.co).status_code, 403)

    def test_create_edit_summary_and_single_review_per_pair(self):
        self.chat(self.cb, self.seller, b_client=self.cs, b_says='hello')
        r = self.review(rating=4, comment='  Fast reply  ')
        self.assertEqual((r.status_code, r.data['rating'], r.data['comment']), (201, 4, 'Fast reply'))
        r = self.review(rating=2, comment='Item was worn')                      # edit, not a second row
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Review.objects.filter(seller=self.seller).count(), 1)
        data = self.cb.get('/api/users/seller/reviews/').data
        self.assertEqual(data['summary'], {'average': 2.0, 'count': 1, 'distribution': {'5': 0, '4': 0, '3': 0, '2': 1, '1': 0}})
        self.assertEqual(data['my_review']['comment'], 'Item was worn')
        self.assertEqual(self.cb.get('/api/users/seller/').data['rating'], {'average': 2.0, 'count': 1})
        self.assertEqual(Notification.objects.filter(recipient=self.seller, verb='review').count(), 1)  # edit does not re-notify

    def test_average_across_reviewers(self):
        for u, stars in ((self.buyer, 5), (self.other, 4)):
            c = self.client_for(u)
            self.chat(c, self.seller, b_client=self.cs, b_says='hi')
            self.assertEqual(c.put('/api/users/seller/reviews/mine/', {'rating': stars}, format='json').status_code, 201)
        self.assertEqual(self.cb.get('/api/users/seller/reviews/').data['summary']['average'], 4.5)

    def test_validation_and_self_review(self):
        self.chat(self.cb, self.seller, b_client=self.cs, b_says='hello')
        for bad in (0, 6, -1, 'x', None):
            self.assertEqual(self.review(rating=bad).status_code, 400, bad)
        self.assertEqual(self.review(comment='x' * 1001).status_code, 400)
        self.assertEqual(self.cs.put('/api/users/seller/reviews/mine/', {'rating': 5}, format='json').status_code, 400)
        mine = self.sell()                                                      # listing must belong to THIS seller
        theirs = self.post(self.other)
        self.assertEqual(self.review(listing_id=theirs['id']).status_code, 400)
        r = self.review(listing_id=mine['id'])
        self.assertEqual((r.status_code, r.data['listing']['title']), (201, 'Road bike'))

    def test_database_rejects_what_the_api_rejects(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Review.objects.create(reviewer=self.buyer, seller=self.seller, rating=9)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Review.objects.create(reviewer=self.seller, seller=self.seller, rating=5)

    def test_blocking_hides_reviews_both_ways_and_delete_works(self):
        self.chat(self.cb, self.seller, b_client=self.cs, b_says='hello')
        self.review()
        self.assertEqual(self.cb.delete('/api/users/seller/reviews/mine/').status_code, 204)
        self.assertEqual(self.cb.delete('/api/users/seller/reviews/mine/').status_code, 404)
        self.review()
        self.cs.post('/api/users/buyer/block/')
        self.assertEqual(self.cb.get('/api/users/seller/reviews/').status_code, 404)
        self.assertEqual(self.review().status_code, 404)

    def test_deleting_the_listing_keeps_the_review(self):
        self.chat(self.cb, self.seller, b_client=self.cs, b_says='hello')
        listing = self.sell()
        self.review(listing_id=listing['id'])
        self.cs.delete(f'/api/marketplace/listings/{listing["id"]}/')
        self.assertIsNone(self.cb.get('/api/users/seller/reviews/').data['results'][0]['listing'])

    def test_review_list_has_constant_queries(self):
        def n_queries():
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(self.cb.get('/api/users/seller/reviews/').status_code, 200)
            return len(ctx)
        self.chat(self.cb, self.seller, b_client=self.cs, b_says='hello')
        self.review()
        few = n_queries()
        for i in range(6):
            u = self.make_user(f'rev{i}')
            c = self.client_for(u)
            self.chat(c, self.seller, b_client=self.cs, b_says='hello')
            c.put('/api/users/seller/reviews/mine/', {'rating': 3}, format='json')
        self.assertEqual(n_queries(), few)


class ListingChatTests(TrustBase):
    def setUp(self):
        super().setUp()
        self.listing = self.sell()
        self.conv = self.cb.post('/api/chat/conversations/', {'user_id': self.seller.pk}, format='json').data['id']

    def send(self, **kw):
        return self.cb.post(f'/api/chat/conversations/{self.conv}/messages/', {'content': 'Still available?', **kw}, format='json')

    def test_message_carries_a_listing_card(self):
        r = self.send(post_id=self.listing['id'])
        self.assertEqual(r.status_code, 201, r.content)
        about = r.data['about']
        self.assertEqual((about['id'], about['title'], about['price'], about['status']),
                         (self.listing['id'], 'Road bike', '100.00', 'available'))
        self.assertTrue(about['thumbnail'].startswith('/media/'))
        listed = self.cs.get(f'/api/chat/conversations/{self.conv}/messages/').data['results']
        self.assertEqual(listed[0]['about']['title'], 'Road bike')
        self.assertIsNone(self.send().data['about'])                            # plain messages unchanged

    def test_only_real_visible_listings_can_be_attached(self):
        plain_post = self.post(self.seller)
        for bad in (plain_post['id'], 999999):
            self.assertEqual(self.send(post_id=bad).status_code, 400)
        self.cs.post('/api/users/buyer/block/')                                 # blocked: can't even message
        self.assertEqual(self.send(post_id=self.listing['id']).status_code, 404)

    def test_card_reflects_current_status_and_survives_listing_deletion(self):
        self.send(post_id=self.listing['id'])
        self.cs.patch(f'/api/marketplace/listings/{self.listing["id"]}/', {'status': 'sold'}, format='json')
        self.assertEqual(self.cs.get(f'/api/chat/conversations/{self.conv}/messages/').data['results'][0]['about']['status'], 'sold')
        self.cs.delete(f'/api/marketplace/listings/{self.listing["id"]}/')
        msgs = self.cs.get(f'/api/chat/conversations/{self.conv}/messages/').data['results']
        self.assertEqual((len(msgs), msgs[0]['about']), (1, None))              # message stays, card is gone

    def test_message_list_has_constant_queries(self):
        def n_queries():
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(self.cs.get(f'/api/chat/conversations/{self.conv}/messages/').status_code, 200)
            return len(ctx)
        self.send(post_id=self.listing['id'])
        few = n_queries()
        for _ in range(5):
            self.send(post_id=self.sell()['id'])
        self.assertEqual(n_queries(), few)


class SavedListingAlertTests(TrustBase):
    def setUp(self):
        super().setUp()
        self.listing = self.sell(price='100')
        self.url = f'/api/marketplace/listings/{self.listing["id"]}/'
        self.cb.post(f'/api/posts/{self.listing["id"]}/save/')                  # buyer saved it

    def alerts(self, user, verb):
        return Notification.objects.filter(recipient=user, verb=verb, post_id=self.listing['id']).count()

    def test_price_drop_notifies_savers_only(self):
        self.cs.patch(self.url, {'price': '80'}, format='json')
        self.assertEqual((self.alerts(self.buyer, 'price_drop'), self.alerts(self.other, 'price_drop'),
                          self.alerts(self.seller, 'price_drop')), (1, 0, 0))
        n = self.cb.get('/api/notifications/').data['results'][0]
        self.assertEqual((n['verb'], n['post_id'], n['message']), ('price_drop', self.listing['id'], 'Seller lowered the price of a listing you saved'))

    def test_price_increase_or_unrelated_edit_is_silent(self):
        self.cs.patch(self.url, {'price': '150'}, format='json')
        self.cs.patch(self.url, {'location': 'York', 'description': 'new'}, format='json')
        self.assertEqual(Notification.objects.filter(recipient=self.buyer).count(), 0)

    def test_marking_sold_notifies_once_and_drop_after_sold_is_silent(self):
        self.cs.patch(self.url, {'status': 'sold'}, format='json')
        self.cs.patch(self.url, {'status': 'sold'}, format='json')              # no transition -> no repeat
        self.cs.patch(self.url, {'price': '10'}, format='json')                 # sold items don't advertise price drops
        self.assertEqual((self.alerts(self.buyer, 'listing_sold'), self.alerts(self.buyer, 'price_drop')), (1, 0))

    def test_blocked_saver_is_not_notified(self):
        self.cs.post('/api/users/buyer/block/')
        self.cs.patch(self.url, {'status': 'sold'}, format='json')
        self.assertEqual(Notification.objects.filter(recipient=self.buyer).count(), 0)

    def test_repeated_price_cuts_do_not_pile_up_while_the_alert_is_unread(self):
        """T-05: a seller shaving the price ten times must not send ten alerts; a new alert is allowed once read."""
        for price in ('90', '80', '70'):
            self.cs.patch(self.url, {'price': price}, format='json')
        self.assertEqual(self.alerts(self.buyer, 'price_drop'), 1)
        self.cb.post('/api/notifications/read/')                                # buyer reads it...
        self.cs.patch(self.url, {'price': '60'}, format='json')                 # ...so the next cut is news again
        self.assertEqual(self.alerts(self.buyer, 'price_drop'), 2)
