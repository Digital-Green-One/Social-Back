"""WebRTC call signalling over the live socket. Media is peer to peer; these tests cover the introduction and relay:
who may call whom, that only one of the callee's tabs connects, that frames are validated and only travel between the
two linked tabs, and what happens when a socket disappears."""
import base64
import hashlib
import hmac
import time
from unittest import mock

from asgiref.sync import sync_to_async
from django.test import override_settings
from rest_framework.test import APIClient

from .base import Base
from .test_live import LiveBase, rest


class CallTests(LiveBase):
    async def conv(self, a=None, b=None):
        a, b = a or self.amy, b or self.bob
        return (await sync_to_async(lambda: rest(a).post('/api/chat/conversations/', {'user_id': b.pk}, format='json').data)())['id']

    async def ring(self, media='video'):
        """amy calls bob who has two tabs open; cat is a bystander. Returns everything the tests need."""
        conv = await self.conv()
        amy, bob1, bob2, cat = (await self.login(self.amy), await self.login(self.bob), await self.login(self.bob), await self.login(self.cat))
        await amy.send_json_to({'type': 'call.invite', 'conversation_id': conv, 'media': media})
        ringing = await amy.receive_json_from()
        self.assertEqual((ringing['type'], ringing['conversation_id'], ringing['media']), ('call.ringing', conv, media))
        return conv, ringing['call_id'], amy, bob1, bob2, cat

    async def test_invite_rings_every_tab_of_the_callee_and_nobody_else(self):
        conv, cid, amy, bob1, bob2, cat = await self.ring()
        for tab in (bob1, bob2):
            ev = await tab.receive_json_from()
            self.assertEqual((ev['type'], ev['call_id'], ev['conversation_id'], ev['media'], ev['caller']['username']),
                             ('call.incoming', cid, conv, 'video', 'amy'))
        self.assertTrue(await cat.receive_nothing(timeout=0.3))
        self.assertTrue(await amy.receive_nothing(timeout=0.1))

    async def test_first_tab_to_accept_wins_and_only_it_negotiates(self):
        conv, cid, amy, bob1, bob2, cat = await self.ring()
        await bob1.receive_json_from(); await bob2.receive_json_from()
        await bob1.send_json_to({'type': 'call.accept', 'call_id': cid})
        self.assertEqual(await amy.receive_json_from(), {'type': 'call.accepted', 'call_id': cid})
        self.assertEqual(await bob2.receive_json_from(), {'type': 'call.ended', 'call_id': cid, 'reason': 'answered_elsewhere'})
        # the other tab can no longer accept it
        await bob2.send_json_to({'type': 'call.accept', 'call_id': cid})
        self.assertTrue(await amy.receive_nothing(timeout=0.3))
        # offer / answer / candidate travel between amy and bob1 only
        offer = {'kind': 'offer', 'sdp': 'v=0 fake'}
        await amy.send_json_to({'type': 'call.signal', 'call_id': cid, 'data': offer})
        self.assertEqual(await bob1.receive_json_from(), {'type': 'call.signal', 'call_id': cid, 'data': offer})
        await bob1.send_json_to({'type': 'call.signal', 'call_id': cid, 'data': {'kind': 'answer', 'sdp': 'v=0 answer'}})
        self.assertEqual((await amy.receive_json_from())['data']['kind'], 'answer')
        await amy.send_json_to({'type': 'call.signal', 'call_id': cid, 'data': {'kind': 'candidate', 'candidate': 'candidate:1 1 udp 1 1.2.3.4 5 typ host', 'sdpMid': '0', 'sdpMLineIndex': 0}})
        self.assertEqual((await bob1.receive_json_from())['data']['candidate'][:11], 'candidate:1')
        self.assertTrue(await bob2.receive_nothing(timeout=0.3))
        self.assertTrue(await cat.receive_nothing(timeout=0.1))

    async def test_strangers_cannot_inject_or_hijack_a_call(self):
        conv, cid, amy, bob1, bob2, cat = await self.ring()
        await bob1.receive_json_from(); await bob2.receive_json_from()
        await bob1.send_json_to({'type': 'call.accept', 'call_id': cid})
        await amy.receive_json_from(); await bob2.receive_json_from()
        for frame in ({'type': 'call.accept', 'call_id': cid}, {'type': 'call.reject', 'call_id': cid}, {'type': 'call.end', 'call_id': cid},
                      {'type': 'call.signal', 'call_id': cid, 'data': {'kind': 'offer', 'sdp': 'evil'}}):
            await cat.send_json_to(frame)
        self.assertTrue(await amy.receive_nothing(timeout=0.3))
        self.assertTrue(await bob1.receive_nothing(timeout=0.1))

    async def test_signals_are_whitelisted_and_size_limited(self):
        conv, cid, amy, bob1, bob2, cat = await self.ring()
        await bob1.receive_json_from(); await bob2.receive_json_from()
        await bob1.send_json_to({'type': 'call.accept', 'call_id': cid}); await amy.receive_json_from(); await bob2.receive_json_from()
        for bad in ({'kind': 'offer', 'sdp': 'x' * 70_000}, {'kind': 'offer'}, {'kind': 'script', 'sdp': 'x'}, 'text', None,
                    {'kind': 'candidate', 'candidate': 'c', 'sdpMLineIndex': 'zero'}, {'kind': 'candidate', 'candidate': 'c', 'sdpMLineIndex': True}):
            await amy.send_json_to({'type': 'call.signal', 'call_id': cid, 'data': bad})
        self.assertTrue(await bob1.receive_nothing(timeout=0.3))
        # extra fields are stripped, not forwarded
        await amy.send_json_to({'type': 'call.signal', 'call_id': cid, 'data': {'kind': 'offer', 'sdp': 'v=0', 'x': '<script>'}, 'extra': 1})
        self.assertEqual((await bob1.receive_json_from())['data'], {'kind': 'offer', 'sdp': 'v=0'})

    async def test_decline_tells_caller_and_stops_other_tabs(self):
        conv, cid, amy, bob1, bob2, cat = await self.ring()
        await bob1.receive_json_from(); await bob2.receive_json_from()
        await bob1.send_json_to({'type': 'call.reject', 'call_id': cid})
        self.assertEqual(await amy.receive_json_from(), {'type': 'call.ended', 'call_id': cid, 'reason': 'declined'})
        self.assertEqual((await bob2.receive_json_from())['reason'], 'handled_elsewhere')

    async def test_busy_reason_is_passed_but_free_text_is_not(self):
        conv, cid, amy, bob1, bob2, cat = await self.ring()
        await bob1.receive_json_from(); await bob2.receive_json_from()
        await bob1.send_json_to({'type': 'call.reject', 'call_id': cid, 'reason': 'busy'})
        self.assertEqual((await amy.receive_json_from())['reason'], 'busy')
        with mock.patch('apps.chat.calls.INVITE_MIN_INTERVAL', 0):
            await amy.send_json_to({'type': 'call.invite', 'conversation_id': conv, 'media': 'audio'})
            cid2 = (await amy.receive_json_from())['call_id']
            await bob1.receive_json_from(); await bob2.receive_json_from()
            await bob2.send_json_to({'type': 'call.reject', 'call_id': cid2, 'reason': '<script>alert(1)</script>'})
        self.assertEqual((await amy.receive_json_from())['reason'], 'declined')

    async def test_caller_cancel_stops_ringing_everywhere(self):
        conv, cid, amy, bob1, bob2, cat = await self.ring()
        await bob1.receive_json_from(); await bob2.receive_json_from()
        await amy.send_json_to({'type': 'call.end', 'call_id': cid})
        for tab in (bob1, bob2):
            self.assertEqual(await tab.receive_json_from(), {'type': 'call.ended', 'call_id': cid, 'reason': 'cancelled'})

    async def test_caller_socket_dropping_while_ringing_cancels(self):
        conv, cid, amy, bob1, bob2, cat = await self.ring()
        await bob1.receive_json_from(); await bob2.receive_json_from()
        await amy.disconnect()
        for tab in (bob1, bob2):
            self.assertEqual((await tab.receive_json_from())['reason'], 'cancelled')

    async def test_connected_call_survives_a_socket_drop_and_hangup_reaches_peer(self):
        conv, cid, amy, bob1, bob2, cat = await self.ring()
        await bob1.receive_json_from(); await bob2.receive_json_from()
        await bob1.send_json_to({'type': 'call.accept', 'call_id': cid}); await amy.receive_json_from(); await bob2.receive_json_from()
        await bob2.disconnect()                    # an unrelated tab closing changes nothing
        self.assertTrue(await amy.receive_nothing(timeout=0.3))
        await amy.send_json_to({'type': 'call.end', 'call_id': cid})
        self.assertEqual(await bob1.receive_json_from(), {'type': 'call.ended', 'call_id': cid, 'reason': 'hangup'})
        # nothing is left behind: a late signal for the ended call goes nowhere
        await bob1.send_json_to({'type': 'call.signal', 'call_id': cid, 'data': {'kind': 'offer', 'sdp': 'late'}})
        self.assertTrue(await amy.receive_nothing(timeout=0.3))

    async def test_connected_call_is_not_ended_when_one_side_socket_drops(self):
        conv, cid, amy, bob1, bob2, cat = await self.ring()
        await bob1.receive_json_from(); await bob2.receive_json_from()
        await bob1.send_json_to({'type': 'call.accept', 'call_id': cid}); await amy.receive_json_from(); await bob2.receive_json_from()
        await amy.disconnect()                     # e.g. the token expired; media is peer to peer and carries on
        self.assertTrue(await bob1.receive_nothing(timeout=0.3))

    async def test_cannot_call_without_a_conversation_or_through_a_block(self):
        conv = await self.conv()
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        with mock.patch('apps.chat.calls.INVITE_MIN_INTERVAL', 0):
            await cat.send_json_to({'type': 'call.invite', 'conversation_id': conv, 'media': 'audio'})   # not in it
            self.assertEqual(await cat.receive_json_from(), {'type': 'call.ended', 'call_id': None, 'reason': 'unavailable'})
            await sync_to_async(lambda: rest(self.bob).post('/api/users/amy/block/'))()
            await amy.send_json_to({'type': 'call.invite', 'conversation_id': conv, 'media': 'audio'})   # blocked
            self.assertEqual((await amy.receive_json_from())['reason'], 'unavailable')
            for bad in ({'conversation_id': conv, 'media': 'screen'}, {'conversation_id': 'x', 'media': 'audio'}, {'media': 'audio'}):
                await amy.send_json_to({'type': 'call.invite', **bad})
        self.assertTrue(await bob.receive_nothing(timeout=0.3))

    async def test_one_call_at_a_time_and_invites_are_rate_limited(self):
        conv = await self.conv()
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        await amy.send_json_to({'type': 'call.invite', 'conversation_id': conv, 'media': 'audio'})
        await amy.receive_json_from(); await bob.receive_json_from()
        await amy.send_json_to({'type': 'call.invite', 'conversation_id': conv, 'media': 'audio'})   # too soon: dropped
        self.assertTrue(await bob.receive_nothing(timeout=0.3))
        with mock.patch('apps.chat.calls.INVITE_MIN_INTERVAL', 0):
            await amy.send_json_to({'type': 'call.invite', 'conversation_id': conv, 'media': 'video'})
            self.assertEqual((await amy.receive_json_from())['reason'], 'busy')
        self.assertTrue(await bob.receive_nothing(timeout=0.2))


class IceServersTests(Base):
    """GET /api/chat/ice-servers/: STUN always, TURN only when configured, with expiring HMAC credentials."""

    def setUp(self):
        self.u = self.make_user('uma')

    def test_requires_login(self):
        self.assertEqual(APIClient().get('/api/chat/ice-servers/').status_code, 401)

    @override_settings(STUN_URLS=['stun:stun.example.org:3478'], TURN_URLS=[], TURN_SECRET='')
    def test_stun_only_by_default(self):
        d = self.client_for(self.u).get('/api/chat/ice-servers/').data
        self.assertEqual(d['ice_servers'], [{'urls': ['stun:stun.example.org:3478']}])

    @override_settings(TURN_URLS=['turn:relay.example.org:3478?transport=udp'], TURN_SECRET='s3cret', TURN_TTL=600)
    def test_turn_credentials_are_time_limited_and_match_the_coturn_format(self):
        before = int(time.time())
        turn = self.client_for(self.u).get('/api/chat/ice-servers/').data['ice_servers'][-1]
        expiry, user_id = turn['username'].split(':')
        self.assertEqual(user_id, str(self.u.pk))
        self.assertTrue(before + 600 <= int(expiry) <= before + 602)
        expected = base64.b64encode(hmac.new(b's3cret', turn['username'].encode(), hashlib.sha1).digest()).decode()
        self.assertEqual(turn['credential'], expected)
        self.assertNotIn('s3cret', str(turn))                       # the shared secret itself is never returned
        self.assertEqual(turn['urls'], ['turn:relay.example.org:3478?transport=udp'])

    @override_settings(TURN_URLS=['turn:relay.example.org:3478'], TURN_SECRET='')
    def test_turn_is_omitted_without_a_secret(self):
        servers = self.client_for(self.u).get('/api/chat/ice-servers/').data['ice_servers']
        self.assertTrue(all('credential' not in s for s in servers))
