"""Server -> browser push. One channel-layer group per user (`user_<id>`); a browser tab joins its user's group after
it has authenticated on the WebSocket. The socket only *receives*: sending stays on REST, so every broadcast happens
after the normal validation, participant and block checks have already passed (the privacy rules stay in one place).

Delivery is best effort. Pushing never raises into the request that caused it, and clients keep a slow poll as a
safety net, so a Redis outage degrades to "a few seconds late", not to "messages lost"."""
import json
import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from rest_framework.renderers import JSONRenderer

log = logging.getLogger('apps.live')


def group_name(user_id):
    return f'user_{int(user_id)}'


def jsonable(data):
    """Layer backends serialise with msgpack/JSON: round-trip through DRF's encoder (datetimes, decimals...)."""
    return json.loads(JSONRenderer().render(data))


def _send(user_ids, event):
    layer = get_channel_layer()
    if layer is None:
        return
    for uid in user_ids:
        try:
            async_to_sync(layer.group_send)(group_name(uid), {'type': 'live.event', 'event': event})
        except Exception:  # noqa: BLE001 - never break the request because the push failed
            log.warning('live push failed for user %s', uid, exc_info=True)


def push(user_ids, event):
    """Push `event` (a JSON-able dict) to every tab of the given users once the surrounding transaction commits."""
    ids = sorted({int(u) for u in user_ids})
    if ids:
        transaction.on_commit(lambda: _send(ids, event))
