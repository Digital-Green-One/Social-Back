from django.test import override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.friends.models import FriendRequest, Friendship
from apps.notifications.models import Notification

from .base import Base, png


class AuthTests(Base):
    def test_register_login_refresh_logout(self):
        c = APIClient()
        r = c.post('/api/auth/register/', {'username': 'Zed_1', 'email': 'Zed@Example.com', 'first_name': 'Zed',
                                           'password': 'a-strong-pass-9'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(User.objects.get(username='Zed_1').email, 'zed@example.com')
        self.assertNotIn('password', r.data['user'])

        r = c.post('/api/auth/login/', {'login': 'ZED@example.com', 'password': 'a-strong-pass-9'}, format='json')
        self.assertEqual(r.status_code, 200)
        refresh = r.data['refresh']
        me = APIClient()
        me.credentials(HTTP_AUTHORIZATION='Bearer ' + r.data['access'])
        self.assertEqual(me.get('/api/users/me/').data['username'], 'Zed_1')

        r2 = c.post('/api/auth/refresh/', {'refresh': refresh}, format='json')
        self.assertEqual(r2.status_code, 200)
        self.assertNotEqual(r2.data['refresh'], refresh)  # rotated
        self.assertEqual(c.post('/api/auth/refresh/', {'refresh': refresh}, format='json').status_code, 401)  # old one blacklisted
        self.assertEqual(c.post('/api/auth/logout/', {'refresh': r2.data['refresh']}, format='json').status_code, 204)
        self.assertEqual(c.post('/api/auth/refresh/', {'refresh': r2.data['refresh']}, format='json').status_code, 401)

    def test_validation(self):
        self.make_user('taken')
        c = APIClient()
        base = {'first_name': 'A', 'password': 'a-strong-pass-9'}
        for bad in ({'username': 'TAKEN', 'email': 'new@x.com'}, {'username': 'new1', 'email': 'TAKEN@example.com'},
                    {'username': 'me', 'email': 'a@x.com'}, {'username': 'a b', 'email': 'b@x.com'}):
            self.assertEqual(c.post('/api/auth/register/', {**base, **bad}, format='json').status_code, 400, bad)
        self.assertEqual(c.post('/api/auth/register/', {**base, 'username': 'okay1', 'email': 'o@x.com',
                                                        'password': '12345678'}, format='json').status_code, 400)

    def test_bad_login_and_auth_required(self):
        self.make_user('amy')
        c = APIClient()
        self.assertEqual(c.post('/api/auth/login/', {'login': 'amy', 'password': 'wrong'}, format='json').status_code, 401)
        self.assertEqual(c.get('/api/posts/feed/').status_code, 401)
        self.assertEqual(c.get('/api/users/me/').status_code, 401)

    def test_profile_update_and_avatar(self):
        u = self.make_user('amy')
        c = self.client_for(u)
        r = c.patch('/api/users/me/', {'bio': 'hi', 'workplace': 'ACME', 'avatar': png()}, format='multipart')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.data['avatar'].startswith('/media/avatars/'))
        r = c.patch('/api/users/me/', {'remove_avatar': 'true'}, format='multipart')
        self.assertIsNone(r.data['avatar'])
        from django.core.files.uploadedfile import SimpleUploadedFile
        bad = SimpleUploadedFile('x.png', b'not really a png', content_type='image/png')
        self.assertEqual(c.patch('/api/users/me/', {'avatar': bad}, format='multipart').status_code, 400)

    def test_change_password(self):
        u = self.make_user('amy')
        c = self.client_for(u)
        self.assertEqual(c.post('/api/auth/password/', {'old_password': 'nope', 'new_password': 'brand-new-pass-77'}, format='json').status_code, 400)
        self.assertEqual(c.post('/api/auth/password/', {'old_password': 'pass-12345-xyz', 'new_password': 'brand-new-pass-77'}, format='json').status_code, 204)
        u.refresh_from_db()
        self.assertTrue(u.check_password('brand-new-pass-77'))


class FriendTests(Base):
    def setUp(self):
        self.a, self.b, self.c = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')

    def test_request_accept_flow(self):
        ca, cb = self.client_for(self.a), self.client_for(self.b)
        r = ca.post('/api/friends/requests/', {'user_id': self.b.pk}, format='json')
        self.assertEqual((r.status_code, r.data['status']), (201, 'request_sent'))
        self.assertEqual(ca.post('/api/friends/requests/', {'user_id': self.b.pk}, format='json').data['request_id'], r.data['request_id'])  # idempotent
        self.assertEqual(FriendRequest.objects.count(), 1)
        self.assertEqual(cb.get(f'/api/users/{self.a.username}/').data['friendship_status'], 'request_received')
        self.assertEqual(ca.get(f'/api/users/{self.b.username}/').data['friendship_status'], 'request_sent')
        # only the receiver can accept
        self.assertEqual(ca.post(f'/api/friends/requests/{r.data["request_id"]}/accept/').status_code, 404)
        self.assertEqual(self.client_for(self.c).post(f'/api/friends/requests/{r.data["request_id"]}/accept/').status_code, 404)
        self.assertEqual(cb.post(f'/api/friends/requests/{r.data["request_id"]}/accept/').status_code, 200)
        self.assertEqual(Friendship.objects.count(), 1)
        self.assertEqual(FriendRequest.objects.count(), 0)
        self.assertEqual(ca.get(f'/api/users/{self.b.username}/').data['friendship_status'], 'friends')
        self.assertTrue(Notification.objects.filter(recipient=self.a, verb='friend_accept').exists())

    def test_reverse_request_becomes_friendship_no_duplicates(self):
        self.client_for(self.a).post('/api/friends/requests/', {'user_id': self.b.pk}, format='json')
        r = self.client_for(self.b).post('/api/friends/requests/', {'user_id': self.a.pk}, format='json')
        self.assertEqual(r.data['status'], 'friends')
        self.assertEqual((Friendship.objects.count(), FriendRequest.objects.count()), (1, 0))

    def test_invalid_requests(self):
        ca = self.client_for(self.a)
        self.assertEqual(ca.post('/api/friends/requests/', {'user_id': self.a.pk}, format='json').status_code, 400)
        self.befriend(self.a, self.b)
        self.assertEqual(ca.post('/api/friends/requests/', {'user_id': self.b.pk}, format='json').status_code, 400)
        self.assertEqual(ca.post('/api/friends/requests/', {'user_id': 99999}, format='json').status_code, 404)

    def test_decline_cancel_unfriend(self):
        ca, cb = self.client_for(self.a), self.client_for(self.b)
        rid = ca.post('/api/friends/requests/', {'user_id': self.b.pk}, format='json').data['request_id']
        self.assertEqual(ca.post(f'/api/friends/requests/{rid}/decline/').status_code, 404)  # sender can't decline
        self.assertEqual(cb.post(f'/api/friends/requests/{rid}/decline/').status_code, 204)
        rid = ca.post('/api/friends/requests/', {'user_id': self.b.pk}, format='json').data['request_id']
        self.assertEqual(cb.delete(f'/api/friends/requests/{rid}/').status_code, 404)  # receiver can't cancel
        self.assertEqual(ca.delete(f'/api/friends/requests/{rid}/').status_code, 204)
        self.befriend(self.a, self.b)
        self.assertEqual(ca.delete(f'/api/friends/{self.b.pk}/').status_code, 204)
        self.assertEqual(ca.delete(f'/api/friends/{self.b.pk}/').status_code, 404)
        self.assertEqual(Friendship.objects.count(), 0)

    def test_lists_mutuals_and_suggestions(self):
        self.befriend(self.a, self.b)
        self.befriend(self.b, self.c)
        ca = self.client_for(self.a)
        sug = ca.get('/api/friends/suggestions/').data['results']
        self.assertEqual([(s['username'], s['mutual_friends_count']) for s in sug][:1], [('cat', 1)])
        self.assertEqual(ca.get(f'/api/users/{self.c.username}/').data['mutual_friends_count'], 1)
        self.assertEqual([u['username'] for u in ca.get('/api/friends/').data['results']], ['bob'])
        # incoming requests list shows mutual count
        self.client_for(self.c).post('/api/friends/requests/', {'user_id': self.a.pk}, format='json')
        reqs = ca.get('/api/friends/requests/').data['results']
        self.assertEqual((reqs[0]['user']['username'], reqs[0]['mutual_friends_count']), ('cat', 1))
        self.assertEqual(self.client_for(self.c).get('/api/friends/requests/?direction=sent').data['count'], 1)
        # suggestions no longer include someone with a pending request
        self.assertNotIn('cat', [s['username'] for s in ca.get('/api/friends/suggestions/').data['results']])

    def test_user_search_has_status(self):
        self.befriend(self.a, self.b)
        res = self.client_for(self.a).get('/api/users/?q=bo').data['results']
        self.assertEqual((res[0]['username'], res[0]['friendship_status']), ('bob', 'friends'))
