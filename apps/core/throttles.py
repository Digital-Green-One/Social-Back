from rest_framework.throttling import AnonRateThrottle, UserRateThrottle


class WriteThrottle(UserRateThrottle):
    """Limits state-changing requests (POST/PUT/PATCH/DELETE) per user (per IP when anonymous).
    Reads are never throttled. Slows spam/scraping bots without bothering normal use."""
    scope = 'write'

    def allow_request(self, request, view):
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return True
        return super().allow_request(request, view)


class GroupChatThrottle(UserRateThrottle):
    """Creating a group chat and adding people to one, per user. Adding someone puts a stranger's name in front of them,
    so this is deliberately tighter than ordinary writes (see GROUP_CHAT_THROTTLE)."""
    scope = 'group_chat'


class EmailThrottle(UserRateThrottle):
    """Anything that makes the server send an email on request (resending a verification link), per user."""
    scope = 'email'


class PublicThrottle(AnonRateThrottle):
    """The sign-in-free preview endpoints (apps/core/public.py), per address. The web server asks on behalf of crawlers and
    forwards their address, so the limit is generous: it only has to stop someone walking every id."""
    scope = 'public'
