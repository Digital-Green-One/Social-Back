"""Saved searches: "tell me when something like this appears". A new listing or task that matches is announced once to each watcher."""
from django.test import override_settings

from apps.marketplace.models import SavedSearch
from apps.notifications.models import Notification

from .base import Base, png
from .test_fintech_direct_api import ON


@override_settings(**ON)
class SavedSearchTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))

    def watch(self, client, **kw):
        return client.post('/api/marketplace/searches/', {'kind': 'listing', **kw}, format='json')

    def sell(self, title='Mountain bike', price='3000', city='Dhaka', category='Sports', content='', client=None):
        r = (client or self.ca).post('/api/marketplace/listings/', {'title': title, 'price': price, 'currency': 'BDT', 'category': category,
                                                                    'condition': 'good', 'city': city, 'description': content, 'media': [png()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data['id']

    def told(self, user, post_id=None):
        qs = Notification.objects.filter(recipient=user, verb='search_match')
        return qs.filter(post_id=post_id).exists() if post_id else qs.exists()

    # ---- keeping the list
    def test_a_search_needs_something_to_watch_for_and_a_known_city_and_category(self):
        self.assertEqual(self.watch(self.cb).status_code, 400)
        self.assertEqual(self.watch(self.cb, q='  ').status_code, 400)
        self.assertEqual(self.watch(self.cb, city='Atlantis').status_code, 400)
        self.assertEqual(self.watch(self.cb, category='Nonsense').status_code, 400)
        self.assertEqual(self.watch(self.cb, min_price='500', max_price='100').status_code, 400)
        self.assertEqual(self.watch(self.cb, q='bike').status_code, 201)

    def test_the_list_is_private_and_a_search_can_be_deleted_only_by_its_owner(self):
        sid = self.watch(self.cb, q='bike', city='Dhaka', max_price='5000').data['id']
        mine = self.cb.get('/api/marketplace/searches/').data
        self.assertEqual([m['label'] for m in mine], ['“bike” · Dhaka · up to 5,000'])
        self.assertEqual(self.cc.get('/api/marketplace/searches/').data, [])
        self.assertEqual(self.cc.delete(f'/api/marketplace/searches/{sid}/').status_code, 404)
        self.assertEqual(self.cb.delete(f'/api/marketplace/searches/{sid}/').status_code, 204)
        self.assertEqual(self.cb.get('/api/marketplace/searches/').data, [])
        self.assertEqual(self.client.get('/api/marketplace/searches/').status_code, 401)

    def test_the_same_search_twice_is_one_and_there_is_a_limit(self):
        self.assertEqual(self.watch(self.cb, q='bike').status_code, 201)
        self.assertEqual(self.watch(self.cb, q='bike').status_code, 200)
        self.assertEqual(SavedSearch.objects.filter(user=self.bob).count(), 1)
        for i in range(SavedSearch.MAX_PER_USER - 1):
            self.assertEqual(self.watch(self.cb, q=f'thing{i}').status_code, 201)
        self.assertEqual(self.watch(self.cb, q='one more').status_code, 400)

    # ---- being told about listings
    def test_a_matching_new_listing_is_announced_to_the_watcher_only(self):
        self.watch(self.cb, q='bike', city='Dhaka', max_price='5000', category='Sports')
        hit = self.sell()
        self.assertTrue(self.told(self.bob, hit))
        self.assertFalse(self.told(self.cat))
        self.assertFalse(self.told(self.amy))

    def test_each_part_of_the_search_has_to_match(self):
        self.watch(self.cb, q='bike', city='Dhaka', max_price='5000', category='Sports')
        for kw in ({'title': 'Sofa'}, {'city': 'Sylhet'}, {'price': '9000'}, {'category': 'Books'}):
            self.sell(**kw)
        self.assertFalse(self.told(self.bob))                       # wrong words, city, price, category: none match
        self.sell(title='Red BIKE helmet', content='barely used')   # words match anywhere in the title or text, any case
        self.assertTrue(self.told(self.bob))

    def test_all_the_words_are_needed_and_the_description_counts(self):
        self.watch(self.cb, q='camera tripod')
        self.sell(title='Camera', content='no stand')
        self.assertFalse(self.told(self.bob))
        pid = self.sell(title='Camera', content='comes with a tripod')
        self.assertTrue(self.told(self.bob, pid))

    def test_two_matching_searches_give_one_notification_and_your_own_listing_is_never_announced(self):
        self.watch(self.cb, q='bike')
        self.watch(self.cb, city='Dhaka')
        pid = self.sell()
        self.assertEqual(Notification.objects.filter(recipient=self.bob, verb='search_match', post_id=pid).count(), 1)
        self.watch(self.ca, q='bike')
        self.sell(title='Another bike')
        self.assertFalse(Notification.objects.filter(recipient=self.amy, verb='search_match').exists())

    def test_a_blocked_person_is_not_told(self):
        from apps.friends.models import Block
        Block.objects.create(blocker=self.bob, blocked=self.amy)
        self.watch(self.cb, q='bike')
        self.sell()
        self.assertFalse(self.told(self.bob))

    # ---- being told about tasks
    def test_a_matching_task_is_announced_and_listing_searches_ignore_tasks(self):
        self.cb.post('/api/marketplace/searches/', {'kind': 'task', 'q': 'sofa', 'city': 'Dhaka', 'max_price': '1000'}, format='json')
        self.watch(self.cc, q='sofa')                                # a LISTING search: tasks are not announced to it
        tid = self.ca.post('/api/marketplace/tasks/', {'title': 'Carry a sofa', 'budget': '800', 'city': 'Dhaka'}, format='json').data['id']
        self.assertTrue(Notification.objects.filter(recipient=self.bob, verb='search_match', task_id=tid).exists())
        self.assertFalse(self.told(self.cat))
        self.ca.post('/api/marketplace/tasks/', {'title': 'Carry a sofa', 'budget': '5000', 'city': 'Dhaka'}, format='json')    # over the budget cap
        self.assertEqual(Notification.objects.filter(recipient=self.bob, verb='search_match').count(), 1)

    def test_someone_already_told_as_a_nearby_helper_is_not_told_twice(self):
        self.bob.city, self.bob.available_now = 'Dhaka', True
        self.bob.save()
        self.cb.post('/api/marketplace/searches/', {'kind': 'task', 'city': 'Dhaka'}, format='json')
        tid = self.ca.post('/api/marketplace/tasks/', {'title': 'Fix a router', 'budget': '300', 'city': 'Dhaka'}, format='json').data['id']
        self.assertTrue(Notification.objects.filter(recipient=self.bob, verb='task_nearby', task_id=tid).exists())
        self.assertFalse(Notification.objects.filter(recipient=self.bob, verb='search_match').exists())

    # ---- followers of the seller
    def test_followers_hear_about_new_items_once_until_they_look(self):
        for c in (self.cb, self.cc):
            c.post('/api/users/amy/follow/')
        self.watch(self.cc, q='bike')
        heard = lambda u: list(Notification.objects.filter(recipient=u, verb='new_listing').order_by('id').values_list('post_id', flat=True))
        bike = self.sell()
        self.assertEqual((heard(self.bob), heard(self.cat), self.told(self.cat, bike)), ([bike], [], True))      # cat was told by the search
        self.sell('Old chair')
        self.assertEqual(heard(self.bob), [bike])                       # still unread: no second alert
        Notification.objects.filter(recipient=self.bob).update(read=True)
        lamp = self.sell('Lamp')
        self.assertEqual(heard(self.bob), [bike, lamp])
        self.assertEqual(self.cb.get('/api/notifications/').data['results'][0]['message'], 'Amy has something new for sale')
        self.sell('Table', client=self.cb)
        self.assertEqual(heard(self.amy), [])                           # amy does not follow bob
