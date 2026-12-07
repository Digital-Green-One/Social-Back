import asyncio
import time

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import AccessToken

from apps.accounts.models import User

from apps.core.live import group_name

AUTH_TIMEOUT = 5          # seconds to send the login frame after connecting
CLOSE_UNAUTHORIZED = 4401  # the client should fetch a fresh access token, then reconnect


@database_sync_to_async
def _active_user(token):
    try:
        t = AccessToken(token)
        user = User.objects.get(pk=t['user_id'], is_active=True)
    except (TokenError, User.DoesNotExist, KeyError):
        return None, 0
    return user, int(t['exp'])


class LiveConsumer(AsyncJsonWebsocketConsumer):
    """One socket per browser tab. Protocol (JSON frames):
        client -> {"type": "auth", "token": "<access jwt>"}          must be the first frame, within 5 s
        server -> {"type": "ready"}                                   then the server pushes events:
        server -> {"type": "message", "conversation_id", "message"}   a chat message in one of my conversations
        server -> {"type": "notification"}                            something new in my notifications
        client -> {"type": "ping"}  /  server -> {"type": "pong"}     keep-alive through proxies
    The token travels in a frame, not in the URL, so it never lands in access logs or browser history."""

    user = None
    _timers = ()

    async def connect(self):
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
            await self.channel_layer.group_add(group_name(user.pk), self.channel_name)
            # The socket must not outlive its token: close at expiry and let the client re-authenticate.
            self._timers.append(asyncio.get_running_loop().call_later(
                max(1, exp - time.time()), lambda: asyncio.ensure_future(self.close(code=CLOSE_UNAUTHORIZED))))
            return await self.send_json({'type': 'ready'})
        if kind == 'ping':
            await self.send_json({'type': 'pong'})

    async def live_event(self, message):
        await self.send_json(message['event'])

    async def disconnect(self, code):
        for t in self._timers:
            t.cancel()
        if self.user is not None:
            await self.channel_layer.group_discard(group_name(self.user.pk), self.channel_name)
