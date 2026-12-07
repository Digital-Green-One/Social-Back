"""Regression tests for defects found by probing: bad query input, half-created chats, and the
reaction-count query shape that keeps feeds O(page) instead of O(all posts)."""
from unittest import mock

from django.db import IntegrityError

from apps.posts.models import Reaction
from apps.posts.selectors import annotate_posts, explore_posts

from .base import Base, png


class PriceFilterTests(Base):
    def setUp(self):
        self.u = self.make_user('buyer')
        self.c = self.client_for(self.u)

    def test_non_finite_or_out_of_range_prices_are_400_not_500(self):
        for bad in ('nan', 'inf', '-inf', '1e400', '-5', '99999999999', 'abc', '1e999999'):
            for key in ('min_price', 'max_price'):
                r = self.c.get('/api/marketplace/listings/', {key: bad})
                self.assertEqual(r.status_code, 400, f'{key}={bad} -> {r.status_code}')

    def test_valid_prices_still_work(self):
        for good in ('0', '10', '10.50', ' 7 '):
            self.assertEqual(self.c.get('/api/marketplace/listings/', {'min_price': good}).status_code, 200)


class ChatCreationAtomicityTests(Base):
    def test_failure_creating_participants_leaves_no_orphan_conversation(self):
        from apps.chat.models import Conversation, Participant
        a, b = self.make_user('amy'), self.make_user('ben')
        with mock.patch.object(Participant.objects, 'bulk_create', side_effect=RuntimeError('boom')):
            c = self.client_for(a)
            c.raise_request_exception = False
            self.assertEqual(c.post('/api/chat/conversations/', {'user_id': b.pk}, format='json').status_code, 500)
        self.assertEqual(Conversation.objects.count(), 0)  # rolled back, not orphaned
        r = self.client_for(a).post('/api/chat/conversations/', {'user_id': b.pk}, format='json')
        self.assertEqual(r.status_code, 201)  # and the pair can still chat afterwards
        self.assertEqual(self.client_for(b).get(f'/api/chat/conversations/{r.data["id"]}/').status_code, 200)

    def test_lost_race_returns_existing_conversation(self):
        from apps.chat.models import Conversation
        a, b = self.make_user('amy'), self.make_user('ben')
        first = self.client_for(a).post('/api/chat/conversations/', {'user_id': b.pk}, format='json')
        real = Conversation.objects.get_or_create
        with mock.patch.object(Conversation.objects, 'get_or_create', side_effect=IntegrityError('dup')):
            r = self.client_for(b).post('/api/chat/conversations/', {'user_id': a.pk}, format='json')
        self.assertEqual((r.status_code, r.data['id']), (200, first.data['id']))
        self.assertTrue(real)


class ReactionCountTests(Base):
    def test_exact_per_type_counts_and_totals(self):
        author = self.make_user('author')
        p = self.post(author)
        users = [self.make_user(f'u{i}') for i in range(6)]
        plan = ['like', 'like', 'like', 'love', 'love', 'haha']
        for u, t in zip(users, plan):
            self.assertEqual(self.client_for(u).post(f'/api/posts/{p["id"]}/react/', {'type': t}, format='json').status_code, 200)
        other = self.post(author, 'second')  # a neighbour post must not leak into the counts
        self.client_for(users[0]).post(f'/api/posts/{other["id"]}/react/', {'type': 'wow'}, format='json')
        got = self.client_for(users[3]).get(f'/api/posts/{p["id"]}/').data
        self.assertEqual(got['reactions'], {'like': 3, 'love': 2, 'haha': 1})
        self.assertEqual((got['reaction_count'], got['my_reaction']), (6, 'love'))
        self.assertEqual(Reaction.objects.filter(post_id=p['id']).count(), 6)

    def test_page_query_has_no_reaction_join_or_group_by(self):
        """Joining + aggregating reactions makes the DB aggregate every visible post before LIMIT applies
        (~250 ms at 30k posts). Counts must stay correlated subqueries. See docs/PERFORMANCE.md."""
        u = self.make_user('viewer')
        sql = str(annotate_posts(explore_posts(u), u).query)
        outer = sql[sql.rindex(') AS "rc_angry"'):]  # everything after the last select-list subquery
        self.assertNotIn('JOIN "posts_reaction"', sql)
        self.assertNotIn('GROUP BY', outer)


class ObservabilityTests(Base):
    def test_health_is_public_and_reports_database(self):
        from rest_framework.test import APIClient
        r = APIClient().get('/api/health/')  # no credentials
        self.assertEqual((r.status_code, r.json()), (200, {'status': 'ok', 'database': 'up'}))

    def test_health_is_503_when_database_is_down(self):
        from django.db.utils import OperationalError
        from rest_framework.test import APIClient
        with mock.patch('apps.core.observability.connection') as conn:
            conn.cursor.side_effect = OperationalError('down')
            r = APIClient().get('/api/health/')
        self.assertEqual((r.status_code, r.json()['status']), (503, 'unavailable'))

    def test_request_id_is_generated_echoed_and_logged(self):
        from rest_framework.test import APIClient
        c = APIClient()
        generated = c.get('/api/health/')['X-Request-ID']
        self.assertRegex(generated, r'^[0-9a-f]{32}$')
        self.assertEqual(c.get('/api/health/', HTTP_X_REQUEST_ID='trace-abc-12345')['X-Request-ID'], 'trace-abc-12345')
        # hostile ids (log injection / oversized) are replaced, never echoed
        for bad in ('x\nFAKE LOG LINE', 'short', 'a' * 200, 'has space in it'):
            self.assertNotEqual(c.get('/api/health/', HTTP_X_REQUEST_ID=bad)['X-Request-ID'], bad)
        me = self.make_user('logger')
        with self.assertLogs('apps.access', level='INFO') as cm:
            self.client_for(me).get('/api/users/me/', HTTP_X_REQUEST_ID='trace-xyz-98765')
        self.assertTrue(any('path=/api/users/me/' in line and 'status=200' in line and f'user={me.pk}' in line
                            for line in cm.output), cm.output)

    def test_health_is_exempt_from_the_https_redirect(self):
        """With HTTPS_ONLY the app redirects http -> https; the Docker probe is plain http inside the container."""
        from django.test import override_settings
        from rest_framework.test import APIClient
        with override_settings(SECURE_SSL_REDIRECT=True, SECURE_REDIRECT_EXEMPT=[r'^api/health/$']):
            self.assertEqual(APIClient().get('/api/health/').status_code, 200)       # probe is not redirected
            self.assertEqual(APIClient().get('/api/users/me/').status_code, 301)     # everything else still is
