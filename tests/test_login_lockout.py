"""Failed sign-ins are counted per account name, so rotating a forged X-Forwarded-For does not help a brute-force script."""
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from rest_framework.settings import api_settings
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from .base import Base

PASSWORD = 'pass-12345-xyz'


class LoginBruteForceTests(Base):
    def setUp(self):
        cache.clear()
        self.amy = self.make_user('amy')

    def tearDown(self):
        cache.clear()

    def attempt(self, login, password, ip):
        return APIClient().post('/api/auth/login/', {'login': login, 'password': password}, format='json',
                                HTTP_X_FORWARDED_FOR=ip).status_code

    @override_settings(LOGIN_FAILURE_LIMIT=3, LOGIN_FAILURE_WINDOW=900)
    def test_rotating_the_source_address_does_not_help(self):
        codes = [self.attempt('amy', 'guess', f'203.0.113.{i}') for i in range(5)]
        self.assertEqual(codes, [401, 401, 401, 429, 429])
        # even the right password is refused while locked, otherwise a correct guess would still get through
        self.assertEqual(self.attempt('amy', PASSWORD, '198.51.100.9'), 429)

    @override_settings(LOGIN_FAILURE_LIMIT=3, LOGIN_FAILURE_WINDOW=900)
    def test_the_lock_is_per_account_and_ignores_letter_case(self):
        self.make_user('bob')
        for i in range(3):
            self.attempt('AMY', 'guess', f'203.0.113.{i}')
        self.assertEqual(self.attempt('amy', 'guess', '203.0.113.50'), 429)
        self.assertEqual(self.attempt('bob', PASSWORD, '203.0.113.50'), 200)

    @override_settings(LOGIN_FAILURE_LIMIT=3, LOGIN_FAILURE_WINDOW=900)
    def test_a_successful_login_resets_the_count(self):
        for _ in range(2):
            self.attempt('amy', 'guess', '203.0.113.1')
        self.assertEqual(self.attempt('amy', PASSWORD, '203.0.113.1'), 200)
        self.assertEqual([self.attempt('amy', 'guess', '203.0.113.1') for _ in range(2)], [401, 401])

    @override_settings(LOGIN_FAILURE_LIMIT=3, LOGIN_FAILURE_WINDOW=900)
    def test_unknown_accounts_are_counted_too_so_the_response_does_not_reveal_which_exist(self):
        codes = [self.attempt('nobody', 'guess', f'203.0.113.{i}') for i in range(4)]
        self.assertEqual(codes, [401, 401, 401, 429])

    def test_trusted_proxy_count_ignores_forged_leading_addresses(self):
        """With NUM_PROXIES=1 only the address the one trusted proxy appended counts: forged entries before it are noise."""
        with mock.patch.object(ScopedRateThrottle, 'THROTTLE_RATES', {'auth': '3/min', 'write': '1000/min', 'group_chat': '1000/min'}), \
                mock.patch.object(api_settings, 'NUM_PROXIES', 1):
            codes = [self.attempt(f'user{i}', 'guess', f'forged-{i}, 192.0.2.7') for i in range(5)]
        self.assertEqual(codes, [401, 401, 401, 429, 429])
