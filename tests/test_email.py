"""Email is optional: with no credentials nothing is sent and everything works; with credentials there are verification links,
a listing gate for unverified accounts, and digest emails about what is still unread."""
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts import emailtokens
from apps.accounts.models import User
from apps.chat.models import Message
from apps.friends.services import block_user
from apps.notifications import digest
from apps.notifications.models import Notification

from .base import Base, png

ON = override_settings(EMAIL_ENABLED=True, EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
REGISTER = {'username': 'newbie', 'email': 'newbie@example.com', 'first_name': 'New', 'last_name': 'Bie', 'password': 'a-strong-pass-9911'}


class WithoutCredentialsTests(Base):
    """The default: no EMAIL_HOST / user / password in the environment."""

    def test_signing_up_sends_nothing_and_still_works(self):
        r = APIClient().post('/api/auth/register/', REGISTER, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(len(mail.outbox), 0)
        me = self.client_for(User.objects.get(username='newbie')).get('/api/users/me/').data
        self.assertEqual((me['email_verified'], me['can_verify_email'], me['email_notifications']), (False, False, True))

    def test_an_unverified_member_can_sell_when_email_is_not_set_up(self):
        r = self.client_for(self.make_user('amy')).post('/api/marketplace/listings/', {
            'title': 'Bike', 'price': '10', 'category': 'Sports', 'condition': 'good', 'description': 'x', 'media': [png()]}, format='multipart')
        self.assertEqual(r.status_code, 201)

    def test_resend_says_so_plainly(self):
        r = self.client_for(self.make_user('amy')).post('/api/auth/verify-email/resend/')
        self.assertEqual((r.status_code, 'not set up' in r.data['detail']), (400, True))

    def test_the_digest_command_sends_nothing_and_leaves_everything_as_it_was(self):
        amy, bob = self.make_user('amy', email_verified=True), self.make_user('bob')
        n = Notification.objects.create(recipient=amy, actor=bob, verb='follow')
        Notification.objects.filter(pk=n.pk).update(created_at=timezone.now() - timedelta(hours=1))
        out = StringIO()
        call_command('send_notification_emails', stdout=out)
        self.assertIn('not set up', out.getvalue())
        self.assertEqual(len(mail.outbox), 0)
        n.refresh_from_db()
        amy.refresh_from_db()
        self.assertEqual((n.emailed_at, amy.last_digest_at), (None, None))

    def test_the_password_reset_email_still_goes_to_the_console_backend_in_development(self):
        self.make_user('amy')
        r = APIClient().post('/api/auth/password-reset/', {'email': 'amy@example.com'}, format='json')
        self.assertEqual((r.status_code, len(mail.outbox)), (204, 1))


@ON
class VerificationTests(Base):
    def test_signing_up_emails_a_verification_link(self):
        self.assertEqual(APIClient().post('/api/auth/register/', REGISTER, format='json').status_code, 201)
        self.assertEqual(len(mail.outbox), 1)
        m = mail.outbox[0]
        self.assertEqual(m.to, ['newbie@example.com'])
        self.assertIn('http://localhost:3000/verify-email?token=', m.body)

    def test_a_mail_server_problem_does_not_fail_the_sign_up(self):
        with mock.patch('apps.core.mail.EmailMultiAlternatives.send', side_effect=OSError('smtp down')), self.assertLogs('apps.mail', 'WARNING'):
            r = APIClient().post('/api/auth/register/', REGISTER, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertTrue(User.objects.filter(username='newbie').exists())

    def test_the_link_verifies_the_address_without_logging_in(self):
        amy = self.make_user('amy')
        r = APIClient().post('/api/auth/verify-email/', {'token': emailtokens.verify_token(amy)}, format='json')
        self.assertEqual(r.status_code, 204)
        amy.refresh_from_db()
        self.assertTrue(amy.email_verified)
        again = APIClient().post('/api/auth/verify-email/', {'token': emailtokens.verify_token(amy)}, format='json')
        self.assertEqual(again.status_code, 204, 'opening the link twice is fine')

    def test_bad_expired_and_foreign_tokens_are_refused(self):
        amy = self.make_user('amy')
        c = APIClient()
        for token in ('', 'junk', emailtokens.verify_token(amy)[:-3] + 'abc', emailtokens.unsubscribe_token(amy)):
            self.assertEqual(c.post('/api/auth/verify-email/', {'token': token}, format='json').status_code, 400, token)
        old = timezone.now() - timedelta(days=4)
        with mock.patch('django.core.signing.time.time', return_value=old.timestamp()):
            stale = emailtokens.verify_token(amy)
        self.assertEqual(c.post('/api/auth/verify-email/', {'token': stale}, format='json').status_code, 400)
        amy.refresh_from_db()
        self.assertFalse(amy.email_verified)

    def test_a_link_for_a_deactivated_account_does_nothing(self):
        amy = self.make_user('amy', is_active=False)
        self.assertEqual(APIClient().post('/api/auth/verify-email/', {'token': emailtokens.verify_token(amy)}, format='json').status_code, 400)

    def test_resend_sends_a_fresh_link_and_does_nothing_for_a_verified_account(self):
        amy = self.make_user('amy')
        c = self.client_for(amy)
        self.assertEqual(c.post('/api/auth/verify-email/resend/').status_code, 204)
        self.assertEqual(len(mail.outbox), 1)
        User.objects.filter(pk=amy.pk).update(email_verified=True)
        amy.refresh_from_db()
        self.assertEqual(self.client_for(amy).post('/api/auth/verify-email/resend/').status_code, 204)
        self.assertEqual(len(mail.outbox), 1)

    def test_me_tells_the_page_when_to_ask_for_verification(self):
        me = self.client_for(self.make_user('amy')).get('/api/users/me/').data
        self.assertEqual((me['can_verify_email'], me['email_verified']), (True, False))

    def test_selling_needs_a_verified_address_once_email_is_on(self):
        body = {'title': 'Bike', 'price': '10', 'category': 'Sports', 'condition': 'good', 'description': 'x'}
        amy = self.make_user('amy')
        blocked = self.client_for(amy).post('/api/marketplace/listings/', {**body, 'media': [png()]}, format='multipart')
        self.assertEqual(blocked.status_code, 403)
        self.assertIn('verify', blocked.data['detail'].lower())
        User.objects.filter(pk=amy.pk).update(email_verified=True)
        amy.refresh_from_db()
        ok = self.client_for(amy).post('/api/marketplace/listings/', {**body, 'media': [png()]}, format='multipart')
        self.assertEqual(ok.status_code, 201)

    def test_existing_accounts_were_verified_by_the_migration_so_nobody_is_locked_out(self):
        from importlib import import_module
        from django.apps import apps as registry
        amy = self.make_user('amy')
        self.assertFalse(amy.email_verified)
        import_module('apps.accounts.migrations.0002_email').verify_existing_accounts(registry, None)
        amy.refresh_from_db()
        self.assertTrue(amy.email_verified)


class UnsubscribeTests(Base):
    def test_the_link_turns_digests_off_without_logging_in(self):
        amy = self.make_user('amy')
        r = APIClient().post('/api/auth/unsubscribe/', {'token': emailtokens.unsubscribe_token(amy)}, format='json')
        self.assertEqual(r.status_code, 204)
        amy.refresh_from_db()
        self.assertFalse(amy.email_notifications)

    def test_a_verification_token_cannot_be_used_to_unsubscribe(self):
        amy = self.make_user('amy')
        r = APIClient().post('/api/auth/unsubscribe/', {'token': emailtokens.verify_token(amy)}, format='json')
        self.assertEqual(r.status_code, 400)
        amy.refresh_from_db()
        self.assertTrue(amy.email_notifications)

    def test_the_setting_can_be_changed_in_the_account(self):
        amy = self.make_user('amy')
        c = self.client_for(amy)
        self.assertEqual(c.patch('/api/users/me/', {'email_notifications': False}, format='json').status_code, 200)
        amy.refresh_from_db()
        self.assertFalse(amy.email_notifications)


@ON
class DigestTests(Base):
    def setUp(self):
        self.amy = self.make_user('amy', email_verified=True)
        self.bob, self.cat = self.make_user('bob'), self.make_user('cat')
        self.bc = self.client_for(self.bob)

    def old(self, minutes=30):
        return timezone.now() - timedelta(minutes=minutes)

    def note(self, verb='follow', minutes=30, **kw):
        n = Notification.objects.create(recipient=self.amy, actor=kw.pop('actor', self.bob), verb=verb, **kw)
        Notification.objects.filter(pk=n.pk).update(created_at=self.old(minutes))
        return n

    def message(self, sender=None, to=None, text='hello', minutes=30, conv=None):
        sender, to = sender or self.bob, to or self.amy
        if conv is None:
            conv = self.client_for(sender).post('/api/chat/conversations/', {'user_id': to.pk}, format='json').data['id']
        msg = Message.objects.create(conversation_id=conv, sender=sender, content=text)
        Message.objects.filter(pk=msg.pk).update(created_at=self.old(minutes))
        return conv, msg

    def run_digest(self, **kw):
        result = digest.send_digests(**kw)
        result.pop('skipped', None)        # people with nothing to be told: not interesting here
        return result

    def test_an_unread_notification_is_emailed_once(self):
        n = self.note()
        self.assertEqual(self.run_digest(), {'sent': 1})
        m = mail.outbox[0]
        self.assertEqual((m.to, m.subject), (['amy@example.com'], '1 new notification on Hubbly'))
        self.assertIn('Bob started following you', m.body)
        self.assertIn('http://localhost:3000/notifications', m.body)
        n.refresh_from_db()
        self.assertIsNotNone(n.emailed_at)
        self.assertEqual(self.run_digest(), {}, 'nobody is due again: no second email')
        self.assertEqual(len(mail.outbox), 1)

    def test_every_email_can_be_unsubscribed_from(self):
        self.note()
        self.run_digest()
        m = mail.outbox[0]
        link = emailtokens.unsubscribe_link(self.amy)
        self.assertIn(link, m.body)
        self.assertEqual(m.extra_headers['List-Unsubscribe'], f'<{link}>')

    def test_unread_messages_are_summed_per_sender(self):
        conv, _ = self.message(text='one')
        self.message(text='two', conv=conv)
        self.message(sender=self.cat, text='three')
        self.assertEqual(self.run_digest(), {'sent': 1})
        m = mail.outbox[0]
        self.assertEqual(m.subject, '3 new messages on Hubbly')
        self.assertIn('Bob sent you 2 messages', m.body)
        self.assertIn('Cat sent you 1 message\n', m.body)
        self.assertIn('/messages', m.body)

    def test_notifications_and_messages_share_one_email(self):
        self.note()
        self.message()
        self.run_digest()
        self.assertEqual((len(mail.outbox), mail.outbox[0].subject), (1, '1 new notification and 1 new message on Hubbly'))

    def test_things_that_are_already_read_are_not_mentioned(self):
        n = self.note()
        Notification.objects.filter(pk=n.pk).update(read=True)
        conv, msg = self.message()
        from apps.chat.models import Participant
        Participant.objects.filter(conversation_id=conv, user=self.amy).update(last_read_id=msg.pk)
        self.assertEqual(self.run_digest(), {})
        self.assertEqual(len(mail.outbox), 0)

    def test_what_is_too_fresh_or_too_old_waits_or_is_dropped(self):
        self.note(minutes=2)                       # inside the grace period: they may be about to read it in the app
        self.note(minutes=60 * 30)                 # older than the window: not news any more
        self.message(minutes=1)
        self.assertEqual(self.run_digest(), {})
        later = timezone.now() + timedelta(minutes=20)
        self.assertEqual(self.run_digest(now=later), {'sent': 1}, 'the fresh ones are due once the grace period has passed')
        self.assertEqual(mail.outbox[0].subject, '1 new notification and 1 new message on Hubbly')

    def test_at_most_one_digest_per_hour(self):
        self.note()
        self.run_digest()
        self.note('reaction')
        User.objects.filter(pk=self.amy.pk).update(last_digest_at=timezone.now() - timedelta(minutes=20))
        self.assertEqual(self.run_digest(), {})
        User.objects.filter(pk=self.amy.pk).update(last_digest_at=timezone.now() - timedelta(minutes=90))
        self.assertEqual(self.run_digest(), {'sent': 1})
        self.assertIn('Bob reacted to your post', mail.outbox[-1].body)

    def test_only_people_who_verified_and_did_not_opt_out_are_emailed(self):
        self.note()
        for fields in ({'email_verified': False}, {'email_notifications': False}, {'is_active': False}):
            User.objects.filter(pk=self.amy.pk).update(email_verified=True, email_notifications=True, is_active=True)
            User.objects.filter(pk=self.amy.pk).update(**fields)
            self.assertEqual(self.run_digest(), {}, fields)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_blocked_senders_messages_are_not_mentioned(self):
        self.message()
        block_user(self.amy, self.bob)
        self.assertEqual(self.run_digest(), {})

    def test_group_chat_messages_from_before_joining_are_not_mentioned(self):
        from apps.chat.models import Participant
        conv, first = self.message()
        Participant.objects.filter(conversation_id=conv, user=self.amy).update(history_from_id=first.pk, last_read_id=first.pk)
        self.assertEqual(self.run_digest(), {})
        self.message(conv=conv, text='after')
        self.assertEqual(self.run_digest(), {'sent': 1})

    def test_system_notices_and_my_own_messages_are_not_unread_news(self):
        conv, _ = self.message(text='from bob')
        Message.objects.filter(conversation_id=conv).update(kind=Message.SYSTEM)
        self.message(sender=self.amy, to=self.bob, conv=conv, text='mine')
        self.assertEqual(self.run_digest(), {})

    def test_a_long_list_is_cut_short(self):
        verbs = ['reaction', 'comment', 'reply', 'share', 'friend_request', 'friend_accept', 'group_join_request', 'group_approved',
                 'review', 'listing_sold', 'price_drop', 'follow', 'offer_received', 'offer_accepted']
        for v in verbs:
            self.note(v)
        self.run_digest()
        body = mail.outbox[0].body
        self.assertEqual(mail.outbox[0].subject, '14 new notifications on Hubbly')
        self.assertIn('Bob asked to join your group', body.replace('asked to join your group', 'asked to join your group'))
        self.assertEqual(body.count('\n  - '), 11)
        self.assertIn('...and 4 more', body)

    def test_a_failed_send_changes_nothing_so_the_next_run_tries_again(self):
        n = self.note()
        with mock.patch('apps.core.mail.EmailMultiAlternatives.send', side_effect=OSError('smtp down')), self.assertLogs('apps.mail', 'WARNING'):
            self.assertEqual(self.run_digest(), {'failed': 1})
        n.refresh_from_db()
        self.amy.refresh_from_db()
        self.assertEqual((n.emailed_at, self.amy.last_digest_at), (None, None))
        self.assertEqual(self.run_digest(), {'sent': 1})

    def test_dry_run_counts_and_changes_nothing(self):
        n = self.note()
        out = StringIO()
        call_command('send_notification_emails', '--dry-run', stdout=out)
        self.assertIn('would send 1', out.getvalue())
        n.refresh_from_db()
        self.assertEqual((len(mail.outbox), n.emailed_at), (0, None))

    def test_the_command_sends_when_credentials_are_set(self):
        self.note()
        out = StringIO()
        call_command('send_notification_emails', stdout=out)
        self.assertIn('sent 1', out.getvalue())
        self.assertEqual(len(mail.outbox), 1)

    def test_the_limit_caps_one_run_and_the_rest_wait_for_the_next(self):
        self.note()
        dan = self.make_user('dan', email_verified=True)
        n = Notification.objects.create(recipient=dan, actor=self.bob, verb='follow')
        Notification.objects.filter(pk=n.pk).update(created_at=self.old())
        self.assertEqual(self.run_digest(limit=1), {'sent': 1})
        self.assertEqual(self.run_digest(limit=1), {'sent': 1})
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['amy@example.com', 'dan@example.com'])

    def test_the_cost_of_a_run_does_not_grow_with_the_number_of_notifications(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        for i in range(3):
            self.note('comment')
        with CaptureQueriesContext(connection) as few:
            self.run_digest(dry_run=True)
        for i in range(20):
            self.note('comment')
            self.message(text=f'm{i}')
        with CaptureQueriesContext(connection) as many:
            self.run_digest(dry_run=True)
        self.assertLessEqual(len(many), len(few) + 1, [q['sql'] for q in many.captured_queries])
