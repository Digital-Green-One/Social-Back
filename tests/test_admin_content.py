"""The staff lists for tasks, jobs, reviews, stories and orders, and what staff may do to an account."""
from django.test import override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.fintech.direct import sales
from apps.fintech.models import Order
from apps.marketplace.models import Job, Task
from apps.moderation.models import ModerationLog
from apps.reviews.models import Review
from apps.stories.models import Story

from .base import png
from .test_fintech_direct import ON, DirectCase

LISTS = ['tasks', 'jobs', 'reviews', 'stories', 'orders']


@override_settings(**ON)
class AdminContentTests(DirectCase):
    def setUp(self):
        super().setUp()
        self.staff = self.make_user('mod', is_staff=True)
        self.root = User.objects.create_superuser('root', 'root@example.com', 'root-pass-12345')
        self.cs, self.cr, self.cb = (self.client_for(u) for u in (self.staff, self.root, self.bob))

    def rows(self, path):
        r = self.cs.get(f'/api/admin/{path}')
        self.assertEqual(r.status_code, 200, r.content)
        return r.data['results']

    def logged(self):
        return set(ModerationLog.objects.values_list('action', flat=True))

    def test_only_staff(self):
        story = Story.objects.create(author=self.amy, media=png(), media_type='image')
        for path in LISTS:
            self.assertEqual(APIClient().get(f'/api/admin/{path}/').status_code, 401, path)
            self.assertEqual(self.cb.get(f'/api/admin/{path}/').status_code, 403, path)
        self.assertEqual(self.cb.delete(f'/api/admin/stories/{story.pk}/').status_code, 403)
        self.assertEqual(self.cb.post(f'/api/admin/users/{self.amy.pk}/sign-out/').status_code, 403)
        self.assertEqual(self.cb.delete(f'/api/admin/users/{self.amy.pk}/').status_code, 403)

    def test_tasks_jobs_reviews_and_stories(self):
        t = Task.objects.create(poster=self.amy, title='Carry a sofa', budget=500, city='Dhaka')
        done = Task.objects.create(poster=self.amy, title='Old one', budget=500, city='Dhaka', status=Task.DONE)
        self.assertEqual([x['id'] for x in self.rows('tasks/?status=open&q=sofa')], [t.pk])
        self.assertEqual(self.cs.post(f'/api/admin/tasks/{t.pk}/cancel/', {'note': 'scam'}, format='json').data['status'], 'cancelled')
        self.assertEqual(self.cs.post(f'/api/admin/tasks/{done.pk}/cancel/').status_code, 400)

        job = Job.objects.create(poster=self.amy, title='Shop assistant', details='x', pay='12,000', kind='full_time', city='Dhaka')
        self.assertEqual([x['id'] for x in self.rows('jobs/?q=amy')], [job.pk])
        self.assertEqual(self.cs.delete(f'/api/marketplace/jobs/{job.pk}/').status_code, 204)

        review = Review.objects.create(reviewer=self.bob, seller=self.amy, rating=1, comment='rude words')
        self.assertEqual([x['id'] for x in self.rows('reviews/?rating=1')], [review.pk])
        self.assertEqual(self.rows('reviews/?rating=5'), [])
        self.assertEqual(self.cs.delete(f'/api/admin/reviews/{review.pk}/?note=abuse').status_code, 204)

        story = Story.objects.create(author=self.amy, media=png(), media_type='image', caption='hello')
        self.assertEqual([x['caption'] for x in self.rows('stories/')], ['hello'])
        self.assertEqual(self.cs.delete(f'/api/admin/stories/{story.pk}/').status_code, 204)
        self.assertFalse(Story.objects.exists() or Review.objects.exists() or Job.objects.exists())
        self.assertEqual(self.logged(), {'task_cancelled', 'job_deleted', 'review_deleted', 'story_deleted'})

    def test_orders_are_listed_without_the_delivery_details(self):
        o = self.place()
        Order.objects.filter(pk=o.pk).update(delivery_name='Bob B', delivery_phone='01711111111', delivery_address='House 5', claimed_phone='01722222222')
        Order.objects.create(kind=Order.REQUEST, title='Dinner', buyer=self.bob, seller=self.amy, amount=10, request_key='k')
        r = self.cs.get('/api/admin/orders/?status=awaiting&q=bob')
        self.assertEqual([x['listing_id'] for x in r.data['results']], [self.lid])          # not the request made inside a chat
        for private in (b'Bob B', b'01711111111', b'House 5', b'01722222222'):
            self.assertNotIn(private, r.content)
        self.assertEqual(self.cs.delete(f'/api/admin/orders/{o.pk}/').status_code, 404)

    def test_sign_out_everywhere(self):
        login = APIClient().post('/api/auth/login/', {'login': 'bob', 'password': 'pass-12345-xyz'}, format='json').data
        self.assertEqual(self.cs.post(f'/api/admin/users/{self.bob.pk}/sign-out/').status_code, 204)
        self.assertEqual(APIClient().post('/api/auth/refresh/', {'refresh': login['refresh']}, format='json').status_code, 401)
        self.assertEqual(self.cs.post(f'/api/admin/users/{self.root.pk}/sign-out/').status_code, 400)
        self.assertEqual(self.logged(), {'user_signed_out'})

    def test_only_a_superuser_deletes_an_account_and_the_orders_stay(self):
        o = sales.confirm_by_seller(self.place(), self.amy)
        url = f'/api/admin/users/{self.bob.pk}/'
        self.assertEqual(self.cs.delete(url).status_code, 403)
        self.assertTrue(User.objects.filter(pk=self.bob.pk).exists())
        self.assertEqual(self.cr.delete(f'/api/admin/users/{self.root.pk}/').status_code, 400)         # not themselves
        self.assertEqual(self.cr.delete(url + '?note=asked+by+email').status_code, 204)
        self.assertFalse(User.objects.filter(pk=self.bob.pk).exists())
        o.refresh_from_db()
        self.assertEqual((o.status, o.buyer.full_name), ('paid', 'Deleted user'))
        self.assertEqual(self.logged(), {'user_deleted'})
