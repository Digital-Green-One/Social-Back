"""Local jobs (/api/marketplace/jobs/): who can post, see and take down an advert."""
from datetime import timedelta

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.friends.models import Block
from apps.marketplace.models import Job
from apps.moderation.models import ModerationLog

from .base import Base

JOBS = '/api/marketplace/jobs/'


class JobTests(Base):
    def setUp(self):
        self.amy, self.bob, self.mod = self.make_user('amy'), self.make_user('bob'), self.make_user('mod', is_staff=True)
        self.ca, self.cb, self.cm = (self.client_for(u) for u in (self.amy, self.bob, self.mod))
        self.anon = APIClient()

    def post(self, **kw):
        return self.ca.post(JOBS, {'title': 'Shop assistant', 'details': 'Ten to six, Fridays off', 'pay': '12,000 a month', 'kind': 'full_time', 'city': 'Dhaka', **kw}, format='json')

    def ids(self, client, path=JOBS):
        return [j['id'] for j in client.get(path).data['results']]

    def test_post_find_and_filter(self):
        a, b = self.post().data['id'], self.post(title='Tutor', city='Sylhet', kind='part_time').data['id']
        self.assertEqual(self.ids(self.cb), [b, a])
        for query, want in (('?city=Sylhet', [b]), ('?kind=full_time', [a]), ('?q=tut', [b]), ('?mine=1', [])):
            self.assertEqual(self.ids(self.cb, JOBS + query), want, query)
        self.assertEqual(self.cb.get(f'{JOBS}{a}/').data['poster']['username'], 'amy')
        self.assertEqual(len(self.ca.get('/api/users/me/export/').json()['jobs']), 2)

    def test_what_is_missing_or_wrong_is_refused(self):
        for bad in ({'title': ' '}, {'pay': ''}, {'details': ''}, {'city': 'Paris'}, {'kind': 'sometimes'}):
            self.assertEqual(self.post(**bad).status_code, 400, bad)

    @override_settings(EMAIL_ENABLED=True)
    def test_posting_needs_a_verified_email(self):
        self.assertEqual(self.post().status_code, 403)

    def test_ten_at_a_time(self):
        for _ in range(Job.MAX_OPEN_PER_POSTER):
            self.assertEqual(self.post().status_code, 201)
        self.assertEqual(self.post().status_code, 400)

    def test_it_runs_out_after_thirty_days(self):
        pk = self.post().data['id']
        Job.objects.update(created_at=timezone.now() - timedelta(days=31))
        self.assertEqual((self.ids(self.cb), self.ids(self.ca, JOBS + '?mine=1')), ([], [pk]))
        self.assertEqual((self.cb.get(f'{JOBS}{pk}/').status_code, self.anon.get(f'/api/public/jobs/{pk}/').status_code), (404, 404))
        self.assertFalse(self.ca.get(f'{JOBS}{pk}/').data['open'])

    def test_a_block_hides_it(self):
        pk = self.post().data['id']
        Block.objects.create(blocker=self.bob, blocked=self.amy)
        self.assertEqual((self.ids(self.cb), self.cb.get(f'{JOBS}{pk}/').status_code), ([], 404))

    def test_only_the_poster_or_staff_takes_it_down(self):
        a, b = self.post().data['id'], self.post().data['id']
        self.assertEqual(self.cb.delete(f'{JOBS}{a}/').status_code, 403)
        self.assertEqual(self.ca.delete(f'{JOBS}{a}/').status_code, 204)
        self.assertEqual(ModerationLog.objects.count(), 0)
        self.assertEqual(self.cm.delete(f'{JOBS}{b}/').status_code, 204)
        self.assertEqual((Job.objects.count(), ModerationLog.objects.get().action), (0, 'job_deleted'))

    def test_a_visitor_reads_it_but_not_who_posted_it(self):
        pk = self.post().data['id']
        r = self.anon.get(f'/api/public/jobs/{pk}/')
        self.assertEqual((r.data['pay'], 'amy' in r.content.decode().lower()), ('12,000 a month', False))
        self.assertEqual(self.ids(self.anon, '/api/public/jobs/?city=Dhaka'), [pk])
        self.assertEqual([j['id'] for j in self.anon.get('/api/public/sitemap/').data['jobs']], [pk])
        self.post(city='Other')
        self.assertEqual(self.anon.get('/api/public/sitemap/').data['cities'], ['Dhaka'], 'only cities with something in them')
        self.amy.is_active = False
        self.amy.save()
        self.assertEqual(self.ids(self.anon, '/api/public/jobs/'), [])
