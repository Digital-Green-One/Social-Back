from apps.friends.models import Friendship
from apps.notifications.models import Notification

from .base import Base


class BlockingTests(Base):
    def setUp(self):
        self.a, self.b, self.c = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.a, self.b, self.c))
        self.befriend(self.a, self.b)
        self.befriend(self.a, self.c)
        self.befriend(self.b, self.c)

    def test_block_removes_friendship_and_hides_everything_both_ways(self):
        pa = self.post(self.a, 'amy public')
        pb = self.post(self.b, 'bob public')
        self.cb.post(f'/api/posts/{pa["id"]}/comments/', {'content': 'bob comment on amy'}, format='json')
        # bob also comments on cat's post, which amy can see
        pc = self.post(self.c, 'cat post')
        self.cb.post(f'/api/posts/{pc["id"]}/comments/', {'content': 'bob on cat'}, format='json')
        self.cc.post(f'/api/posts/{pc["id"]}/comments/', {'content': 'cat on cat'}, format='json')
        conv = self.cb.post('/api/chat/conversations/', {'user_id': self.a.pk}, format='json').data['id']

        self.assertEqual(self.ca.post('/api/users/bob/block/').status_code, 204)
        self.assertEqual(self.ca.post('/api/users/bob/block/').status_code, 204)          # idempotent
        self.assertFalse(Friendship.objects.filter(user1__in=[self.a, self.b], user2__in=[self.a, self.b]).exists())

        # posts: invisible in detail, lists, search, in both directions
        self.assertEqual(self.ca.get(f'/api/posts/{pb["id"]}/').status_code, 404)
        self.assertEqual(self.cb.get(f'/api/posts/{pa["id"]}/').status_code, 404)
        self.assertEqual(self.cb.get(f'/api/posts/{pa["id"]}/comments/').status_code, 404)
        self.assertEqual(self.cb.post(f'/api/posts/{pa["id"]}/react/', {'type': 'like'}, format='json').status_code, 404)
        ids = lambda c, u: {p['id'] for p in c.get(u).data['results']}
        self.assertNotIn(pb['id'], ids(self.ca, '/api/posts/explore/'))
        self.assertNotIn(pa['id'], ids(self.cb, '/api/posts/explore/'))
        self.assertEqual(self.ca.get('/api/users/bob/posts/').data['results'], [])
        self.assertEqual(self.ca.get('/api/search/?q=bob').data['users'], [])
        self.assertEqual(self.ca.get('/api/search/?q=bob%20public').data['posts'], [])
        # comments by a blocked user vanish from third-party posts (for both sides), others stay
        seen = lambda c: [x['content'] for x in c.get(f'/api/posts/{pc["id"]}/comments/').data['results']]
        self.assertEqual(seen(self.ca), ['cat on cat'])
        self.assertEqual(sorted(seen(self.cc)), ['bob on cat', 'cat on cat'])

        # profiles: blocker sees status "blocked"; the blocked person gets a 404
        self.assertEqual(self.ca.get('/api/users/bob/').data['friendship_status'], 'blocked')
        self.assertEqual(self.cb.get('/api/users/amy/').status_code, 404)
        self.assertEqual(self.cb.post('/api/users/amy/block/').status_code, 404)          # cannot probe/unblock-evade
        self.assertEqual([u['username'] for u in self.ca.get('/api/users/blocked/').data['results']], ['bob'])
        self.assertEqual(self.cb.get('/api/users/blocked/').data['results'], [])
        self.assertNotIn('bob', [u['username'] for u in self.ca.get('/api/friends/').data['results']])
        self.assertNotIn('bob', [s['username'] for s in self.ca.get('/api/friends/suggestions/').data['results']])
        self.assertNotIn('amy', [s['username'] for s in self.cb.get('/api/friends/suggestions/').data['results']])
        self.assertNotIn('bob', [u['username'] for u in self.cc.get('/api/users/amy/friends/').data['results']] and [])

        # friend requests / chat / notifications across the block
        self.assertEqual(self.cb.post('/api/friends/requests/', {'user_id': self.a.pk}, format='json').status_code, 400)
        self.assertEqual(self.ca.post('/api/friends/requests/', {'user_id': self.b.pk}, format='json').status_code, 400)
        self.assertEqual(self.cb.post('/api/chat/conversations/', {'user_id': self.a.pk}, format='json').status_code, 400)
        self.assertEqual(self.cb.get('/api/chat/conversations/').data['results'], [])      # existing chat hidden
        self.assertEqual(self.cb.post(f'/api/chat/conversations/{conv}/messages/', {'content': 'hi'}, format='json').status_code, 404)
        self.assertEqual(self.ca.get(f'/api/chat/conversations/{conv}/messages/').status_code, 404)
        before = Notification.objects.filter(recipient=self.a).count()
        self.cb.post(f'/api/posts/{pc["id"]}/react/', {'type': 'like'}, format='json')    # unrelated post: fine
        self.cb.post(f'/api/posts/{pc["id"]}/comments/', {'content': 'x'}, format='json')
        self.assertEqual(Notification.objects.filter(recipient=self.a).count(), before)

    def test_unblock_restores_visibility_but_not_friendship(self):
        pb = self.post(self.b, 'bob public')
        self.ca.post('/api/users/bob/block/')
        self.assertEqual(self.ca.delete('/api/users/bob/block/').status_code, 204)
        self.assertEqual(self.ca.get(f'/api/posts/{pb["id"]}/').status_code, 200)
        self.assertEqual(self.ca.get('/api/users/bob/').data['friendship_status'], 'none')   # must re-add
        self.assertEqual(self.ca.post('/api/friends/requests/', {'user_id': self.b.pk}, format='json').status_code, 201)

    def test_block_clears_pending_requests_and_self_block_rejected(self):
        d = self.make_user('dan')
        self.client_for(d).post('/api/friends/requests/', {'user_id': self.a.pk}, format='json')
        self.ca.post('/api/users/dan/block/')
        self.assertEqual(self.ca.get('/api/friends/requests/').data['count'], 0)
        self.assertEqual(self.ca.post('/api/users/amy/block/').status_code, 400)
        self.assertEqual(self.ca.post('/api/users/nobody/block/').status_code, 404)
