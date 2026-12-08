"""The upload validator knows four kinds of file (image, video, audio, document) and every caller opts in to the ones it
wants, so supporting mp3 or PDF in the platform does not open any existing endpoint to them."""
import io
import zipfile

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from apps.core.uploads import MAX_AUDIO, MAX_DOCUMENT, classify_upload

from .base import Base, mp4, png


def upload(name, data):
    return SimpleUploadedFile(name, data)


def office(name, member):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr(member, '<x/>')
    return upload(name, buf.getvalue())


AUDIO = {
    'song.mp3': b'ID3\x04\x00\x00\x00\x00\x00\x00' + b'\x00' * 32,
    'frame.mp3': b'\xff\xfb\x90\x64' + b'\x00' * 32,
    'voice.m4a': b'\x00\x00\x00\x20ftypM4A ' + b'\x00' * 32,
    'clip.ogg': b'OggS\x00\x02' + b'\x00' * 32,
    'tone.wav': b'RIFF\x24\x00\x00\x00WAVEfmt ' + b'\x00' * 32,
}


class AudioTests(SimpleTestCase):
    def test_each_audio_format_is_recognised_by_its_content(self):
        for name, data in AUDIO.items():
            self.assertEqual(classify_upload(upload(name, data), allow={'audio'}), 'audio', name)

    def test_audio_with_the_wrong_content_is_refused(self):
        for name in AUDIO:
            with self.assertRaises(ValidationError, msg=name):
                classify_upload(upload(name, b'this is not audio at all'), allow={'audio'})

    def test_a_renamed_file_is_not_audio(self):
        with self.assertRaises(ValidationError):
            classify_upload(upload('song.mp3', b'\x89PNG\r\n\x1a\n' + b'\x00' * 32), allow={'audio'})

    def test_size_cap(self):
        big = SimpleUploadedFile('big.mp3', b'ID3' + b'\x00' * MAX_AUDIO)
        with self.assertRaisesMessage(ValidationError, '20 MB'):
            classify_upload(big, allow={'audio'})


class DocumentTests(SimpleTestCase):
    def test_pdf_and_text(self):
        self.assertEqual(classify_upload(upload('a.pdf', b'%PDF-1.7\n...'), allow={'document'}), 'document')
        self.assertEqual(classify_upload(upload('a.txt', 'héllo\nworld'.encode()), allow={'document'}), 'document')

    def test_office_files_must_really_be_that_format(self):
        for name, member in (('a.docx', 'word/document.xml'), ('a.xlsx', 'xl/workbook.xml'), ('a.pptx', 'ppt/presentation.xml')):
            self.assertEqual(classify_upload(office(name, member), allow={'document'}), 'document', name)
        with self.assertRaises(ValidationError):       # a zip, but of the wrong kind
            classify_upload(office('a.docx', 'xl/workbook.xml'), allow={'document'})
        with self.assertRaises(ValidationError):       # not a zip at all
            classify_upload(upload('a.docx', b'plain text'), allow={'document'})

    def test_refused_content(self):
        for name, data in (('a.pdf', b'<html>not a pdf</html>'), ('a.txt', b'text\x00with a null byte'), ('a.txt', b'\xff\xfe\xfa not utf-8')):
            with self.assertRaises(ValidationError, msg=name):
                classify_upload(upload(name, data), allow={'document'})

    def test_scripts_and_markup_are_never_a_document(self):
        for name in ('a.html', 'a.svg', 'a.js', 'a.exe', 'a.php'):
            with self.assertRaises(ValidationError, msg=name):
                classify_upload(upload(name, b'<script>alert(1)</script>'), allow={'document', 'audio', 'image', 'video'})

    def test_size_cap(self):
        with self.assertRaisesMessage(ValidationError, '25 MB'):
            classify_upload(SimpleUploadedFile('big.txt', b'a' * (MAX_DOCUMENT + 1)), allow={'document'})


class CallersOptInTests(SimpleTestCase):
    def test_default_is_still_images_and_video_only(self):
        for name, data in (('a.mp3', AUDIO['song.mp3']), ('a.pdf', b'%PDF-1.7'), ('a.txt', b'hello')):
            with self.assertRaises(ValidationError, msg=name):
                classify_upload(upload(name, data))
        with self.assertRaises(ValidationError):
            classify_upload(upload('a.mp3', AUDIO['song.mp3']), allow_video=False)

    def test_existing_wording_is_unchanged(self):
        with self.assertRaisesMessage(ValidationError, 'Unsupported file type. Use JPG, PNG, GIF, WebP, MP4, MOV or WebM.'):
            classify_upload(upload('a.zip', b'PK'))
        with self.assertRaisesMessage(ValidationError, 'Unsupported file type. Use JPG, PNG, GIF, WebP.'):
            classify_upload(upload('a.zip', b'PK'), allow_video=False)

    def test_a_caller_naming_more_kinds_lists_them(self):
        with self.assertRaisesMessage(ValidationError, 'MP3, M4A, OGG, WAV, PDF, DOCX, XLSX, PPTX or TXT'):
            classify_upload(upload('a.zip', b'PK'), allow={'audio', 'document'})


class NoEndpointAcceptsThemYetTests(Base):
    """Post and story uploads call classify_upload with the default, so audio and documents are still refused there."""

    def test_posts_still_refuse_audio_and_documents(self):
        amy = self.client_for(self.make_user('amy'))
        for name, data in (('song.mp3', AUDIO['song.mp3']), ('paper.pdf', b'%PDF-1.7 ...')):
            r = amy.post('/api/posts/', {'content': 'x', 'media': [upload(name, data)]}, format='multipart')
            self.assertEqual(r.status_code, 400, name)

    def test_posts_still_accept_images_and_video(self):
        amy = self.client_for(self.make_user('amy'))
        r = amy.post('/api/posts/', {'content': 'x', 'media': [png(), mp4()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
