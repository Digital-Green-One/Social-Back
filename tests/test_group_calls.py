"""Group calls: a call room per community Group, peer-to-peer mesh, signalled over the live socket. These tests cover the
roster and the rules around it (who may join, the cap, blocks), the relay, and the nasty timing cases: a stale socket's
late disconnect, a reconnect, the same person on two tabs, and two people joining at the same moment."""
import asyncio
from datetime import timedelta

from asgiref.sync import sync_to_async
from django.test import override_settings
from django.utils import timezone

from apps.chat.models import GroupCallParticipant

from .test_live import LiveBase, make, rest


class GroupCallBase(LiveBase):
    def setUp(self):
        super().setUp()
        self.dan = make('dan')
        self.gid = self._group('public', members=[self.bob, self.cat])

    def _group(self, privacy, members=()):
        gid = rest(self.amy).post('/api/groups/', {'name': f'{privacy} club', 'privacy': privacy}, format='multipart').data['id']
        for m in members:
            rest(m).post(f'/api/groups/{gid}/join/')
        return gid

    async def join(self, comm, media='video', gid=None):
        await comm.send_json_to({'type': 'gcall.join', 'group_id': gid or self.gid, 'media': media})
        return await comm.receive_json_from()

    async def drain(self, *comms, timeout=0.15):
        for c in comms:
            while not await c.receive_nothing(timeout=timeout):
                await c.receive_output()


class GroupCallRulesTests(GroupCallBase):
    async def test_members_join_and_see_the_roster_and_everyone_is_told(self):
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        first = await self.join(amy, 'video')
        self.assertEqual((first['type'], first['group_id'], first['participants']), ('gcall.joined', self.gid, []))
        second = await self.join(bob, 'audio')
        self.assertEqual([(p['user']['username'], p['media']) for p in second['participants']], [('amy', 'video')])
        told = await amy.receive_json_from()
        self.assertEqual((told['type'], told['user']['username'], told['media']), ('gcall.peer_joined', 'bob', 'audio'))
        third = await self.join(cat)
        self.assertEqual(sorted(p['user']['username'] for p in third['participants']), ['amy', 'bob'])
        for older in (amy, bob):
            self.assertEqual((await older.receive_json_from())['user']['username'], 'cat')

    async def test_non_members_and_pending_members_are_refused(self):
        private = await sync_to_async(self._group)('private', members=[self.bob])       # bob's request is only pending
        dan, bob = await self.login(self.dan), await self.login(self.bob)
        self.assertEqual((await self.join(dan))['reason'], 'not_member')               # not in the public group
        self.assertEqual((await self.join(bob, gid=private))['reason'], 'not_member')  # pending, not approved
        self.assertEqual(await sync_to_async(GroupCallParticipant.objects.count)(), 0)

    @override_settings(GROUP_CALL_MAX=2)
    async def test_a_full_room_refuses_and_a_rejoining_member_is_not_counted_twice(self):
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await self.join(amy); await self.join(bob)
        self.assertEqual((await self.join(cat))['reason'], 'full')
        bob2 = await self.login(self.bob)                                               # bob again (another tab): replaces, not a 3rd person
        self.assertEqual((await self.join(bob2))['type'], 'gcall.joined')

    async def test_blocks_keep_two_people_out_of_the_same_room(self):
        await sync_to_async(lambda: rest(self.cat).post('/api/users/bob/block/'))()
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await self.join(bob)
        self.assertEqual((await self.join(cat))['reason'], 'blocked')                  # either direction
        self.assertTrue(await bob.receive_nothing(timeout=0.2))                         # bob is never told
        self.assertEqual((await self.join(amy))['type'], 'gcall.joined')               # amy has no block with anyone

    async def test_state_endpoint_for_members_only_hides_blocked_people(self):
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        await self.join(amy, 'audio'); await self.join(bob, 'video')
        url = f'/api/chat/group-calls/{self.gid}/'
        d = (await sync_to_async(lambda: rest(self.cat).get(url).data)())
        self.assertEqual((d['active'], [(p['user']['username'], p['media']) for p in d['participants']], d['joinable']),
                         (True, [('amy', 'audio'), ('bob', 'video')], True))
        self.assertEqual((await sync_to_async(lambda: rest(self.dan).get(url).status_code)()), 404)      # not a member
        await sync_to_async(lambda: rest(self.cat).post('/api/users/bob/block/'))()
        d = (await sync_to_async(lambda: rest(self.cat).get(url).data)())
        self.assertEqual(([p['user']['username'] for p in d['participants']], d['joinable']), (['amy'], False))


class GroupCallRelayTests(GroupCallBase):
    async def room(self):
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await self.join(amy); await self.join(bob); await self.join(cat)
        await self.drain(amy, bob, cat)
        return amy, bob, cat

    async def test_signals_go_only_to_the_addressed_person_with_the_sender_attached(self):
        amy, bob, cat = await self.room()
        await amy.send_json_to({'type': 'gcall.signal', 'group_id': self.gid, 'to': self.bob.pk, 'data': {'kind': 'offer', 'sdp': 'v=0 x', 'junk': 1}})
        ev = await bob.receive_json_from()
        self.assertEqual((ev['type'], ev['from']['username'], ev['data']), ('gcall.signal', 'amy', {'kind': 'offer', 'sdp': 'v=0 x'}))
        self.assertTrue(await cat.receive_nothing(timeout=0.3))
        self.assertTrue(await amy.receive_nothing(timeout=0.1))

    async def test_outsiders_and_non_roommates_cannot_inject(self):
        amy, bob, cat = await self.room()
        dan = await self.login(self.dan)
        await dan.send_json_to({'type': 'gcall.signal', 'group_id': self.gid, 'to': self.bob.pk, 'data': {'kind': 'offer', 'sdp': 'evil'}})
        await dan.send_json_to({'type': 'gcall.join', 'group_id': self.gid, 'media': 'audio'})       # refused
        await dan.receive_json_from()
        await dan.send_json_to({'type': 'gcall.signal', 'group_id': self.gid, 'to': self.bob.pk, 'data': {'kind': 'offer', 'sdp': 'evil'}})
        for bad in ({'kind': 'offer', 'sdp': 'x' * 70_000}, {'kind': 'nope'}, 'text'):
            await amy.send_json_to({'type': 'gcall.signal', 'group_id': self.gid, 'to': self.bob.pk, 'data': bad})
        await amy.send_json_to({'type': 'gcall.signal', 'group_id': self.gid, 'to': 9999, 'data': {'kind': 'offer', 'sdp': 'v=0'}})
        await amy.send_json_to({'type': 'gcall.signal', 'group_id': self.gid + 1, 'to': self.bob.pk, 'data': {'kind': 'offer', 'sdp': 'v=0'}})
        self.assertTrue(await bob.receive_nothing(timeout=0.3))

    async def test_leave_is_announced_once_and_removes_the_slot(self):
        amy, bob, cat = await self.room()
        await cat.send_json_to({'type': 'gcall.leave', 'group_id': self.gid})
        for peer in (amy, bob):
            self.assertEqual(await peer.receive_json_from(), {'type': 'gcall.peer_left', 'group_id': self.gid, 'user_id': self.cat.pk})
        await cat.send_json_to({'type': 'gcall.leave', 'group_id': self.gid})        # a second leave announces nothing
        self.assertTrue(await amy.receive_nothing(timeout=0.3))
        self.assertEqual(await sync_to_async(GroupCallParticipant.objects.count)(), 2)

    async def test_a_closing_socket_leaves_the_room(self):
        amy, bob, cat = await self.room()
        await bob.disconnect()
        self.assertEqual((await amy.receive_json_from())['type'], 'gcall.peer_left')
        self.assertEqual((await cat.receive_json_from())['user_id'], self.bob.pk)
        self.assertEqual(sorted(await sync_to_async(lambda: list(GroupCallParticipant.objects.values_list('user__username', flat=True)))()), ['amy', 'cat'])

    async def test_a_stale_sockets_late_goodbye_does_not_evict_the_rejoined_person(self):
        amy, bob_old, cat = await self.room()
        bob_new = await self.login(self.bob)                                   # same person, new socket (a reconnect)
        again = await self.join(bob_new)
        self.assertEqual(sorted(p['user']['username'] for p in again['participants']), ['amy', 'cat'])
        # the replaced socket is told to stand down (and must NOT delete the new socket's row)
        self.assertEqual(await bob_old.receive_json_from(), {'type': 'gcall.ended', 'group_id': self.gid, 'reason': 'joined_elsewhere'})
        await self.drain(amy, cat)
        await bob_old.disconnect()                                             # ...and then its connection really closes, late
        self.assertTrue(await amy.receive_nothing(timeout=0.4))                # nobody is told bob left
        self.assertTrue(await cat.receive_nothing(timeout=0.1))
        row = await sync_to_async(lambda: GroupCallParticipant.objects.get(user=self.bob).channel_name)()
        self.assertTrue(row)                                                   # his slot (the new socket's) is still there
        # and relayed frames still reach the NEW socket
        await amy.send_json_to({'type': 'gcall.signal', 'group_id': self.gid, 'to': self.bob.pk, 'data': {'kind': 'offer', 'sdp': 'v=0'}})
        self.assertEqual((await bob_new.receive_json_from())['type'], 'gcall.signal')

    async def test_a_late_disconnect_from_a_replaced_socket_deletes_nothing_and_announces_nothing(self):
        """The old socket is noticed dead only AFTER the same person rejoined on a new one (so it never got the kick)."""
        amy, bob_old, cat = await self.room()
        await sync_to_async(lambda: GroupCallParticipant.objects.filter(user=self.bob).update(channel_name='specific.newer!socket'))()
        await bob_old.disconnect()
        self.assertTrue(await amy.receive_nothing(timeout=0.4))
        self.assertTrue(await cat.receive_nothing(timeout=0.1))
        self.assertEqual(await sync_to_async(lambda: GroupCallParticipant.objects.get(user=self.bob).channel_name)(), 'specific.newer!socket')

    async def test_a_reconnecting_member_updates_everyones_channel_mapping(self):
        amy, bob_old, cat = await self.room()
        await bob_old.disconnect()                                             # the socket drops (e.g. its token expired)
        await self.drain(amy, cat)
        bob_new = await self.login(self.bob)
        await self.join(bob_new)                                               # the client re-sends its join after reconnecting
        for peer in (amy, cat):
            ev = await peer.receive_json_from()
            self.assertEqual((ev['type'], ev['user']['username']), ('gcall.peer_joined', 'bob'))
        await cat.send_json_to({'type': 'gcall.signal', 'group_id': self.gid, 'to': self.bob.pk, 'data': {'kind': 'answer', 'sdp': 'v=0'}})
        self.assertEqual((await bob_new.receive_json_from())['from']['username'], 'cat')

    async def test_two_people_joining_at_the_same_moment_both_learn_of_each_other(self):
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        await asyncio.gather(amy.send_json_to({'type': 'gcall.join', 'group_id': self.gid, 'media': 'audio'}),
                             bob.send_json_to({'type': 'gcall.join', 'group_id': self.gid, 'media': 'audio'}))

        async def learned(comm):                       # everyone this socket was told about, from the roster or a join event
            names = set()
            while not await comm.receive_nothing(timeout=0.3):
                ev = await comm.receive_json_from()
                if ev['type'] == 'gcall.joined':
                    names |= {p['user']['username'] for p in ev['participants']}
                elif ev['type'] == 'gcall.peer_joined':
                    names.add(ev['user']['username'])
            return names
        self.assertIn('bob', await learned(amy))
        self.assertIn('amy', await learned(bob))

    async def test_ghosts_from_a_crashed_server_expire_and_pings_keep_the_living(self):
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await self.join(amy)
        await sync_to_async(lambda: GroupCallParticipant.objects.filter(user=self.amy).update(last_seen=timezone.now() - timedelta(minutes=5)))()
        self.assertEqual((await self.join(bob))['participants'], [])           # amy's slot went stale: she is not on the roster
        await amy.send_json_to({'type': 'ping'})                               # but she is alive: her keep-alive ping revives it
        self.assertEqual((await amy.receive_json_from())['type'], 'pong')
        joined = await self.join(cat)
        self.assertEqual(sorted(p['user']['username'] for p in joined['participants']), ['amy', 'bob'])

    async def test_one_call_at_a_time_across_one_to_one_and_group_calls(self):
        conv = (await sync_to_async(lambda: rest(self.amy).post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json').data)())['id']
        amy = await self.login(self.amy)
        await self.join(amy)
        await amy.send_json_to({'type': 'call.invite', 'conversation_id': conv, 'media': 'audio'})
        self.assertEqual((await amy.receive_json_from())['reason'], 'busy')
