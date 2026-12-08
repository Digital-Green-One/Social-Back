"""Throttle counters and the login lock can be shared by every worker (Redis), and a Redis outage must not take the API down."""
import logging
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient

from apps.core.cache import ResilientRedisCache
from config.caches import build_caches

from .base import Base

# Nothing listens on port 1, so every operation fails with a real connection error, with no Redis needed.
DEAD = {'default': {'BACKEND': 'apps.core.cache.ResilientRedisCache', 'LOCATION': 'redis://127.0.0.1:1/0',
                    'OPTIONS': {'socket_connect_timeout': 0.2, 'socket_timeout': 0.2}}}


class BuildCachesTests(SimpleTestCase):
    def test_per_process_memory_without_redis(self):
        for env in ({}, {'REDIS_URL': ''}, {'REDIS_URL': '  '}):
            self.assertEqual(build_caches(env), {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})

    def test_redis_when_configured(self):
        c = build_caches({'REDIS_URL': 'redis://redis:6379/0'})['default']
        self.assertEqual((c['BACKEND'], c['LOCATION'], c['KEY_PREFIX']), ('apps.core.cache.ResilientRedisCache', 'redis://redis:6379/0', 'hubbly'))
        self.assertLessEqual(c['OPTIONS']['socket_connect_timeout'], 1)      # an outage must not hang requests


class ResilientCacheTests(SimpleTestCase):
    def setUp(self):
        self.c = ResilientRedisCache('redis://127.0.0.1:1/0', {'OPTIONS': DEAD['default']['OPTIONS']})

    def test_every_operation_degrades_instead_of_raising(self):
        with self.assertLogs('apps.cache', level=logging.WARNING) as logs:
            self.assertEqual(self.c.get('k', 7), 7)
            self.assertIsNone(self.c.set('k', 1, 60))
            self.assertTrue(self.c.add('k', 1, 60))
            self.assertEqual(self.c.incr('k'), 0)
            self.assertFalse(self.c.delete('k'))
        self.assertEqual(len(logs.records), 5)
        self.assertIn('not enforced', logs.output[0])


class ApiKeepsWorkingWithoutRedisTests(Base):
    """Rate limits and the login lock fail open: a dead cache costs protection, not availability."""

    @override_settings(CACHES=DEAD)
    def test_writes_and_sign_in_still_work(self):
        amy = self.make_user('amy')
        with self.assertLogs('apps.cache', level=logging.WARNING):
            r = self.client_for(amy).post('/api/posts/', {'content': 'still here'}, format='json')
            self.assertEqual(r.status_code, 201, r.content)
            login = APIClient().post('/api/auth/login/', {'login': 'amy', 'password': 'pass-12345-xyz'}, format='json')
            self.assertEqual(login.status_code, 200, login.content)
            bad = APIClient().post('/api/auth/login/', {'login': 'amy', 'password': 'wrong'}, format='json')
            self.assertEqual(bad.status_code, 401)

    def test_the_default_cache_in_tests_is_still_local_memory(self):
        cache.set('probe', 1)
        self.assertEqual(cache.get('probe'), 1)
