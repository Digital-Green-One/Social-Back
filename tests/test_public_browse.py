"""Browsing without an account (/api/public/listings/, tasks/, sitemap/): what a visitor finds, and what they must not."""
from django.test import override_settings
from rest_framework.test import APIClient

from apps.marketplace.models import Task
from apps.posts.models import Post

from .base import Base, png
from .test_fintech_direct_api import ON


class PublicBrowseTests(Base):
    def setUp(self):
        self.amy = self.make_user('amy')
        self.ca, self.anon = self.client_for(self.amy), APIClient()

    def listing(self, **kw):
        r = self.ca.post('/api/marketplace/listings/', {'title': 'Road bike', 'price': '120', 'category': 'Sports', 'city': 'Dhaka', 'media': [png()], **kw}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data['id']

    def ids(self, path):
        r = self.anon.get(f'/api/public/{path}')
        self.assertEqual(r.status_code, 200, r.content)
        return [x['id'] for x in r.data['results']]

    def test_a_visitor_can_browse_and_filter_what_is_for_sale(self):
        bike, lamp = self.listing(), self.listing(title='Lamp', category='Home & Garden', city='Sylhet')
        self.assertEqual(self.ids('listings/'), [lamp, bike])
        self.assertEqual(self.ids('listings/?city=Sylhet'), [lamp])
        self.assertEqual(self.ids('listings/?category=Sports'), [bike])
        self.assertEqual(self.ids('listings/?q=lam'), [lamp])
        card = self.anon.get('/api/public/listings/').data['results'][0]
        self.assertEqual(set(card), {'id', 'title', 'price', 'currency', 'location', 'city', 'image'})

    def test_sold_hidden_and_inactive_sellers_are_left_out(self):
        sold, hidden = self.listing(), self.listing()
        self.ca.patch(f'/api/marketplace/listings/{sold}/', {'status': 'sold'}, format='json')
        Post.objects.filter(pk=hidden).update(is_hidden=True)
        self.assertEqual(self.ids('listings/'), [])
        self.listing()
        self.amy.is_active = False
        self.amy.save()
        self.assertEqual((self.ids('listings/'), self.anon.get('/api/public/sitemap/').data['listings']), ([], []))

    def test_pages_follow_on(self):
        made = [self.listing() for _ in range(3)]
        first = self.anon.get('/api/public/listings/?page_size=2').data
        self.assertEqual([x['id'] for x in first['results']], made[:0:-1])
        self.assertEqual([x['id'] for x in self.anon.get(first['next']).data['results']], made[:1])

    @override_settings(**ON)
    def test_open_tasks_never_say_who_posted_them(self):
        t = Task.objects.create(poster=self.amy, title='Carry a sofa', budget=500, city='Dhaka')
        done = Task.objects.create(poster=self.amy, title='Old job', budget=500, city='Dhaka', status=Task.DONE)
        self.assertEqual((self.ids('tasks/'), self.ids('tasks/?city=Sylhet')), ([t.pk], []))
        r = self.anon.get(f'/api/public/tasks/{t.pk}/')
        self.assertNotIn('amy', r.content.decode().lower())
        self.assertEqual(self.anon.get(f'/api/public/tasks/{done.pk}/').status_code, 404)
        self.assertEqual([x['id'] for x in self.anon.get('/api/public/sitemap/').data['tasks']], [t.pk])

    def test_tasks_are_empty_while_they_are_switched_off(self):
        Task.objects.create(poster=self.amy, title='Carry a sofa', budget=500, city='Dhaka')
        self.assertEqual(self.ids('tasks/'), [])

    @override_settings(PUBLIC_PREVIEWS=False)
    def test_the_switch_turns_browsing_off_too(self):
        self.assertEqual(self.anon.get('/api/public/listings/').status_code, 404)
