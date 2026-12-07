"""Group audio/video calls: one call room per community Group and one per group chat, open to its members. Peer-to-peer
*mesh*: each participant holds a WebRTC connection to every other participant and the server only introduces them and
relays validated offer/answer/ICE frames (see docs/adr/0008, and 0010 for group chats).

A room is a `Room` (rooms.py): a community Group (addressed on the wire by `group_id`, unchanged) or a group chat (addressed
by `conversation_id`). Every query about a room goes through the Room, never through a bare `group_id=` keyword.

Shared state is the `GroupCallParticipant` table (not per-socket state, as in 1:1 calls), because the room spans sockets
and processes. Clients address each other by *user id*; only this server knows which socket (channel) holds a user.

Join order (matters for two people joining at once): 1) save my own row, 2) read the roster, 3) tell everyone on it.
Whoever joins second therefore always sees the first, and the first is always told; a person may learn of someone twice
(roster and join event), so clients de-duplicate by user id.

Departures are keyed by (room, user, channel): a late disconnect from an old socket must not evict the same person's
new socket after a reconnect, and announces nothing unless a row was really deleted."""
import logging
import time
from datetime import timedelta

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.conf import settings
from django.db import transaction
from django.http import Http404
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.serializers import MiniUserSerializer
from apps.communities.models import Group, Membership
from apps.communities.services import approved_group_ids
from apps.core.live import jsonable
from apps.friends.services import blocked_ids
from apps.notifications.models import Notification
from apps.notifications.services import notify_many

from .calls import clean_signal
from .models import Conversation, GroupCallParticipant, Participant
from .rooms import Room

log = logging.getLogger('apps.live')

GROUP_SIGNAL_BURST = 900        # relayed frames per minute per socket: a join against 5 peers is ~150
MEDIA = ('audio', 'video')


def _roster_qs(room):
    cutoff = timezone.now() - timedelta(seconds=settings.GROUP_CALL_STALE_SECONDS)
    return GroupCallParticipant.objects.filter(**room.where, last_seen__gte=cutoff)


def _is_member(user, room):
    """May `user` be in this room? A community Group needs an approved membership; a group chat needs a seat in it (a 1:1
    conversation is not a room at all: its calls are the ringing kind, see calls.py)."""
    if room.kind == 'group':
        return approved_group_ids(user).filter(group_id=room.id).exists()
    return Participant.objects.filter(conversation_id=room.id, user=user, conversation__kind=Conversation.GROUP).exists()


def _entries(rows):
    users = {u.pk: u for u in User.objects.filter(pk__in=[r.user_id for r in rows])}
    return [{'user_id': r.user_id, 'user': jsonable(MiniUserSerializer(users[r.user_id]).data), 'channel': r.channel_name, 'media': r.media}
            for r in rows if r.user_id in users]


def is_call_starter(mine, roster, had_fresh_slot):
    """True for the person whose join began the call: nobody else in the room joined before them, and they are not just
    returning after a reconnect. (`roster` = everyone else now in the room, `mine` = this person's slot.)"""
    return not had_fresh_slot and all((r.joined_at, r.pk) > (mine.joined_at, mine.pk) for r in roster)


def call_state(user, room):
    """The room's call as `user` may see it (REST, for the banner on the group or chat page). Members only (404
    otherwise). People you have a block with are not shown, and joining a room that contains one of them is refused,
    so `joinable` says so up front."""
    if not _is_member(user, room):
        raise Http404
    rows = list(_roster_qs(room).select_related('user').order_by('joined_at'))
    hidden = blocked_ids(user)
    others = [r for r in rows if r.user_id != user.pk]
    shown = [r for r in rows if r.user_id not in hidden]
    return {
        'active': bool(shown),
        'participants': [{'user': MiniUserSerializer(r.user).data, 'media': r.media} for r in shown],
        'max': settings.GROUP_CALL_MAX,
        'joinable': len(others) + 1 <= settings.GROUP_CALL_MAX and not any(r.user_id in hidden for r in others),
    }


@database_sync_to_async
def join_room(user, room, channel_name, media):
    """Returns ('ok', roster_excluding_me, replaced_channel_or_None, started) or (refusal_reason, None, None, False).
    `started` is True for the person whose join began the call (see below)."""
    if not _is_member(user, room):
        return 'not_member', None, None, False
    with transaction.atomic():
        # Serialises joins on PostgreSQL (a no-op on SQLite, which serialises writers anyway).
        if room.kind == 'group':
            Group.objects.select_for_update().filter(pk=room.id).first()
        else:
            Conversation.objects.select_for_update().filter(pk=room.id).first()
        others = list(_roster_qs(room).exclude(user=user))
        if len(others) + 1 > settings.GROUP_CALL_MAX:
            return 'full', None, None, False
        if blocked_ids(user) & {r.user_id for r in others}:
            return 'blocked', None, None, False
        mine_before = GroupCallParticipant.objects.filter(**room.where, user=user).first()
        previous = mine_before.channel_name if mine_before else None
        had_fresh_slot = bool(mine_before and mine_before.last_seen >= timezone.now() - timedelta(seconds=settings.GROUP_CALL_STALE_SECONDS))
        mine, _ = GroupCallParticipant.objects.update_or_create(              # 1) save my own row first
            **room.where, user=user,
            defaults={'channel_name': channel_name, 'media': media, 'last_seen': timezone.now()})
        roster = list(_roster_qs(room).exclude(user=user))                   # 2) then read the roster
    # Who started the call? The person whose slot is the EARLIEST of everyone now in the room, and who is not just
    # coming back after a reconnect. Counting "was the roster empty" is not enough: two people joining at the same
    # moment can each see the other and neither would count as the starter (nobody would be notified); the earliest
    # slot is the same answer for both of them, so exactly one of them notifies.
    started = is_call_starter(mine, roster, had_fresh_slot)
    return 'ok', _entries(roster), (previous if previous and previous != channel_name else None), started


@database_sync_to_async
def notify_call_started(user, room, media, mini):
    """Tell the room's members a call has started: a bell notification for each, plus one live event so people who are
    online get a "Join" prompt. Bounded (see settings): at most GROUP_CALL_NOTIFY_MAX members, and not again within
    GROUP_CALL_NOTIFY_COOLDOWN_SECONDS of the last time for this room, so starting and stopping cannot be used to ping everyone.
    Members who already have an unread "call" notification for this room are skipped rather than piled onto."""
    if room.kind == 'group':
        place = Group.objects.filter(pk=room.id).first()
        members = Membership.objects.filter(group_id=room.id, status=Membership.APPROVED).exclude(user=user)
    else:
        place = Conversation.objects.filter(pk=room.id, kind=Conversation.GROUP).first()
        members = Participant.objects.filter(conversation_id=room.id).exclude(user=user)
    if place is None:
        return 0
    cooldown = timezone.now() - timedelta(seconds=settings.GROUP_CALL_NOTIFY_COOLDOWN_SECONDS)
    if Notification.objects.filter(verb='group_call', **room.where, created_at__gte=cooldown).exists():
        return 0
    ids = list(members.order_by('-id').values_list('user_id', flat=True)[:settings.GROUP_CALL_NOTIFY_MAX])
    unread = set(Notification.objects.filter(verb='group_call', **room.where, read=False, recipient_id__in=ids)
                 .values_list('recipient_id', flat=True))
    return notify_many([m for m in ids if m not in unread], user, 'group_call',
                       group=place if room.kind == 'group' else None, conversation=place if room.kind == 'chat' else None,
                       event={'type': 'gcall.started', **room.wire, 'group_name': place.name, 'media': media, 'starter': mini})


@database_sync_to_async
def leave_room(user, room, channel_name):
    """Delete MY slot only if this very socket still holds it. Returns the channels to notify, or None if nothing was deleted."""
    deleted, _ = GroupCallParticipant.objects.filter(**room.where, user=user, channel_name=channel_name).delete()
    if not deleted:
        return None
    return list(_roster_qs(room).values_list('channel_name', flat=True))


@database_sync_to_async
def heartbeat(user, room, channel_name):
    GroupCallParticipant.objects.filter(**room.where, user=user, channel_name=channel_name).update(last_seen=timezone.now())


def eject_from_call(room, user_id):
    """Take a person out of a room's call right now, because they were removed from the chat (or left it): delete their
    slot, and once the surrounding transaction commits tell their socket(s) to stand down and everyone else that they
    left. Without this a removed member would keep hearing the call until they hung up themselves."""
    mine = list(GroupCallParticipant.objects.filter(**room.where, user_id=user_id))
    if not mine:
        return
    others = [r.channel_name for r in _roster_qs(room).exclude(user_id=user_id)]
    GroupCallParticipant.objects.filter(pk__in=[m.pk for m in mine]).delete()
    channels = [m.channel_name for m in mine]

    def send():
        layer = get_channel_layer()
        if layer is None:
            return
        for ch in channels:
            try:
                async_to_sync(layer.send)(ch, {'type': 'live.gcall_kicked', 'room': room.key, 'channel': ch, 'reason': 'removed'})
                for other in others:       # `removed`: unlike an ordinary departure this is final, drop their connection at once
                    async_to_sync(layer.send)(other, {'type': 'live.gcall_peer_left', 'room': room.key, 'user_id': user_id, 'channel': ch,
                                                      'removed': True})
            except Exception:  # noqa: BLE001 - never break the request because the push failed
                log.warning('call eject push failed for user %s', user_id, exc_info=True)
    transaction.on_commit(send)


class GroupCallMixin:
    gcall = None             # {'room': Room, 'peers': {user_id: channel_name}} while this socket is in a room
    _group_signal_times: list

    def init_group_calls(self):
        self.gcall, self._group_signal_times = None, []

    def _in(self, key):
        """Is this socket currently in the room a channel-layer message is about?"""
        return self.gcall is not None and self.gcall['room'].key == key

    async def handle_gcall_frame(self, kind, content):
        room = Room.from_frame(content)         # exactly one of group_id / conversation_id, else the frame is ignored
        if room is None:
            return
        if kind == 'gcall.join':
            await self.gcall_join(room, content.get('media'))
        elif kind == 'gcall.leave':
            await self.gcall_leave(room)
        elif kind == 'gcall.signal':
            await self.gcall_signal(room, content.get('to'), content.get('data'))

    async def gcall_join(self, room, media):
        if media not in MEDIA:
            return
        if self.gcall is not None and self.gcall['room'] != room:         # one room per socket (and per person)
            return await self.send_json({'type': 'gcall.ended', **room.wire, 'reason': 'busy'})
        if any(c['role'] == 'caller' or c['state'] == 'active' for c in self.calls.values()):
            return await self.send_json({'type': 'gcall.ended', **room.wire, 'reason': 'busy'})
        status, roster, replaced, started = await join_room(self.user, room, self.channel_name, media)
        if status != 'ok':
            return await self.send_json({'type': 'gcall.ended', **room.wire, 'reason': status})
        if replaced:                                                       # same person joined from another tab: that tab leaves
            await self.channel_layer.send(replaced, {'type': 'live.gcall_kicked', 'room': room.key, 'channel': replaced,
                                                     'reason': 'joined_elsewhere'})
        self.gcall = {'room': room, 'peers': {r['user_id']: r['channel'] for r in roster}}
        await self.send_json({'type': 'gcall.joined', **room.wire, 'max': settings.GROUP_CALL_MAX,
                              'participants': [{'user': r['user'], 'media': r['media']} for r in roster]})
        for r in roster:                                                   # 3) tell everyone who was already there
            await self.channel_layer.send(r['channel'], {'type': 'live.gcall_peer_joined', 'room': room.key, 'user_id': self.user.pk,
                                                         'user': self.mini, 'media': media, 'channel': self.channel_name})
        if started:                                                        # after the joiner has been answered: never delay a join for this
            await notify_call_started(self.user, room, media, self.mini)

    async def gcall_leave(self, room):
        if self.gcall is None or self.gcall['room'] != room:
            return
        self.gcall = None
        channels = await leave_room(self.user, room, self.channel_name)
        for ch in channels or []:
            await self.channel_layer.send(ch, {'type': 'live.gcall_peer_left', 'room': room.key, 'user_id': self.user.pk, 'channel': self.channel_name})

    async def gcall_signal(self, room, to, data):
        if self.gcall is None or self.gcall['room'] != room or not isinstance(to, int) or isinstance(to, bool):
            return
        channel = self.gcall['peers'].get(to)
        if channel is None:
            return
        now = time.monotonic()
        self._group_signal_times = [t for t in self._group_signal_times if now - t < 60]
        if len(self._group_signal_times) >= GROUP_SIGNAL_BURST:
            return
        self._group_signal_times.append(now)
        clean = clean_signal(data)
        if clean is not None:
            await self.channel_layer.send(channel, {'type': 'live.gcall_signal', 'room': room.key, 'from_id': self.user.pk,
                                                    'from_user': self.mini, 'channel': self.channel_name, 'data': clean})

    async def gcall_keepalive(self):
        if self.gcall is not None:
            await heartbeat(self.user, self.gcall['room'], self.channel_name)

    # -- events from other sockets ------------------------------------------------------------------------------
    async def live_gcall_peer_joined(self, m):
        if not self._in(m['room']):
            return
        self.gcall['peers'][m['user_id']] = m['channel']                   # also updates the channel after a rejoin
        await self.send_json({'type': 'gcall.peer_joined', **self.gcall['room'].wire, 'user': m['user'], 'media': m['media']})

    async def live_gcall_peer_left(self, m):
        if not self._in(m['room']):
            return
        if self.gcall['peers'].get(m['user_id']) == m['channel']:         # ignore a stale socket's goodbye after they rejoined
            del self.gcall['peers'][m['user_id']]
            await self.send_json({'type': 'gcall.peer_left', **self.gcall['room'].wire, 'user_id': m['user_id'],
                                  **({'removed': True} if m.get('removed') else {})})

    async def live_gcall_signal(self, m):
        if not self._in(m['room']):
            return
        self.gcall['peers'][m['from_id']] = m['channel']
        await self.send_json({'type': 'gcall.signal', **self.gcall['room'].wire, 'from': m['from_user'], 'data': m['data']})

    async def live_gcall_kicked(self, m):
        """This socket has to leave its room: because the same person joined from another tab ('joined_elsewhere': their
        row now belongs to the newer socket, so it must not be deleted), or because they were removed from the chat."""
        if self._in(m['room']) and m['channel'] == self.channel_name:
            room = self.gcall['room']
            self.gcall = None
            await self.send_json({'type': 'gcall.ended', **room.wire, 'reason': m.get('reason', 'joined_elsewhere')})

    async def drop_group_call_on_disconnect(self):
        if self.gcall is not None:
            await self.gcall_leave(self.gcall['room'])
