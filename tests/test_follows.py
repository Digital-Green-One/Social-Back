"""One-way follow, and the seller identity on a profile. Following gives a person's public posts in your feed and nothing else:
no extra access, no consent needed, and blocks end it."""
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.friends.models import Follow
from apps.friends.services import block_user
from apps.notifications.models import Notification
from apps.posts.models import Post

from .base import Base, png
from .test_reels import mp4_of


class FollowTestCase(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')

    def follow(self, who, target):
        return self.client_for(who).post(f'/api/users/{target.username}/follow/')

    def feed_ids(self, user):
        r = self.client_for(user).get('/api/posts/feed/?page_size=50')
        self.assertEqual(r.status_code, 200, r.content)
        return [p['id'] for p in r.data['results']]


class FollowTests(FollowTestCase):
    def test_follow_and_unfollow_are_idempotent_and_report_the_count(self):
        r = self.follow(self.amy, self.bob)
        self.assertEqual((r.status_code, r.data), (200, {'following': True, 'followers_count': 1}))
        self.assertEqual(self.follow(self.amy, self.bob).data['followers_count'], 1)      # again: still one
        self.assertEqual(Follow.objects.count(), 1)
        self.assertEqual(self.follow(self.cat, self.bob).data['followers_count'], 2)
        r = self.client_for(self.amy).delete(f'/api/users/{self.bob.username}/follow/')
        self.assertEqual((r.status_code, r.data), (200, {'following': False, 'followers_count': 1}))
        self.assertEqual(self.client_for(self.amy).delete(f'/api/users/{self.bob.username}/follow/').data['following'], False)

    def test_you_cannot_follow_yourself_or_a_missing_person(self):
        self.assertEqual(self.follow(self.amy, self.amy).status_code, 400)
        self.assertEqual(self.client_for(self.amy).post('/api/users/nobody/follow/').status_code, 404)

    def test_an_inactive_account_cannot_be_followed(self):
        self.bob.is_active = False
        self.bob.save()
        self.assertEqual(self.follow(self.amy, self.bob).status_code, 404)

    def test_blocks_forbid_following_and_end_it_both_ways(self):
        self.follow(self.amy, self.bob)
        self.follow(self.bob, self.amy)
        block_user(self.amy, self.bob)
        self.assertEqual(Follow.objects.count(), 0, 'a block ends following in both directions')
        self.assertEqual(self.follow(self.amy, self.bob).status_code, 400)      # I blocked them
        self.assertEqual(self.follow(self.bob, self.amy).status_code, 404)      # they blocked me: they do not exist for me

    def test_following_notifies_once_until_it_is_read(self):
        self.follow(self.amy, self.bob)
        self.client_for(self.amy).delete(f'/api/users/{self.bob.username}/follow/')
        self.follow(self.amy, self.bob)
        notes = Notification.objects.filter(recipient=self.bob, verb='follow')
        self.assertEqual(notes.count(), 1)
        self.assertEqual(notes[0].message, 'Amy started following you')

    def test_deleting_an_account_removes_its_follows(self):
        self.follow(self.amy, self.bob)
        self.follow(self.bob, self.amy)
        self.assertEqual(self.client_for(self.amy).delete('/api/users/me/', {'password': 'pass-12345-xyz'}, format='json').status_code, 204)
        self.assertEqual(Follow.objects.count(), 0)


class FollowProfileAndListsTests(FollowTestCase):
    def test_profile_shows_counts_and_whether_you_follow(self):
        self.follow(self.amy, self.bob)
        self.follow(self.cat, self.bob)
        self.follow(self.bob, self.cat)
        d = self.client_for(self.amy).get(f'/api/users/{self.bob.username}/').data
        self.assertEqual((d['followers_count'], d['following_count'], d['is_following']), (2, 1, True))
        d = self.client_for(self.cat).get(f'/api/users/{self.amy.username}/').data
        self.assertEqual((d['followers_count'], d['following_count'], d['is_following']), (0, 1, False))
        me = self.client_for(self.bob).get(f'/api/users/{self.bob.username}/').data
        self.assertEqual((me['friendship_status'], me['is_following']), ('self', False))

    def test_followers_and_following_lists(self):
        self.follow(self.amy, self.bob)
        self.follow(self.cat, self.bob)
        self.follow(self.bob, self.cat)
        c = self.client_for(self.amy)
        self.assertEqual([u['username'] for u in c.get(f'/api/users/{self.bob.username}/followers/').data['results']], ['amy', 'cat'])
        self.assertEqual([u['username'] for u in c.get(f'/api/users/{self.bob.username}/following/').data['results']], ['cat'])

    def test_lists_hide_people_you_have_a_block_with_and_404_for_someone_who_blocked_you(self):
        self.follow(self.amy, self.bob)
        self.follow(self.cat, self.bob)
        block_user(self.amy, self.cat)
        names = [u['username'] for u in self.client_for(self.amy).get(f'/api/users/{self.bob.username}/followers/').data['results']]
        self.assertEqual(names, ['amy'])
        block_user(self.bob, self.cat)
        self.assertEqual(self.client_for(self.cat).get(f'/api/users/{self.bob.username}/followers/').status_code, 404)

    def test_account_export_lists_who_you_follow(self):
        self.follow(self.amy, self.bob)
        self.assertEqual(self.client_for(self.amy).get('/api/users/me/export/').data['following'], ['bob'])


class FollowFeedTests(FollowTestCase):
    def test_a_followed_persons_public_posts_reach_your_feed(self):
        theirs = self.post(self.bob, 'from bob')
        self.assertNotIn(theirs['id'], self.feed_ids(self.amy))
        self.follow(self.amy, self.bob)
        self.assertIn(theirs['id'], self.feed_ids(self.amy))
        self.assertNotIn(theirs['id'], self.feed_ids(self.cat), 'only the follower gets them')

    def test_following_gives_no_extra_access(self):
        friends_only = self.post(self.bob, 'for friends', 'friends')
        only_me = self.post(self.bob, 'private', 'only_me')
        self.follow(self.amy, self.bob)
        self.assertEqual({friends_only['id'], only_me['id']} & set(self.feed_ids(self.amy)), set())
        self.assertEqual(self.client_for(self.amy).get(f'/api/posts/{friends_only["id"]}/').status_code, 404)

    def test_unfollowing_removes_them_again(self):
        theirs = self.post(self.bob, 'from bob')
        self.follow(self.amy, self.bob)
        self.client_for(self.amy).delete(f'/api/users/{self.bob.username}/follow/')
        self.assertNotIn(theirs['id'], self.feed_ids(self.amy))

    def test_hidden_posts_and_listings_stay_out(self):
        hidden = self.post(self.bob, 'moderated')
        Post.objects.filter(pk=hidden['id']).update(is_hidden=True)
        listing = self.client_for(self.bob).post('/api/marketplace/listings/', {'title': 'Lamp', 'description': 'nice', 'price': '5',
                                                                                'category': 'Sports', 'condition': 'good', 'media': [png()]},
                                                 format='multipart')
        self.follow(self.amy, self.bob)
        ids = self.feed_ids(self.amy)
        self.assertNotIn(hidden['id'], ids)
        self.assertNotIn(listing.data.get('id'), ids, 'listings live in the marketplace, not the feed')

    def test_the_feed_runs_the_same_number_of_queries_however_many_people_you_follow(self):
        c = self.client_for(self.amy)

        def queries():
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(c.get('/api/posts/feed/').status_code, 200)
            return len(ctx)
        self.follow(self.amy, self.bob)
        self.post(self.bob, 'one')
        few = queries()
        for i in range(12):
            other = self.make_user(f'u{i}')
            self.post(other, f'post {i}')
            self.follow(self.amy, other)
        self.assertEqual(queries(), few, 'the follow list must be a subquery, not a Python list that grows')

    def test_reels_can_be_limited_to_people_you_follow(self):
        def reel(user):
            return self.client_for(user).post('/api/posts/', {'kind': 'reel', 'media': [mp4_of(5)]}, format='multipart').data['id']
        mine, theirs, other = reel(self.bob), reel(self.cat), reel(self.cat)
        self.follow(self.amy, self.bob)
        c = self.client_for(self.amy)
        self.assertEqual([p['id'] for p in c.get('/api/posts/reels/').data['results']], [other, theirs, mine])
        self.assertEqual([p['id'] for p in c.get('/api/posts/reels/?following=1').data['results']], [mine])


class SellerIdentityTests(FollowTestCase):
    def listing(self, user, title='Lamp'):
        r = self.client_for(user).post('/api/marketplace/listings/', {'title': title, 'description': 'nice', 'price': '5', 'category': 'Sports',
                                                                      'condition': 'good', 'media': [png()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def seller(self, viewer, target):
        d = dict(self.client_for(viewer).get(f'/api/users/{target.username}/').data['seller'])
        d.pop('verified_sales', None)          # the payments trust signal has its own tests (test_fintech_social)
        return d

    def test_a_profile_counts_what_is_for_sale_and_what_has_sold(self):
        self.assertEqual(self.seller(self.amy, self.bob), {'listings_available': 0, 'listings_sold': 0})
        a, b = self.listing(self.bob, 'Lamp'), self.listing(self.bob, 'Chair')
        self.listing(self.bob, 'Desk')
        self.client_for(self.bob).patch(f'/api/marketplace/listings/{a["id"]}/', {'status': 'sold'}, format='json')
        self.assertEqual(self.seller(self.amy, self.bob), {'listings_available': 2, 'listings_sold': 1})
        self.assertEqual(self.seller(self.bob, self.bob), {'listings_available': 2, 'listings_sold': 1})

    def test_hidden_listings_are_not_counted_and_blocks_hide_them(self):
        a = self.listing(self.bob, 'Lamp')
        self.listing(self.bob, 'Chair')
        Post.objects.filter(pk=a['id']).update(is_hidden=True)
        self.assertEqual(self.seller(self.amy, self.bob)['listings_available'], 1)
        block_user(self.amy, self.bob)
        self.assertEqual(self.seller(self.amy, self.bob), {'listings_available': 0, 'listings_sold': 0})

    def test_the_shop_tab_lists_a_persons_available_listings(self):
        self.listing(self.bob, 'Lamp')
        self.listing(self.cat, 'Not bob')
        r = self.client_for(self.amy).get(f'/api/marketplace/listings/?user={self.bob.username}')
        self.assertEqual([p['listing']['title'] for p in r.data['results']], ['Lamp'])
