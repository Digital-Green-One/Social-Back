from datetime import timedelta

from django.utils import timezone

from apps.stories.models import Story

from .base import Base, mp4, png


class MarketplaceTests(Base):
    def setUp(self):
        self.seller, self.buyer = self.make_user('seller'), self.make_user('buyer')
        self.cs, self.cb = self.client_for(self.seller), self.client_for(self.buyer)

    def sell(self, title='Old bike', price='120.5', category='Sports', **kw):
        r = self.cs.post('/api/marketplace/listings/', {'title': title, 'price': price, 'category': category,
                                                         'condition': 'good', 'location': 'Leeds',
                                                         'description': 'Works great', 'media': [png()], **kw}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def test_create_listing_validation(self):
        base = {'title': 'x', 'price': '5', 'category': 'Books'}
        self.assertEqual(self.cs.post('/api/marketplace/listings/', base, format='multipart').status_code, 400)  # no photo
        self.assertEqual(self.cs.post('/api/marketplace/listings/', {**base, 'price': '-1', 'media': [png()]}, format='multipart').status_code, 400)
        self.assertEqual(self.cs.post('/api/marketplace/listings/', {**base, 'category': 'Weapons', 'media': [png()]}, format='multipart').status_code, 400)
        self.assertEqual(self.cs.post('/api/marketplace/listings/', {**base, 'media': [mp4()]}, format='multipart').status_code, 400)  # photos only
        self.assertEqual(self.cs.get('/api/marketplace/listings/').data['results'], [])

    def test_listing_shape_filters_and_discussion(self):
        l1 = self.sell()
        self.sell('Gaming laptop', '800', 'Electronics')
        self.assertEqual((l1['kind'], l1['listing']['price'], l1['listing']['status'], l1['listing']['currency']), ('listing', '120.50', 'available', 'USD'))
        get = lambda qs: [x['listing']['title'] for x in self.cb.get('/api/marketplace/listings/' + qs).data['results']]
        self.assertEqual(sorted(get('')), ['Gaming laptop', 'Old bike'])
        self.assertEqual(get('?category=Electronics'), ['Gaming laptop'])
        self.assertEqual(get('?q=bike'), ['Old bike'])
        self.assertEqual(get('?min_price=500'), ['Gaming laptop'])
        self.assertEqual(get('?max_price=500'), ['Old bike'])
        self.assertEqual(self.cb.get('/api/marketplace/listings/?min_price=abc').status_code, 400)
        # listings never leak into the social feed / explore, but search finds them
        self.befriend(self.seller, self.buyer)
        self.assertEqual(self.cb.get('/api/posts/feed/').data['results'], [])
        self.assertEqual(self.cb.get('/api/posts/explore/').data['results'], [])
        self.assertEqual(len(self.cb.get('/api/search/?q=laptop').data['listings']), 1)
        # discussion = ordinary comments / reactions on the post
        c = self.cb.post(f'/api/posts/{l1["id"]}/comments/', {'content': 'Is it still available?'}, format='json')
        self.assertEqual(c.status_code, 201)
        self.assertEqual(self.cb.get(f'/api/marketplace/listings/{l1["id"]}/').data['comment_count'], 1)

    def test_only_seller_can_change(self):
        l = self.sell()
        url = f'/api/marketplace/listings/{l["id"]}/'
        self.assertEqual(self.cb.patch(url, {'status': 'sold'}, format='json').status_code, 403)
        self.assertEqual(self.cb.delete(url).status_code, 403)
        r = self.cs.patch(url, {'status': 'sold', 'price': '99', 'description': 'new text'}, format='json')
        self.assertEqual((r.data['listing']['status'], r.data['listing']['price'], r.data['content']), ('sold', '99.00', 'new text'))
        self.assertEqual(self.cb.get('/api/marketplace/listings/').data['results'], [])  # default: available only
        self.assertEqual(len(self.cb.get('/api/marketplace/listings/?status=sold').data['results']), 1)
        self.assertEqual(len(self.cb.get('/api/marketplace/listings/?status=all').data['results']), 1)
        self.assertEqual(self.cs.delete(url).status_code, 204)
        self.assertEqual(self.cb.get(url).status_code, 404)
        # a normal post id is not a listing
        p = self.post(self.seller)
        self.assertEqual(self.cb.get(f'/api/marketplace/listings/{p["id"]}/').status_code, 404)

    def test_options(self):
        o = self.cb.get('/api/marketplace/options/').data
        self.assertIn('Electronics', o['categories'])
        self.assertEqual(o['conditions'][0], {'value': 'new', 'label': 'New'})


class StoryTests(Base):
    def setUp(self):
        self.a, self.f, self.s = self.make_user('amy'), self.make_user('fran'), self.make_user('stan')
        self.befriend(self.a, self.f)

    def test_visibility_views_expiry(self):
        ca, cf, cs = (self.client_for(u) for u in (self.a, self.f, self.s))
        r = ca.post('/api/stories/', {'media': png(), 'caption': 'hi'}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        sid = r.data['id']
        self.assertEqual(ca.post('/api/stories/', {}, format='multipart').status_code, 400)
        cf.post('/api/stories/', {'media': mp4()}, format='multipart')
        groups = cf.get('/api/stories/').data['results']
        self.assertEqual([g['user']['username'] for g in groups], ['fran', 'amy'])  # own first
        self.assertTrue(groups[1]['has_unseen'])
        self.assertIsNone(groups[1]['stories'][0]['view_count'])  # not the owner
        self.assertEqual(cs.get('/api/stories/').data['results'], [])  # stranger sees none
        self.assertEqual(cs.post(f'/api/stories/{sid}/view/').status_code, 404)
        self.assertEqual(cf.post(f'/api/stories/{sid}/view/').status_code, 204)
        self.assertEqual(cf.post(f'/api/stories/{sid}/view/').status_code, 204)  # idempotent
        self.assertFalse(cf.get('/api/stories/').data['results'][1]['has_unseen'])
        self.assertEqual(ca.get('/api/stories/').data['results'][0]['stories'][0]['view_count'], 1)  # owner sees count
        self.assertEqual(cf.delete(f'/api/stories/{sid}/').status_code, 403)
        # expired stories disappear
        Story.objects.filter(pk=sid).update(created_at=timezone.now() - timedelta(hours=25))
        self.assertEqual([g['user']['username'] for g in cf.get('/api/stories/').data['results']], ['fran'])
        self.assertEqual(cf.post(f'/api/stories/{sid}/view/').status_code, 404)


class ChatTests(Base):
    def setUp(self):
        self.a, self.b, self.c = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.a, self.b, self.c))

    def test_conversation_flow_and_unread(self):
        r = self.ca.post('/api/chat/conversations/', {'user_id': self.b.pk}, format='json')
        self.assertEqual(r.status_code, 201)
        cid = r.data['id']
        self.assertEqual(self.cb.post('/api/chat/conversations/', {'user_id': self.a.pk}, format='json').data['id'], cid)  # same convo
        self.assertEqual(self.ca.post('/api/chat/conversations/', {'user_id': self.b.pk}, format='json').status_code, 200)
        self.assertEqual(self.ca.post('/api/chat/conversations/', {'user_id': self.a.pk}, format='json').status_code, 400)

        for t in ('one', 'two', 'three'):
            self.assertEqual(self.ca.post(f'/api/chat/conversations/{cid}/messages/', {'content': t}, format='json').status_code, 201)
        self.assertEqual(self.ca.post(f'/api/chat/conversations/{cid}/messages/', {'content': '  '}, format='json').status_code, 400)
        conv_b = self.cb.get('/api/chat/conversations/').data['results'][0]
        self.assertEqual((conv_b['user']['username'], conv_b['unread_count'], conv_b['last_message']['content']), ('amy', 3, 'three'))
        self.assertEqual(self.ca.get('/api/chat/conversations/').data['results'][0]['unread_count'], 0)  # own messages aren't unread
        self.assertEqual(self.cb.get('/api/chat/unread-count/').data, {'count': 1})
        msgs = self.cb.get(f'/api/chat/conversations/{cid}/messages/').data['results']
        self.assertEqual([m['content'] for m in msgs], ['three', 'two', 'one'])  # newest first
        self.assertEqual(self.cb.post(f'/api/chat/conversations/{cid}/read/').status_code, 204)
        self.assertEqual(self.cb.get('/api/chat/unread-count/').data, {'count': 0})
        self.cb.post(f'/api/chat/conversations/{cid}/messages/', {'content': 'reply'}, format='json')
        self.assertEqual(self.ca.get(f'/api/chat/conversations/{cid}/').data['unread_count'], 1)

    def test_after_param_returns_only_newer_messages(self):
        cid = self.ca.post('/api/chat/conversations/', {'user_id': self.b.pk}, format='json').data['id']
        ids = [self.ca.post(f'/api/chat/conversations/{cid}/messages/', {'content': t}, format='json').data['id']
               for t in ('one', 'two', 'three')]
        url = f'/api/chat/conversations/{cid}/messages/'
        self.assertEqual([m['content'] for m in self.cb.get(f'{url}?after={ids[0]}').data['results']], ['three', 'two'])
        self.assertEqual(self.cb.get(f'{url}?after={ids[-1]}').data['results'], [])
        self.assertEqual(len(self.cb.get(f'{url}?after=junk').data['results']), 3)  # ignored, not an error
        self.assertEqual(self.cc.get(f'{url}?after=0').status_code, 404)  # still participants-only

    def test_non_participants_are_locked_out(self):
        cid = self.ca.post('/api/chat/conversations/', {'user_id': self.b.pk}, format='json').data['id']
        self.ca.post(f'/api/chat/conversations/{cid}/messages/', {'content': 'private'}, format='json')
        for method, url, body in (('get', f'/api/chat/conversations/{cid}/', None),
                                  ('get', f'/api/chat/conversations/{cid}/messages/', None),
                                  ('post', f'/api/chat/conversations/{cid}/messages/', {'content': 'intruder'}),
                                  ('post', f'/api/chat/conversations/{cid}/read/', None)):
            r = getattr(self.cc, method)(url, body, format='json') if body else getattr(self.cc, method)(url)
            self.assertEqual(r.status_code, 404, (method, url))
        self.assertEqual(self.cc.get('/api/chat/conversations/').data['results'], [])
        self.assertEqual(len(self.ca.get(f'/api/chat/conversations/{cid}/messages/').data['results']), 1)  # participants still can

    def test_conversation_list_pagination(self):
        for i in range(3):
            u = self.make_user(f'x{i}')
            self.ca.post('/api/chat/conversations/', {'user_id': u.pk}, format='json')
        self.assertEqual(self.ca.get('/api/chat/conversations/').data['count'], 3)


class NotificationSearchTests(Base):
    def test_notifications_flow(self):
        a, b = self.make_user('amy'), self.make_user('bob')
        p = self.post(a)
        cb, ca = self.client_for(b), self.client_for(a)
        cb.post(f'/api/posts/{p["id"]}/react/', {'type': 'wow'}, format='json')
        cb.post(f'/api/posts/{p["id"]}/comments/', {'content': 'nice'}, format='json')
        self.assertEqual(ca.get('/api/notifications/unread-count/').data['count'], 2)
        items = ca.get('/api/notifications/').data['results']
        self.assertEqual([n['verb'] for n in items], ['comment', 'reaction'])
        self.assertEqual((items[0]['message'], items[0]['post_id'], items[0]['actor']['username']), ('Bob commented on your post', p['id'], 'bob'))
        self.assertEqual(cb.get('/api/notifications/').data['results'], [])  # only your own
        self.assertEqual(cb.post(f'/api/notifications/{items[0]["id"]}/read/').status_code, 404)  # not yours
        self.assertEqual(ca.post(f'/api/notifications/{items[0]["id"]}/read/').status_code, 204)
        self.assertEqual(ca.get('/api/notifications/unread-count/').data['count'], 1)
        ca.post('/api/notifications/read/')
        self.assertEqual(ca.get('/api/notifications/unread-count/').data['count'], 0)

    def test_search(self):
        a, b = self.make_user('amy'), self.make_user('bob')
        self.post(b, 'I love pickled onions')
        ca = self.client_for(a)
        self.assertEqual(ca.get('/api/search/?q=a').status_code, 400)
        r = ca.get('/api/search/?q=pickled').data
        self.assertEqual(len(r['posts']), 1)
        self.assertEqual(ca.get('/api/search/?q=bob').data['users'][0]['friendship_status'], 'none')
        g = ca.post('/api/groups/', {'name': 'Pickle fans', 'privacy': 'private'}, format='multipart').data
        res = ca.get('/api/search/?q=pickle').data
        self.assertEqual((res['groups'][0]['id'], res['groups'][0]['my_role'], res['groups'][0]['member_count']), (g['id'], 'admin', 1))
