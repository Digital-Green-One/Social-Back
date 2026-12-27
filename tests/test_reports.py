"""Reporting a person, a comment or a chat message: who may, what staff see, and what they can do about it."""
from apps.chat.models import Message
from apps.posts.models import Comment, Report

from .base import Base, png


class ReportTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = (self.make_user(n) for n in ('amy', 'bob', 'cat'))
        self.mod = self.make_user('mod', is_staff=True)
        self.ca, self.cb, self.cc, self.cs = (self.client_for(u) for u in (self.amy, self.bob, self.cat, self.mod))
        self.pid = self.ca.post('/api/posts/', {'content': 'hello'}, format='json').data['id']

    def report(self, client, path, **data):
        return client.post(f'/api/{path}/report/', {'reason': 'abuse', **data}, format='json').status_code

    def queue(self, **q):
        return self.cs.get('/api/admin/reports/', q).data['results']

    def resolve(self, rid, action):
        return self.cs.post(f'/api/admin/reports/{rid}/resolve/', {'action': action}, format='json')

    def test_a_comment(self):
        cid = self.cb.post(f'/api/posts/{self.pid}/comments/', {'content': 'nasty words'}, format='json').data['id']
        self.assertEqual([self.report(self.ca, f'comments/{cid}'), self.report(self.ca, f'comments/{cid}', reason='spam'), self.report(self.cc, f'comments/{cid}')], [201] * 3)
        self.assertEqual(self.report(self.cb, f'comments/{cid}'), 400)            # their own
        rows = self.queue(kind='comment')
        self.assertEqual(len(rows), 2)                                             # one per person
        self.assertEqual((rows[0]['user']['username'], rows[0]['excerpt'], rows[0]['comment_post'], rows[0]['post']), ('bob', 'nasty words', self.pid, None))
        self.assertEqual(self.resolve(rows[0]['id'], 'hide_post').status_code, 400)
        r = self.resolve(rows[0]['id'], 'delete_comment')
        self.assertEqual((r.status_code, r.data['resolved'], r.data['report']['resolution'], r.data['report']['excerpt']), (200, 2, 'comment_deleted', 'nasty words'))
        self.assertFalse(Comment.objects.filter(pk=cid).exists())

    def test_a_comment_on_a_post_you_cannot_see(self):
        self.ca.patch(f'/api/posts/{self.pid}/', {'privacy': 'only_me'}, format='json')
        cid = self.ca.post(f'/api/posts/{self.pid}/comments/', {'content': 'note'}, format='json').data['id']
        self.assertEqual(self.report(self.cb, f'comments/{cid}'), 404)

    def test_a_message_shows_staff_that_message_only(self):
        chat = self.ca.post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json').data['id']
        url = f'/api/chat/conversations/{chat}/messages/'
        self.ca.post(url, {'content': 'my private words'}, format='json')
        mid = self.cb.post(url, {'content': 'a threat', 'image': png()}, format='multipart').data['id']
        self.assertEqual([self.report(self.cc, f'chat/messages/{mid}'), self.report(self.cb, f'chat/messages/{mid}'), self.report(self.ca, f'chat/messages/{mid}')], [404, 400, 201])
        r = self.cs.get('/api/admin/reports/')
        self.assertNotContains(r, 'my private words')
        row = r.data['results'][0]
        self.assertEqual((row['kind'], row['excerpt'], bool(row['image'])), ('message', 'a threat', True))
        Message.objects.get(pk=mid).delete()
        self.assertEqual((self.queue()[0]['excerpt'], self.queue()[0]['image']), ('a threat', None))      # deleting it does not empty the queue
        self.assertEqual(self.resolve(row['id'], 'dismiss').data['resolved'], 1)

    def test_a_person(self):
        self.assertEqual([self.report(self.ca, 'users/bob'), self.report(self.ca, 'users/bob'), self.report(self.ca, 'users/amy'), self.report(self.ca, 'users/nobody')], [201, 201, 400, 404])
        rid = self.queue(kind='user')[0]['id']
        self.assertEqual(self.cs.get(f'/api/admin/users/{self.bob.pk}/').data['reports_against'], 1)
        self.assertEqual(self.resolve(rid, 'dismiss').status_code, 200)
        self.assertEqual(self.report(self.ca, 'users/bob'), 201)                   # it can happen again
        self.assertEqual(Report.objects.count(), 2)
        self.assertEqual(self.resolve(self.queue()[0]['id'], 'deactivate_author').data['report']['resolution'], 'author_deactivated')
        self.bob.refresh_from_db()
        self.assertFalse(self.bob.is_active)

    def test_blocks(self):
        self.ca.post('/api/users/bob/block/')
        self.assertEqual([self.report(self.ca, 'users/bob'), self.report(self.cb, 'users/amy')], [201, 404])
