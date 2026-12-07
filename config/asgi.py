"""ASGI entry point: plain HTTP goes to Django as before, WebSockets (`/ws/`) go to Channels."""
import os

from django.core.asgi import get_asgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django_asgi = get_asgi_application()  # must run before importing anything that touches models

from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from channels.security.websocket import AllowedHostsOriginValidator  # noqa: E402
from django.urls import path  # noqa: E402

from apps.chat.consumers import LiveConsumer  # noqa: E402

application = ProtocolTypeRouter({
    'http': django_asgi,
    # Origin must be an allowed host (blocks cross-site WebSocket hijacking); login happens in the first frame.
    'websocket': AllowedHostsOriginValidator(URLRouter([path('ws/', LiveConsumer.as_asgi())])),
})
