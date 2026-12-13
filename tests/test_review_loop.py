"""Closing the loop after a deal: both people are asked to review each other, and either may (a buyer or a task poster has a reputation too)."""
from django.test import override_settings

from apps.notifications.models import Notification
from apps.reviews.models import Review

from .base import Base, png
from .test_fintech_direct_api import ON


@override_settings(**ON)
class ReviewLoopTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))

    def sale(self):
        """Amy sells a bike to bob in cash: bob starts the order, amy types his handover code."""
        pid = self.ca.post('/api/marketplace/listings/', {'title': 'Bike', 'price': '3000', 'currency': 'BDT', 'category': 'Sports',
                                                           'condition': 'good', 'media': [png()]}, format='multipart').data['id']
        o = self.cb.post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json').data
        r = self.ca.post(f'/api/fintech/direct/orders/{o["id"]}/handover/', {'code': o['handover_code']}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        return pid

    def invites(self, who):
        return list(Notification.objects.filter(recipient=who, verb='review_invite').values_list('actor__username', flat=True))

    def test_a_settled_sale_asks_both_people_to_review_the_other(self):
        self.sale()
        self.assertEqual(self.invites(self.bob), ['amy'])          # the buyer reviews the seller
        self.assertEqual(self.invites(self.amy), ['bob'])          # and the seller reviews the buyer
        self.assertEqual(self.invites(self.cat), [])

    def test_a_settled_job_asks_both_people_too(self):
        self.bob.city, self.bob.available_now = 'Dhaka', True
        self.bob.save()
        tid = self.ca.post('/api/marketplace/tasks/', {'title': 'Carry', 'budget': '500', 'city': 'Dhaka'}, format='json').data['id']
        self.cb.post(f'/api/marketplace/tasks/{tid}/bids/', {'amount': '400'}, format='json')
        from apps.marketplace.models import Bid
        order = self.ca.post(f'/api/marketplace/bids/{Bid.objects.get(task_id=tid).pk}/accept/').data['order']
        self.cb.post(f'/api/fintech/direct/orders/{order["id"]}/confirm/')
        self.assertEqual(self.invites(self.amy), ['bob'])
        self.assertEqual(self.invites(self.bob), ['amy'])

    def test_no_invite_before_the_deal_is_settled_or_for_practice_money(self):
        pid = self.ca.post('/api/marketplace/listings/', {'title': 'Lamp', 'price': '90', 'currency': 'BDT', 'category': 'Other',
                                                           'condition': 'good', 'media': [png()]}, format='multipart').data['id']
        self.cb.post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json')          # started, not settled
        self.assertEqual(self.invites(self.bob) + self.invites(self.amy), [])

    def test_the_seller_can_review_the_buyer_after_a_deal_without_any_chat(self):
        self.sale()
        r = self.ca.put('/api/users/bob/reviews/mine/', {'rating': 5, 'comment': 'Paid on time, easy to meet'}, format='json')
        self.assertEqual((r.status_code, r.data['verified_purchase']), (201, True), r.content)    # marked as a real deal, in this direction too
        self.assertEqual(self.cc.get('/api/users/bob/reviews/').data['summary']['count'], 1)
        self.assertEqual(self.cb.get('/api/users/bob/').data['rating']['count'], 1)               # it shows as bob's rating on his profile

    def test_the_buyer_can_still_review_the_seller_and_strangers_cannot_review_either(self):
        self.sale()
        self.assertEqual(self.cb.put('/api/users/amy/reviews/mine/', {'rating': 4}, format='json').status_code, 201)
        self.assertEqual(self.cc.put('/api/users/amy/reviews/mine/', {'rating': 1}, format='json').status_code, 403)
        self.assertEqual(self.cc.put('/api/users/bob/reviews/mine/', {'rating': 1}, format='json').status_code, 403)
        self.assertEqual(Review.objects.count(), 1)

    def test_can_review_is_true_for_both_sides_of_a_deal(self):
        self.assertFalse(self.ca.get('/api/users/bob/reviews/').data['can_review'])
        self.sale()
        self.assertTrue(self.ca.get('/api/users/bob/reviews/').data['can_review'])
        self.assertTrue(self.cb.get('/api/users/amy/reviews/').data['can_review'])

    def test_a_review_can_be_about_a_listing_by_either_person(self):
        pid = self.sale()
        r = self.ca.put('/api/users/bob/reviews/mine/', {'rating': 5, 'listing_id': pid}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data['listing']['id'], pid)
        bad = self.cb.put('/api/users/amy/reviews/mine/', {'rating': 5, 'listing_id': 99999}, format='json')
        self.assertEqual(bad.status_code, 400)
