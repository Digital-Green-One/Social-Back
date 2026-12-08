"""Live push over WebSockets (Channels). The socket only receives; sending stays on REST, so these tests check
that (a) only authenticated, active users get a socket, (b) a pushed message reaches exactly the people in the
conversation, and (c) the privacy rules that guard the REST API also guard the push."""
from datetime import timedelta
from unittest import mock

from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import User
from apps.notifications.services import notify_many
from config.asgi import application

CHANNELS = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
ORIGIN = [(b'origin', b'http://localhost')]


def make(username, **kw):
    return User.objects.create_user(username=username, email=f'{username}@example.com', password='pass-12345-xyz', **kw)


def rest(user):
    c = APIClient()
    c.force_authenticate(user)
    return c


@override_settings(CHANNEL_LAYERS=CHANNELS)
class LiveBase(TransactionTestCase):
    def setUp(self):
        self.amy, self.bob, self.cat = make('amy'), make('bob'), make('cat')

    async def open(self, token, headers=ORIGIN):
        comm = WebsocketCommunicator(application, '/ws/', headers=headers)
        connected, _ = await comm.connect()
        return comm, connected

    async def login(self, user):
        comm, connected = await self.open(str(AccessToken.for_user(user)))
        self.assertTrue(connected)
        await comm.send_json_to({'type': 'auth', 'token': str(AccessToken.for_user(user))})
        self.assertEqual(await comm.receive_json_from(), {'type': 'ready'})
        return comm


class LiveSocketTests(LiveBase):
    async def test_valid_token_gets_ready(self):
        comm = await self.login(self.amy)
        await comm.send_json_to({'type': 'ping'})
        self.assertEqual(await comm.receive_json_from(), {'type': 'pong'})
        await comm.disconnect()

    async def test_bad_first_frames_are_closed(self):
        for frame in ({'type': 'auth', 'token': 'garbage'}, {'type': 'ping'}, {'type': 'auth'}, 'not-an-object'):
            comm, _ = await self.open(None)
            await comm.send_json_to(frame)
            out = await comm.receive_output()
            self.assertEqual((out['type'], out.get('code')), ('websocket.close', 4401), frame)

    async def test_inactive_and_expired_tokens_are_refused(self):
        dead = await sync_to_async(make)('dora', is_active=False)
        comm, _ = await self.open(None)
        await comm.send_json_to({'type': 'auth', 'token': str(AccessToken.for_user(dead))})
        self.assertEqual((await comm.receive_output()).get('code'), 4401)
        expired = AccessToken.for_user(self.amy)
        expired.set_exp(lifetime=-timedelta(minutes=1))
        comm, _ = await self.open(None)
        await comm.send_json_to({'type': 'auth', 'token': str(expired)})
        self.assertEqual((await comm.receive_output()).get('code'), 4401)

    async def test_foreign_origin_is_refused(self):
        comm, connected = await self.open(None, headers=[(b'origin', b'https://evil.example')])
        self.assertFalse(connected)

    async def test_message_reaches_both_participants_and_nobody_else(self):
        conv = (await sync_to_async(lambda: rest(self.amy).post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json').data)())['id']
        amy_tab1, amy_tab2, bob, cat = (await self.login(self.amy), await self.login(self.amy),
                                        await self.login(self.bob), await self.login(self.cat))
        r = await sync_to_async(lambda: rest(self.amy).post(f'/api/chat/conversations/{conv}/messages/', {'content': 'hi bob'}, format='json'))()
        self.assertEqual(r.status_code, 201)
        for comm in (bob, amy_tab1, amy_tab2):  # recipient, and the sender's other tabs
            ev = await comm.receive_json_from()
            self.assertEqual((ev['type'], ev['conversation_id'], ev['message']['content'], ev['message']['id']),
                             ('message', conv, 'hi bob', r.data['id']))
        self.assertTrue(await cat.receive_nothing(timeout=0.3))  # not a participant

    async def test_rejected_message_is_not_pushed(self):
        conv = (await sync_to_async(lambda: rest(self.amy).post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json').data)())['id']
        bob = await self.login(self.bob)
        # blank content fails validation; a stranger gets 404: neither may produce a push
        r1 = await sync_to_async(lambda: rest(self.amy).post(f'/api/chat/conversations/{conv}/messages/', {'content': ' '}, format='json'))()
        r2 = await sync_to_async(lambda: rest(self.cat).post(f'/api/chat/conversations/{conv}/messages/', {'content': 'intruder'}, format='json'))()
        self.assertEqual((r1.status_code, r2.status_code), (400, 404))
        self.assertTrue(await bob.receive_nothing(timeout=0.3))

    async def test_blocked_pair_gets_no_push(self):
        conv = (await sync_to_async(lambda: rest(self.amy).post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json').data)())['id']
        await sync_to_async(lambda: rest(self.bob).post('/api/users/amy/block/'))()
        bob = await self.login(self.bob)
        r = await sync_to_async(lambda: rest(self.amy).post(f'/api/chat/conversations/{conv}/messages/', {'content': 'hello?'}, format='json'))()
        self.assertEqual(r.status_code, 404)
        self.assertTrue(await bob.receive_nothing(timeout=0.3))

    async def test_notification_and_bulk_notification_are_pushed(self):
        bob, cat = await self.login(self.bob), await self.login(self.cat)
        await sync_to_async(lambda: notify_many([self.bob, self.cat], self.amy, 'price_drop'))()
        self.assertEqual(await bob.receive_json_from(), {'type': 'notification'})
        self.assertEqual(await cat.receive_json_from(), {'type': 'notification'})

    async def test_disconnected_user_stops_receiving(self):
        bob = await self.login(self.bob)
        await bob.disconnect()
        await sync_to_async(lambda: notify_many([self.bob], self.amy, 'price_drop'))()  # must not raise


class TypingIndicatorTests(LiveBase):
    """Typing frames go only to the other participant; they reuse the REST rules (participants only, no blocks)."""

    async def conversation(self):
        return (await sync_to_async(lambda: rest(self.amy).post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json').data)())['id']

    async def test_typing_reaches_only_the_other_participant(self):
        conv = await self.conversation()
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        amy_other_tab = await self.login(self.amy)
        await amy.send_json_to({'type': 'typing', 'conversation_id': conv, 'typing': True})
        self.assertEqual(await bob.receive_json_from(),
                         {'type': 'typing', 'conversation_id': conv, 'user_id': self.amy.pk, 'name': 'amy', 'typing': True})
        self.assertTrue(await cat.receive_nothing(timeout=0.3))             # a stranger
        self.assertTrue(await amy.receive_nothing(timeout=0.1))             # not echoed to the typist
        self.assertTrue(await amy_other_tab.receive_nothing(timeout=0.1))   # nor to their other tabs
        await amy.send_json_to({'type': 'typing', 'conversation_id': conv, 'typing': False})  # "stopped" is never throttled
        self.assertFalse((await bob.receive_json_from())['typing'])

    async def test_non_participant_cannot_make_someone_see_typing(self):
        conv = await self.conversation()
        bob, cat = await self.login(self.bob), await self.login(self.cat)
        await cat.send_json_to({'type': 'typing', 'conversation_id': conv, 'typing': True})
        self.assertTrue(await bob.receive_nothing(timeout=0.3))

    async def test_blocked_pair_gets_no_typing(self):
        conv = await self.conversation()
        await sync_to_async(lambda: rest(self.bob).post('/api/users/amy/block/'))()
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        await amy.send_json_to({'type': 'typing', 'conversation_id': conv, 'typing': True})
        self.assertTrue(await bob.receive_nothing(timeout=0.3))

    async def test_flood_is_limited_and_bad_frames_are_ignored(self):
        conv = await self.conversation()
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        for _ in range(5):
            await amy.send_json_to({'type': 'typing', 'conversation_id': conv, 'typing': True})
        self.assertEqual((await bob.receive_json_from())['type'], 'typing')
        self.assertTrue(await bob.receive_nothing(timeout=0.3))  # the other four were dropped
        for bad in ({'type': 'typing'}, {'type': 'typing', 'conversation_id': 'x'}, {'type': 'typing', 'conversation_id': True},
                    {'type': 'typing', 'conversation_id': conv, 'typing': 'yes'}, {'type': 'typing', 'conversation_id': 10 ** 9}):
            await amy.send_json_to(bad)
        self.assertTrue(await bob.receive_nothing(timeout=0.3))
        await amy.send_json_to({'type': 'ping'})
        self.assertEqual(await amy.receive_json_from(), {'type': 'pong'})  # the socket survived the junk


class DeactivatedAccountSocketTests(LiveBase):
    """A deactivated account is refused by REST immediately; its open socket must not keep working for the rest of its token."""

    async def deactivate(self, user):
        await sync_to_async(lambda: User.objects.filter(pk=user.pk).update(is_active=False))()

    async def test_the_socket_is_closed_at_the_next_recheck(self):
        comm = await self.login(self.amy)
        await self.deactivate(self.amy)
        with mock.patch('apps.chat.consumers.ACTIVE_RECHECK', 0):
            await comm.send_json_to({'type': 'ping'})
            out = await comm.receive_output()
        self.assertEqual((out['type'], out.get('code')), ('websocket.close', 4401))

    async def test_an_active_account_keeps_its_socket(self):
        comm = await self.login(self.amy)
        with mock.patch('apps.chat.consumers.ACTIVE_RECHECK', 0):
            await comm.send_json_to({'type': 'ping'})
            self.assertEqual(await comm.receive_json_from(), {'type': 'pong'})
        await comm.disconnect()

    async def test_the_check_is_not_made_on_every_ping(self):
        comm = await self.login(self.amy)
        await self.deactivate(self.amy)
        await comm.send_json_to({'type': 'ping'})        # the default interval has not elapsed since login: no query, a normal pong
        self.assertEqual(await comm.receive_json_from(), {'type': 'pong'})
        await comm.disconnect()
