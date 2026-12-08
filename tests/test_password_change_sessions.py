"""Changing a password signs out every other device; the one that sent its refresh token stays signed in."""
from rest_framework.test import APIClient

from .base import Base

PASSWORD = 'pass-12345-xyz'


class PasswordChangeSessionTests(Base):
    def login(self, user):
        r = APIClient().post('/api/auth/login/', {'login': user.username, 'password': PASSWORD}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        return r.data

    def refresh(self, token):
        return APIClient().post('/api/auth/refresh/', {'refresh': token}, format='json').status_code

    def change(self, session, **extra):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {session["access"]}')
        return c.post('/api/auth/password/', {'old_password': PASSWORD, 'new_password': 'brand-new-pass-77', **extra}, format='json')

    def test_other_devices_are_signed_out_but_this_one_stays(self):
        amy = self.make_user('amy')
        here, stolen = self.login(amy), self.login(amy)
        self.assertEqual(self.change(here, refresh=here['refresh']).status_code, 204)
        self.assertEqual(self.refresh(stolen['refresh']), 401)
        self.assertEqual(self.refresh(here['refresh']), 200)

    def test_without_a_refresh_token_every_session_is_revoked(self):
        amy = self.make_user('amy')
        here, other = self.login(amy), self.login(amy)
        self.assertEqual(self.change(here).status_code, 204)
        self.assertEqual((self.refresh(here['refresh']), self.refresh(other['refresh'])), (401, 401))

    def test_someone_elses_refresh_token_cannot_be_used_to_stay_signed_in(self):
        amy, bob = self.make_user('amy'), self.make_user('bob')
        here, bobs = self.login(amy), self.login(bob)
        self.assertEqual(self.change(here, refresh=bobs['refresh']).status_code, 204)
        self.assertEqual(self.refresh(here['refresh']), 401)
        self.assertEqual(self.refresh(bobs['refresh']), 200)     # bob is untouched

    def test_a_failed_change_revokes_nothing(self):
        amy = self.make_user('amy')
        s = self.login(amy)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {s["access"]}')
        r = c.post('/api/auth/password/', {'old_password': 'wrong', 'new_password': 'brand-new-pass-77', 'refresh': s['refresh']}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.refresh(s['refresh']), 200)
