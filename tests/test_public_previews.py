"""Link previews: what a visitor who is not signed in may learn from /api/public/...; and, above all, what they may not."""
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.posts.models import Post

from .base import Base, png


class PublicPreviewTests(Base):
    def setUp(self):
        self.amy, self.bob = self.make_user('amy', bio='Bikes   and\nbooks'), self.make_user('bob')
        self.ca = self.client_for(self.amy)
        self.anon = APIClient()

    def listing(self, user=None, **kw):
        r = self.client_for(user or self.amy).post('/api/marketplace/listings/', {
            'title': 'Road bike', 'price': '120.50', 'category': 'Sports', 'condition': 'good', 'description': 'Great   bike\nlight', 'media': [png()],
            'location': 'Leeds', **kw}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data['id']

    def test_a_public_listing_gives_a_card_without_signing_in(self):
        pid = self.listing()
        r = self.anon.get(f'/api/public/listings/{pid}/')
        self.assertEqual(r.status_code, 200)
        d = r.data
        self.assertEqual((d['type'], d['title'], d['price'], d['currency'], d['status'], d['location']), ('listing', 'Road bike', '120.50', 'USD', 'available', 'Leeds'))
        self.assertEqual(d['description'], 'Great bike light')
        self.assertTrue(d['image'].startswith('/media/'))
        self.assertEqual(d['seller'], {'username': 'amy', 'name': 'Amy', 'avatar': None, 'verified_seller': False})
        self.assertEqual(r['Cache-Control'], 'public, max-age=60')

    def test_only_what_a_card_needs_is_returned(self):
        d = self.anon.get(f'/api/public/listings/{self.listing()}/').data
        self.assertEqual(set(d), {'type', 'id', 'title', 'description', 'price', 'currency', 'status', 'condition', 'category', 'location',
                                  'image', 'seller', 'created_at', 'text', 'city', 'images', 'quantity'})
        self.assertEqual(set(d['seller']), {'username', 'name', 'avatar', 'verified_seller'}, 'no email, id or contact details')
        self.assertEqual(set(self.anon.get('/api/public/users/amy/').data), {'username', 'name', 'avatar', 'verified_seller', 'bio'})

    def test_a_listing_can_be_read_in_full_without_signing_in(self):
        text = 'word ' * 100
        pid = self.listing(description=text, media=[png(), png('b.png')], city='Dhaka')
        d = self.anon.get(f'/api/public/listings/{pid}/').data
        self.assertEqual((d['text'], d['city'], len(d['images']), d['images'][0]), (text.strip(), 'Dhaka', 2, d['image']))

    def test_a_sold_listing_still_has_a_card(self):
        pid = self.listing()
        self.ca.patch(f'/api/marketplace/listings/{pid}/', {'status': 'sold'}, format='json')
        self.assertEqual(self.anon.get(f'/api/public/listings/{pid}/').data['status'], 'sold')

    def test_a_public_post_and_a_reel(self):
        p = self.post(self.amy, 'Hello   world\n\nsecond line', media=[png()])
        d = self.anon.get(f'/api/public/posts/{p["id"]}/').data
        self.assertEqual((d['type'], d['text'], d['has_video'], d['author']['username']), ('post', 'Hello world second line', False, 'amy'))
        self.assertTrue(d['image'].startswith('/media/'))

    def test_long_text_is_cut_for_the_card(self):
        p = self.post(self.amy, 'word ' * 200)
        text = self.anon.get(f'/api/public/posts/{p["id"]}/').data['text']
        self.assertTrue(len(text) <= 200 and text.endswith('…'), text)

    def test_a_profile(self):
        d = self.anon.get('/api/public/users/amy/').data
        self.assertEqual((d['username'], d['name'], d['bio']), ('amy', 'Amy', 'Bikes and books'))

    def test_what_is_not_public_is_a_404_exactly_like_what_does_not_exist(self):
        friends = self.post(self.amy, 'friends only', privacy='friends')
        only_me = self.post(self.amy, 'mine', privacy='only_me')
        hidden = self.post(self.amy, 'bad')
        Post.objects.filter(pk=hidden['id']).update(is_hidden=True)
        gid = self.ca.post('/api/groups/', {'name': 'Open club', 'description': 'd', 'privacy': 'public', 'cover': png()}, format='multipart').data['id']
        group_post = self.ca.post('/api/posts/', {'content': 'in a group', 'group': gid}, format='multipart')
        self.assertEqual(group_post.status_code, 201, group_post.content)
        share = self.client_for(self.bob).post(f'/api/posts/{self.post(self.amy, "orig")["id"]}/share/', {'content': 'look'}, format='json')
        self.assertEqual((share.status_code, share.data['kind']), (201, 'share'))
        hidden_listing = self.listing()
        Post.objects.filter(pk=hidden_listing).update(is_hidden=True)
        for pid in (friends['id'], only_me['id'], hidden['id'], group_post.data['id'], share.data['id'], 999999):
            self.assertEqual(self.anon.get(f'/api/public/posts/{pid}/').status_code, 404, pid)
        self.assertEqual(self.anon.get(f'/api/public/listings/{hidden_listing}/').status_code, 404)
        a, b = self.anon.get(f'/api/public/posts/{friends["id"]}/'), self.anon.get('/api/public/posts/999999/')
        self.assertEqual((a.content, b.content), (b.content, a.content))

    def test_a_listing_is_not_a_post_and_a_post_is_not_a_listing(self):
        lid, pid = self.listing(), self.post(self.amy, 'plain')['id']
        self.assertEqual(self.anon.get(f'/api/public/posts/{lid}/').status_code, 404)
        self.assertEqual(self.anon.get(f'/api/public/listings/{pid}/').status_code, 404)

    def test_deactivated_members_disappear_from_previews(self):
        pid, p = self.listing(), self.post(self.amy, 'hi')
        User.objects.filter(pk=self.amy.pk).update(is_active=False)
        self.assertEqual(self.anon.get('/api/public/users/amy/').status_code, 404)
        self.assertEqual(self.anon.get(f'/api/public/listings/{pid}/').status_code, 404)
        self.assertEqual(self.anon.get(f'/api/public/posts/{p["id"]}/').status_code, 404)

    def test_a_login_token_changes_nothing_for_a_public_endpoint(self):
        friends = self.post(self.amy, 'friends only', privacy='friends')
        self.befriend(self.amy, self.bob)
        self.assertEqual(self.client_for(self.bob).get(f'/api/posts/{friends["id"]}/').status_code, 200)
        self.assertEqual(self.client_for(self.bob).get(f'/api/public/posts/{friends["id"]}/').status_code, 404)

    def test_the_whole_thing_can_be_switched_off(self):
        pid = self.listing()
        with override_settings(PUBLIC_PREVIEWS=False):
            for url in (f'/api/public/listings/{pid}/', '/api/public/users/amy/'):
                self.assertEqual(self.anon.get(url).status_code, 404, url)

    def test_only_reads_are_allowed(self):
        self.assertEqual(self.anon.post('/api/public/users/amy/', {}, format='json').status_code, 405)

    def test_each_card_takes_a_fixed_number_of_queries(self):
        pid, p = self.listing(), self.post(self.amy, 'hello', media=[png(), png()])
        for url, limit in ((f'/api/public/listings/{pid}/', 3), (f'/api/public/posts/{p["id"]}/', 3), ('/api/public/users/amy/', 2)):
            with CaptureQueriesContext(connection) as q:
                self.assertEqual(self.anon.get(url).status_code, 200)
            self.assertLessEqual(len(q), limit, [x['sql'] for x in q.captured_queries])
