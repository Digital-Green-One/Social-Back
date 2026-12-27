from datetime import timedelta

from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.moderation.models import ModerationLog
from apps.moderation.spam import check_post
from apps.posts.models import Post, Report

from .base import Base, png


class AdminApiTests(Base):
    def setUp(self):
        self.staff = User.objects.create_user('mod', 'mod@example.com', 'mod-pass-12345', first_name='Mod', is_staff=True)
        self.root = User.objects.create_superuser('root', 'root@example.com', 'root-pass-12345')
        self.a, self.b = self.make_user('amy'), self.make_user('bob')
        self.cs, self.cr, self.ca, self.cb = (self.client_for(u) for u in (self.staff, self.root, self.a, self.b))

    ENDPOINTS = ['stats', 'users', 'users/1', 'posts', 'posts/1', 'comments', 'reports', 'groups', 'log']

    def test_staff_only(self):
        anon = APIClient()
        for path in self.ENDPOINTS:
            self.assertEqual(anon.get(f'/api/admin/{path}/').status_code, 401, path)
            self.assertEqual(self.ca.get(f'/api/admin/{path}/').status_code, 403, path)   # normal user
        p = self.post(self.a, 'x')
        self.assertEqual(self.ca.delete(f'/api/admin/posts/{p["id"]}/').status_code, 403)
        self.assertEqual(self.ca.post(f'/api/admin/posts/{p["id"]}/hide/').status_code, 403)
        self.assertEqual(self.ca.patch(f'/api/admin/users/{self.b.pk}/', {'is_active': False}, format='json').status_code, 403)
        self.assertTrue(Post.objects.filter(pk=p['id']).exists())
        for path in self.ENDPOINTS[:2] + ['posts', 'reports', 'log']:
            self.assertEqual(self.cs.get(f'/api/admin/{path}/').status_code, 200, path)
        self.assertTrue(self.ca.get('/api/users/me/').data['is_staff'] is False)
        self.assertTrue(self.cs.get('/api/users/me/').data['is_staff'])

    def test_stats_and_users(self):
        self.post(self.a, 'one')
        self.befriend(self.a, self.b)
        s = self.cs.get('/api/admin/stats/').data
        self.assertEqual((s['users']['total'], s['users']['staff'], s['posts']['total'], s['reports']['open']), (4, 2, 1, 0))
        self.assertEqual(len(s['signups_by_day']), 14)
        self.assertEqual(s['signups_by_day'][-1]['count'], 4)                      # zero-filled, today last
        self.assertEqual(sum(d['count'] for d in s['posts_by_day']), 1)
        users = self.cs.get('/api/admin/users/?q=amy').data['results']
        self.assertEqual((len(users), users[0]['post_count'], users[0]['friend_count'], users[0]['email']), (1, 1, 1, 'amy@example.com'))
        self.assertEqual(len(self.cs.get('/api/admin/users/?status=staff').data['results']), 2)
        self.assertEqual(self.cs.get('/api/admin/users/?ordering=-post_count').data['results'][0]['username'], 'amy')
        d = self.cs.get(f'/api/admin/users/{self.a.pk}/').data
        self.assertEqual(len(d['recent_posts']), 1)

    def test_user_management_rules_and_immediate_logout(self):
        tokens = APIClient().post('/api/auth/login/', {'login': 'bob', 'password': 'pass-12345-xyz'}, format='json').data
        bob = APIClient()
        bob.credentials(HTTP_AUTHORIZATION='Bearer ' + tokens['access'])
        self.assertEqual(bob.get('/api/users/me/').status_code, 200)
        r = self.cs.patch(f'/api/admin/users/{self.b.pk}/', {'is_active': False, 'note': 'abuse'}, format='json')
        self.assertEqual((r.status_code, r.data['is_active']), (200, False))
        self.assertEqual(bob.get('/api/users/me/').status_code, 401)                 # live access token dead at once
        self.assertEqual(APIClient().post('/api/auth/refresh/', {'refresh': tokens['refresh']}, format='json').status_code, 401)
        self.assertEqual(APIClient().post('/api/auth/login/', {'login': 'bob', 'password': 'pass-12345-xyz'}, format='json').status_code, 401)
        self.assertEqual(self.cs.patch(f'/api/admin/users/{self.b.pk}/', {'is_active': True}, format='json').data['is_active'], True)
        # guard rails
        self.assertEqual(self.cs.patch(f'/api/admin/users/{self.staff.pk}/', {'is_active': False}, format='json').status_code, 400)  # self
        self.assertEqual(self.cs.patch(f'/api/admin/users/{self.root.pk}/', {'is_active': False}, format='json').status_code, 400)   # superuser
        self.assertEqual(self.cs.patch(f'/api/admin/users/{self.a.pk}/', {'is_staff': True}, format='json').status_code, 403)         # needs superuser
        self.assertEqual(self.cr.patch(f'/api/admin/users/{self.a.pk}/', {'is_staff': True}, format='json').status_code, 400)         # not even one: add a new account
        other_staff = User.objects.create_user('mod2', 'm2@example.com', 'x-pass-12345', is_staff=True)
        self.assertEqual(self.cs.patch(f'/api/admin/users/{other_staff.pk}/', {'is_active': False}, format='json').status_code, 403)  # staff vs staff
        self.assertEqual([l['action'] for l in self.cs.get('/api/admin/log/').data['results']][:2],
                         ['user_activated', 'user_deactivated'])

    def test_report_queue_and_resolution(self):
        p = self.post(self.a, 'nasty content', 'friends')
        self.befriend(self.a, self.b)
        self.cb.post(f'/api/posts/{p["id"]}/report/', {'reason': 'abuse', 'details': 'rude'}, format='json')
        c = self.make_user('cat'); self.befriend(self.a, c)
        self.client_for(c).post(f'/api/posts/{p["id"]}/report/', {'reason': 'spam'}, format='json')
        q = self.cs.get('/api/admin/reports/').data['results']
        self.assertEqual(len(q), 2)
        self.assertEqual((q[0]['post']['id'], q[0]['post']['open_report_count'], q[0]['post']['author']['username']), (p['id'], 2, 'amy'))
        self.assertEqual(self.cs.get('/api/admin/reports/?reason=abuse').data['results'][0]['reporter']['username'], 'bob')
        self.assertEqual(self.cs.get('/api/admin/posts/?reported=1').data['results'][0]['id'], p['id'])
        # moderators see friends-only content
        self.assertEqual(self.cs.get(f'/api/admin/posts/{p["id"]}/').data['content'], 'nasty content')
        # hide: resolves ALL open reports on the post; hidden for others, still visible to the author
        r = self.cs.post(f'/api/admin/reports/{q[0]["id"]}/resolve/', {'action': 'hide_post', 'note': 'rude'}, format='json')
        self.assertEqual((r.status_code, r.data['resolved'], r.data['report']['resolution']), (200, 2, 'post_hidden'))
        self.assertEqual(r.data['report']['resolved_by']['username'], 'mod')
        self.assertEqual(self.cb.get(f'/api/posts/{p["id"]}/').status_code, 404)
        self.assertEqual(self.ca.get(f'/api/posts/{p["id"]}/').status_code, 200)
        self.assertNotIn(p['id'], [x['id'] for x in self.cb.get('/api/posts/feed/').data['results']])
        self.assertEqual(self.cs.get('/api/admin/reports/').data['results'], [])
        self.assertEqual(len(self.cs.get('/api/admin/reports/?status=resolved').data['results']), 2)
        self.assertEqual(self.cs.post(f'/api/admin/reports/{q[0]["id"]}/resolve/', {'action': 'dismiss'}, format='json').status_code, 400)
        self.assertEqual(self.cs.post(f'/api/admin/posts/{p["id"]}/unhide/').data['is_hidden'], False)
        self.assertEqual(self.cb.get(f'/api/posts/{p["id"]}/').status_code, 200)

    def test_hide_works_for_group_posts_and_delete_and_deactivate_actions(self):
        g = self.ca.post('/api/groups/', {'name': 'Mod test group', 'privacy': 'public'}, format='multipart').data
        gp = self.ca.post('/api/posts/', {'content': 'group spam', 'group': g['id']}, format='multipart').data
        self.cs.post(f'/api/admin/posts/{gp["id"]}/hide/', {'note': 'x'}, format='json')
        self.assertEqual(self.cb.get(f'/api/posts/{gp["id"]}/').status_code, 404)       # public group post, still hidden
        self.assertEqual(self.cb.get(f'/api/groups/{g["id"]}/posts/').data['results'], [])
        # dismiss
        p1 = self.post(self.a, 'fine post')
        self.cb.post(f'/api/posts/{p1["id"]}/report/', {'reason': 'other'}, format='json')
        rid = Report.objects.get(post_id=p1['id']).pk
        r = self.cs.post(f'/api/admin/reports/{rid}/resolve/', {'action': 'dismiss'}, format='json')
        self.assertEqual((r.data['report']['resolution'], Post.objects.get(pk=p1['id']).is_hidden), ('dismissed', False))
        # delete post
        p2 = self.post(self.a, 'delete me')
        self.cb.post(f'/api/posts/{p2["id"]}/report/', {'reason': 'abuse'}, format='json')
        rid = Report.objects.get(post_id=p2['id']).pk
        r = self.cs.post(f'/api/admin/reports/{rid}/resolve/', {'action': 'delete_post'}, format='json')
        self.assertEqual((r.data['resolved'], r.data['report']), (1, None))
        self.assertFalse(Post.objects.filter(pk=p2['id']).exists())
        # deactivate author
        p3 = self.post(self.a, 'bad actor')
        self.cb.post(f'/api/posts/{p3["id"]}/report/', {'reason': 'abuse'}, format='json')
        rid = Report.objects.get(post_id=p3['id']).pk
        r = self.cs.post(f'/api/admin/reports/{rid}/resolve/', {'action': 'deactivate_author'}, format='json')
        self.assertEqual(r.data['report']['resolution'], 'author_deactivated')
        self.a.refresh_from_db()
        self.assertFalse(self.a.is_active)
        # cannot deactivate a superuser or yourself via a report
        sp = self.post(self.root, 'root post')
        self.cb.post(f'/api/posts/{sp["id"]}/report/', {'reason': 'other'}, format='json')
        rid = Report.objects.get(post_id=sp['id']).pk
        self.assertEqual(self.cs.post(f'/api/admin/reports/{rid}/resolve/', {'action': 'deactivate_author'}, format='json').status_code, 400)
        self.assertTrue(User.objects.get(pk=self.root.pk).is_active)
        self.assertFalse(Report.objects.get(pk=rid).resolved)                           # rolled back
        actions = [l.action for l in ModerationLog.objects.all()]
        for expected in ('post_hidden', 'report_dismiss', 'report_post_deleted', 'report_deactivate_author', 'user_deactivated'):
            self.assertIn(expected, actions)

    def test_comments_groups_and_delete_with_log(self):
        p = self.post(self.a, 'host')
        c = self.cb.post(f'/api/posts/{p["id"]}/comments/', {'content': 'rude words'}, format='json').data
        self.assertEqual(self.cs.get('/api/admin/comments/?q=rude').data['results'][0]['author']['username'], 'bob')
        self.assertEqual(self.cs.delete(f'/api/admin/comments/{c["id"]}/?note=abuse').status_code, 204)
        g = self.ca.post('/api/groups/', {'name': 'Admin visible', 'privacy': 'private'}, format='multipart').data
        gl = self.cs.get('/api/admin/groups/?q=visible').data['results']
        self.assertEqual((gl[0]['id'], gl[0]['member_count'], gl[0]['posts_count']), (g['id'], 1, 0))
        self.assertEqual(self.cs.delete(f'/api/admin/groups/{g["id"]}/').status_code, 204)
        self.assertEqual(self.cs.delete(f'/api/admin/posts/{p["id"]}/').status_code, 204)
        log = self.cs.get('/api/admin/log/').data['results']
        self.assertEqual([l['action'] for l in log], ['post_deleted', 'group_deleted', 'comment_deleted'])
        self.assertEqual(log[2]['note'], 'abuse')
        self.assertEqual(log[0]['admin']['username'], 'mod')


class SpamFilterTests(Base):
    def test_duplicate_flood_flags_for_review_without_deleting(self):
        a = self.make_user('spammer')
        text = 'Buy cheap watches now at my totally legit shop'
        ids = [self.post(a, text)['id'] for _ in range(3)]
        reports = Report.objects.filter(reporter__isnull=True)
        self.assertEqual([r.post_id for r in reports], [ids[2]])       # flagged on the 3rd copy only
        self.assertIn('same text', reports[0].details)
        self.assertEqual(Post.objects.count(), 3)                       # nothing auto-deleted
        self.assertFalse(Post.objects.get(pk=ids[2]).is_hidden)
        check_post(Post.objects.get(pk=ids[2]))
        self.assertEqual(reports.count(), 1)                            # no duplicate auto-reports

    def test_new_account_link_burst_and_link_dump(self):
        a = self.make_user('newbie')
        for i in range(3):
            self.post(a, f'check http://spam{i}.example.com out')
        self.assertTrue(Report.objects.filter(post__author=a, reporter__isnull=True, details__contains='new account').exists())
        old = self.make_user('veteran')
        User.objects.filter(pk=old.pk).update(date_joined=timezone.now() - timedelta(days=30))
        old.refresh_from_db()   # the API client authenticates with this object, so it must carry the new date
        for i in range(4):
            self.post(old, f'my blog http://blog.example.com/{i}')
        self.assertFalse(Report.objects.filter(post__author=old).exists())     # old accounts may share links
        self.post(old, ' '.join(f'http://l{i}.example.com' for i in range(7)))
        self.assertTrue(Report.objects.filter(post__author=old, details__contains='links in one post').exists())

    def test_normal_posting_is_not_flagged(self):
        a = self.make_user('normal')
        for t in ('hello world', 'hello world', 'hello world', 'a very different longer message here today'):
            self.post(a, t)                                              # short repeats (<20 chars) are not spam
        self.assertEqual(Report.objects.count(), 0)
        # auto reports appear in the admin queue as "no reporter"
        mod = User.objects.create_user('mod', 'm@example.com', 'x-pass-12345', is_staff=True)
        for _ in range(3):
            self.post(a, 'this is a long enough repeated message')
        row = self.client_for(mod).get('/api/admin/reports/').data['results'][0]
        self.assertIsNone(row['reporter'])
