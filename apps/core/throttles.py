from rest_framework.throttling import UserRateThrottle


class WriteThrottle(UserRateThrottle):
    """Limits state-changing requests (POST/PUT/PATCH/DELETE) per user (per IP when anonymous).
    Reads are never throttled. Slows spam/scraping bots without bothering normal use."""
    scope = 'write'

    def allow_request(self, request, view):
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return True
        return super().allow_request(request, view)
