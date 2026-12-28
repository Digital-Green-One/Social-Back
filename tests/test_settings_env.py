"""The names a .env may use for the secret key, and `*` for CORS."""
import json
import os
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

CODE = ("import json; from config import settings as s; "
        "print(json.dumps([s.SECRET_KEY, s.CORS_ALLOW_ALL_ORIGINS, s.CORS_ALLOWED_ORIGINS]))")
NAMES = ('DJANGO_SECRET_KEY', 'SECRET_KEY', 'CORS_ALLOWED_ORIGINS', 'DEBUG')


def load(**env):
    """Settings in a fresh process; the `test` argument keeps this machine's .env out."""
    clean = {k: v for k, v in os.environ.items() if k not in NAMES}
    return subprocess.run([sys.executable, '-c', CODE, 'test'], cwd=settings.BASE_DIR, env={**clean, **env}, capture_output=True, text=True)


class EnvNamesTests(SimpleTestCase):
    def test_secret_key_names(self):
        for env, expected in (({'DJANGO_SECRET_KEY': 'new'}, 'new'), ({'SECRET_KEY': 'old'}, 'old'),
                              ({'DJANGO_SECRET_KEY': 'new', 'SECRET_KEY': 'old'}, 'new')):
            with self.subTest(env=env):
                out = load(DEBUG='false', **env)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(json.loads(out.stdout)[0], expected)

    def test_no_secret_key_is_refused_outside_debug(self):
        self.assertIn('DJANGO_SECRET_KEY must be set', load(DEBUG='false').stderr)

    def test_cors_star_allows_every_origin_and_a_list_stays_a_list(self):
        self.assertEqual(json.loads(load(CORS_ALLOWED_ORIGINS='*').stdout)[1:], [True, []])
        self.assertEqual(json.loads(load(CORS_ALLOWED_ORIGINS='https://a.example').stdout)[1:], [False, ['https://a.example']])
