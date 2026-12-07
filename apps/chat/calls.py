"""1:1 audio/video call signalling for the live WebSocket (WebRTC). The media itself flows browser to browser; the
server only introduces the two sides and relays a small set of validated frames. See docs/adr/0007.

Per-socket state (each browser tab is one consumer), so nothing is trusted from client-supplied ids:
  pending[call_id]  calls this tab was told are ringing; only these can be accepted or declined here
  calls[call_id]    calls this tab is part of: ringing (caller side) or active, with the peer's exact channel

Multi-tab: an invite rings every tab of the callee (their user group). The first tab to accept is linked to the caller
*channel to channel*; all offer/answer/ICE frames use that link, never the group, so exactly one tab negotiates. The
other tabs are told to stop ringing. Frames are rebuilt from whitelisted fields, never forwarded as received."""
import time
import uuid

from channels.db import database_sync_to_async

from apps.core.live import group_name, jsonable

MAX_SDP = 64_000
MAX_CANDIDATE = 2_000
INVITE_MIN_INTERVAL = 3.0       # seconds between invites from one socket
SIGNAL_BURST = 300              # signalling frames allowed per minute per socket (a call needs ~30)
MEDIA = ('audio', 'video')


@database_sync_to_async
def call_peer(user, conversation_id):
    """The one other participant of a 1:1 conversation `user` may call, or None (not a participant, hidden by a
    block, or not a 1:1 conversation). Same rule as the REST chat endpoints. A group chat is never a 1:1 conversation,
    even with only two people left in it: it has call *rooms*, not ringing (see groupcalls.py)."""
    from .models import Conversation, Participant
    from .views import my_participations

    if not my_participations(user).filter(conversation_id=conversation_id, conversation__kind=Conversation.DIRECT).exists():
        return None
    others = list(Participant.objects.filter(conversation_id=conversation_id).exclude(user=user)
                  .values_list('user_id', flat=True))
    return others[0] if len(others) == 1 else None


def clean_signal(data):
    """Whitelist and size-limit an offer/answer/candidate. Returns a new dict, or None if it is not acceptable."""
    if not isinstance(data, dict):
        return None
    kind = data.get('kind')
    if kind in ('offer', 'answer'):
        sdp = data.get('sdp')
        if isinstance(sdp, str) and 0 < len(sdp) <= MAX_SDP:
            return {'kind': kind, 'sdp': sdp}
    elif kind == 'candidate':
        cand, mid, idx = data.get('candidate', ''), data.get('sdpMid'), data.get('sdpMLineIndex')
        if (isinstance(cand, str) and len(cand) <= MAX_CANDIDATE
                and (mid is None or (isinstance(mid, str) and len(mid) <= 100))
                and (idx is None or (isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < 64))):
            return {'kind': 'candidate', 'candidate': cand, 'sdpMid': mid, 'sdpMLineIndex': idx}
    return None


class CallMixin:
    pending: dict
    calls: dict
    _last_invite = 0.0
    _signal_times: list

    def init_calls(self):
        self.pending, self.calls, self._signal_times = {}, {}, []

    # -- frames from this tab ------------------------------------------------------------------------------------
    async def handle_call_frame(self, kind, content):
        cid = content.get('call_id')
        if kind == 'call.invite':
            return await self.call_invite(content)
        if not isinstance(cid, str):
            return
        if kind == 'call.accept':
            await self.call_accept(cid)
        elif kind == 'call.reject':
            await self.call_reject(cid, content.get('reason'))
        elif kind == 'call.signal':
            await self.call_signal(cid, content.get('data'))
        elif kind == 'call.end':
            await self.call_end(cid)

    async def call_invite(self, content):
        cid, media = content.get('conversation_id'), content.get('media')
        if not isinstance(cid, int) or isinstance(cid, bool) or media not in MEDIA:
            return
        now = time.monotonic()
        if now - self._last_invite < INVITE_MIN_INTERVAL:
            return
        self._last_invite = now
        if self.gcall is not None or any(c['role'] == 'caller' for c in self.calls.values()):
            return await self.send_json({'type': 'call.ended', 'call_id': None, 'reason': 'busy'})
        peer_id = await call_peer(self.user, cid)
        if peer_id is None:
            return await self.send_json({'type': 'call.ended', 'call_id': None, 'reason': 'unavailable'})
        call_id = uuid.uuid4().hex
        self.calls[call_id] = {'role': 'caller', 'state': 'ringing', 'conversation_id': cid, 'peer_id': peer_id, 'peer_channel': None}
        await self.send_json({'type': 'call.ringing', 'call_id': call_id, 'conversation_id': cid, 'media': media})
        await self.channel_layer.group_send(group_name(peer_id), {
            'type': 'live.call_incoming', 'call_id': call_id, 'conversation_id': cid, 'media': media,
            'caller': self.mini, 'caller_id': self.user.pk, 'caller_channel': self.channel_name})

    async def call_accept(self, cid):
        p = self.pending.pop(cid, None)
        if p is None:
            return
        self.calls[cid] = {'role': 'callee', 'state': 'active', 'conversation_id': p['conversation_id'],
                           'peer_id': p['caller_id'], 'peer_channel': p['caller_channel']}
        await self.channel_layer.send(p['caller_channel'], {'type': 'live.call_accepted', 'call_id': cid, 'channel': self.channel_name})
        await self._call_taken(cid, 'answered_elsewhere')

    async def call_reject(self, cid, reason=None):
        p = self.pending.pop(cid, None)
        if p is None:
            return
        reason = reason if reason in ('declined', 'busy') else 'declined'   # a fixed vocabulary, never client text
        await self.channel_layer.send(p['caller_channel'], {'type': 'live.call_ended', 'call_id': cid, 'channel': self.channel_name, 'reason': reason})
        await self._call_taken(cid, 'handled_elsewhere')

    async def call_signal(self, cid, data):
        c = self.calls.get(cid)
        if c is None or c['state'] != 'active' or not c['peer_channel']:
            return
        now = time.monotonic()
        self._signal_times = [t for t in self._signal_times if now - t < 60]
        if len(self._signal_times) >= SIGNAL_BURST:
            return
        self._signal_times.append(now)
        clean = clean_signal(data)
        if clean is None:
            return
        await self.channel_layer.send(c['peer_channel'], {'type': 'live.call_signal', 'call_id': cid, 'channel': self.channel_name, 'data': clean})

    async def call_end(self, cid):
        if cid in self.pending:          # hanging up an incoming call == declining it
            return await self.call_reject(cid)
        c = self.calls.pop(cid, None)
        if c is None:
            return
        if c['peer_channel']:
            await self.channel_layer.send(c['peer_channel'], {'type': 'live.call_ended', 'call_id': cid, 'channel': self.channel_name,
                                                              'reason': 'hangup'})
        else:                            # still ringing: tell every tab of the callee to stop
            await self.channel_layer.group_send(group_name(c['peer_id']), {'type': 'live.call_cancelled', 'call_id': cid, 'channel': self.channel_name})

    async def _call_taken(self, cid, reason):
        """Tell this user's *other* tabs to stop ringing for `cid`."""
        await self.channel_layer.group_send(group_name(self.user.pk), {'type': 'live.call_taken', 'call_id': cid,
                                                                      'channel': self.channel_name, 'reason': reason})

    async def drop_calls_on_disconnect(self):
        """Socket gone. A call that is still ringing is cancelled. A connected call is NOT ended: the media is
        peer-to-peer and this socket may only be reconnecting (it is closed on purpose when its token expires);
        the clients end it on an explicit hang-up or when the WebRTC connection itself fails."""
        for cid, c in list(self.calls.items()):
            if c['state'] == 'ringing':
                await self.channel_layer.group_send(group_name(c['peer_id']), {'type': 'live.call_cancelled', 'call_id': cid, 'channel': self.channel_name})
        self.calls.clear()
        self.pending.clear()

    # -- events delivered to this tab from other sockets ---------------------------------------------------------
    async def live_call_incoming(self, m):
        if self.user is None or m['caller_channel'] == self.channel_name:
            return
        self.pending[m['call_id']] = {'conversation_id': m['conversation_id'], 'caller_id': m['caller_id'], 'caller_channel': m['caller_channel']}
        await self.send_json({'type': 'call.incoming', 'call_id': m['call_id'], 'conversation_id': m['conversation_id'],
                              'media': m['media'], 'caller': m['caller']})

    async def live_call_accepted(self, m):
        c = self.calls.get(m['call_id'])
        if c and c['state'] == 'ringing':
            c['state'], c['peer_channel'] = 'active', m['channel']
            await self.send_json({'type': 'call.accepted', 'call_id': m['call_id']})

    async def live_call_signal(self, m):
        c = self.calls.get(m['call_id'])
        if c and c['state'] == 'active' and c['peer_channel'] == m['channel']:   # only from the linked peer tab
            await self.send_json({'type': 'call.signal', 'call_id': m['call_id'], 'data': m['data']})

    async def live_call_ended(self, m):
        c = self.calls.get(m['call_id'])
        if c and (c['peer_channel'] in (None, m['channel'])):
            del self.calls[m['call_id']]
            await self.send_json({'type': 'call.ended', 'call_id': m['call_id'], 'reason': m['reason']})

    async def live_call_cancelled(self, m):
        p = self.pending.get(m['call_id'])
        if p and p['caller_channel'] == m['channel']:
            del self.pending[m['call_id']]
            await self.send_json({'type': 'call.ended', 'call_id': m['call_id'], 'reason': 'cancelled'})

    async def live_call_taken(self, m):
        if m['channel'] != self.channel_name and self.pending.pop(m['call_id'], None) is not None:
            await self.send_json({'type': 'call.ended', 'call_id': m['call_id'], 'reason': m['reason']})
