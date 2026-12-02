from django.core.files.uploadedfile import SimpleUploadedFile

from apps.communities.models import Group, Membership
from apps.notifications.models import Notification
from apps.posts.models import Post

from .base import Base, mp4, png


class PrivacyTests(Base):
    """A stranger must not see friends-only / only-me posts through ANY endpoint."""

    def setUp(self):
        self.author, self.friend, self.stranger = self.make_user('author'), self.make_user('friend'), self.make_user('stranger')
        self.befriend(self.author, self.friend)
        self.pub = self.post(self.author, 'PUBLIC-post', 'public')
        self.fr = self.post(self.author, 'FRIENDS-post', 'friends')
        self.me = self.post(self.author, 'ONLYME-post', 'only_me')

    def ids(self, user, url):
        return {p['id'] for p in self.client_for(user).get(url).data['results']}

    def test_detail_visibility(self):
        s, f, a = (self.client_for(u) for u in (self.stranger, self.friend, self.author))
        self.assertEqual(s.get(f'/api/posts/{self.pub["id"]}/').status_code, 200)
        self.assertEqual(s.get(f'/api/posts/{self.fr["id"]}/').status_code, 404)
        self.assertEqual(s.get(f'/api/posts/{self.me["id"]}/').status_code, 404)
        self.assertEqual(f.get(f'/api/posts/{self.fr["id"]}/').status_code, 200)
        self.assertEqual(f.get(f'/api/posts/{self.me["id"]}/').status_code, 404)
        self.assertEqual(a.get(f'/api/posts/{self.me["id"]}/').status_code, 200)

    def test_lists(self):
        p, fr, me = self.pub['id'], self.fr['id'], self.me['id']
        self.assertEqual(self.ids(self.stranger, '/api/users/author/posts/'), {p})
        self.assertEqual(self.ids(self.friend, '/api/users/author/posts/'), {p, fr})
        self.assertEqual(self.ids(self.author, '/api/users/author/posts/'), {p, fr, me})
        self.assertEqual(self.ids(self.stranger, '/api/posts/explore/'), {p})
        self.assertEqual(self.ids(self.stranger, '/api/posts/feed/'), set())  # not friends: nothing in feed
        self.assertEqual(self.ids(self.friend, '/api/posts/feed/'), {p, fr})

    def test_side_doors_are_closed(self):
        s = self.client_for(self.stranger)
        fr = self.fr['id']
        self.assertEqual(s.get(f'/api/posts/{fr}/comments/').status_code, 404)
        self.assertEqual(s.post(f'/api/posts/{fr}/comments/', {'content': 'x'}, format='json').status_code, 404)
        self.assertEqual(s.post(f'/api/posts/{fr}/react/', {'type': 'like'}, format='json').status_code, 404)
        self.assertEqual(s.post(f'/api/posts/{fr}/share/', {}, format='json').status_code, 404)
        self.assertEqual(s.post(f'/api/posts/{fr}/save/').status_code, 404)
        self.assertEqual(s.post(f'/api/posts/{fr}/report/', {'reason': 'spam'}, format='json').status_code, 404)
        self.assertEqual(s.get(f'/api/posts/{fr}/reactions/').status_code, 404)
        res = s.get('/api/search/?q=FRIENDS-post').data
        self.assertEqual(res['posts'], [])
        # existing comment (made while they were friends) is not reachable by a stranger either
        cid = self.client_for(self.friend).post(f'/api/posts/{fr}/comments/', {'content': 'hi'}, format='json').data['id']
        self.assertEqual(s.patch(f'/api/comments/{cid}/', {'content': 'hacked'}, format='json').status_code, 404)
        self.assertEqual(s.delete(f'/api/comments/{cid}/').status_code, 404)
        self.assertEqual(s.post(f'/api/comments/{cid}/like/').status_code, 404)

    def test_unfriend_revokes_access(self):
        self.client_for(self.author).delete(f'/api/friends/{self.friend.pk}/')
        self.assertEqual(self.client_for(self.friend).get(f'/api/posts/{self.fr["id"]}/').status_code, 404)

    def test_only_author_edits_and_deletes(self):
        f = self.client_for(self.friend)
        self.assertEqual(f.patch(f'/api/posts/{self.fr["id"]}/', {'content': 'x'}, format='json').status_code, 403)
        self.assertEqual(f.delete(f'/api/posts/{self.fr["id"]}/').status_code, 403)
        a = self.client_for(self.author)
        r = a.patch(f'/api/posts/{self.fr["id"]}/', {'content': 'edited', 'privacy': 'public'}, format='json')
        self.assertEqual((r.data['content'], r.data['is_edited'], r.data['privacy']), ('edited', True, 'public'))
        self.assertEqual(a.delete(f'/api/posts/{self.fr["id"]}/').status_code, 204)


class PostTests(Base):
    def setUp(self):
        self.a, self.b, self.c = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')

    def test_create_with_media_and_validation(self):
        ca = self.client_for(self.a)
        r = ca.post('/api/posts/', {'content': 'pics', 'media': [png('1.png'), mp4()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual([m['type'] for m in r.data['media']], ['image', 'video'])
        self.assertTrue(all(m['url'].startswith('/media/posts/') for m in r.data['media']))
        self.assertEqual(ca.post('/api/posts/', {'content': ' '}, format='multipart').status_code, 400)  # empty
        fake = SimpleUploadedFile('evil.png', b'<html>script</html>', content_type='image/png')
        self.assertEqual(ca.post('/api/posts/', {'content': 'x', 'media': fake}, format='multipart').status_code, 400)
        exe = SimpleUploadedFile('a.exe', b'MZ....', content_type='application/octet-stream')
        self.assertEqual(ca.post('/api/posts/', {'content': 'x', 'media': exe}, format='multipart').status_code, 400)
        fake_vid = SimpleUploadedFile('v.mp4', b'just text, no ftyp', content_type='video/mp4')
        self.assertEqual(ca.post('/api/posts/', {'content': 'x', 'media': fake_vid}, format='multipart').status_code, 400)
        self.assertEqual(Post.objects.count(), 1)

    def test_counts_are_not_inflated_by_joins(self):
        """3 reactions x 4 comments x 2 shares must still report 3 / 4 / 2."""
        p = self.post(self.a, 'popular')
        users = [self.make_user(f'u{i}') for i in range(3)]
        for u, t in zip(users, ['like', 'like', 'love']):
            self.client_for(u).post(f'/api/posts/{p["id"]}/react/', {'type': t}, format='json')
        for i in range(4):
            self.client_for(users[i % 3]).post(f'/api/posts/{p["id"]}/comments/', {'content': f'c{i}'}, format='json')
        for u in users[:2]:
            self.client_for(u).post(f'/api/posts/{p["id"]}/share/', {'content': 'look'}, format='json')
        got = self.client_for(self.b).get(f'/api/posts/{p["id"]}/').data
        self.assertEqual((got['reaction_count'], got['comment_count'], got['share_count']), (3, 4, 2))
        self.assertEqual(got['reactions'], {'like': 2, 'love': 1})
        # same numbers when the post is shown inside a list
        lst = [x for x in self.client_for(self.b).get('/api/users/amy/posts/').data['results'] if x['id'] == p['id']][0]
        self.assertEqual((lst['reaction_count'], lst['comment_count'], lst['share_count']), (3, 4, 2))

    def test_reactions_switch_remove_and_notify(self):
        p = self.post(self.a)
        cb = self.client_for(self.b)
        r = cb.post(f'/api/posts/{p["id"]}/react/', {'type': 'like'}, format='json')
        self.assertEqual((r.data['my_reaction'], r.data['reaction_count']), ('like', 1))
        r = cb.post(f'/api/posts/{p["id"]}/react/', {'type': 'angry'}, format='json')
        self.assertEqual((r.data['my_reaction'], r.data['reaction_count'], r.data['reactions']), ('angry', 1, {'angry': 1}))
        self.assertEqual(cb.post(f'/api/posts/{p["id"]}/react/', {'type': 'bogus'}, format='json').status_code, 400)
        self.assertEqual(Notification.objects.filter(recipient=self.a, verb='reaction').count(), 1)
        self.assertEqual(cb.get(f'/api/posts/{p["id"]}/reactions/?type=angry').data['count'], 1)
        self.assertEqual(cb.delete(f'/api/posts/{p["id"]}/react/').data['reaction_count'], 0)
        self.client_for(self.a).post(f'/api/posts/{p["id"]}/react/', {'type': 'like'}, format='json')
        self.assertFalse(Notification.objects.filter(recipient=self.a, actor=self.a).exists())  # no self-notify

    def test_comments_threading_likes_permissions(self):
        p = self.post(self.a)
        cb, cc, ca = (self.client_for(u) for u in (self.b, self.c, self.a))
        top = cb.post(f'/api/posts/{p["id"]}/comments/', {'content': 'top'}, format='json').data
        rep = cc.post(f'/api/posts/{p["id"]}/comments/', {'content': 'reply', 'parent': top['id']}, format='json').data
        rep2 = cb.post(f'/api/posts/{p["id"]}/comments/', {'content': 'reply to reply', 'parent': rep['id']}, format='json').data
        self.assertEqual((rep['parent'], rep2['parent']), (top['id'], top['id']))  # one level only
        data = cb.get(f'/api/posts/{p["id"]}/comments/').data
        self.assertEqual(len(data['results']), 1)
        self.assertEqual([r['content'] for r in data['results'][0]['replies']], ['reply', 'reply to reply'])
        self.assertEqual(cb.post(f'/api/comments/{top["id"]}/like/').data, {'liked': True, 'like_count': 1})
        self.assertEqual(cb.post(f'/api/comments/{top["id"]}/like/').data['like_count'], 1)  # idempotent
        got = cc.get(f'/api/posts/{p["id"]}/comments/').data['results'][0]
        self.assertEqual((got['like_count'], got['liked']), (1, False))
        # post author is told about comments (never 'reply'); the parent's author is told about the reply
        self.assertTrue(Notification.objects.filter(recipient=self.a, verb='comment').exists())
        self.assertTrue(Notification.objects.filter(recipient=self.b, verb='reply').exists())
        self.assertFalse(Notification.objects.filter(recipient=self.a, verb='reply').exists())
        self.assertEqual(cc.patch(f'/api/comments/{top["id"]}/', {'content': 'x'}, format='json').status_code, 403)
        self.assertEqual(cc.delete(f'/api/comments/{top["id"]}/').status_code, 403)
        self.assertEqual(cb.patch(f'/api/comments/{top["id"]}/', {'content': 'edited'}, format='json').data['is_edited'], True)
        self.assertEqual(self.client_for(self.make_user('dan')).post(f'/api/posts/{p["id"]}/comments/', {'content': ''}, format='json').status_code, 400)
        # post author may moderate comments on their own post
        self.assertEqual(ca.delete(f'/api/comments/{rep["id"]}/').status_code, 204)
        self.assertEqual(ca.get(f'/api/posts/{p["id"]}/').data['comment_count'], 2)

    def test_comment_pagination_follows_next(self):
        p = self.post(self.a)
        cb = self.client_for(self.b)
        for i in range(17):
            cb.post(f'/api/posts/{p["id"]}/comments/', {'content': f'c{i}'}, format='json')
        first = cb.get(f'/api/posts/{p["id"]}/comments/').data
        self.assertEqual(len(first['results']), 15)
        self.assertEqual(first['results'][0]['content'], 'c0')  # oldest first
        second = cb.get(first['next']).data
        self.assertEqual([c['content'] for c in second['results']], ['c15', 'c16'])
        self.assertIsNone(second['next'])

    def test_share_rules(self):
        pub = self.post(self.a, 'orig', 'public')
        friends_only = self.post(self.a, 'secret', 'friends')
        cb = self.client_for(self.b)
        s = cb.post(f'/api/posts/{pub["id"]}/share/', {'content': 'wow'}, format='json')
        self.assertEqual(s.status_code, 201, s.content)
        self.assertEqual((s.data['kind'], s.data['shared_post']['content']), ('share', 'orig'))
        self.assertNotIn('comment_count', s.data['shared_post'])
        # sharing a share shares the original
        s2 = self.client_for(self.c).post(f'/api/posts/{s.data["id"]}/share/', {}, format='json')
        self.assertEqual(s2.data['shared_post']['id'], pub['id'])
        self.assertEqual(self.client_for(self.a).get(f'/api/posts/{pub["id"]}/').data['share_count'], 2)
        self.befriend(self.a, self.b)
        self.assertEqual(cb.post(f'/api/posts/{friends_only["id"]}/share/', {}, format='json').status_code, 400)
        # original later made private -> share shows unavailable, no leak
        self.client_for(self.a).patch(f'/api/posts/{pub["id"]}/', {'privacy': 'only_me'}, format='json')
        got = self.client_for(self.c).get(f'/api/posts/{s.data["id"]}/').data
        self.assertEqual((got['share_unavailable'], got['shared_post']), (True, None))
        # deleted original
        self.client_for(self.a).delete(f'/api/posts/{pub["id"]}/')
        got = self.client_for(self.c).get(f'/api/posts/{s.data["id"]}/').data
        self.assertTrue(got['share_unavailable'])

    def test_save_and_report(self):
        p = self.post(self.a)
        cb = self.client_for(self.b)
        self.assertTrue(cb.post(f'/api/posts/{p["id"]}/save/').data['saved'])
        self.assertTrue(cb.get(f'/api/posts/{p["id"]}/').data['saved'])
        self.assertEqual([x['id'] for x in cb.get('/api/posts/saved/').data['results']], [p['id']])
        self.assertEqual(self.client_for(self.c).get('/api/posts/saved/').data['results'], [])
        self.assertFalse(cb.delete(f'/api/posts/{p["id"]}/save/').data['saved'])
        self.assertEqual(cb.post(f'/api/posts/{p["id"]}/report/', {'reason': 'spam'}, format='json').status_code, 201)
        self.assertEqual(cb.post(f'/api/posts/{p["id"]}/report/', {'reason': 'abuse'}, format='json').status_code, 201)  # no dup row
        self.assertEqual(cb.post(f'/api/posts/{p["id"]}/report/', {'reason': 'nope'}, format='json').status_code, 400)

    def test_feed_cursor_pagination_and_media_cleanup(self):
        self.befriend(self.a, self.b)
        for i in range(12):
            self.post(self.b, f'post {i}')
        cb = self.client_for(self.a)
        first = cb.get('/api/posts/feed/').data
        self.assertEqual(len(first['results']), 10)
        self.post(self.b, 'brand new while paging')   # inserts must not shift page 2
        second = cb.get(first['next']).data
        self.assertEqual([p['content'] for p in second['results']], ['post 1', 'post 0'])
        self.assertIsNone(second['next'])
        # deleting a post removes its files from storage
        p = self.client_for(self.a).post('/api/posts/', {'content': 'm', 'media': png()}, format='multipart').data
        from apps.posts.models import PostMedia
        path = PostMedia.objects.get(pk=p['media'][0]['id']).file.path
        import os
        self.assertTrue(os.path.exists(path))
        self.client_for(self.a).delete(f'/api/posts/{p["id"]}/')
        self.assertFalse(os.path.exists(path))


class GroupTests(Base):
    def setUp(self):
        self.admin, self.member, self.stranger = self.make_user('admin'), self.make_user('member'), self.make_user('stranger')
        self.ca, self.cm, self.cs = (self.client_for(u) for u in (self.admin, self.member, self.stranger))

    def make_group(self, privacy):
        r = self.ca.post('/api/groups/', {'name': f'{privacy} club', 'description': 'd', 'privacy': privacy, 'cover': png()}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data['my_role'], r.data['member_count']), ('admin', 1))
        return r.data['id']

    def test_private_group_is_walled_off(self):
        gid = self.make_group('private')
        # listed, but nothing inside is readable by outsiders
        listed = self.cs.get('/api/groups/?q=club').data['results']
        self.assertEqual((listed[0]['id'], listed[0]['my_status']), (gid, None))
        self.assertEqual(self.cs.get(f'/api/groups/{gid}/posts/').status_code, 403)
        self.assertEqual(self.cs.get(f'/api/groups/{gid}/members/').status_code, 403)
        self.assertEqual(self.cs.post('/api/posts/', {'content': 'sneak', 'group': gid}, format='multipart').status_code, 403)
        gp = self.client_for(self.admin).post('/api/posts/', {'content': 'GROUP-SECRET', 'group': gid}, format='multipart').data
        self.assertEqual(self.cs.get(f'/api/posts/{gp["id"]}/').status_code, 404)
        self.assertEqual(self.cs.get(f'/api/posts/{gp["id"]}/comments/').status_code, 404)
        self.assertEqual(self.cs.get('/api/search/?q=GROUP-SECRET').data['posts'], [])
        self.assertEqual(self.cs.get('/api/posts/explore/').data['results'], [])
        self.assertEqual(self.cs.get('/api/users/admin/posts/').data['results'], [])
        # join request -> still walled off until approved
        self.assertEqual(self.cm.post(f'/api/groups/{gid}/join/').data['my_status'], 'pending')
        self.assertEqual(self.cm.get(f'/api/groups/{gid}/posts/').status_code, 403)
        self.assertEqual(self.cm.get(f'/api/groups/{gid}/requests/').status_code, 403)  # not staff
        reqs = self.ca.get(f'/api/groups/{gid}/requests/').data['results']
        self.assertEqual(len(reqs), 1)
        self.assertEqual(self.cm.post(f'/api/groups/{gid}/requests/{reqs[0]["id"]}/approve/').status_code, 403)
        self.assertEqual(self.ca.post(f'/api/groups/{gid}/requests/{reqs[0]["id"]}/approve/').status_code, 200)
        self.assertTrue(Notification.objects.filter(recipient=self.member, verb='group_approved').exists())
        self.assertEqual(self.cm.get(f'/api/groups/{gid}/posts/').data['results'][0]['content'], 'GROUP-SECRET')
        self.assertEqual(self.cm.get(f'/api/posts/{gp["id"]}/').status_code, 200)
        self.assertIn(gp['id'], [p['id'] for p in self.cm.get('/api/posts/feed/').data['results']])  # joined group shows in feed
        self.assertEqual(self.cm.get(f'/api/groups/{gid}/').data['member_count'], 2)
        # group posts can't be shared
        self.assertEqual(self.cm.post(f'/api/posts/{gp["id"]}/share/', {}, format='json').status_code, 400)
        # leaving revokes access
        self.assertEqual(self.cm.post(f'/api/groups/{gid}/leave/').status_code, 204)
        self.assertEqual(self.cm.get(f'/api/posts/{gp["id"]}/').status_code, 404)

    def test_public_group_and_roles(self):
        gid = self.make_group('public')
        self.assertEqual(self.cm.post(f'/api/groups/{gid}/join/').data['my_status'], 'member')
        self.assertEqual(self.cm.post(f'/api/groups/{gid}/join/').data['my_status'], 'member')  # idempotent
        self.assertEqual(self.cs.get(f'/api/groups/{gid}/posts/').status_code, 200)  # public: readable
        self.assertEqual(self.cs.post('/api/posts/', {'content': 'x', 'group': gid}, format='multipart').status_code, 403)  # but must join to post
        p = self.cm.post('/api/posts/', {'content': 'hello group', 'group': gid}, format='multipart').data
        self.assertEqual(p['group']['id'], gid)
        self.assertEqual(self.cs.get(f'/api/posts/{p["id"]}/').status_code, 200)
        # members can't moderate; a moderator can delete posts; only admins change roles
        self.assertEqual(self.cm.patch(f'/api/groups/{gid}/', {'name': 'hacked'}, format='json').status_code, 403)
        self.assertEqual(self.cm.post(f'/api/groups/{gid}/members/{self.admin.pk}/role/', {'role': 'member'}, format='json').status_code, 403)
        self.assertEqual(self.ca.post(f'/api/groups/{gid}/members/{self.member.pk}/role/', {'role': 'moderator'}, format='json').status_code, 200)
        self.assertEqual(self.ca.post(f'/api/groups/{gid}/members/{self.admin.pk}/role/', {'role': 'member'}, format='json').status_code, 400)  # last admin
        ap = self.ca.post('/api/posts/', {'content': 'admin post', 'group': gid}, format='multipart').data
        self.assertEqual(self.cm.delete(f'/api/posts/{ap["id"]}/').status_code, 204)  # moderator removes content
        self.assertEqual(self.cs.delete(f'/api/posts/{p["id"]}/').status_code, 403)
        self.assertEqual(self.cm.delete(f'/api/groups/{gid}/members/{self.admin.pk}/').status_code, 403)  # mod can't remove admin
        # sole admin can't leave; after promoting another admin they can
        self.assertEqual(self.ca.post(f'/api/groups/{gid}/leave/').status_code, 400)
        self.ca.post(f'/api/groups/{gid}/members/{self.member.pk}/role/', {'role': 'admin'}, format='json')
        self.assertEqual(self.ca.post(f'/api/groups/{gid}/leave/').status_code, 204)
        self.assertEqual(self.cm.get('/api/groups/?mine=1').data['results'][0]['member_count'], 1)  # count not narrowed by `mine`
        self.assertEqual(self.cs.delete(f'/api/groups/{gid}/').status_code, 403)
        self.assertEqual(self.cm.delete(f'/api/groups/{gid}/').status_code, 204)
        self.assertEqual(Group.objects.count(), 0)
        self.assertEqual(Membership.objects.count(), 0)
