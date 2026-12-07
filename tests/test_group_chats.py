"""Group chats in Messages (REST side): creating one, membership and roles, what each person may read, and what blocks do.
The live side (pushes, typing, calls inside a chat) is in test_group_chat_live.py."""
from unittest import mock

from django.core.cache import cache
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.test import override_settings

from apps.chat.models import Conversation, GroupCallParticipant, Message, Participant
from apps.notifications.models import Notification

from .base import Base, png


class GroupChatBase(Base):
    def setUp(self):
        self.amy, self.bob, self.cat, self.dan, self.eve = (self.make_user(n) for n in ('amy', 'bob', 'cat', 'dan', 'eve'))

    def create(self, creator, members, name='Trip'):
        return self.client_for(creator).post('/api/chat/groups/', {'name': name, 'user_ids': [m.pk for m in members]}, format='json')

    def chat(self, creator=None, members=None, name='Trip'):
        """A group chat made by amy with bob and cat (by default); returns its id."""
        r = self.create(creator or self.amy, members if members is not None else [self.bob, self.cat], name)
        self.assertEqual(r.status_code, 201, r.content)
        return r.data['id']

    def say(self, user, cid, text='hi'):
        r = self.client_for(user).post(f'/api/chat/conversations/{cid}/messages/', {'content': text}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def texts(self, user, cid):
        """What `user` can read, oldest first."""
        r = self.client_for(user).get(f'/api/chat/conversations/{cid}/messages/?page_size=50')
        self.assertEqual(r.status_code, 200, r.content)
        return [m['content'] for m in reversed(r.data['results'])]

    def detail(self, user, cid):
        r = self.client_for(user).get(f'/api/chat/conversations/{cid}/')
        self.assertEqual(r.status_code, 200, r.content)
        return r.data

    def item(self, user, cid):
        rows = self.client_for(user).get('/api/chat/conversations/').data['results']
        return next((c for c in rows if c['id'] == cid), None)

    def members(self, user, cid):
        return {m['user']['username']: m['role'] for m in self.detail(user, cid)['members']}

    def block(self, blocker, target):
        self.assertEqual(self.client_for(blocker).post(f'/api/users/{target.username}/block/').status_code, 204)


class CreatingAGroupChatTests(GroupChatBase):
    def test_the_creator_becomes_admin_and_everyone_sees_the_chat(self):
        cid = self.chat()
        d = self.detail(self.amy, cid)
        self.assertEqual((d['kind'], d['name'], d['user'], d['member_count'], d['my_role']), ('group', 'Trip', None, 3, 'admin'))
        self.assertEqual(self.members(self.amy, cid), {'amy': 'admin', 'bob': 'member', 'cat': 'member'})
        self.assertEqual(self.detail(self.bob, cid)['my_role'], 'member')
        for u in (self.amy, self.bob, self.cat):
            self.assertIsNotNone(self.item(u, cid))
        self.assertIsNone(self.item(self.dan, cid))
        self.assertEqual(self.client_for(self.dan).get(f'/api/chat/conversations/{cid}/').status_code, 404)

    def test_the_start_is_written_into_the_chat_as_a_notice_and_does_not_count_as_unread(self):
        cid = self.chat()
        self.assertEqual(self.texts(self.bob, cid), ['Amy created the group “Trip”'])
        m = self.client_for(self.bob).get(f'/api/chat/conversations/{cid}/messages/').data['results'][0]
        self.assertEqual((m['kind'], m['sender']['username']), ('system', 'amy'))
        self.assertEqual(self.item(self.bob, cid)['unread_count'], 0)
        self.assertEqual(self.item(self.bob, cid)['last_message']['kind'], 'system')      # but it is what the list shows
        self.assertEqual(self.client_for(self.bob).get('/api/chat/unread-count/').data['count'], 0)

    def test_people_added_are_told_in_their_notifications(self):
        cid = self.chat()
        n = Notification.objects.filter(verb='chat_added')
        self.assertEqual(sorted(n.values_list('recipient__username', flat=True)), ['bob', 'cat'])
        got = self.client_for(self.bob).get('/api/notifications/').data['results'][0]
        self.assertEqual((got['message'], got['conversation_id'], got['group_id']), ('Amy added you to the group chat Trip', cid, None))

    def test_the_name_and_the_people_are_validated(self):
        c = self.client_for(self.amy)
        cases = [({'name': '', 'user_ids': [self.bob.pk]}, 'name'), ({'name': '   ', 'user_ids': [self.bob.pk]}, 'name'),
                 ({'name': 'x' * 61, 'user_ids': [self.bob.pk]}, 'name'), ({'user_ids': [self.bob.pk]}, 'name'),
                 ({'name': 'Trip', 'user_ids': []}, 'user_ids'), ({'name': 'Trip', 'user_ids': [self.amy.pk]}, 'user_ids'),
                 ({'name': 'Trip'}, 'user_ids'), ({'name': 'Trip', 'user_ids': 'bob'}, 'user_ids'),
                 ({'name': 'Trip', 'user_ids': [True]}, 'user_ids'), ({'name': 'Trip', 'user_ids': [99999]}, 'user_ids')]
        for body, field in cases:
            r = c.post('/api/chat/groups/', body, format='json')
            self.assertEqual(r.status_code, 400, body)
            self.assertIn(field, r.data, body)
        self.assertEqual(Conversation.objects.count(), 0)

    def test_the_name_is_tidied_and_repeats_and_the_creator_in_the_list_are_ignored(self):
        r = self.client_for(self.amy).post('/api/chat/groups/', {'name': '  Weekend    away ', 'user_ids': [self.bob.pk, self.bob.pk, self.amy.pk]}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual((r.data['name'], r.data['member_count']), ('Weekend away', 2))

    def test_an_inactive_account_cannot_be_added(self):
        self.dan.is_active = False
        self.dan.save()
        self.assertEqual(self.create(self.amy, [self.bob, self.dan]).status_code, 400)

    @override_settings(GROUP_CHAT_MAX_MEMBERS=3)
    def test_the_size_limit_counts_the_creator(self):
        self.assertEqual(self.create(self.amy, [self.bob, self.cat, self.dan]).status_code, 400)      # four people
        r = self.create(self.amy, [self.bob, self.cat])
        self.assertEqual((r.status_code, r.data['member_count'], r.data['max_members']), (201, 3, 3))

    def test_nobody_you_have_a_block_with_can_be_added_in_either_direction_and_nothing_is_created(self):
        self.block(self.amy, self.bob)
        self.block(self.cat, self.amy)
        for blocked in (self.bob, self.cat):
            r = self.create(self.amy, [self.dan, blocked])
            self.assertEqual(r.status_code, 400)
        self.assertEqual(Conversation.objects.count(), 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_strangers_can_be_added_it_is_not_friends_only(self):
        self.assertEqual(self.create(self.amy, [self.dan, self.eve]).status_code, 201)

    def test_anonymous_requests_are_refused(self):
        from rest_framework.test import APIClient
        self.assertEqual(APIClient().post('/api/chat/groups/', {'name': 'x', 'user_ids': [1]}, format='json').status_code, 401)

    def test_creating_groups_is_rate_limited_separately_from_other_writes(self):
        from rest_framework.throttling import SimpleRateThrottle
        cache.clear()
        with mock.patch.object(SimpleRateThrottle, 'THROTTLE_RATES', {'write': '1000/min', 'group_chat': '2/min'}):
            codes = [self.create(self.amy, [self.bob], name=f'g{i}').status_code for i in range(3)]
            self.assertEqual(codes, [201, 201, 429])
            self.assertEqual(self.say(self.amy, Conversation.objects.first().pk)['content'], 'hi')      # ordinary writes are not affected
        cache.clear()


class MessagesInAGroupChatTests(GroupChatBase):
    def test_everyone_reads_everyones_messages_with_the_sender(self):
        cid = self.chat()
        self.say(self.bob, cid, 'hello all')
        self.say(self.cat, cid, 'hi bob')
        for u in (self.amy, self.bob, self.cat):
            self.assertEqual(self.texts(u, cid)[1:], ['hello all', 'hi bob'])
        r = self.client_for(self.amy).get(f'/api/chat/conversations/{cid}/messages/').data['results']
        self.assertEqual([(m['sender']['username'], m['kind']) for m in r][:2], [('cat', 'text'), ('bob', 'text')])

    def test_outsiders_can_neither_read_nor_write(self):
        cid = self.chat()
        c = self.client_for(self.dan)
        self.assertEqual(c.get(f'/api/chat/conversations/{cid}/messages/').status_code, 404)
        self.assertEqual(c.post(f'/api/chat/conversations/{cid}/messages/', {'content': 'x'}, format='json').status_code, 404)
        self.assertEqual(c.post(f'/api/chat/conversations/{cid}/read/').status_code, 404)

    def test_unread_counts_are_per_person_and_exclude_your_own_and_notices(self):
        cid = self.chat()
        self.say(self.bob, cid, 'one')
        self.say(self.bob, cid, 'two')
        self.assertEqual([self.item(u, cid)['unread_count'] for u in (self.amy, self.bob, self.cat)], [2, 0, 2])
        self.assertEqual(self.client_for(self.cat).get('/api/chat/unread-count/').data['count'], 1)
        self.assertEqual(self.client_for(self.cat).post(f'/api/chat/conversations/{cid}/read/').status_code, 204)
        self.assertEqual([self.item(u, cid)['unread_count'] for u in (self.amy, self.bob, self.cat)], [2, 0, 0])

    def test_the_list_shows_the_last_message_with_who_wrote_it(self):
        cid = self.chat()
        self.say(self.bob, cid, 'see you at nine')
        last = self.item(self.amy, cid)['last_message']
        self.assertEqual((last['content'], last['sender_name'], last['kind']), ('see you at nine', 'Bob', 'text'))

    def test_a_listing_cannot_be_attached_in_a_group_chat(self):
        """A real listing the sender could perfectly well send to one person: the refusal must come from the chat being a group,
        not from the listing being unavailable (a made-up id would be refused either way and prove nothing)."""
        cid = self.chat()
        listing = self.client_for(self.amy).post('/api/marketplace/listings/', {
            'title': 'Tent', 'price': '40', 'category': 'Sports', 'condition': 'good', 'location': 'Leeds',
            'description': 'Sleeps four', 'media': [png()]}, format='multipart')
        self.assertEqual(listing.status_code, 201, listing.content)
        url = f'/api/chat/conversations/{cid}/messages/'
        r = self.client_for(self.amy).post(url, {'content': 'look', 'post_id': listing.data['id']}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.data['post_id'][0], 'A listing can only be sent in a one-to-one chat.')
        self.assertEqual(Message.objects.filter(conversation_id=cid, about_post__isnull=False).count(), 0)
        direct = self.client_for(self.amy).post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json')
        self.assertEqual(self.client_for(self.amy).post(f'/api/chat/conversations/{direct.data["id"]}/messages/',
                                                        {'content': 'look', 'post_id': listing.data['id']}, format='json').status_code, 201)

    def test_a_client_cannot_write_a_system_notice(self):
        cid = self.chat()
        r = self.client_for(self.amy).post(f'/api/chat/conversations/{cid}/messages/', {'content': 'Bob left', 'kind': 'system'}, format='json')
        self.assertEqual((r.status_code, r.data['kind']), (201, 'text'))
        self.assertEqual(Message.objects.get(pk=r.data['id']).kind, 'text')
        self.assertEqual(self.item(self.bob, cid)['unread_count'], 1)                      # and so it counts as unread like any message

    def test_a_huge_list_of_people_is_refused_before_anything_is_looked_up(self):
        with CaptureQueriesContext(connection) as q:
            r = self.client_for(self.amy).post('/api/chat/groups/', {'name': 'x', 'user_ids': list(range(1, 500))}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertFalse([x for x in q.captured_queries if 'accounts_user' in x['sql'] and 'IN (' in x['sql']])

    def test_messages_are_validated_as_before(self):
        cid = self.chat()
        for bad in ('', '   ', 'x' * 3001):
            self.assertEqual(self.client_for(self.amy).post(f'/api/chat/conversations/{cid}/messages/', {'content': bad}, format='json').status_code, 400)

    def test_polling_for_newer_messages_works_in_a_group_chat(self):
        cid = self.chat()
        first = self.say(self.bob, cid, 'a')
        self.say(self.cat, cid, 'b')
        r = self.client_for(self.amy).get(f'/api/chat/conversations/{cid}/messages/?after={first["id"]}')
        self.assertEqual([m['content'] for m in r.data['results']], ['b'])

    def test_the_account_export_lists_what_you_wrote_but_not_the_notices(self):
        cid = self.chat()
        self.say(self.amy, cid, 'my own words')
        sent = self.client_for(self.amy).get('/api/users/me/export/').data['messages_sent']
        self.assertEqual([m['content'] for m in sent], ['my own words'])


class WhatNewcomersCanReadTests(GroupChatBase):
    def test_someone_added_later_reads_only_what_comes_after_and_is_not_told_about_old_messages(self):
        cid = self.chat()
        self.say(self.bob, cid, 'secret plan')
        self.assertEqual(self.client_for(self.amy).post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk]}, format='json').status_code, 201)
        self.assertEqual(self.texts(self.dan, cid), ['Amy added Dan'])            # the notice about them, nothing before it
        self.assertEqual((self.item(self.dan, cid)['unread_count'], self.item(self.dan, cid)['last_message']['content']), (0, 'Amy added Dan'))
        self.say(self.cat, cid, 'welcome dan')
        self.assertEqual(self.texts(self.dan, cid), ['Amy added Dan', 'welcome dan'])
        self.assertIn('secret plan', self.texts(self.bob, cid))                   # the others still have it
        self.assertEqual(self.item(self.dan, cid)['unread_count'], 1)

    def test_polling_cannot_reach_behind_the_join_point(self):
        cid = self.chat()
        old = self.say(self.bob, cid, 'old')
        self.client_for(self.amy).post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk]}, format='json')
        r = self.client_for(self.dan).get(f'/api/chat/conversations/{cid}/messages/?after={old["id"] - 5}')
        self.assertNotIn('old', [m['content'] for m in r.data['results']])

    def test_leaving_and_being_added_again_starts_fresh(self):
        cid = self.chat()
        self.client_for(self.cat).delete(f'/api/chat/conversations/{cid}/members/{self.cat.pk}/')
        self.say(self.bob, cid, 'while cat was away')
        self.client_for(self.amy).post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.cat.pk]}, format='json')
        self.assertNotIn('while cat was away', self.texts(self.cat, cid))


class BlocksInsideAGroupChatTests(GroupChatBase):
    def test_the_chat_stays_but_you_do_not_see_the_messages_of_someone_you_blocked_nor_they_yours(self):
        cid = self.chat()
        self.block(self.bob, self.cat)
        self.say(self.cat, cid, 'from cat')
        self.say(self.bob, cid, 'from bob')
        self.say(self.amy, cid, 'from amy')
        self.assertEqual(self.texts(self.bob, cid)[1:], ['from bob', 'from amy'])        # bob blocked cat: cat's words are gone for him
        self.assertEqual(self.texts(self.cat, cid)[1:], ['from cat', 'from amy'])         # and cat does not see bob's either
        self.assertEqual(self.texts(self.amy, cid)[1:], ['from cat', 'from bob', 'from amy'])
        self.assertIsNotNone(self.item(self.bob, cid))                                     # still in the list for both
        self.assertIsNotNone(self.item(self.cat, cid))

    def test_hidden_messages_do_not_count_as_unread_nor_become_the_preview(self):
        cid = self.chat()
        self.client_for(self.bob).post(f'/api/chat/conversations/{cid}/read/')
        self.block(self.bob, self.cat)
        self.say(self.cat, cid, 'hidden from bob')
        mine = self.item(self.bob, cid)
        self.assertEqual(mine['unread_count'], 0)
        self.assertNotEqual(mine['last_message']['content'], 'hidden from bob')
        self.assertEqual(self.client_for(self.bob).get('/api/chat/unread-count/').data['count'], 0)
        self.assertEqual(self.item(self.amy, cid)['last_message']['content'], 'hidden from bob')     # everyone else still gets it

    def test_a_one_to_one_chat_with_a_blocked_person_still_disappears(self):
        r = self.client_for(self.amy).post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json')
        self.assertEqual(r.status_code, 201)
        self.block(self.bob, self.amy)
        self.assertIsNone(self.item(self.amy, r.data['id']))
        self.assertEqual(self.client_for(self.amy).get(f'/api/chat/conversations/{r.data["id"]}/').status_code, 404)

    def test_you_cannot_add_someone_you_have_a_block_with_to_an_existing_chat(self):
        cid = self.chat()
        self.block(self.amy, self.dan)
        r = self.client_for(self.amy).post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk]}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertNotIn('dan', self.members(self.amy, cid))

    def test_someone_else_can_add_a_person_who_is_blocked_with_a_member(self):
        """Blocks are between two people; the chat copes by hiding their messages from each other."""
        cid = self.chat()
        self.block(self.cat, self.dan)
        self.assertEqual(self.client_for(self.amy).post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk]}, format='json').status_code, 201)


class ManagingMembersTests(GroupChatBase):
    def test_only_an_admin_can_rename_add_and_remove(self):
        cid = self.chat()
        c = self.client_for(self.bob)
        self.assertEqual(c.patch(f'/api/chat/conversations/{cid}/', {'name': 'Mine now'}, format='json').status_code, 403)
        self.assertEqual(c.post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk]}, format='json').status_code, 403)
        self.assertEqual(c.delete(f'/api/chat/conversations/{cid}/members/{self.cat.pk}/').status_code, 403)
        self.assertEqual((self.detail(self.amy, cid)['name'], sorted(self.members(self.amy, cid))), ('Trip', ['amy', 'bob', 'cat']))

    def test_outsiders_get_a_404_for_every_management_endpoint(self):
        cid = self.chat()
        c = self.client_for(self.dan)
        self.assertEqual(c.patch(f'/api/chat/conversations/{cid}/', {'name': 'x'}, format='json').status_code, 404)
        self.assertEqual(c.post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk]}, format='json').status_code, 404)
        self.assertEqual(c.delete(f'/api/chat/conversations/{cid}/members/{self.bob.pk}/').status_code, 404)
        self.assertEqual(c.get(f'/api/chat/conversations/{cid}/call/').status_code, 404)

    def test_a_one_to_one_conversation_has_no_members_to_manage(self):
        r = self.client_for(self.amy).post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json')
        cid, c = r.data['id'], self.client_for(self.amy)
        self.assertEqual(c.patch(f'/api/chat/conversations/{cid}/', {'name': 'x'}, format='json').status_code, 404)
        self.assertEqual(c.post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk]}, format='json').status_code, 404)
        self.assertEqual(c.delete(f'/api/chat/conversations/{cid}/members/{self.bob.pk}/').status_code, 404)
        self.assertEqual(c.get(f'/api/chat/conversations/{cid}/call/').status_code, 404)
        self.assertEqual((r.data['kind'], r.data['user']['username'], Participant.objects.filter(conversation_id=cid).count()), ('direct', 'bob', 2))

    def test_renaming(self):
        cid = self.chat()
        r = self.client_for(self.amy).patch(f'/api/chat/conversations/{cid}/', {'name': '  New   name '}, format='json')
        self.assertEqual((r.status_code, r.data['name']), (200, 'New name'))
        self.assertEqual(self.texts(self.bob, cid)[-1], 'Amy renamed the group to “New name”')
        before = Message.objects.count()
        self.client_for(self.amy).patch(f'/api/chat/conversations/{cid}/', {'name': 'New name'}, format='json')     # no change: no notice
        self.assertEqual(Message.objects.count(), before)
        for bad in ('', '  ', 'x' * 61, None):
            self.assertEqual(self.client_for(self.amy).patch(f'/api/chat/conversations/{cid}/', {'name': bad}, format='json').status_code, 400)

    def test_adding_people_notifies_and_announces_them_and_respects_the_limits(self):
        cid = self.chat()
        c = self.client_for(self.amy)
        r = c.post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk, self.eve.pk]}, format='json')
        self.assertEqual((r.status_code, r.data['member_count']), (201, 5))
        self.assertEqual(self.texts(self.bob, cid)[-1], 'Amy added Dan and Eve')
        self.assertEqual(sorted(Notification.objects.filter(verb='chat_added', conversation_id=cid).values_list('recipient__username', flat=True)),
                         ['bob', 'cat', 'dan', 'eve'])
        again = c.post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk]}, format='json')
        self.assertEqual(again.status_code, 400)                                         # already in
        with override_settings(GROUP_CHAT_MAX_MEMBERS=5):
            extra = self.make_user('fay')
            self.assertEqual(c.post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [extra.pk]}, format='json').status_code, 400)
        self.assertEqual(c.post(f'/api/chat/conversations/{cid}/members/', {'user_ids': []}, format='json').status_code, 400)

    def test_the_notice_names_at_most_three_people(self):
        cid = self.chat(members=[self.bob])
        crowd = [self.make_user(f'p{i}') for i in range(5)]
        self.client_for(self.amy).post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [u.pk for u in crowd]}, format='json')
        self.assertEqual(self.texts(self.bob, cid)[-1], 'Amy added P0, P1, P2 and 2 others')

    def test_an_admin_removes_someone_who_then_loses_the_chat_completely(self):
        cid = self.chat()
        self.say(self.cat, cid, 'before')
        r = self.client_for(self.amy).delete(f'/api/chat/conversations/{cid}/members/{self.cat.pk}/')
        self.assertEqual(r.status_code, 204)
        self.assertEqual(sorted(self.members(self.amy, cid)), ['amy', 'bob'])
        c = self.client_for(self.cat)
        self.assertIsNone(self.item(self.cat, cid))
        for url in (f'/api/chat/conversations/{cid}/', f'/api/chat/conversations/{cid}/messages/'):
            self.assertEqual(c.get(url).status_code, 404)
        self.assertEqual(c.post(f'/api/chat/conversations/{cid}/messages/', {'content': 'x'}, format='json').status_code, 404)
        self.assertEqual(self.texts(self.bob, cid)[-1], 'Amy removed Cat')
        self.assertEqual(self.client_for(self.amy).delete(f'/api/chat/conversations/{cid}/members/{self.cat.pk}/').status_code, 404)

    def test_anyone_can_leave_but_only_for_themselves(self):
        cid = self.chat()
        self.assertEqual(self.client_for(self.bob).delete(f'/api/chat/conversations/{cid}/members/{self.bob.pk}/').status_code, 204)
        self.assertEqual(sorted(self.members(self.amy, cid)), ['amy', 'cat'])
        self.assertEqual(self.texts(self.amy, cid)[-1], 'Bob left')
        self.assertEqual(self.client_for(self.cat).delete(f'/api/chat/conversations/{cid}/members/{self.amy.pk}/').status_code, 403)

    def test_when_the_admin_leaves_the_longest_standing_member_takes_over(self):
        cid = self.chat()
        self.client_for(self.amy).post(f'/api/chat/conversations/{cid}/members/', {'user_ids': [self.dan.pk]}, format='json')
        self.assertEqual(self.client_for(self.amy).delete(f'/api/chat/conversations/{cid}/members/{self.amy.pk}/').status_code, 204)
        self.assertEqual(self.members(self.bob, cid), {'bob': 'admin', 'cat': 'member', 'dan': 'member'})      # bob was listed first
        self.assertEqual(self.texts(self.cat, cid)[-2:], ['Amy left', 'Bob is now the group admin'])
        self.assertEqual(self.client_for(self.bob).patch(f'/api/chat/conversations/{cid}/', {'name': 'Bob’s trip'}, format='json').status_code, 200)

    def test_a_member_leaving_does_not_change_who_is_admin(self):
        cid = self.chat()
        self.client_for(self.bob).delete(f'/api/chat/conversations/{cid}/members/{self.bob.pk}/')
        self.assertEqual(self.members(self.amy, cid), {'amy': 'admin', 'cat': 'member'})

    def test_when_the_last_person_leaves_the_chat_is_deleted_with_everything_in_it(self):
        cid = self.chat(members=[self.bob])
        self.say(self.bob, cid, 'bye')
        self.client_for(self.bob).delete(f'/api/chat/conversations/{cid}/members/{self.bob.pk}/')
        self.assertTrue(Conversation.objects.filter(pk=cid).exists())
        self.client_for(self.amy).delete(f'/api/chat/conversations/{cid}/members/{self.amy.pk}/')
        self.assertFalse(Conversation.objects.filter(pk=cid).exists())
        self.assertEqual((Message.objects.filter(conversation_id=cid).count(), Participant.objects.filter(conversation_id=cid).count()), (0, 0))
        self.assertEqual(Notification.objects.filter(conversation_id=cid).count(), 0)

    def test_deleting_an_account_hands_its_chats_on_and_removes_emptied_ones(self):
        cid = self.chat()
        solo = self.chat(members=[self.dan], name='Two of us')
        c = self.client_for(self.amy)
        r = c.delete('/api/users/me/', {'password': 'pass-12345-xyz'}, format='json')
        self.assertEqual(r.status_code, 204, r.content)
        self.assertEqual(self.members(self.bob, cid), {'bob': 'admin', 'cat': 'member'})
        self.assertEqual(self.members(self.dan, solo), {'dan': 'admin'})                 # left alone, but not left without an admin
        self.client_for(self.dan).delete('/api/users/me/', {'password': 'pass-12345-xyz'}, format='json')
        self.assertFalse(Conversation.objects.filter(pk=solo).exists())
        self.assertTrue(Conversation.objects.filter(pk=cid).exists())

    def test_the_creator_field_survives_their_departure_and_nothing_else_breaks(self):
        cid = self.chat()
        self.client_for(self.amy).delete('/api/users/me/', {'password': 'pass-12345-xyz'}, format='json')
        self.assertIsNone(Conversation.objects.get(pk=cid).created_by)
        self.say(self.bob, cid, 'still works')


class ListingCostTests(GroupChatBase):
    def test_the_conversation_list_costs_the_same_however_many_groups_and_members(self):
        def cost():
            with CaptureQueriesContext(connection) as q:
                r = self.client_for(self.amy).get('/api/chat/conversations/')
            self.assertEqual(r.status_code, 200)
            return len(q), len(r.data['results'])
        self.chat(members=[self.bob])
        one, n1 = cost()
        crowd = [self.make_user(f'q{i}') for i in range(8)]
        for i in range(6):
            cid = self.chat(members=crowd[:4 + i], name=f'g{i}')
            self.say(crowd[0], cid, 'x')
        self.client_for(self.amy).post('/api/chat/conversations/', {'user_id': self.dan.pk}, format='json')
        many, n2 = cost()
        self.assertEqual((n1, n2), (1, 8))
        self.assertEqual(one, many)

    def test_the_list_shows_a_preview_of_members_and_the_detail_shows_all(self):
        crowd = [self.make_user(f'm{i}') for i in range(7)]
        cid = self.chat(members=crowd)
        item = self.item(self.amy, cid)
        self.assertEqual((item['member_count'], len(item['members'])), (8, 4))
        self.assertNotIn('amy', [m['user']['username'] for m in item['members']])
        self.assertEqual(len(self.detail(self.amy, cid)['members']), 8)

    def test_a_direct_conversation_still_looks_as_before_plus_its_kind(self):
        r = self.client_for(self.amy).post('/api/chat/conversations/', {'user_id': self.bob.pk}, format='json')
        self.assertEqual((r.data['kind'], r.data['name'], r.data['user']['username'], 'members' in r.data), ('direct', '', 'bob', False))


class CallStateOfAGroupChatTests(GroupChatBase):
    def test_members_see_an_idle_room_and_outsiders_cannot_ask(self):
        cid = self.chat()
        r = self.client_for(self.bob).get(f'/api/chat/conversations/{cid}/call/')
        self.assertEqual((r.status_code, r.data['active'], r.data['participants'], r.data['joinable']), (200, False, [], True))
        self.assertEqual(self.client_for(self.dan).get(f'/api/chat/conversations/{cid}/call/').status_code, 404)

    def test_a_chat_call_is_not_visible_in_a_community_group_with_the_same_number(self):
        gid = self.client_for(self.amy).post('/api/groups/', {'name': 'club', 'privacy': 'public'}, format='multipart').data['id']
        chat = Conversation.objects.create(pk=gid, kind='group', name='Same number')          # the very same id as the community group
        Participant.objects.create(conversation=chat, user=self.amy, role='admin')
        Participant.objects.create(conversation=chat, user=self.bob)
        GroupCallParticipant.objects.create(conversation_id=gid, user=self.amy, channel_name='ch')
        self.assertTrue(self.client_for(self.bob).get(f'/api/chat/conversations/{gid}/call/').data['active'])
        self.assertFalse(self.client_for(self.amy).get(f'/api/chat/group-calls/{gid}/').data['active'])
