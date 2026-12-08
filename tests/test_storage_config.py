"""The file store is a configuration choice: local disk today, an S3-compatible bucket later, with no code change."""
import importlib.util
import unittest

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import SimpleTestCase, override_settings

from apps.accounts.models import User
from apps.posts.models import PostMedia
from config.storage import build_storages, serves_media_locally

from .base import Base, png

S3_ENV = {'STORAGE_BACKEND': 's3', 'S3_BUCKET': 'hubbly-media'}


class BuildStoragesTests(SimpleTestCase):
    def test_local_is_the_default_and_keeps_media_root_lazy(self):
        for env in ({}, {'STORAGE_BACKEND': ''}, {'STORAGE_BACKEND': 'LOCAL'}):
            storages = build_storages(env)
            self.assertEqual(storages['default'], {'BACKEND': 'django.core.files.storage.FileSystemStorage'})
            self.assertIn('staticfiles', storages)

    def test_s3_needs_a_bucket(self):
        with self.assertRaisesMessage(RuntimeError, 'S3_BUCKET'):
            build_storages({'STORAGE_BACKEND': 's3'})

    def test_unknown_backend_is_refused_rather_than_silently_local(self):
        with self.assertRaisesMessage(RuntimeError, 'STORAGE_BACKEND'):
            build_storages({'STORAGE_BACKEND': 'ftp'})

    def test_s3_minimal(self):
        default = build_storages(S3_ENV)['default']
        self.assertEqual(default['BACKEND'], 'storages.backends.s3.S3Storage')
        self.assertEqual(default['OPTIONS'], {
            'bucket_name': 'hubbly-media', 'location': 'media', 'file_overwrite': False, 'default_acl': None,
            'querystring_auth': False, 'querystring_expire': 3600})

    def test_s3_with_compatible_service_cdn_and_prefix(self):
        env = {**S3_ENV, 'S3_ENDPOINT_URL': 'https://acct.r2.cloudflarestorage.com', 'S3_REGION': 'auto',
               'S3_CUSTOM_DOMAIN': 'cdn.example.com', 'S3_MEDIA_PREFIX': '/uploads/', 'S3_ACCESS_KEY_ID': 'k', 'S3_SECRET_ACCESS_KEY': 's'}
        o = build_storages(env)['default']['OPTIONS']
        self.assertEqual((o['endpoint_url'], o['region_name'], o['custom_domain'], o['location'], o['access_key'], o['secret_key']),
                         ('https://acct.r2.cloudflarestorage.com', 'auto', 'cdn.example.com', 'uploads', 'k', 's'))

    def test_credentials_are_left_out_so_an_iam_role_can_supply_them(self):
        o = build_storages(S3_ENV)['default']['OPTIONS']
        self.assertNotIn('access_key', o)
        self.assertNotIn('secret_key', o)

    def test_signed_urls_for_a_private_bucket(self):
        o = build_storages({**S3_ENV, 'S3_SIGNED_URLS': 'true', 'S3_URL_EXPIRE': '600'})['default']['OPTIONS']
        self.assertEqual((o['querystring_auth'], o['querystring_expire']), (True, 600))

    def test_signed_urls_and_a_public_cdn_host_cannot_be_mixed(self):
        with self.assertRaisesMessage(RuntimeError, 'S3_SIGNED_URLS'):
            build_storages({**S3_ENV, 'S3_SIGNED_URLS': 'true', 'S3_CUSTOM_DOMAIN': 'cdn.example.com'})

    def test_django_only_serves_media_for_the_local_backend(self):
        self.assertTrue(serves_media_locally({}))
        self.assertFalse(serves_media_locally(S3_ENV))

    @unittest.skipUnless(importlib.util.find_spec('storages') and importlib.util.find_spec('boto3'),
                         'django-storages[s3] is not installed here (it is in requirements-prod.txt and in CI)')
    def test_the_options_are_accepted_by_the_real_s3_storage_class(self):
        from storages.backends.s3 import S3Storage
        env = {**S3_ENV, 'S3_ENDPOINT_URL': 'https://minio.local:9000', 'S3_REGION': 'us-east-1',
               'S3_ACCESS_KEY_ID': 'k', 'S3_SECRET_ACCESS_KEY': 's', 'S3_CUSTOM_DOMAIN': 'cdn.example.com'}
        storage = S3Storage(**build_storages(env)['default']['OPTIONS'])
        self.assertEqual(storage.url('posts/a.mp4'), 'https://cdn.example.com/media/posts/a.mp4')


@override_settings(STORAGES={'default': {'BACKEND': 'django.core.files.storage.memory.InMemoryStorage'},
                             'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}})
class NothingDependsOnTheLocalDiskTests(Base):
    """Run the real upload, read and delete paths against a store that has no disk at all. If any code reached for
    MEDIA_ROOT or a file path, these would fail; so a bucket will work the same way."""

    def test_uploads_are_written_to_and_read_from_the_configured_store(self):
        amy = self.make_user('amy')
        post = self.post(amy, 'with a photo', media=[png()])
        media = PostMedia.objects.get(post_id=post['id'])
        self.assertTrue(default_storage.exists(media.file.name))
        self.assertTrue(media.file.name.startswith('posts/'))
        self.assertEqual(post['media'][0]['url'], media.file.url)

    def test_deleting_the_account_deletes_its_files_from_the_store(self):
        amy = self.make_user('amy')
        c = self.client_for(amy)
        self.assertEqual(c.patch('/api/users/me/', {'avatar': png()}, format='multipart').status_code, 200)
        name = User.objects.get(pk=amy.pk).avatar.name
        self.assertTrue(default_storage.exists(name))
        self.assertEqual(c.delete('/api/users/me/', {'password': 'pass-12345-xyz'}, format='json').status_code, 204)
        self.assertFalse(default_storage.exists(name))

    def test_the_store_is_the_one_the_settings_name(self):
        name = default_storage.save('probe.txt', ContentFile(b'x'))
        self.assertEqual(default_storage.open(name).read(), b'x')
