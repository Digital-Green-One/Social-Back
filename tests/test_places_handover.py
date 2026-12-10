"""Slice 1 of "work near you": a chosen city (so "near me" can mean something) and a handover code that lets a seller close an in-person deal."""
from django.test import override_settings

from apps.fintech.models import Order
from apps.marketplace.models import Listing
from apps.notifications.models import Notification

from .base import Base, png
from .test_fintech_direct_api import ON


class CityTests(Base):
    def setUp(self):
        self.amy, self.bob = self.make_user('amy'), self.make_user('bob')
        self.ca, self.cb = self.client_for(self.amy), self.client_for(self.bob)

    def sell(self, title, city='', **extra):
        r = self.ca.post('/api/marketplace/listings/', {'title': title, 'price': '10', 'currency': 'BDT', 'category': 'Other', 'condition': 'good',
                                                         'city': city, 'media': [png()], **extra}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data['id']

    def test_the_cities_are_offered_with_the_other_options(self):
        cities = self.cb.get('/api/marketplace/options/').data['cities']
        self.assertIn('Dhaka', cities)
        self.assertEqual(cities[-1], 'Other')

    def test_a_listing_keeps_its_city_and_can_be_filtered_by_it(self):
        dhaka, sylhet, none = self.sell('A', 'Dhaka'), self.sell('B', 'Sylhet'), self.sell('C')
        self.assertEqual(self.cb.get(f'/api/marketplace/listings/{dhaka}/').data['listing']['city'], 'Dhaka')
        ids = lambda q: {p['id'] for p in self.cb.get(f'/api/marketplace/listings/?{q}').data['results']}
        self.assertEqual(ids('city=Dhaka'), {dhaka})
        self.assertEqual(ids('city=Sylhet'), {sylhet})
        self.assertEqual(ids(''), {dhaka, sylhet, none})
        self.assertEqual(ids('city=Rangpur'), set())

    def test_only_a_known_city_is_accepted_and_the_seller_can_change_it(self):
        r = self.ca.post('/api/marketplace/listings/', {'title': 'X', 'price': '1', 'category': 'Other', 'city': 'Atlantis', 'media': [png()]}, format='multipart')
        self.assertEqual(r.status_code, 400)
        pid = self.sell('A', 'Dhaka')
        self.assertEqual(self.ca.patch(f'/api/marketplace/listings/{pid}/', {'city': 'Khulna'}, format='json').status_code, 200)
        self.assertEqual(Listing.objects.get(post_id=pid).city, 'Khulna')
        self.assertEqual(self.ca.patch(f'/api/marketplace/listings/{pid}/', {'city': 'Nowhere'}, format='json').status_code, 400)

    def test_a_person_picks_their_city_on_their_profile(self):
        self.assertEqual(self.cb.patch('/api/users/me/', {'city': 'Chittagong'}, format='json').status_code, 200)
        self.assertEqual(self.cb.get('/api/users/me/').data['city'], 'Chittagong')
        self.assertEqual(self.cb.patch('/api/users/me/', {'city': 'Mars'}, format='json').status_code, 400)
        self.assertEqual(self.cb.patch('/api/users/me/', {'city': ''}, format='json').status_code, 200)       # and can clear it


@override_settings(**ON)
class HandoverTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))
        r = self.ca.post('/api/marketplace/listings/', {'title': 'Bike', 'price': '3000', 'currency': 'BDT', 'category': 'Sports',
                                                         'condition': 'good', 'media': [png()]}, format='multipart')
        self.pid = r.data['id']                      # amy has set no bKash/Nagad number: this is a cash deal
        self.order = self.cb.post(f'/api/fintech/direct/listings/{self.pid}/pay/', {}, format='json').data

    def hand(self, client, code, oid=None):
        return client.post(f'/api/fintech/direct/orders/{oid or self.order["id"]}/handover/', {'code': code}, format='json')

    def test_only_the_buyer_sees_the_code_and_only_while_the_order_is_open(self):
        code = self.order['handover_code']
        self.assertRegex(code, r'^\d{6}$')
        self.assertIsNone(self.ca.get(f'/api/fintech/direct/orders/{self.order["id"]}/').data['handover_code'])     # the seller must hear it
        self.assertEqual(self.cb.get(f'/api/fintech/direct/orders/{self.order["id"]}/').data['handover_code'], code)  # stable, not new each time
        self.hand(self.ca, code)
        self.assertIsNone(self.cb.get(f'/api/fintech/direct/orders/{self.order["id"]}/').data['handover_code'])

    def test_each_order_has_its_own_code(self):
        other = self.ca.post('/api/marketplace/listings/', {'title': 'Lamp', 'price': '90', 'currency': 'BDT', 'category': 'Other',
                                                             'condition': 'good', 'media': [png()]}, format='multipart').data['id']
        second = self.cb.post(f'/api/fintech/direct/listings/{other}/pay/', {}, format='json').data
        self.assertNotEqual(second['handover_code'], self.order['handover_code'])

    def test_the_right_code_closes_the_sale_with_its_own_evidence(self):
        r = self.hand(self.ca, self.order['handover_code'])
        self.assertEqual((r.status_code, r.data['status'], r.data['evidence']), (200, 'paid', 'HANDOVER_CODE'), r.content)
        li = Listing.objects.get(post_id=self.pid)
        self.assertEqual((li.status, li.sold_to), ('sold', self.bob))                                   # a verified purchase for bob
        self.assertTrue(Notification.objects.filter(recipient=self.bob, verb='sold_to_you').exists())

    def test_spaces_and_dashes_in_the_code_are_fine(self):
        c = self.order['handover_code']
        self.assertEqual(self.hand(self.ca, f'{c[:3]} - {c[3:]}').status_code, 200)

    def test_a_wrong_code_does_nothing_and_five_wrong_ones_lock_it(self):
        right = self.order['handover_code']
        wrong = '000000' if right != '000000' else '111111'
        for left in (4, 3, 2, 1, 0):
            r = self.hand(self.ca, wrong)
            self.assertEqual(r.status_code, 400)
        r = self.hand(self.ca, right)
        self.assertIn('Too many', str(r.content))                             # even the right code, after the lock
        self.assertEqual(Order.objects.get(pk=self.order['id']).status, 'awaiting')
        self.assertFalse(self.ca.get(f'/api/fintech/direct/orders/{self.order["id"]}/').data['actions']['handover'])
        self.assertTrue(self.ca.get(f'/api/fintech/direct/orders/{self.order["id"]}/').data['actions']['confirm'])   # "I received it" still works

    def test_only_the_seller_can_use_the_code(self):
        code = self.order['handover_code']
        self.assertEqual(self.hand(self.cb, code).status_code, 403)                                     # the buyer cannot close their own order
        self.assertEqual(self.hand(self.cc, code).status_code, 404)
        self.assertEqual(Order.objects.get(pk=self.order['id']).status, 'awaiting')

    def test_a_closed_order_cannot_be_closed_again(self):
        self.hand(self.ca, self.order['handover_code'])
        self.assertEqual(self.hand(self.ca, self.order['handover_code']).status_code, 400)

    def test_a_handover_sale_counts_as_a_verified_sale_but_a_bare_confirmation_does_not(self):
        self.hand(self.ca, self.order['handover_code'])
        self.assertEqual(self.cb.get('/api/users/amy/').data['seller']['verified_sales'], 1)
        pid2 = self.ca.post('/api/marketplace/listings/', {'title': 'Lamp', 'price': '90', 'currency': 'BDT', 'category': 'Other',
                                                            'condition': 'good', 'media': [png()]}, format='multipart').data['id']
        o2 = self.cc.post(f'/api/fintech/direct/listings/{pid2}/pay/', {}, format='json').data
        self.ca.post(f'/api/fintech/direct/orders/{o2["id"]}/confirm/')
        self.assertEqual(self.cb.get('/api/users/amy/').data['seller']['verified_sales'], 1)       # still one: her word is not proof
