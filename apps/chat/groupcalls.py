"""Group audio/video calls: one call room per community Group, open to approved members. Peer-to-peer *mesh*: each
participant holds a WebRTC connection to every other participant and the server only introduces them and relays
validated offer/answer/ICE frames (see docs/adr/0008).

Shared state is the `GroupCallParticipant` table (not per-socket state, as in 1:1 calls), because the room spans sockets
and processes. Clients address each other by *user id*; only this server knows which socket (channel) holds a user.

Join order (matters for two people joining at once): 1) save my own row, 2) read the roster, 3) tell everyone on it.
Whoever joins second therefore always sees the first, and the first is always told; a person may learn of someone twice
(roster and join event), so clients de-duplicate by user id.

Departures are keyed by (group, user, channel): a late disconnect from an old socket must not evict the same person's
new socket after a reconnect, and announces nothing unless a row was really deleted."""
import time
from datetime import timedelta

from channels.db import database_sync_to_async
from django.conf import settings
from django.db import transaction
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
from .models import GroupCallParticipant

GROUP_SIGNAL_BURST = 900        # relayed frames per minute per socket: a join against 5 peers is ~150
MEDIA = ('audio', 'video')


def _roster_qs(group_id):
    cutoff = timezone.now() - timedelta(seconds=settings.GROUP_CALL_STALE_SECONDS)
    return GroupCallParticipant.objects.filter(group_id=group_id, last_seen__gte=cutoff)


def _entries(rows):
    users = {u.pk: u for u in User.objects.filter(pk__in=[r.user_id for r in rows])}
    return [{'user_id': r.user_id, 'user': jsonable(MiniUserSerializer(users[r.user_id]).data), 'channel': r.channel_name, 'media': r.media}
            for r in rows if r.user_id in users]


def is_call_starter(mine, roster, had_fresh_slot):
    """True for the person whose join began the call: nobody else in the room joined before them, and they are not just
    returning after a reconnect. (`roster` = everyone else now in the room, `mine` = this person's slot.)"""
    return not had_fresh_slot and all((r.joined_at, r.pk) > (mine.joined_at, mine.pk) for r in roster)


@database_sync_to_async
def join_room(user, group_id, channel_name, media):
    """Returns ('ok', roster_excluding_me, replaced_channel_or_None, started) or (refusal_reason, None, None, False).
    `started` is True for the person whose join began the call (see below)."""
    if not approved_group_ids(user).filter(group_id=group_id).exists():
        return 'not_member', None, None, False
    with transaction.atomic():
        Group.objects.select_for_update().filter(pk=group_id).first()        # serialises joins on PostgreSQL
        others = list(_roster_qs(group_id).exclude(user=user))
        if len(others) + 1 > settings.GROUP_CALL_MAX:
            return 'full', None, None, False
        if blocked_ids(user) & {r.user_id for r in others}:
            return 'blocked', None, None, False
        mine_before = GroupCallParticipant.objects.filter(group_id=group_id, user=user).first()
        previous = mine_before.channel_name if mine_before else None
        had_fresh_slot = bool(mine_before and mine_before.last_seen >= timezone.now() - timedelta(seconds=settings.GROUP_CALL_STALE_SECONDS))
        mine, _ = GroupCallParticipant.objects.update_or_create(              # 1) save my own row first
            group_id=group_id, user=user,
            defaults={'channel_name': channel_name, 'media': media, 'last_seen': timezone.now()})
        roster = list(_roster_qs(group_id).exclude(user=user))               # 2) then read the roster
    # Who started the call? The person whose slot is the EARLIEST of everyone now in the room, and who is not just
    # coming back after a reconnect. Counting "was the roster empty" is not enough: two people joining at the same
    # moment can each see the other and neither would count as the starter (nobody would be notified); the earliest
    # slot is the same answer for both of them, so exactly one of them notifies.
    started = is_call_starter(mine, roster, had_fresh_slot)
    return 'ok', _entries(roster), (previous if previous and previous != channel_name else None), started


@database_sync_to_async
def notify_call_started(user, group_id, media, mini):
    """Tell the group's members a call has started: a bell notification for each, plus one live event so people who are
    online get a "Join" prompt. Bounded (see settings): at most GROUP_CALL_NOTIFY_MAX members, and not again within
    GROUP_CALL_NOTIFY_COOLDOWN_SECONDS of the last time for this group, so starting and stopping cannot be used to ping everyone.
    Members who already have an unread "call" notification for this group are skipped rather than piled onto."""
    group = Group.objects.filter(pk=group_id).first()
    if group is None:
        return 0
    cooldown = timezone.now() - timedelta(seconds=settings.GROUP_CALL_NOTIFY_COOLDOWN_SECONDS)
    if Notification.objects.filter(verb='group_call', group_id=group_id, created_at__gte=cooldown).exists():
        return 0
    members = list(Membership.objects.filter(group_id=group_id, status=Membership.APPROVED).exclude(user=user)
                   .order_by('-id').values_list('user_id', flat=True)[:settings.GROUP_CALL_NOTIFY_MAX])
    unread = set(Notification.objects.filter(verb='group_call', group_id=group_id, read=False, recipient_id__in=members)
                 .values_list('recipient_id', flat=True))
    return notify_many([m for m in members if m not in unread], user, 'group_call', group=group,
                       event={'type': 'gcall.started', 'group_id': group_id, 'group_name': group.name, 'media': media, 'starter': mini})


@database_sync_to_async
def leave_room(user, group_id, channel_name):
    """Delete MY slot only if this very socket still holds it. Returns the channels to notify, or None if nothing was deleted."""
    deleted, _ = GroupCallParticipant.objects.filter(group_id=group_id, user=user, channel_name=channel_name).delete()
    if not deleted:
        return None
    return list(_roster_qs(group_id).values_list('channel_name', flat=True))


@database_sync_to_async
def heartbeat(user, group_id, channel_name):
    GroupCallParticipant.objects.filter(group_id=group_id, user=user, channel_name=channel_name).update(last_seen=timezone.now())


class GroupCallMixin:
    gcall = None             # {'group_id': int, 'peers': {user_id: channel_name}} while this socket is in a room
    _group_signal_times: list

    def init_group_calls(self):
        self.gcall, self._group_signal_times = None, []

    async def handle_gcall_frame(self, kind, content):
        gid = content.get('group_id')
        if not isinstance(gid, int) or isinstance(gid, bool):
            return
        if kind == 'gcall.join':
            await self.gcall_join(gid, content.get('media'))
        elif kind == 'gcall.leave':
            await self.gcall_leave(gid)
        elif kind == 'gcall.signal':
            await self.gcall_signal(gid, content.get('to'), content.get('data'))

    async def gcall_join(self, gid, media):
        if media not in MEDIA:
            return
        if self.gcall is not None and self.gcall['group_id'] != gid:      # one room per socket (and per person)
            return await self.send_json({'type': 'gcall.ended', 'group_id': gid, 'reason': 'busy'})
        if any(c['role'] == 'caller' or c['state'] == 'active' for c in self.calls.values()):
            return await self.send_json({'type': 'gcall.ended', 'group_id': gid, 'reason': 'busy'})
        status, roster, replaced, started = await join_room(self.user, gid, self.channel_name, media)
        if status != 'ok':
            return await self.send_json({'type': 'gcall.ended', 'group_id': gid, 'reason': status})
        if replaced:                                                       # same person joined from another tab: that tab leaves
            await self.channel_layer.send(replaced, {'type': 'live.gcall_kicked', 'group_id': gid, 'channel': replaced})
        self.gcall = {'group_id': gid, 'peers': {r['user_id']: r['channel'] for r in roster}}
        await self.send_json({'type': 'gcall.joined', 'group_id': gid, 'max': settings.GROUP_CALL_MAX,
                              'participants': [{'user': r['user'], 'media': r['media']} for r in roster]})
        for r in roster:                                                   # 3) tell everyone who was already there
            await self.channel_layer.send(r['channel'], {'type': 'live.gcall_peer_joined', 'group_id': gid, 'user_id': self.user.pk,
                                                         'user': self.mini, 'media': media, 'channel': self.channel_name})
        if started:                                                        # after the joiner has been answered: never delay a join for this
            await notify_call_started(self.user, gid, media, self.mini)

    async def gcall_leave(self, gid):
        if self.gcall is None or self.gcall['group_id'] != gid:
            return
        self.gcall = None
        channels = await leave_room(self.user, gid, self.channel_name)
        for ch in channels or []:
            await self.channel_layer.send(ch, {'type': 'live.gcall_peer_left', 'group_id': gid, 'user_id': self.user.pk, 'channel': self.channel_name})

    async def gcall_signal(self, gid, to, data):
        if self.gcall is None or self.gcall['group_id'] != gid or not isinstance(to, int) or isinstance(to, bool):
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
            await self.channel_layer.send(channel, {'type': 'live.gcall_signal', 'group_id': gid, 'from_id': self.user.pk,
                                                    'from_user': self.mini, 'channel': self.channel_name, 'data': clean})

    async def gcall_keepalive(self):
        if self.gcall is not None:
            await heartbeat(self.user, self.gcall['group_id'], self.channel_name)

    # -- events from other sockets ------------------------------------------------------------------------------
    async def live_gcall_peer_joined(self, m):
        if self.gcall is None or self.gcall['group_id'] != m['group_id']:
            return
        self.gcall['peers'][m['user_id']] = m['channel']                   # also updates the channel after a rejoin
        await self.send_json({'type': 'gcall.peer_joined', 'group_id': m['group_id'], 'user': m['user'], 'media': m['media']})

    async def live_gcall_peer_left(self, m):
        if self.gcall is None or self.gcall['group_id'] != m['group_id']:
            return
        if self.gcall['peers'].get(m['user_id']) == m['channel']:         # ignore a stale socket's goodbye after they rejoined
            del self.gcall['peers'][m['user_id']]
            await self.send_json({'type': 'gcall.peer_left', 'group_id': m['group_id'], 'user_id': m['user_id']})

    async def live_gcall_signal(self, m):
        if self.gcall is None or self.gcall['group_id'] != m['group_id']:
            return
        self.gcall['peers'][m['from_id']] = m['channel']
        await self.send_json({'type': 'gcall.signal', 'group_id': m['group_id'], 'from': m['from_user'], 'data': m['data']})

    async def live_gcall_kicked(self, m):
        if self.gcall is not None and m['channel'] == self.channel_name:
            gid = self.gcall['group_id']
            self.gcall = None                                              # its row now belongs to the newer socket: do not delete it
            await self.send_json({'type': 'gcall.ended', 'group_id': gid, 'reason': 'joined_elsewhere'})

    async def drop_group_call_on_disconnect(self):
        if self.gcall is not None:
            await self.gcall_leave(self.gcall['group_id'])
