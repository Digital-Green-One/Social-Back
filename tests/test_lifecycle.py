import io
import os
import re
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.communities.models import Group
from apps.core.throttles import WriteThrottle
from apps.posts.models import Post, PostMedia

from .base import Base, png


def jpeg_with_gps():
    """A 'phone photo': rotated via EXIF orientation and carrying GPS + camera metadata."""
    img = Image.new('RGB', (60, 30), 'green')
    exif = Image.Exif()
    exif[0x0112] = 6                       # orientation: rotate 90
    exif[0x010F] = 'SecretPhoneCo'         # camera make
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = 'N', (51.0, 30.0, 0.0), 'W', (0.0, 7.0, 0.0)
    buf = io.BytesIO()
    img.save(buf, 'JPEG', exif=exif)
    return SimpleUploadedFile('holiday.jpg', buf.getvalue(), content_type='image/jpeg'), buf.getvalue()


class ImagePrivacyTests(Base):
    def test_exif_gps_is_stripped_and_orientation_applied(self):
        upload, original = jpeg_with_gps()
        self.assertIn(b'SecretPhoneCo', original)                                   # sanity: the fixture really has metadata
        self.assertTrue(Image.open(io.BytesIO(original)).getexif().get_ifd(0x8825))
        p = self.client_for(self.make_user('amy')).post('/api/posts/', {'content': 'trip', 'media': [upload]}, format='multipart').data
        stored = PostMedia.objects.get(pk=p['media'][0]['id']).file
        data = stored.read()
        self.assertNotIn(b'SecretPhoneCo', data)
        img = Image.open(io.BytesIO(data))
        self.assertEqual(dict(img.getexif()), {})                                  # no EXIF at all
        self.assertEqual(img.size, (30, 60))                                       # rotated upright (was 60x30 + orientation 6)

    def test_avatar_story_and_group_cover_are_sanitized_too(self):
        u = self.make_user('amy')
        c = self.client_for(u)
        up, _ = jpeg_with_gps()
        r = c.patch('/api/users/me/', {'avatar': up}, format='multipart')
        self.assertEqual(r.status_code, 200, r.content)
        path = User.objects.get(pk=u.pk).avatar.path
        self.assertNotIn(b'SecretPhoneCo', open(path, 'rb').read())
        up, _ = jpeg_with_gps()
        s = c.post('/api/stories/', {'media': up}, format='multipart')
        self.assertEqual(s.status_code, 201)
        from apps.stories.models import Story
        self.assertNotIn(b'SecretPhoneCo', Story.objects.get(pk=s.data['id']).media.read())
        up, _ = jpeg_with_gps()
        g = c.post('/api/groups/', {'name': 'Cover test', 'cover': up}, format='multipart')
        self.assertEqual(g.status_code, 201, g.content)
        self.assertNotIn(b'SecretPhoneCo', Group.objects.get(pk=g.data['id']).cover.read())

    def test_png_and_gif_still_work(self):
        c = self.client_for(self.make_user('amy'))
        r = c.post('/api/posts/', {'content': 'x', 'media': [png('a.png')]}, format='multipart')
        self.assertEqual(r.status_code, 201)
        buf = io.BytesIO(); Image.new('P', (4, 4)).save(buf, 'GIF')
        gif = SimpleUploadedFile('a.gif', buf.getvalue(), content_type='image/gif')
        self.assertEqual(c.post('/api/posts/', {'content': 'x', 'media': [gif]}, format='multipart').status_code, 201)

    def test_total_upload_size_is_capped(self):
        c = self.client_for(self.make_user('amy'))
        big = lambda n: SimpleUploadedFile(f'v{n}.mp4', b'\x00\x00\x00\x18ftypmp42' + b'\x00' * (40 * 1024 * 1024), content_type='video/mp4')
        r = c.post('/api/posts/', {'content': 'too much', 'media': [big(1), big(2), big(3)]}, format='multipart')   # 120 MB
        self.assertEqual(r.status_code, 400)
        self.assertIn('100 MB', str(r.data))
        self.assertEqual(Post.objects.count(), 0)


class ThrottleTests(Base):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_writes_are_limited_but_reads_are_not(self):
        u = self.make_user('amy')
        c = self.client_for(u)
        with mock.patch.object(WriteThrottle, 'THROTTLE_RATES', {'write': '3/min'}):
            codes = [c.post('/api/posts/', {'content': f'p{i}'}, format='multipart').status_code for i in range(5)]
            self.assertEqual(codes, [201, 201, 201, 429, 429])
            self.assertEqual([c.get('/api/posts/feed/').status_code for _ in range(10)], [200] * 10)
            # per user: someone else is unaffected
            other = self.client_for(self.make_user('bob'))
            self.assertEqual(other.post('/api/posts/', {'content': 'hi'}, format='multipart').status_code, 201)


class PasswordResetTests(Base):
    def setUp(self):
        self.u = self.make_user('amy')
        self.c = APIClient()

    def link_params(self):
        body = mail.outbox[-1].body
        m = re.search(r'/reset-password\?uid=([^&\s]+)&token=([^\s]+)', body)
        return m.group(1), m.group(2)

    def test_full_flow_revokes_sessions_and_is_single_use(self):
        tokens = self.c.post('/api/auth/login/', {'login': 'amy', 'password': 'pass-12345-xyz'}, format='json').data
        r = self.c.post('/api/auth/password-reset/', {'email': 'AMY@example.com'}, format='json')
        self.assertEqual(r.status_code, 204)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['amy@example.com'])
        self.assertIn('http://localhost:3000/reset-password?uid=', mail.outbox[0].body)
        uid, token = self.link_params()

        weak = self.c.post('/api/auth/password-reset/confirm/', {'uid': uid, 'token': token, 'new_password': '12345678'}, format='json')
        self.assertEqual(weak.status_code, 400)
        self.assertIn('new_password', weak.data)
        ok = self.c.post('/api/auth/password-reset/confirm/', {'uid': uid, 'token': token, 'new_password': 'brand-new-pass-77'}, format='json')
        self.assertEqual(ok.status_code, 204)
        self.assertEqual(self.c.post('/api/auth/login/', {'login': 'amy', 'password': 'brand-new-pass-77'}, format='json').status_code, 200)
        self.assertEqual(self.c.post('/api/auth/login/', {'login': 'amy', 'password': 'pass-12345-xyz'}, format='json').status_code, 401)
        # old sessions are dead
        self.assertEqual(self.c.post('/api/auth/refresh/', {'refresh': tokens['refresh']}, format='json').status_code, 401)
        # the link cannot be used twice
        again = self.c.post('/api/auth/password-reset/confirm/', {'uid': uid, 'token': token, 'new_password': 'another-pass-8899'}, format='json')
        self.assertEqual(again.status_code, 400)
        self.assertIn('invalid or has expired', again.data['detail'])

    def test_no_account_enumeration_and_bad_links(self):
        known = self.c.post('/api/auth/password-reset/', {'email': 'amy@example.com'}, format='json')
        unknown = self.c.post('/api/auth/password-reset/', {'email': 'nobody@example.com'}, format='json')
        self.assertEqual((known.status_code, unknown.status_code), (204, 204))
        self.assertEqual(known.content, unknown.content)
        self.assertEqual(len(mail.outbox), 1)                                          # only the real account got mail
        self.assertEqual(self.c.post('/api/auth/password-reset/', {'email': 'not-an-email'}, format='json').status_code, 400)
        for payload in ({'uid': 'zzz', 'token': 'abc'}, {'uid': 'MQ', 'token': 'bad-token'}):
            r = self.c.post('/api/auth/password-reset/confirm/', {**payload, 'new_password': 'brand-new-pass-77'}, format='json')
            self.assertEqual(r.status_code, 400, payload)
        # a deactivated account cannot reset
        User.objects.filter(pk=self.u.pk).update(is_active=False)
        self.c.post('/api/auth/password-reset/', {'email': 'amy@example.com'}, format='json')
        self.assertEqual(len(mail.outbox), 1)


class AccountDataTests(Base):
    def test_export_contains_my_data_only(self):
        a, b = self.make_user('amy'), self.make_user('bob')
        self.befriend(a, b)
        ca, cb = self.client_for(a), self.client_for(b)
        p = ca.post('/api/posts/', {'content': 'my secret diary', 'media': [png()]}, format='multipart').data
        bp = self.post(b, 'bob only text')
        ca.post(f'/api/posts/{bp["id"]}/comments/', {'content': 'nice one'}, format='json')
        ca.post(f'/api/posts/{bp["id"]}/react/', {'type': 'love'}, format='json')
        conv = ca.post('/api/chat/conversations/', {'user_id': b.pk}, format='json').data['id']
        ca.post(f'/api/chat/conversations/{conv}/messages/', {'content': 'hello bob'}, format='json')
        r = ca.get('/api/users/me/export/')
        self.assertEqual(r.status_code, 200)
        self.assertIn('attachment; filename="hubbly-data-amy.json"', r['Content-Disposition'])
        d = r.json() if hasattr(r, 'json') else r.data
        self.assertEqual(d['profile']['email'], 'amy@example.com')
        self.assertEqual([x['content'] for x in d['posts']], ['my secret diary'])
        self.assertEqual(d['comments'][0]['content'], 'nice one')
        self.assertEqual(d['reactions'][0]['type'], 'love')
        self.assertEqual(d['friends'], ['bob'])
        self.assertEqual(d['messages_sent'][0]['content'], 'hello bob')
        self.assertNotIn('bob only text', str(d['posts']))
        self.assertEqual(APIClient().get('/api/users/me/export/').status_code, 401)

    def test_delete_account_removes_everything_including_files(self):
        a, b = self.make_user('amy'), self.make_user('bob')
        self.befriend(a, b)
        ca, cb = self.client_for(a), self.client_for(b)
        ca.patch('/api/users/me/', {'avatar': png()}, format='multipart')
        p = ca.post('/api/posts/', {'content': 'to be erased', 'media': [png()]}, format='multipart').data
        path = PostMedia.objects.get(pk=p['media'][0]['id']).file.path
        avatar_path = User.objects.get(pk=a.pk).avatar.path
        cb.post(f'/api/posts/{p["id"]}/comments/', {'content': 'bob replies'}, format='json')
        ca.post('/api/stories/', {'media': png()}, format='multipart')
        self.assertTrue(os.path.exists(path) and os.path.exists(avatar_path))

        self.assertEqual(ca.delete('/api/users/me/', {'password': 'wrong'}, format='json').status_code, 400)
        self.assertTrue(User.objects.filter(pk=a.pk).exists())
        self.assertEqual(ca.delete('/api/users/me/', {'password': 'pass-12345-xyz'}, format='json').status_code, 204)

        self.assertFalse(User.objects.filter(pk=a.pk).exists())
        self.assertFalse(Post.objects.filter(pk=p['id']).exists())
        self.assertFalse(os.path.exists(path))
        self.assertFalse(os.path.exists(avatar_path))
        self.assertEqual(cb.get('/api/users/amy/').status_code, 404)
        self.assertEqual(cb.get('/api/friends/').data['results'], [])
        self.assertEqual(APIClient().post('/api/auth/login/', {'login': 'amy', 'password': 'pass-12345-xyz'}, format='json').status_code, 401)

    def test_cannot_orphan_a_community_or_delete_superuser(self):
        a, b = self.make_user('amy'), self.make_user('bob')
        ca, cb = self.client_for(a), self.client_for(b)
        g = ca.post('/api/groups/', {'name': 'Keep me alive', 'privacy': 'public'}, format='multipart').data
        cb.post(f'/api/groups/{g["id"]}/join/')
        r = ca.delete('/api/users/me/', {'password': 'pass-12345-xyz'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('only admin', r.data['detail'])
        ca.post(f'/api/groups/{g["id"]}/members/{b.pk}/role/', {'role': 'admin'}, format='json')
        self.assertEqual(ca.delete('/api/users/me/', {'password': 'pass-12345-xyz'}, format='json').status_code, 204)
        grp = Group.objects.get(pk=g['id'])                                           # group survives its creator
        self.assertIsNone(grp.created_by)
        self.assertEqual(cb.get(f'/api/groups/{g["id"]}/').data['created_by'], None)
        root = User.objects.create_superuser('root', 'r@example.com', 'root-pass-12345')
        self.assertEqual(self.client_for(root).delete('/api/users/me/', {'password': 'root-pass-12345'}, format='json').status_code, 400)
