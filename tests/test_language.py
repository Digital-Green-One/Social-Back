"""Language: a person can choose Bangla; their notifications (and digest lines) then read in Bangla. English stays the default."""
from apps.notifications.models import Notification
from apps.notifications.digest import compose

from .base import Base


class LanguageTests(Base):
    def setUp(self):
        self.amy, self.bob = self.make_user('amy'), self.make_user('bob')
        self.ca, self.cb = self.client_for(self.amy), self.client_for(self.bob)

    def test_english_is_the_default_and_the_choice_is_kept_and_checked(self):
        self.assertEqual(self.cb.get('/api/users/me/').data['language'], 'en')
        self.assertEqual(self.cb.patch('/api/users/me/', {'language': 'bn'}, format='json').status_code, 200)
        self.assertEqual(self.cb.get('/api/users/me/').data['language'], 'bn')
        self.assertEqual(self.cb.patch('/api/users/me/', {'language': 'fr'}, format='json').status_code, 400)
        self.assertEqual(self.cb.get('/api/users/me/').data['language'], 'bn')
        self.assertEqual(self.cb.patch('/api/users/me/', {'language': 'en'}, format='json').status_code, 200)

    def note(self, verb, **kw):
        return Notification.objects.create(recipient=self.bob, actor=self.amy, verb=verb, **kw)

    def test_notifications_come_in_the_readers_language(self):
        self.note('follow')
        first = lambda: self.cb.get('/api/notifications/').data['results'][0]['message']
        self.assertEqual(first(), f'{self.amy.full_name} started following you')
        self.cb.patch('/api/users/me/', {'language': 'bn'}, format='json')
        self.assertEqual(first(), f'{self.amy.full_name} আপনাকে অনুসরণ করা শুরু করেছেন')
        self.cb.patch('/api/users/me/', {'language': 'en'}, format='json')
        self.assertEqual(first(), f'{self.amy.full_name} started following you')

    def test_every_verb_has_bangla_wording_and_calls_name_the_place(self):
        from apps.notifications.bn import BN_VERBS
        self.assertEqual(set(BN_VERBS), set(Notification.VERBS))               # a new verb must not be forgotten
        from apps.chat.models import Conversation
        conv = Conversation.objects.create(kind=Conversation.GROUP, name='Weekend trip', created_by=self.amy)
        n = self.note('group_call', conversation=conv)
        self.assertEqual(n.message_for('bn'), f'{self.amy.full_name} Weekend trip-এ কল শুরু করেছেন')
        self.assertEqual(n.message_for('en'), f'{self.amy.full_name} started a call in Weekend trip')
        self.assertTrue(all(isinstance(self.note(v).message_for('bn'), str) for v in Notification.VERBS if v not in ('group_call', 'chat_added')))

    def test_the_digest_lines_follow_the_language_too(self):
        n = self.note('follow')
        self.bob.language = 'bn'
        subject, body = compose(self.bob, [n], [])
        self.assertIn('আপনাকে অনুসরণ করা শুরু করেছেন', body)
        self.bob.language = 'en'
        self.assertIn('started following you', compose(self.bob, [n], [])[1])
