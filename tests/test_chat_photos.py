"""Photos in chat: who may send and see them, what is refused, and that camera data and files do not stay behind."""
import io

from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.chat.models import Message

from .base import Base, mp4, png


class ChatPhotoTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = (self.make_user(n) for n in ('amy', 'bob', 'cat'))
        self.ca, self.cb = self.client_for(self.amy), self.client_for(self.bob)
        self.cid = self.ca.post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json').data['id']
        self.url = f'/api/chat/conversations/{self.cid}/messages/'

    def send(self, client=None, **data):
        return (client or self.ca).post(self.url, data, format='multipart')

    def test_a_photo_with_or_without_words(self):
        r = self.send(image=png(), content='The back')
        self.assertEqual((r.status_code, r.data['content']), (201, 'The back'), r.content)
        self.assertTrue(r.data['image'].startswith('/media/chat/'))
        self.assertEqual(self.send(image=png()).status_code, 201)
        self.assertEqual([bool(m['image']) for m in self.cb.get(self.url).data['results']], [True, True])
        self.assertIn('Photo', self.cb.get('/api/chat/conversations/').data['results'][0]['last_message']['content'])
        self.assertIsNone(self.ca.post(self.url, {'content': 'words only'}, format='json').data['image'])

    def test_what_is_refused(self):
        fake = SimpleUploadedFile('x.png', b'not an image', content_type='image/png')
        for bad in ({'image': fake}, {'image': mp4()}, {'content': '  '}, {}):
            self.assertEqual(self.send(**bad).status_code, 400, bad)
        self.assertEqual(self.send(self.client_for(self.cat), image=png()).status_code, 404)      # not in this chat
        self.assertEqual(Message.objects.count(), 0)

    def test_camera_data_is_removed_and_the_file_goes_with_the_message(self):
        exif = Image.Exif(); exif[0x010F] = 'SecretCam'
        buf = io.BytesIO(); Image.new('RGB', (8, 8)).save(buf, 'JPEG', exif=exif)
        self.assertEqual(self.send(image=SimpleUploadedFile('a.jpg', buf.getvalue(), content_type='image/jpeg')).status_code, 201)
        m = Message.objects.get()
        self.assertNotIn(b'SecretCam', m.image.read())
        name = m.image.name
        m.delete()
        self.assertFalse(default_storage.exists(name))
