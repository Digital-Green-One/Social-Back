"""Request tracing + access log + health probe.

* Every request gets an id (honouring a sane inbound X-Request-ID from a proxy), echoed on the response and
  stamped on every log line, so one user-reported failure can be followed through the logs.
* One structured access-log line per API request: method, path, status, duration, user id.
* /api/health/ is a readiness probe: 200 only when the database answers (orchestrators stop routing otherwise).
"""
import contextvars
import logging
import re
import time
import uuid

from django.db import connection
from django.http import JsonResponse

_request_id = contextvars.ContextVar('request_id', default='-')
_SAFE_ID = re.compile(r'^[A-Za-z0-9._-]{8,64}$')  # reject anything that could forge/inject log lines

access_log = logging.getLogger('apps.access')


class RequestIdFilter(logging.Filter):
    def filter(self, record):
        record.request_id = _request_id.get()
        return True


class RequestLogMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        inbound = request.headers.get('X-Request-ID', '')
        rid = inbound if _SAFE_ID.match(inbound) else uuid.uuid4().hex
        token = _request_id.set(rid)
        request.request_id = rid
        start = time.perf_counter()
        status = 500
        try:
            response = self.get_response(request)
            status = response.status_code
            response['X-Request-ID'] = rid
            return response
        finally:
            if not request.path.startswith('/api/health'):  # probes every few seconds would drown the log
                ms = (time.perf_counter() - start) * 1000
                user = getattr(getattr(request, 'user', None), 'pk', None)
                level = logging.ERROR if status >= 500 else logging.WARNING if ms > 1000 else logging.INFO
                access_log.log(level, 'method=%s path=%s status=%s ms=%.0f user=%s',
                               request.method, request.path, status, ms, user)
            _request_id.reset(token)


def health(request):
    """Readiness: can we reach the database? Deliberately unauthenticated and free of side effects."""
    try:
        with connection.cursor() as cur:
            cur.execute('SELECT 1')
            cur.fetchone()
    except Exception:  # noqa: BLE001 - any failure means "not ready"
        logging.getLogger('apps.health').exception('database check failed')
        return JsonResponse({'status': 'unavailable', 'database': 'down'}, status=503)
    return JsonResponse({'status': 'ok', 'database': 'up'})
