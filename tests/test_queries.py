from django.db import connection
from django.test.utils import CaptureQueriesContext

from .base import Base, png


class QueryCountTests(Base):
    """List endpoints must run a constant number of queries regardless of page size (no N+1)."""

    def count(self, client, url):
        with CaptureQueriesContext(connection) as ctx:
            r = client.get(url)
        self.assertEqual(r.status_code, 200)
        return len(ctx), r

    def test_feed_and_comments_constant_queries(self):
        a, b = self.make_user('amy'), self.make_user('bob')
        self.befriend(a, b)
        ca, cb = self.client_for(a), self.client_for(b)

        def add_posts(n):
            for i in range(n):
                p = cb.post('/api/posts/', {'content': f'p{i}', 'media': [png(), png()]}, format='multipart').data
                ca.post(f'/api/posts/{p["id"]}/react/', {'type': 'like'}, format='json')
                c = ca.post(f'/api/posts/{p["id"]}/comments/', {'content': 'c'}, format='json').data
                cb.post(f'/api/posts/{p["id"]}/comments/', {'content': 'r', 'parent': c['id']}, format='json')

        add_posts(2)
        small, _ = self.count(ca, '/api/posts/feed/')
        add_posts(8)
        big, r = self.count(ca, '/api/posts/feed/')
        self.assertEqual(len(r.data['results']), 10)
        self.assertLessEqual(big, small + 1, f'feed queries grew with page size: {small} -> {big}')

        pid = r.data['results'][0]['id']
        for i in range(12):
            ca.post(f'/api/posts/{pid}/comments/', {'content': f'x{i}'}, format='json')
        few, _ = self.count(ca, f'/api/posts/{r.data["results"][1]["id"]}/comments/')
        many, _ = self.count(ca, f'/api/posts/{pid}/comments/')
        self.assertLessEqual(many, few + 1)

    def test_conversation_list_constant_queries(self):
        a = self.make_user('amy')
        ca = self.client_for(a)
        for i in range(2):
            u = self.make_user(f'a{i}')
            cid = ca.post('/api/chat/conversations/', {'user_id': u.pk}, format='json').data['id']
            ca.post(f'/api/chat/conversations/{cid}/messages/', {'content': 'hi'}, format='json')
        small, _ = self.count(ca, '/api/chat/conversations/')
        for i in range(6):
            u = self.make_user(f'b{i}')
            cid = ca.post('/api/chat/conversations/', {'user_id': u.pk}, format='json').data['id']
            ca.post(f'/api/chat/conversations/{cid}/messages/', {'content': 'hi'}, format='json')
        big, _ = self.count(ca, '/api/chat/conversations/')
        self.assertLessEqual(big, small + 1)
