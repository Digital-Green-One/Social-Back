import io

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework.test import APIClient, APITestCase

from apps.accounts.models import User


def png(name='pic.png', size=(8, 8), color='red'):
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, 'PNG')
    return SimpleUploadedFile(name, buf.getvalue(), content_type='image/png')


def mp4(name='clip.mp4'):
    return SimpleUploadedFile(name, b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 64, content_type='video/mp4')


class Base(APITestCase):
    def make_user(self, username, **kw):
        return User.objects.create_user(username=username, email=f'{username}@example.com',
                                        password='pass-12345-xyz', first_name=username.title(), **kw)

    def client_for(self, user):
        c = APIClient()
        c.force_authenticate(user)
        return c

    def befriend(self, a, b):
        ca, cb = self.client_for(a), self.client_for(b)
        r = ca.post('/api/friends/requests/', {'user_id': b.pk}, format='json')
        assert r.status_code == 201, r.content
        cb.post(f'/api/friends/requests/{r.data["request_id"]}/accept/')

    def post(self, user, content='hello', privacy='public', **extra):
        r = self.client_for(user).post('/api/posts/', {'content': content, 'privacy': privacy, **extra}, format='multipart')
        assert r.status_code == 201, r.content
        return r.data
