from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.posts.models import Post, Report

from .base import Base, png


class AdminTests(Base):
    def setUp(self):
        self.root = User.objects.create_superuser('root', 'root@example.com', 'admin-pass-123')
        self.c = Client()
        self.c.force_login(self.root)
        self.a, self.b = self.make_user('amy'), self.make_user('bob')

    def test_changelists_and_detail_pages_render(self):
        p = self.client_for(self.a).post('/api/posts/', {'content': 'reportable', 'media': [png()]}, format='multipart').data
        self.client_for(self.b).post(f'/api/posts/{p["id"]}/report/', {'reason': 'spam', 'details': 'ads'}, format='json')
        self.client_for(self.b).post(f'/api/posts/{p["id"]}/comments/', {'content': 'hi'}, format='json')
        self.client_for(self.a).post('/api/groups/', {'name': 'Admin test group', 'privacy': 'public'}, format='multipart')
        self.client_for(self.a).post('/api/marketplace/listings/', {'title': 'Lamp', 'price': '5', 'category': 'Other', 'media': [png()]}, format='multipart')
        self.client_for(self.a).post('/api/stories/', {'media': png()}, format='multipart')
        for name in ('accounts_user', 'posts_post', 'posts_comment', 'posts_report', 'communities_group',
                     'marketplace_listing', 'stories_story', 'friends_friendship', 'notifications_notification'):
            r = self.c.get(reverse(f'admin:{name}_changelist'))
            self.assertEqual(r.status_code, 200, name)
        for name, obj in (('posts_post', Post.objects.first()), ('accounts_user', self.a)):
            self.assertEqual(self.c.get(reverse(f'admin:{name}_change', args=[obj.pk])).status_code, 200, name)
        self.assertContains(self.c.get(reverse('admin:posts_post_changelist') + '?q=reportable'), 'reportable')

    def test_moderation_actions_and_dm_privacy(self):
        p = self.post(self.a, 'bad post')
        self.client_for(self.b).post(f'/api/posts/{p["id"]}/report/', {'reason': 'abuse'}, format='json')
        url = reverse('admin:posts_report_changelist')
        ids = [str(r.pk) for r in Report.objects.all()]
        self.c.post(url, {'action': 'hide_and_resolve', '_selected_action': ids})
        self.assertEqual(Post.objects.get(pk=p['id']).privacy, 'only_me')
        self.assertTrue(Report.objects.get().resolved)
        self.assertEqual(self.client_for(self.b).get(f'/api/posts/{p["id"]}/').status_code, 404)  # hidden for others
        self.c.post(url, {'action': 'delete_post_and_resolve', '_selected_action': ids})
        self.assertFalse(Post.objects.filter(pk=p['id']).exists())
        # deactivated users can't log in
        self.c.post(reverse('admin:accounts_user_changelist'), {'action': 'deactivate', '_selected_action': [str(self.b.pk)]})
        r = self.client_for(self.a).__class__().post('/api/auth/login/', {'login': 'bob', 'password': 'pass-12345-xyz'}, format='json')
        self.assertEqual(r.status_code, 401)
        # private messages are not exposed in the admin
        self.assertEqual(self.c.get('/admin/chat/message/').status_code, 404)
