"""Expert / remote tasks: a job done online needs no city, can last days, and names its skills. It is bid on, accepted and paid like any task."""
from django.test import override_settings

from apps.marketplace.models import Bid, SavedSearch, Task
from apps.notifications.models import Notification

from .base import Base
from .test_fintech_direct_api import ON


@override_settings(**ON)
class RemoteTaskTests(Base):
    def setUp(self):
        self.amy, self.bob = self.make_user('amy'), self.make_user('bob')
        self.ca, self.cb = self.client_for(self.amy), self.client_for(self.bob)
        self.bob.city, self.bob.available_now = 'Dhaka', True
        self.bob.save()

    def post(self, **kw):
        body = {'title': 'Design a logo', 'details': 'Three options please', 'budget': '5000', 'remote': True, 'days': 5,
                'skills': 'Logo Design, figma ,, FIGMA', **kw}
        return self.ca.post('/api/marketplace/tasks/', body, format='json')

    def test_a_remote_task_needs_no_city_and_keeps_clean_skills_and_days(self):
        r = self.post()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data['remote'], r.data['city'], r.data['days'], r.data['skills']), (True, '', 5, 'logo design,figma'))
        self.assertIsNone(r.data['hours'])

    def test_an_in_person_task_still_needs_a_city_and_cannot_set_days(self):
        self.assertEqual(self.post(remote=False, days=None).status_code, 400)                          # no city
        r = self.post(remote=False, city='Dhaka')
        self.assertEqual((r.status_code, 'days' in r.data), (400, True))
        self.assertEqual(self.post(remote=False, city='Dhaka', days=None, hours=3).status_code, 201)

    def test_skills_are_limited(self):
        self.assertEqual(self.post(skills='a,b,c,d,e,f').status_code, 400)
        self.assertEqual(self.post(skills='x' * 25).status_code, 400)
        self.assertEqual(self.post(days=91).status_code, 400)

    def test_nobody_is_told_nearby_but_a_remote_task_with_a_city_still_tells_that_city(self):
        self.post()
        self.assertFalse(Notification.objects.filter(verb='task_nearby').exists())
        self.post(city='Dhaka')
        self.assertEqual(Notification.objects.filter(verb='task_nearby', recipient=self.bob).count(), 1)

    def test_the_list_filters_by_remote_and_skill(self):
        a = self.post().data['id']
        b = self.post(skills='translation').data['id']
        c = self.ca.post('/api/marketplace/tasks/', {'title': 'Move a sofa', 'budget': '500', 'city': 'Dhaka'}, format='json').data['id']
        ids = lambda q: sorted(t['id'] for t in self.cb.get('/api/marketplace/tasks/' + q).data['results'])
        self.assertEqual(ids(''), sorted([a, b, c]))
        self.assertEqual(ids('?remote=1'), sorted([a, b]))
        self.assertEqual(ids('?remote=1&skill=Figma'), [a])
        self.assertEqual(ids('?skill=translation'), [b])
        self.assertEqual(ids('?city=Dhaka'), [c])

    def test_a_remote_task_is_bid_accepted_and_paid_like_any_other(self):
        tid = self.post().data['id']
        self.assertEqual(self.cb.post(f'/api/marketplace/tasks/{tid}/bids/', {'amount': '4500'}, format='json').status_code, 201)
        r = self.ca.post(f'/api/marketplace/bids/{Bid.objects.get(task_id=tid).pk}/accept/')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Task.objects.get(pk=tid).status, Task.ASSIGNED)

    def test_saved_searches_find_a_remote_task_by_its_skills(self):
        SavedSearch.objects.create(user=self.bob, kind='task', q='figma')
        self.post()
        self.assertEqual(Notification.objects.filter(recipient=self.bob, verb='search_match').count(), 1)
