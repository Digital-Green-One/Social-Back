"""Reels: short public videos. A reel is an ordinary post of kind 'reel', so only what is specific to it is tested here;
visibility, reactions and moderation are checked as "still the ordinary rules apply"."""
import struct

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from apps.friends.services import block_user
from apps.posts.models import Post, PostMedia

from . import video_samples as real
from .base import Base, mp4, png


def box(kind, body):
    return struct.pack('>I4s', 8 + len(body), kind) + body


def mp4_of(seconds, name='reel.mp4'):
    """A tiny container that says it is `seconds` long (the length check reads the header, not the frames)."""
    mvhd = box(b'mvhd', b'\x00\x00\x00\x00' + b'\x00' * 8 + struct.pack('>II', 1000, int(seconds * 1000)) + b'\x00' * 80)
    data = box(b'ftyp', b'isom\x00\x00\x02\x00isomiso2') + box(b'moov', mvhd)
    return SimpleUploadedFile(name, data, content_type='video/mp4')


def real_reel(name='real.mp4'):
    return SimpleUploadedFile(name, real.MP4_MOOV_LAST, content_type='video/mp4')


class ReelTestCase(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')

    def make_reel(self, user, seconds=10, caption='', **extra):
        r = self.client_for(user).post('/api/posts/', {'kind': 'reel', 'content': caption, 'media': [mp4_of(seconds)], **extra},
                                       format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def reel_ids(self, user, url='/api/posts/reels/'):
        r = self.client_for(user).get(url)
        self.assertEqual(r.status_code, 200, r.content)
        return [p['id'] for p in r.data['results']]


class CreateReelTests(ReelTestCase):
    def test_a_reel_is_a_public_post_with_one_video_and_its_length(self):
        r = self.client_for(self.amy).post('/api/posts/', {'kind': 'reel', 'content': 'my first', 'media': [real_reel()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data['kind'], r.data['privacy'], r.data['content']), ('reel', 'public', 'my first'))
        self.assertEqual(len(r.data['media']), 1)
        self.assertEqual(r.data['media'][0]['type'], 'video')
        self.assertAlmostEqual(r.data['media'][0]['duration'], 2.0, places=2)

    def test_the_caption_is_optional(self):
        self.assertEqual(self.make_reel(self.amy)['content'], '')

    def test_the_limit_is_inclusive_and_configurable(self):
        self.make_reel(self.amy, seconds=60)
        r = self.client_for(self.amy).post('/api/posts/', {'kind': 'reel', 'media': [mp4_of(61)]}, format='multipart')
        self.assertEqual(r.status_code, 400)
        self.assertIn('at most 60 seconds', r.data['media'][0])
        with override_settings(REEL_MAX_SECONDS=5):
            self.assertEqual(self.client_for(self.amy).post('/api/posts/', {'kind': 'reel', 'media': [mp4_of(6)]}, format='multipart').status_code, 400)
            self.assertEqual(self.client_for(self.amy).post('/api/posts/', {'kind': 'reel', 'media': [mp4_of(5)]}, format='multipart').status_code, 201)

    def test_a_video_whose_length_cannot_be_read_is_refused(self):
        for f in (mp4(), SimpleUploadedFile('rec.webm', real.WEBM_NO_DURATION, content_type='video/webm'), mp4_of(0)):
            r = self.client_for(self.amy).post('/api/posts/', {'kind': 'reel', 'media': [f]}, format='multipart')
            self.assertEqual(r.status_code, 400, f.name)
            self.assertIn('length', r.data['media'][0])

    def test_a_real_webm_with_a_duration_is_accepted(self):
        f = SimpleUploadedFile('clip.webm', real.WEBM, content_type='video/webm')
        self.assertEqual(self.client_for(self.amy).post('/api/posts/', {'kind': 'reel', 'media': [f]}, format='multipart').status_code, 201)

    def test_exactly_one_video(self):
        c = self.client_for(self.amy)
        for media in ([], [png()], [mp4_of(5), mp4_of(5, 'b.mp4')], [mp4_of(5), png()]):
            r = c.post('/api/posts/', {'kind': 'reel', 'content': 'caption only' if not media else '', 'media': media}, format='multipart')
            self.assertEqual(r.status_code, 400, media)

    def test_not_in_a_group_and_not_private(self):
        group = self.client_for(self.amy).post('/api/groups/', {'name': 'Cooks', 'privacy': 'public'}, format='json').data
        c = self.client_for(self.amy)
        self.assertEqual(c.post('/api/posts/', {'kind': 'reel', 'group': group['id'], 'media': [mp4_of(5)]}, format='multipart').status_code, 400)
        for privacy in ('friends', 'only_me'):
            r = c.post('/api/posts/', {'kind': 'reel', 'privacy': privacy, 'media': [mp4_of(5)]}, format='multipart')
            self.assertEqual(r.status_code, 400, privacy)
        self.assertEqual(Post.objects.count(), 0, 'a refused reel must leave nothing behind')

    def test_listings_and_shares_cannot_be_made_through_this_endpoint(self):
        for kind in ('listing', 'share'):
            r = self.client_for(self.amy).post('/api/posts/', {'kind': kind, 'content': 'x'}, format='multipart')
            self.assertEqual(r.status_code, 400, kind)

    def test_ordinary_video_posts_work_as_before_and_record_their_length(self):
        r = self.client_for(self.amy).post('/api/posts/', {'content': 'clip', 'media': [mp4_of(30)]}, format='multipart')
        self.assertEqual((r.status_code, r.data['kind']), (201, 'post'))
        self.assertAlmostEqual(r.data['media'][0]['duration'], 30.0)
        r = self.client_for(self.amy).post('/api/posts/', {'content': 'long clip', 'media': [mp4_of(600)]}, format='multipart')
        self.assertEqual(r.status_code, 201, 'only reels have a length limit')
        photo = self.client_for(self.amy).post('/api/posts/', {'content': 'pic', 'media': [png()]}, format='multipart')
        self.assertIsNone(photo.data['media'][0]['duration'])
        self.assertEqual(PostMedia.objects.get(post_id=photo.data['id']).duration, None)


class ReelsFeedTests(ReelTestCase):
    def test_only_reels_are_listed_newest_first(self):
        first, second = self.make_reel(self.amy), self.make_reel(self.bob)
        self.post(self.amy, 'a text post')
        self.client_for(self.amy).post('/api/posts/', {'content': 'a clip', 'media': [mp4_of(5)]}, format='multipart')
        self.assertEqual(self.reel_ids(self.cat), [second['id'], first['id']])

    def test_pagination_follows_the_cursor(self):
        made = [self.make_reel(self.amy)['id'] for _ in range(5)]
        page = self.client_for(self.cat).get('/api/posts/reels/?page_size=2').data
        self.assertEqual([p['id'] for p in page['results']], made[::-1][:2])
        nxt = self.client_for(self.cat).get(page['next']).data
        self.assertEqual([p['id'] for p in nxt['results']], made[::-1][2:4])

    def test_a_hidden_reel_is_only_seen_by_its_author(self):
        reel = self.make_reel(self.amy)
        Post.objects.filter(pk=reel['id']).update(is_hidden=True)
        self.assertEqual(self.reel_ids(self.bob), [])
        self.assertEqual(self.reel_ids(self.amy), [reel['id']])

    def test_blocked_people_do_not_appear_either_way(self):
        reel = self.make_reel(self.amy)
        block_user(self.bob, self.amy)
        self.assertEqual(self.reel_ids(self.bob), [])
        self.assertEqual(self.reel_ids(self.amy), [reel['id']])
        self.assertEqual(self.reel_ids(self.cat), [reel['id']])

    def test_a_reel_made_friends_only_later_leaves_the_reels_feed(self):
        reel = self.make_reel(self.amy)
        self.client_for(self.amy).patch(f'/api/posts/{reel["id"]}/', {'privacy': 'friends'}, format='json')
        self.assertEqual(self.reel_ids(self.cat), [])

    def test_the_list_runs_a_constant_number_of_queries(self):
        for _ in range(2):
            self.make_reel(self.amy)
        c = self.client_for(self.cat)

        def queries():
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(c.get('/api/posts/reels/').status_code, 200)
            return len(ctx)
        small = queries()
        for _ in range(8):
            self.make_reel(self.bob)
        self.assertLessEqual(queries(), small + 1)

    def test_it_needs_a_login(self):
        from rest_framework.test import APIClient
        self.assertEqual(APIClient().get('/api/posts/reels/').status_code, 401)


class ReelsAreOrdinaryPostsTests(ReelTestCase):
    def test_react_comment_share_save_and_report_work(self):
        reel = self.make_reel(self.amy, caption='watch')
        c = self.client_for(self.bob)
        self.assertEqual(c.post(f'/api/posts/{reel["id"]}/react/', {'type': 'love'}, format='json').status_code, 200)
        self.assertEqual(c.post(f'/api/posts/{reel["id"]}/comments/', {'content': 'nice'}, format='json').status_code, 201)
        self.assertTrue(c.post(f'/api/posts/{reel["id"]}/save/').data['saved'])
        self.assertEqual(c.post(f'/api/posts/{reel["id"]}/report/', {'reason': 'spam'}, format='json').status_code, 201)
        share = c.post(f'/api/posts/{reel["id"]}/share/', {'content': 'look'}, format='json')
        self.assertEqual(share.status_code, 201, share.content)
        self.assertEqual(share.data['shared_post']['media'][0]['type'], 'video')
        got = self.client_for(self.cat).get(f'/api/posts/{reel["id"]}/').data
        self.assertEqual((got['reaction_count'], got['comment_count'], got['share_count']), (1, 1, 1))

    def test_it_also_appears_in_explore_and_the_friends_feed(self):
        reel = self.make_reel(self.amy)
        self.befriend(self.amy, self.bob)
        self.assertIn(reel['id'], self.reel_ids(self.cat, '/api/posts/explore/'))
        self.assertIn(reel['id'], self.reel_ids(self.bob, '/api/posts/feed/'))

    def test_staff_can_filter_the_admin_post_list_by_reels(self):
        reel = self.make_reel(self.amy)
        self.post(self.amy, 'plain')
        staff = self.make_user('mod', is_staff=True)
        r = self.client_for(staff).get('/api/admin/posts/?kind=reel')
        self.assertEqual([p['id'] for p in r.data['results']], [reel['id']])
        self.assertEqual(r.data['results'][0]['kind'], 'reel')
