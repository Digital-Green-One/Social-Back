"""Staff accounts live in the admin app only: Hubbly refuses them at sign-in and nobody there can find, open or write to one."""
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.friends.models import Follow
from apps.friends.services import suggestions
from apps.moderation.models import ModerationLog
from apps.posts.models import Post

from .base import Base

PASSWORD = 'pass-12345-xyz'
NEW = {'username': 'helper', 'email': 'helper@example.com', 'first_name': 'Helper', 'password': 'a-strong-pass-9'}


class StaffAccountTests(Base):
    def setUp(self):
        self.amy, self.staff = self.make_user('amy'), self.make_user('mod', is_staff=True)
        self.root = User.objects.create_superuser('root', 'root@example.com', PASSWORD, first_name='Root')
        self.ca = self.client_for(self.amy)

    def login(self, name, password=PASSWORD, **extra):
        return APIClient().post('/api/auth/login/', {'login': name, 'password': password, **extra}, format='json')

    def test_staff_sign_in_only_through_the_admin_app(self):
        for name in ('mod', 'root'):
            r = self.login(name)
            self.assertEqual((r.status_code, 'access' in r.data), (403, False), name)
            self.assertIn('admin app', r.data['detail'])
            self.assertEqual(self.login(name, staff_app=True).status_code, 200, name)
            wrong = self.login(name, 'wrong')
            self.assertEqual((wrong.status_code, wrong.data), (401, self.login('nobody', 'wrong').data), name)      # says nothing about staff
        self.assertEqual(self.login('amy').status_code, 200)

    def test_people_cannot_find_open_or_write_to_staff(self):
        for u in (self.staff, self.root):
            Post.objects.create(author=u, content='from staff')
            name = u.username
            self.assertEqual(self.ca.get(f'/api/search/?q={name}').data['users'], [])
            self.assertEqual(self.ca.get(f'/api/users/?q={name}').data['results'], [])
            for path in (f'users/{name}', f'users/{name}/posts', f'users/{name}/friends', f'users/{name}/followers', f'users/{name}/reviews', f'public/users/{name}'):
                self.assertEqual(self.ca.get(f'/api/{path}/').status_code, 404, path)
            for path, body in (('chat/conversations', {'user_id': u.pk}), ('friends/requests', {'user_id': u.pk}), (f'users/{name}/follow', {}),
                               (f'users/{name}/report', {'reason': 'spam'})):
                self.assertEqual(self.ca.post(f'/api/{path}/', body, format='json').status_code, 404, path)
            self.assertEqual(self.ca.post('/api/chat/groups/', {'name': 'x', 'user_ids': [u.pk]}, format='json').status_code, 400)
        self.assertEqual(suggestions(self.amy), [])
        post = Post.objects.filter(author=self.staff).get()
        self.assertEqual(APIClient().get(f'/api/public/posts/{post.pk}/').status_code, 404)

    def test_someone_followed_before_they_became_staff_can_be_unfollowed(self):
        Follow.objects.create(follower=self.amy, followee=self.staff)
        self.assertEqual(self.ca.delete('/api/users/mod/follow/').status_code, 200)
        self.assertFalse(Follow.objects.exists())

    def test_only_a_superuser_adds_staff(self):
        self.assertEqual(self.ca.post('/api/admin/users/', NEW, format='json').status_code, 403)
        self.assertEqual(self.client_for(self.staff).post('/api/admin/users/', NEW, format='json').status_code, 403)
        root = self.client_for(self.root)
        self.assertEqual(root.post('/api/admin/users/', {**NEW, 'password': '123'}, format='json').status_code, 400)
        self.assertEqual(root.post('/api/admin/users/', {**NEW, 'email': 'amy@example.com'}, format='json').status_code, 400)
        r = root.post('/api/admin/users/', {**NEW, 'is_superuser': True}, format='json')
        self.assertEqual((r.status_code, r.data['is_staff'], r.data['is_superuser']), (201, True, False))
        self.assertNotIn('password', r.data)
        self.assertEqual(self.login('helper', NEW['password'], staff_app=True).status_code, 200)
        self.assertEqual(ModerationLog.objects.get().action, 'staff_created')
        # taking it away works; giving it to an ordinary account does not
        self.assertEqual(root.patch(f'/api/admin/users/{r.data["id"]}/', {'is_staff': False}, format='json').data['is_staff'], False)
        self.assertEqual(root.patch(f'/api/admin/users/{r.data["id"]}/', {'is_staff': True}, format='json').status_code, 400)
