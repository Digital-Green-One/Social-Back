from io import StringIO

from django.core.management import call_command

from apps.accounts.models import User

from .base import Base


class SeedStaffTests(Base):
    def test_a_seeded_database_gets_only_the_missing_staff_accounts(self):
        self.make_user('alice')
        kept = self.make_user('moderator', is_staff=True)
        for _ in range(2):                                    # a second run changes nothing
            call_command('seed_demo', stdout=StringIO())
        admin = User.objects.get(username='admin')
        self.assertTrue(admin.is_superuser and admin.is_staff and admin.check_password('password123'))
        kept.refresh_from_db()
        self.assertTrue(kept.check_password('pass-12345-xyz') and not kept.is_superuser)
        self.assertEqual(User.objects.filter(username__in=['alice', 'moderator', 'admin']).count(), 3)
