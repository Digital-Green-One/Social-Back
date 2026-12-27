"""Trust levels (New, Trusted, Top) are worked out from proved deals, ratings, refunds and open reports, and shown on the profile and on task offers."""
from unittest import mock

from django.test import override_settings

from apps.fintech.direct import trust

from .base import Base, png
from .test_fintech_direct_api import ON


def _calc(deals, avg=None, n=0, bad=0):
    with mock.patch.object(trust.dashboard, 'verified_sales', return_value=deals), \
            mock.patch.object(trust, 'rating_summary', return_value={'average': avg, 'count': n}), \
            mock.patch.object(trust, 'problems', return_value=bad):
        return trust.trust(object())


class RuleTests(Base):
    def test_levels(self):
        self.assertEqual(_calc(0)['level'], 'new')
        self.assertEqual(_calc(2, 5.0, 2)['level'], 'new')                     # not enough deals
        self.assertEqual(_calc(3)['level'], 'trusted')                         # no ratings yet is fine
        self.assertEqual(_calc(3, 3.9, 4)['level'], 'new')                     # rated badly
        self.assertEqual(_calc(10, 4.0, 3)['level'], 'trusted')                # top needs five ratings
        self.assertEqual(_calc(10, 4.4, 8)['level'], 'trusted')                # ... averaging 4.5
        self.assertEqual(_calc(10, 4.5, 5)['level'], 'top')

    def test_problems_hold_a_level_back(self):
        self.assertEqual(_calc(5, bad=1)['level'], 'trusted')                  # 20% of 5 allows one
        self.assertEqual(_calc(5, bad=2)['level'], 'new')
        self.assertEqual(_calc(10, 4.9, 9, bad=1)['level'], 'top')             # 10% of 10 allows one
        self.assertEqual(_calc(10, 4.9, 9, bad=2)['level'], 'trusted')

    def test_it_says_what_is_missing_for_the_next_level(self):
        self.assertEqual(_calc(1)['needs'], ['2 more verified deals'])
        self.assertEqual(_calc(2)['needs'], ['1 more verified deal'])
        self.assertEqual(_calc(3, 4.2, 2)['needs'], ['7 more verified deals', '3 more ratings', 'an average rating of 4.5 or more'])
        self.assertEqual(_calc(10, 5.0, 5)['needs'], [])


@override_settings(**ON)
class TrustApiTests(Base):
    def setUp(self):
        self.amy = self.make_user('amy')
        self.ca = self.client_for(self.amy)

    def deal(self, buyer_name):
        buyer = self.make_user(buyer_name)
        cb = self.client_for(buyer)
        pid = self.ca.post('/api/marketplace/listings/', {'title': f'Item {buyer_name}', 'price': '500', 'currency': 'BDT', 'category': 'Sports',
                                                           'condition': 'good', 'media': [png()]}, format='multipart').data['id']
        o = cb.post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json').data
        self.ca.post(f'/api/fintech/direct/orders/{o["id"]}/handover/', {'code': o['handover_code']}, format='json')
        return o['id'], cb

    def level(self):
        return self.ca.get('/api/users/amy/').data['trust']

    def test_a_new_seller_becomes_trusted_after_three_deals_with_different_buyers(self):
        self.assertEqual((self.level()['level'], self.level()['verified_deals']), ('new', 0))
        for name in ('b1', 'b2'):
            self.deal(name)
        self.assertEqual(self.level()['level'], 'new')
        self.deal('b3')
        self.assertEqual((self.level()['level'], self.level()['verified_deals']), ('trusted', 3))

    def test_a_refund_counts_against_the_seller_and_an_open_report_too(self):
        ids = [self.deal(n) for n in ('b1', 'b2', 'b3')]
        self.assertEqual(self.level()['level'], 'trusted')
        oid, cb = ids[0]
        self.assertEqual(cb.post(f'/api/fintech/direct/orders/{oid}/report/', {'reason': 'item_not_received'}, format='json').status_code, 201)
        self.assertEqual((self.level()['problems'], self.level()['level']), (1, 'new'))   # one problem in two deals left is over 20%
        self.assertEqual(self.ca.post(f'/api/fintech/direct/orders/{ids[1][0]}/refund/', {}, format='json').status_code, 200)
        self.assertEqual(self.level()['problems'], 2)

    def test_the_level_shows_on_task_offers(self):
        for n in ('b1', 'b2', 'b3'):
            self.deal(n)
        poster = self.make_user('pam', city='Dhaka')
        cp = self.client_for(poster)
        t = cp.post('/api/marketplace/tasks/', {'title': 'Fix tap', 'details': 'Leaking', 'budget': '800', 'city': 'Dhaka', 'area': 'Dhanmondi', 'hours': 1},
                    format='json').data
        self.assertEqual(self.ca.post(f'/api/marketplace/tasks/{t["id"]}/bids/', {'amount': '700', 'message': 'On it'}, format='json').status_code, 201)
        bids = cp.get(f'/api/marketplace/tasks/{t["id"]}/').data['bids']
        self.assertEqual(bids[0]['trust_level'], 'trusted')

    def test_shop_hours_and_areas_are_saved_and_public(self):
        r = self.ca.patch('/api/users/me/', {'shop_hours': 'Sat-Thu 10am-8pm', 'shop_areas': 'Dhanmondi, Mirpur'}, format='json')
        self.assertEqual((r.status_code, r.data['shop_hours']), (200, 'Sat-Thu 10am-8pm'), r.content)
        other = self.client_for(self.make_user('zed'))
        self.assertEqual(other.get('/api/users/amy/').data['shop_areas'], 'Dhanmondi, Mirpur')

    def test_shop_phone_and_address_are_for_members_only(self):
        r = self.ca.patch('/api/users/me/', {'shop_phone': '+88 01711-111111', 'shop_address': '12 Road 5, Dhanmondi'}, format='json')
        self.assertEqual((r.status_code, r.data['shop_phone']), (200, '01711111111'), r.content)
        self.assertEqual(self.ca.patch('/api/users/me/', {'shop_phone': '12345'}, format='json').status_code, 400)
        self.assertEqual(self.client_for(self.make_user('zed')).get('/api/users/amy/').data['shop_address'], '12 Road 5, Dhanmondi')
        self.assertNotIn('01711111111', self.client_class().get('/api/public/users/amy/').content.decode())
        self.assertEqual(self.ca.patch('/api/users/me/', {'shop_phone': ''}, format='json').data['shop_phone'], '')
