import asyncio
import time

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import User
from apps.accounts.serializers import MiniUserSerializer
from apps.core.live import group_name, jsonable

from .calls import CallMixin
from .groupcalls import GroupCallMixin

AUTH_TIMEOUT = 5          # seconds to send the login frame after connecting
TYPING_MIN_INTERVAL = 1.0  # seconds between "typing" frames from one socket; extra ones are dropped
CLOSE_UNAUTHORIZED = 4401  # the client should fetch a fresh access token, then reconnect
ACTIVE_RECHECK = 60        # seconds between checks that the signed-in account is still active (see receive_json)


@database_sync_to_async
def _active_user(token):
    try:
        t = AccessToken(token)
        user = User.objects.get(pk=t['user_id'], is_active=True)
    except (TokenError, User.DoesNotExist, KeyError):
        return None, 0
    return user, int(t['exp'])


@database_sync_to_async
def _is_active(user_id):
    return User.objects.filter(pk=user_id, is_active=True).exists()


@database_sync_to_async
def _typing_recipients(user, conversation_id):
    """Who should be told `user` is typing in this conversation: the other participants, but only if `user` is really
    in it and the conversation is not hidden by a block (the same rule the REST chat endpoints use). In a group chat the
    people `user` has a block with (either way) are left out: they must not even see that this person is typing."""
    from apps.friends.services import blocked_ids

    from .models import Participant
    from .views import my_participations

    if not my_participations(user).filter(conversation_id=conversation_id).exists():
        return []
    qs = Participant.objects.filter(conversation_id=conversation_id).exclude(user=user)
    hidden = blocked_ids(user)
    if hidden:
        qs = qs.exclude(user_id__in=hidden)
    return list(qs.values_list('user_id', flat=True))


class LiveConsumer(CallMixin, GroupCallMixin, AsyncJsonWebsocketConsumer):
    """One socket per browser tab. Protocol (JSON frames):
        client -> {"type": "auth", "token": "<access jwt>"}          must be the first frame, within 5 s
        server -> {"type": "ready"}                                   then the server pushes events:
        server -> {"type": "message", "conversation_id", "message"}   a chat message in one of my conversations
        server -> {"type": "notification"}                            something new in my notifications
        client -> {"type": "typing", "conversation_id": N, "typing": bool}
        server -> {"type": "typing", "conversation_id": N, "user_id": M, "name": "...", "typing": bool}   someone is typing
        client -> {"type": "ping"}  /  server -> {"type": "pong"}     keep-alive through proxies
    The token travels in a frame, not in the URL, so it never lands in access logs or browser history."""

    user = None
    _checked = 0.0
    _timers = ()
    _last_typing = 0.0
    mini = None

    async def connect(self):
        self.init_calls()
        self.init_group_calls()
        await self.accept()
        self._timers = [asyncio.get_running_loop().call_later(
            AUTH_TIMEOUT, lambda: asyncio.ensure_future(self.close(code=CLOSE_UNAUTHORIZED)) if self.user is None else None)]

    async def receive_json(self, content, **kwargs):
        kind = content.get('type') if isinstance(content, dict) else None
        if self.user is None:
            if kind != 'auth' or not isinstance(content.get('token'), str):
                return await self.close(code=CLOSE_UNAUTHORIZED)
            user, exp = await _active_user(content['token'])
            if user is None:
                return await self.close(code=CLOSE_UNAUTHORIZED)
            self.user = user
            self._checked = time.monotonic()
            self.mini = jsonable(MiniUserSerializer(user).data)
            await self.channel_layer.group_add(group_name(user.pk), self.channel_name)
            # The socket must not outlive its token: close at expiry and let the client re-authenticate.
            self._timers.append(asyncio.get_running_loop().call_later(
                max(1, exp - time.time()), lambda: asyncio.ensure_future(self.close(code=CLOSE_UNAUTHORIZED))))
            return await self.send_json({'type': 'ready'})
        if kind == 'ping':
            # REST stops answering a deactivated account at once; the socket must not outlive that for the rest of its token's
            # life. The client pings every 25 s, so this re-checks about once a minute without a query per frame.
            if time.monotonic() - self._checked >= ACTIVE_RECHECK:
                self._checked = time.monotonic()
                if not await _is_active(self.user.pk):
                    return await self.close(code=CLOSE_UNAUTHORIZED)
            await self.send_json({'type': 'pong'})
            await self.gcall_keepalive()
        elif kind == 'typing':
            await self.relay_typing(content)
        elif isinstance(kind, str) and kind.startswith('call.'):
            await self.handle_call_frame(kind, content)
        elif isinstance(kind, str) and kind.startswith('gcall.'):
            await self.handle_gcall_frame(kind, content)

    async def relay_typing(self, content):
        cid, flag = content.get('conversation_id'), content.get('typing', True)
        if not isinstance(cid, int) or isinstance(cid, bool) or not isinstance(flag, bool):
            return
        now = time.monotonic()
        if flag and now - self._last_typing < TYPING_MIN_INTERVAL:  # a client cannot flood its partner
            return
        if flag:
            self._last_typing = now
        for uid in await _typing_recipients(self.user, cid):
            # `name` lets a group chat say "Amy is typing" without knowing every member; a 1:1 screen ignores it.
            await self.channel_layer.group_send(group_name(uid), {'type': 'live.event', 'event': {
                'type': 'typing', 'conversation_id': cid, 'user_id': self.user.pk, 'name': self.mini['full_name'], 'typing': flag}})

    async def live_event(self, message):
        await self.send_json(message['event'])

    async def disconnect(self, code):
        if self.user is not None:
            await self.drop_calls_on_disconnect()
            await self.drop_group_call_on_disconnect()
        for t in self._timers:
            t.cancel()
        if self.user is not None:
            await self.channel_layer.group_discard(group_name(self.user.pk), self.channel_name)
