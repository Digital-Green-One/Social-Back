"""A post inside a share obeys the same visibility rules as everywhere else: moderator-hidden and blocked originals are not shown."""
from apps.friends.services import block_user
from apps.posts.models import Post

from .base import Base


class SharedOriginalVisibilityTests(Base):
    def setUp(self):
        self.a, self.b, self.c = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.orig = self.post(self.a, 'the original', 'public')
        self.share = self.client_for(self.b).post(f'/api/posts/{self.orig["id"]}/share/', {'content': 'look'}, format='json').data

    def share_as(self, user):
        return self.client_for(user).get(f'/api/posts/{self.share["id"]}/').data

    def test_embedded_original_is_shown_normally(self):
        got = self.share_as(self.c)
        self.assertEqual(got['shared_post']['content'], 'the original')
        self.assertFalse(got['share_unavailable'])

    def test_moderator_hidden_original_disappears_from_shares(self):
        Post.objects.filter(pk=self.orig['id']).update(is_hidden=True)
        got = self.share_as(self.c)
        self.assertEqual((got['share_unavailable'], got['shared_post']), (True, None))
        # hide-don't-delete: the original's own author still sees it, as everywhere else
        self.assertEqual(self.share_as(self.a)['shared_post']['content'], 'the original')

    def test_blocked_author_is_not_embedded_in_someone_elses_share(self):
        block_user(self.c, self.a)
        got = self.share_as(self.c)
        self.assertEqual((got['share_unavailable'], got['shared_post']), (True, None))
        self.assertEqual(self.share_as(self.b)['shared_post']['content'], 'the original')   # b has no block

    def test_block_in_either_direction_hides_it(self):
        block_user(self.a, self.c)
        self.assertIsNone(self.share_as(self.c)['shared_post'])

    def test_feed_list_applies_the_same_rule(self):
        self.befriend(self.c, self.b)
        block_user(self.c, self.a)
        rows = self.client_for(self.c).get('/api/posts/feed/').data['results']
        shares = [r for r in rows if r['kind'] == 'share']
        self.assertEqual([(r['share_unavailable'], r['shared_post']) for r in shares], [(True, None)])
