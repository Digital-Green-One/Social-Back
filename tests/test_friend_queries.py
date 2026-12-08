"""Friend lists are SQL, not Python lists: results must equal a plain brute-force reading of the friendship rows, and the
number of queries must not grow with the number of friends."""
import itertools
import random

from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.accounts.models import User
from apps.friends import services
from apps.friends.models import Friendship, FriendRequest
from apps.friends.services import block_user, friend_q, mutual_counts, relationship_map, suggestions

from .base import Base


def friends_of(user_id):
    """Brute force: read every row in Python."""
    out = set()
    for a, b in Friendship.objects.values_list('user1_id', 'user2_id'):
        if a == user_id:
            out.add(b)
        elif b == user_id:
            out.add(a)
    return out


class FriendGraphTests(Base):
    def setUp(self):
        rnd = random.Random(7)
        self.users = [self.make_user(f'u{i:02d}') for i in range(14)]
        for a, b in itertools.combinations(self.users, 2):
            if rnd.random() < 0.3:
                services.make_friends(a, b)       # ordered either way round: ids are not sorted by who "added" whom
        self.me = self.users[0]

    def test_friend_q_is_the_other_side_of_a_row_either_way_round(self):
        for u in self.users:
            self.assertEqual(set(User.objects.filter(friend_q('pk', u)).values_list('pk', flat=True)), friends_of(u.pk), u.username)

    def test_relationship_map_marks_exactly_the_friends(self):
        ids = [u.pk for u in self.users]
        got = {k for k, v in relationship_map(self.me, ids).items() if v == 'friends'}
        self.assertEqual(got, friends_of(self.me.pk) & set(ids))

    def test_mutual_counts_match_brute_force(self):
        mine = friends_of(self.me.pk)
        expected = {}
        for u in self.users[1:]:
            n = len(mine & friends_of(u.pk))
            if n:
                expected[u.pk] = n
        self.assertEqual(mutual_counts(self.me, [u.pk for u in self.users[1:]]), expected)
        self.assertEqual(mutual_counts(self.me, []), {})

    def test_suggestions_rank_friends_of_friends_and_skip_everyone_known(self):
        mine = friends_of(self.me.pk)
        pending = self.users[5]
        FriendRequest.objects.get_or_create(sender=self.me, receiver=pending)
        blocked = next(u for u in self.users[1:] if u.pk not in mine and u != pending)
        block_user(self.me, blocked)
        mine = friends_of(self.me.pk)
        result = suggestions(self.me, limit=50)
        ids = [u.pk for u, _ in result]
        self.assertNotIn(self.me.pk, ids)
        self.assertFalse(set(ids) & mine, 'existing friends are never suggested')
        self.assertNotIn(pending.pk, ids)
        self.assertNotIn(blocked.pk, ids)
        self.assertEqual(len(ids), len(set(ids)))
        for user, mutual in result:
            self.assertEqual(mutual, len(mine & friends_of(user.pk)), user.username)
        counts = [m for _, m in result]
        ranked = [m for m in counts if m > 0]
        self.assertEqual(ranked, sorted(ranked, reverse=True), 'friends-of-friends come first, most mutual first')
        self.assertTrue(all(m == 0 for m in counts[len(ranked):]), 'newest strangers fill the rest')

    def test_a_friends_only_post_is_visible_to_a_friend_whichever_side_added_whom(self):
        low, high = sorted(self.users[:2], key=lambda u: u.pk)
        outsider = self.make_user('outsider')
        for author, friend in ((low, high), (high, low)):
            Friendship.objects.filter(user1__in=[low, high], user2__in=[low, high]).delete()
            services.make_friends(author, friend)
            p = self.post(author, f'friends only by {author.username}', 'friends')
            self.assertEqual(self.client_for(friend).get(f'/api/posts/{p["id"]}/').status_code, 200)
            self.assertEqual(self.client_for(outsider).get(f'/api/posts/{p["id"]}/').status_code, 404)


class FriendQueryCostTests(Base):
    def count(self, client, url):
        with CaptureQueriesContext(connection) as ctx:
            self.assertEqual(client.get(url).status_code, 200)
        return len(ctx)

    def test_feed_stories_suggestions_and_friend_lists_do_not_grow_with_the_number_of_friends(self):
        me = self.make_user('me')
        c = self.client_for(me)
        first = self.make_user('first')
        services.make_friends(me, first)
        self.post(first, 'hello')
        urls = ['/api/posts/feed/', '/api/stories/', '/api/friends/suggestions/', '/api/friends/', f'/api/users/{first.username}/']
        before = {u: self.count(c, u) for u in urls}
        for i in range(25):
            other = self.make_user(f'f{i}')
            services.make_friends(me, other)
            self.post(other, f'post {i}')
        after = {u: self.count(c, u) for u in urls}
        self.assertEqual(after, before, 'a query count that grows with friends means a friend list is being loaded again')
