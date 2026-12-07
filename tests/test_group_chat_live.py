"""Group chats over the live socket: who is pushed what (messages, typing, membership changes), and the call rooms that
live inside a chat. Rooms are keyed by `conversation_id` on the wire; the community-group protocol (`group_id`) is
covered in test_group_calls.py and must keep working beside it."""
import asyncio

from asgiref.sync import sync_to_async
from django.test import override_settings

from apps.chat.models import Conversation, GroupCallParticipant, Participant
from apps.notifications.models import Notification

from .test_live import LiveBase, make, rest


class ChatLiveBase(LiveBase):
    def setUp(self):
        super().setUp()
        self.dan = make('dan')

    def mkchat(self, creator, members, name='Trip'):
        r = rest(creator).post('/api/chat/groups/', {'name': name, 'user_ids': [m.pk for m in members]}, format='json')
        assert r.status_code == 201, r.content
        return r.data['id']

    def call(self, user, method, url, body=None):
        return getattr(rest(user), method)(url, body, format='json') if body is not None else getattr(rest(user), method)(url)

    async def collect(self, comm, timeout=0.3):
        """Everything this socket is sent until it goes quiet."""
        out = []
        while not await comm.receive_nothing(timeout=timeout):
            out.append(await comm.receive_json_from())
        return out

    async def join(self, comm, cid, media='video'):
        await comm.send_json_to({'type': 'gcall.join', 'conversation_id': cid, 'media': media})
        return await comm.receive_json_from()

    async def settle(self):
        await asyncio.sleep(0.4)


class PushesInAGroupChatTests(ChatLiveBase):
    async def test_a_message_reaches_every_member_and_nobody_else(self):
        cid = await sync_to_async(self.mkchat)(self.amy, [self.bob, self.cat])
        amy, bob, cat, dan = (await self.login(self.amy), await self.login(self.bob), await self.login(self.cat), await self.login(self.dan))
        r = await sync_to_async(lambda: self.call(self.bob, 'post', f'/api/chat/conversations/{cid}/messages/', {'content': 'hi all'}))()
        self.assertEqual(r.status_code, 201)
        for member in (amy, bob, cat):                                       # the sender's own tabs too
            ev = await member.receive_json_from()
            self.assertEqual((ev['type'], ev['conversation_id'], ev['message']['content'], ev['message']['sender']['username'], ev['message']['kind']),
                             ('message', cid, 'hi all', 'bob', 'text'))
        self.assertTrue(await dan.receive_nothing(timeout=0.3))

    async def test_someone_with_a_block_against_the_sender_is_not_told(self):
        cid = await sync_to_async(self.mkchat)(self.amy, [self.bob, self.cat])
        await sync_to_async(lambda: self.call(self.cat, 'post', '/api/users/bob/block/'))()
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await sync_to_async(lambda: self.call(self.bob, 'post', f'/api/chat/conversations/{cid}/messages/', {'content': 'psst'}))()
        self.assertEqual((await amy.receive_json_from())['message']['content'], 'psst')
        self.assertEqual((await bob.receive_json_from())['type'], 'message')
        self.assertTrue(await cat.receive_nothing(timeout=0.3))

    async def test_typing_reaches_the_others_with_a_name_but_not_blocked_people_or_outsiders(self):
        cid = await sync_to_async(self.mkchat)(self.amy, [self.bob, self.cat])
        await sync_to_async(lambda: self.call(self.cat, 'post', '/api/users/amy/block/'))()
        amy, bob, cat, dan = (await self.login(self.amy), await self.login(self.bob), await self.login(self.cat), await self.login(self.dan))
        await amy.send_json_to({'type': 'typing', 'conversation_id': cid, 'typing': True})
        self.assertEqual(await bob.receive_json_from(),
                         {'type': 'typing', 'conversation_id': cid, 'user_id': self.amy.pk, 'name': 'amy', 'typing': True})
        self.assertTrue(await cat.receive_nothing(timeout=0.3))              # blocked with the typist: not even this
        self.assertTrue(await dan.receive_nothing(timeout=0.1))              # an outsider
        self.assertTrue(await amy.receive_nothing(timeout=0.1))              # and not echoed back
        await dan.send_json_to({'type': 'typing', 'conversation_id': cid, 'typing': True})       # an outsider cannot make others see typing
        self.assertTrue(await bob.receive_nothing(timeout=0.3))

    async def test_renaming_and_adding_people_tell_open_screens_to_refresh(self):
        cid = await sync_to_async(self.mkchat)(self.amy, [self.bob])
        amy, bob, dan = await self.login(self.amy), await self.login(self.bob), await self.login(self.dan)
        await sync_to_async(lambda: self.call(self.amy, 'patch', f'/api/chat/conversations/{cid}/', {'name': 'New'}))()
        got = await self.collect(bob)
        self.assertIn({'type': 'conversation', 'conversation_id': cid, 'change': 'updated'}, got)
        self.assertEqual([e['message']['content'] for e in got if e['type'] == 'message'], ['amy renamed the group to “New”'])
        await self.collect(amy)
        await sync_to_async(lambda: self.call(self.amy, 'post', f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk]}))()
        for who in (bob, dan):                                                # the newcomer is told too
            self.assertIn({'type': 'conversation', 'conversation_id': cid, 'change': 'updated'}, await self.collect(who))

    async def test_a_removed_member_hears_nothing_more_but_is_told_once(self):
        cid = await sync_to_async(self.mkchat)(self.amy, [self.bob, self.cat])
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await sync_to_async(lambda: self.call(self.amy, 'delete', f'/api/chat/conversations/{cid}/members/{self.cat.pk}/'))()
        self.assertEqual(await self.collect(cat), [{'type': 'conversation', 'conversation_id': cid, 'change': 'removed'}])
        notice = [e for e in await self.collect(bob) if e['type'] == 'message']
        self.assertEqual([e['message']['content'] for e in notice], ['amy removed cat'])
        await self.collect(amy)
        await sync_to_async(lambda: self.call(self.bob, 'post', f'/api/chat/conversations/{cid}/messages/', {'content': 'cat cannot see this'}))()
        self.assertTrue(await cat.receive_nothing(timeout=0.4))
        await bob.send_json_to({'type': 'typing', 'conversation_id': cid, 'typing': True})
        self.assertTrue(await cat.receive_nothing(timeout=0.3))


@override_settings(GROUP_CALL_NOTIFY_MAX=0)       # these tests are about the room; notifications have their own class below
class ChatRoomTests(ChatLiveBase):
    def setUp(self):
        super().setUp()
        self.cid = self.mkchat(self.amy, [self.bob, self.cat])

    async def test_members_join_see_each_other_and_are_told_with_conversation_id_on_the_wire(self):
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        first = await self.join(amy, self.cid, 'video')
        self.assertEqual((first['type'], first['conversation_id'], first['participants'], 'group_id' in first), ('gcall.joined', self.cid, [], False))
        second = await self.join(bob, self.cid, 'audio')
        self.assertEqual([(p['user']['username'], p['media']) for p in second['participants']], [('amy', 'video')])
        told = await amy.receive_json_from()
        self.assertEqual((told['type'], told['conversation_id'], told['user']['username'], told['media'], 'group_id' in told),
                         ('gcall.peer_joined', self.cid, 'bob', 'audio', False))

    async def test_only_members_of_a_group_chat_may_join(self):
        dan = await self.login(self.dan)
        self.assertEqual((await self.join(dan, self.cid))['reason'], 'not_member')
        direct = (await sync_to_async(lambda: self.call(self.amy, 'post', '/api/chat/conversations/', {'user_id': self.bob.pk}).data)())['id']
        amy = await self.login(self.amy)
        reply = await self.join(amy, direct)                                      # a 1:1 conversation is not a room
        self.assertEqual((reply['type'], reply['reason'], reply['conversation_id']), ('gcall.ended', 'not_member', direct))
        self.assertEqual(await sync_to_async(GroupCallParticipant.objects.count)(), 0)

    async def test_a_frame_naming_both_kinds_of_room_or_neither_is_ignored(self):
        gid = (await sync_to_async(lambda: rest(self.amy).post('/api/groups/', {'name': 'club', 'privacy': 'public'}, format='multipart').data)())['id']
        amy = await self.login(self.amy)
        for frame in ({'type': 'gcall.join', 'group_id': gid, 'conversation_id': self.cid, 'media': 'audio'},
                      {'type': 'gcall.join', 'media': 'audio'},
                      {'type': 'gcall.join', 'conversation_id': 'x', 'media': 'audio'},
                      {'type': 'gcall.join', 'conversation_id': True, 'media': 'audio'},
                      {'type': 'gcall.join', 'conversation_id': 0, 'media': 'audio'},
                      {'type': 'gcall.join', 'conversation_id': None, 'group_id': None, 'media': 'audio'}):
            await amy.send_json_to(frame)
        self.assertTrue(await amy.receive_nothing(timeout=0.4))
        self.assertEqual(await sync_to_async(GroupCallParticipant.objects.count)(), 0)

    async def test_a_chat_room_and_a_community_group_with_the_same_number_never_mix(self):
        """Different tables, the same id: `group_id=7` and `conversation_id=7` are two rooms."""
        def twin_group():
            from apps.communities.models import Group, Membership
            g = Group.objects.create(pk=self.cid, name='club', privacy='public', created_by=self.amy)     # the chat's very own number
            for u, role in ((self.amy, 'admin'), (self.bob, 'member'), (self.cat, 'member')):
                Membership.objects.create(group=g, user=u, role=role, status='approved')
            return g.pk
        gid = await sync_to_async(twin_group)()
        self.assertEqual(gid, self.cid)
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await amy.send_json_to({'type': 'gcall.join', 'group_id': gid, 'media': 'audio'})
        self.assertEqual((await amy.receive_json_from())['group_id'], gid)
        chat_join = await self.join(bob, self.cid)                                    # the chat with that number: an empty room
        self.assertEqual((chat_join['type'], chat_join['participants']), ('gcall.joined', []))
        self.assertTrue(await amy.receive_nothing(timeout=0.3))                       # amy (community room) was not told
        await cat.send_json_to({'type': 'gcall.join', 'group_id': gid, 'media': 'audio'})
        cat_join = await cat.receive_json_from()
        self.assertEqual([p['user']['username'] for p in cat_join['participants']], ['amy'])       # not bob
        self.assertEqual((await amy.receive_json_from())['user']['username'], 'cat')
        self.assertTrue(await bob.receive_nothing(timeout=0.3))
        self.assertEqual(await sync_to_async(lambda: sorted((r.group_id or 0, r.conversation_id or 0, r.user.username)
                                                            for r in GroupCallParticipant.objects.select_related('user')))(),
                         [(0, self.cid, 'bob'), (gid, 0, 'amy'), (gid, 0, 'cat')])

    async def test_rooms_of_different_chats_are_isolated_from_each_other(self):
        other = await sync_to_async(self.mkchat)(self.amy, [self.bob, self.dan], 'Other')
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await self.join(amy, self.cid)
        joined = await self.join(bob, other)                                          # a different chat: not in amy's room
        self.assertEqual(joined['participants'], [])
        self.assertTrue(await amy.receive_nothing(timeout=0.3))
        await self.join(cat, self.cid)
        self.assertEqual((await amy.receive_json_from())['user']['username'], 'cat')
        self.assertTrue(await bob.receive_nothing(timeout=0.3))
        await bob.send_json_to({'type': 'gcall.signal', 'conversation_id': self.cid, 'to': self.amy.pk, 'data': {'kind': 'offer', 'sdp': 'v=0'}})
        self.assertTrue(await amy.receive_nothing(timeout=0.3))                      # bob is in the other room: no relay into this one
        self.assertEqual(sorted(await sync_to_async(lambda: list(GroupCallParticipant.objects.values_list('conversation_id', flat=True)))()),
                         sorted([self.cid, other, self.cid]))

    async def test_signals_are_relayed_inside_a_chat_room_with_the_sender_attached(self):
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await self.join(amy, self.cid); await self.join(bob, self.cid); await self.join(cat, self.cid)
        await self.collect(amy); await self.collect(bob)
        await amy.send_json_to({'type': 'gcall.signal', 'conversation_id': self.cid, 'to': self.bob.pk, 'data': {'kind': 'offer', 'sdp': 'v=0 x', 'junk': 1}})
        ev = await bob.receive_json_from()
        self.assertEqual((ev['type'], ev['conversation_id'], ev['from']['username'], ev['data']), ('gcall.signal', self.cid, 'amy', {'kind': 'offer', 'sdp': 'v=0 x'}))
        self.assertTrue(await cat.receive_nothing(timeout=0.3))

    async def test_a_one_to_one_ring_on_a_group_chat_is_refused_even_with_two_people_left(self):
        await sync_to_async(lambda: self.call(self.amy, 'delete', f'/api/chat/conversations/{self.cid}/members/{self.cat.pk}/'))()
        self.assertEqual(await sync_to_async(Participant.objects.filter(conversation_id=self.cid).count)(), 2)
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        await amy.send_json_to({'type': 'call.invite', 'conversation_id': self.cid, 'media': 'audio'})
        self.assertEqual(await amy.receive_json_from(), {'type': 'call.ended', 'call_id': None, 'reason': 'unavailable'})
        self.assertTrue(await bob.receive_nothing(timeout=0.3))                       # bob's phone never rings

    async def test_blocks_keep_two_people_out_of_the_same_chat_room(self):
        await sync_to_async(lambda: self.call(self.cat, 'post', '/api/users/bob/block/'))()
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await self.join(bob, self.cid)
        self.assertEqual((await self.join(cat, self.cid))['reason'], 'blocked')
        self.assertTrue(await bob.receive_nothing(timeout=0.2))
        self.assertEqual((await self.join(amy, self.cid))['type'], 'gcall.joined')

    @override_settings(GROUP_CALL_MAX=2)
    async def test_the_call_cap_applies_even_though_the_chat_holds_more_people(self):
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await self.join(amy, self.cid); await self.join(bob, self.cid)
        self.assertEqual((await self.join(cat, self.cid))['reason'], 'full')

    async def test_one_room_at_a_time_across_a_community_group_and_a_chat(self):
        gid = (await sync_to_async(lambda: rest(self.amy).post('/api/groups/', {'name': 'club', 'privacy': 'public'}, format='multipart').data)())['id']
        amy = await self.login(self.amy)
        self.assertEqual((await self.join(amy, self.cid))['type'], 'gcall.joined')
        await amy.send_json_to({'type': 'gcall.join', 'group_id': gid, 'media': 'audio'})
        busy = await amy.receive_json_from()
        self.assertEqual((busy['type'], busy['reason'], busy['group_id']), ('gcall.ended', 'busy', gid))
        await amy.send_json_to({'type': 'gcall.leave', 'group_id': self.cid})         # naming the wrong kind of room leaves nothing
        await amy.send_json_to({'type': 'gcall.leave', 'conversation_id': self.cid})
        await amy.send_json_to({'type': 'gcall.join', 'group_id': gid, 'media': 'audio'})
        self.assertEqual((await amy.receive_json_from())['type'], 'gcall.joined')

    async def test_a_removed_member_is_thrown_out_of_the_running_call_and_cannot_come_back(self):
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await self.join(amy, self.cid); await self.join(bob, self.cid); await self.join(cat, self.cid)
        await self.collect(amy); await self.collect(bob); await self.collect(cat)
        r = await sync_to_async(lambda: self.call(self.amy, 'delete', f'/api/chat/conversations/{self.cid}/members/{self.cat.pk}/'))()
        self.assertEqual(r.status_code, 204)
        cat_events = await self.collect(cat)
        self.assertIn({'type': 'gcall.ended', 'conversation_id': self.cid, 'reason': 'removed'}, cat_events)
        for peer in (amy, bob):                      # `removed`: final, so clients close their connection to cat at once
            self.assertIn({'type': 'gcall.peer_left', 'conversation_id': self.cid, 'user_id': self.cat.pk, 'removed': True}, await self.collect(peer))
        self.assertEqual(await sync_to_async(lambda: sorted(GroupCallParticipant.objects.values_list('user__username', flat=True)))(), ['amy', 'bob'])
        await cat.send_json_to({'type': 'gcall.signal', 'conversation_id': self.cid, 'to': self.bob.pk, 'data': {'kind': 'offer', 'sdp': 'v=0'}})
        await amy.send_json_to({'type': 'gcall.signal', 'conversation_id': self.cid, 'to': self.cat.pk, 'data': {'kind': 'offer', 'sdp': 'v=0'}})
        self.assertTrue(await bob.receive_nothing(timeout=0.3))                       # nothing goes either way any more
        self.assertTrue(await cat.receive_nothing(timeout=0.1))
        self.assertEqual((await self.join(cat, self.cid))['reason'], 'not_member')
        await cat.disconnect()                                                         # and the dead socket's goodbye announces nothing
        self.assertTrue(await amy.receive_nothing(timeout=0.3))

    async def test_leaving_the_chat_takes_you_out_of_its_call_on_every_tab(self):
        amy, bob, cat, cat2 = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat), await self.login(self.cat)
        await self.join(amy, self.cid); await self.join(cat, self.cid)
        await self.collect(amy); await self.collect(cat); await self.collect(cat2)
        await sync_to_async(lambda: self.call(self.cat, 'delete', f'/api/chat/conversations/{self.cid}/members/{self.cat.pk}/'))()
        self.assertIn({'type': 'gcall.ended', 'conversation_id': self.cid, 'reason': 'removed'}, await self.collect(cat))
        self.assertIn({'type': 'gcall.peer_left', 'conversation_id': self.cid, 'user_id': self.cat.pk, 'removed': True}, await self.collect(amy))
        self.assertEqual(await sync_to_async(GroupCallParticipant.objects.filter(user=self.cat).count)(), 0)

    async def test_removing_someone_who_is_not_in_the_call_disturbs_nobody(self):
        amy, bob, cat = await self.login(self.amy), await self.login(self.bob), await self.login(self.cat)
        await self.join(amy, self.cid); await self.join(bob, self.cid)
        await self.collect(amy); await self.collect(bob)
        await sync_to_async(lambda: self.call(self.amy, 'delete', f'/api/chat/conversations/{self.cid}/members/{self.cat.pk}/'))()
        self.assertEqual([e['type'] for e in await self.collect(amy) if e['type'].startswith('gcall')], [])
        self.assertEqual(await sync_to_async(GroupCallParticipant.objects.count)(), 2)

    async def test_the_same_person_on_two_tabs_can_be_in_two_rooms_without_either_disturbing_the_other(self):
        """One call at a time is enforced per socket, so two tabs may be in two rooms. A slot in the first room must not be
        mistaken for "this person is moving" when they start the second: tab one is not told to leave, and both slots stay."""
        other = await sync_to_async(self.mkchat)(self.amy, [self.bob, self.dan], 'Other')
        amy1, amy2 = await self.login(self.amy), await self.login(self.amy)
        await self.join(amy1, self.cid)
        await self.join(amy2, other)
        self.assertTrue(await amy1.receive_nothing(timeout=0.3))                      # tab one was not told to leave
        self.assertEqual(await sync_to_async(lambda: sorted(GroupCallParticipant.objects.values_list('conversation_id', flat=True)))(),
                         sorted([self.cid, other]))

    async def test_leaving_one_room_never_deletes_a_slot_in_another(self):
        from apps.chat.groupcalls import leave_room
        from apps.chat.rooms import Room
        other = await sync_to_async(self.mkchat)(self.amy, [self.bob], 'Other')
        for cid in (self.cid, other):
            await sync_to_async(GroupCallParticipant.objects.create)(conversation_id=cid, user=self.amy, channel_name='same.channel')
        await leave_room(self.amy, Room('chat', self.cid), 'same.channel')
        self.assertEqual(await sync_to_async(lambda: list(GroupCallParticipant.objects.values_list('conversation_id', flat=True)))(), [other])

    async def test_a_stale_sockets_late_goodbye_does_not_evict_the_rejoined_person_in_a_chat_room(self):
        amy, bob_old = await self.login(self.amy), await self.login(self.bob)
        await self.join(amy, self.cid); await self.join(bob_old, self.cid)
        await self.collect(amy)
        bob_new = await self.login(self.bob)
        again = await self.join(bob_new, self.cid)
        self.assertEqual([p['user']['username'] for p in again['participants']], ['amy'])
        self.assertEqual(await bob_old.receive_json_from(), {'type': 'gcall.ended', 'conversation_id': self.cid, 'reason': 'joined_elsewhere'})
        await self.collect(amy)
        await bob_old.disconnect()
        self.assertTrue(await amy.receive_nothing(timeout=0.4))
        await amy.send_json_to({'type': 'gcall.signal', 'conversation_id': self.cid, 'to': self.bob.pk, 'data': {'kind': 'offer', 'sdp': 'v=0'}})
        self.assertEqual((await bob_new.receive_json_from())['type'], 'gcall.signal')

    async def test_a_closing_socket_leaves_the_room_and_pings_keep_the_living(self):
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        await self.join(amy, self.cid); await self.join(bob, self.cid)
        await self.collect(amy)
        await bob.disconnect()
        self.assertEqual(await amy.receive_json_from(), {'type': 'gcall.peer_left', 'conversation_id': self.cid, 'user_id': self.bob.pk})
        await amy.send_json_to({'type': 'ping'})
        self.assertEqual((await amy.receive_json_from())['type'], 'pong')

    async def test_the_state_endpoint_shows_the_chats_call_and_hides_people_you_blocked(self):
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        await self.join(amy, self.cid, 'audio'); await self.join(bob, self.cid, 'video')
        url = f'/api/chat/conversations/{self.cid}/call/'
        d = (await sync_to_async(lambda: self.call(self.cat, 'get', url).data)())
        self.assertEqual((d['active'], [(p['user']['username'], p['media']) for p in d['participants']], d['joinable']),
                         (True, [('amy', 'audio'), ('bob', 'video')], True))
        await sync_to_async(lambda: self.call(self.cat, 'post', '/api/users/bob/block/'))()
        d = (await sync_to_async(lambda: self.call(self.cat, 'get', url).data)())
        self.assertEqual(([p['user']['username'] for p in d['participants']], d['joinable']), (['amy'], False))
        self.assertEqual((await sync_to_async(lambda: self.call(self.dan, 'get', url).status_code)()), 404)


def chat_call_notifications(**filters):
    return Notification.objects.filter(verb='group_call', **filters)


class ChatCallStartedNotificationTests(ChatLiveBase):
    """Starting a call in a group chat tells its other members (bell + a live prompt), bounded and rate-limited exactly as
    for community groups, but per room: one chat's call never silences another chat's, nor a community group's."""

    def setUp(self):
        super().setUp()
        self.cid = self.mkchat(self.amy, [self.bob, self.cat])

    async def test_members_are_notified_and_the_text_says_where(self):
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        await self.join(amy, self.cid, 'video')
        ev = await bob.receive_json_from()
        self.assertEqual((ev['type'], ev['conversation_id'], ev['group_name'], ev['media'], ev['starter']['username'], 'group_id' in ev),
                         ('gcall.started', self.cid, 'Trip', 'video', 'amy', False))
        self.assertTrue(await amy.receive_nothing(timeout=0.3))
        await self.settle()
        rows = await sync_to_async(lambda: [(n.recipient.username, n.message, n.conversation_id, n.group_id)
                                            for n in chat_call_notifications().select_related('recipient', 'actor', 'conversation', 'group')])()
        self.assertEqual(sorted(rows), [('bob', 'amy started a call in Trip', self.cid, None), ('cat', 'amy started a call in Trip', self.cid, None)])

    async def test_the_list_costs_no_extra_queries_and_points_at_the_chat(self):
        amy = await self.login(self.amy)
        await self.join(amy, self.cid)
        await self.settle()

        def listing():
            from django.db import connection
            from django.test.utils import CaptureQueriesContext
            with CaptureQueriesContext(connection) as q:
                r = rest(self.bob).get('/api/notifications/')
            return r.data['results'], len(q)
        results, queries = await sync_to_async(listing)()
        top = results[0]
        self.assertEqual((top['verb'], top['message'], top['conversation_id'], top['group_id']), ('group_call', 'amy started a call in Trip', self.cid, None))
        self.assertLessEqual(queries, 4)

    async def test_non_members_and_people_with_a_block_against_the_starter_are_not_told(self):
        await sync_to_async(lambda: self.call(self.cat, 'post', '/api/users/amy/block/'))()
        amy = await self.login(self.amy)
        await self.join(amy, self.cid)
        await self.settle()
        self.assertEqual(await sync_to_async(lambda: list(chat_call_notifications().values_list('recipient__username', flat=True)))(), ['bob'])

    async def test_joining_a_call_that_is_going_or_rejoining_does_not_notify_again(self):
        with override_settings(GROUP_CALL_NOTIFY_COOLDOWN_SECONDS=0):
            amy, bob = await self.login(self.amy), await self.login(self.bob)
            await self.join(amy, self.cid)
            await self.settle()
            self.assertEqual(await sync_to_async(chat_call_notifications().count)(), 2)
            await sync_to_async(lambda: Notification.objects.all().update(read=True))()
            await self.join(bob, self.cid)
            amy2 = await self.login(self.amy)
            await self.join(amy2, self.cid)                                           # amy's socket replaced within seconds: a reconnect
            await self.settle()
            self.assertEqual(await sync_to_async(chat_call_notifications().count)(), 2)

    async def test_the_cooldown_is_per_chat_not_shared(self):
        """The trap: a query on `conversation_id=None` or a shared cooldown would let one chat's call silence the others."""
        other = await sync_to_async(self.mkchat)(self.amy, [self.bob, self.dan], 'Other')
        gid = (await sync_to_async(lambda: rest(self.amy).post('/api/groups/', {'name': 'club', 'privacy': 'public'}, format='multipart').data)())['id']
        await sync_to_async(lambda: rest(self.cat).post(f'/api/groups/{gid}/join/'))()
        amy = await self.login(self.amy)
        await self.join(amy, self.cid)
        await self.settle()
        await amy.send_json_to({'type': 'gcall.leave', 'conversation_id': self.cid})
        await self.join(amy, other)                                                    # a different chat, seconds later: still notified
        await self.settle()
        await amy.send_json_to({'type': 'gcall.leave', 'conversation_id': other})
        await amy.send_json_to({'type': 'gcall.join', 'group_id': gid, 'media': 'audio'})   # and a community group: also still notified
        await amy.receive_json_from()
        await self.settle()
        by_place = await sync_to_async(lambda: sorted((n.conversation_id or 0, n.group_id or 0, n.recipient.username)
                                                      for n in chat_call_notifications().select_related('recipient')))()
        self.assertEqual(by_place, sorted([(self.cid, 0, 'bob'), (self.cid, 0, 'cat'), (other, 0, 'bob'), (other, 0, 'dan'), (0, gid, 'cat')]))
        await amy.send_json_to({'type': 'gcall.leave', 'group_id': gid})
        await amy.send_json_to({'type': 'gcall.join', 'conversation_id': self.cid, 'media': 'audio'})    # the same chat again, inside its cooldown
        await amy.receive_json_from()
        await self.settle()
        self.assertEqual(await sync_to_async(lambda: chat_call_notifications(conversation_id=self.cid).count())(), 2)

    async def test_a_call_started_on_a_second_tab_in_another_chat_still_notifies_that_chat(self):
        """The first tab's slot must not make the second tab's join look like "just reconnecting", which would silence it."""
        other = await sync_to_async(self.mkchat)(self.amy, [self.bob, self.dan], 'Other')
        amy1, amy2 = await self.login(self.amy), await self.login(self.amy)
        await self.join(amy1, self.cid)
        await self.settle()
        await self.join(amy2, other)
        await self.settle()
        who = await sync_to_async(lambda: sorted(chat_call_notifications(conversation_id=other).values_list('recipient__username', flat=True)))()
        self.assertEqual(who, ['bob', 'dan'])

    async def test_unread_call_notifications_of_one_chat_do_not_hide_another_chats(self):
        with override_settings(GROUP_CALL_NOTIFY_COOLDOWN_SECONDS=0):
            other = await sync_to_async(self.mkchat)(self.amy, [self.bob], 'Other')
            amy = await self.login(self.amy)
            await self.join(amy, self.cid)
            await self.settle()
            await amy.send_json_to({'type': 'gcall.leave', 'conversation_id': self.cid})
            await self.join(amy, other)                                                # bob still has an unread one from the first chat
            await self.settle()
        self.assertEqual(await sync_to_async(lambda: chat_call_notifications(recipient=self.bob).count())(), 2)

    @override_settings(GROUP_CALL_NOTIFY_MAX=1)
    async def test_the_notification_bound_applies_to_chats_too(self):
        amy = await self.login(self.amy)
        await self.join(amy, self.cid)
        await self.settle()
        self.assertEqual(await sync_to_async(chat_call_notifications().count)(), 1)

    async def test_two_people_starting_at_the_same_moment_notify_once(self):
        amy, bob = await self.login(self.amy), await self.login(self.bob)
        await asyncio.gather(amy.send_json_to({'type': 'gcall.join', 'conversation_id': self.cid, 'media': 'audio'}),
                             bob.send_json_to({'type': 'gcall.join', 'conversation_id': self.cid, 'media': 'audio'}))
        await self.collect(amy, 0.5); await self.collect(bob, 0.5)
        await self.settle()
        actors = await sync_to_async(lambda: set(chat_call_notifications().values_list('actor__username', flat=True)))()
        total = await sync_to_async(chat_call_notifications().count)()
        self.assertEqual((len(actors), total), (1, 2))
