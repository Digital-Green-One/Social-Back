"""A Redis cache that fails open.

Rate limits and the login lock are protections, not the product: if Redis is unreachable the API should keep serving, not
return a 500 for every write and every sign-in. Each operation therefore catches a connection problem, logs it, and answers
as if the key were not there (counters read as zero, so nobody is blocked while the shared counters are down). The cost of
failing open is that limits are not enforced during the outage; the warning in the log says so. Live pushes follow the same
rule (see core/live.py)."""
import logging

from django.core.cache.backends.base import DEFAULT_TIMEOUT
from django.core.cache.backends.redis import RedisCache
from redis.exceptions import RedisError

log = logging.getLogger('apps.cache')
DOWN = (RedisError, OSError)


class ResilientRedisCache(RedisCache):
    def _down(self, op, exc):
        log.warning('cache %s failed (%s): rate limits and the login lock are not enforced while Redis is unreachable', op, exc)

    def get(self, key, default=None, version=None):
        try:
            return super().get(key, default, version)
        except DOWN as e:
            self._down('get', e)
            return default

    def set(self, key, value, timeout=DEFAULT_TIMEOUT, version=None):
        try:
            return super().set(key, value, timeout, version)
        except DOWN as e:
            self._down('set', e)

    def add(self, key, value, timeout=DEFAULT_TIMEOUT, version=None):
        try:
            return super().add(key, value, timeout, version)
        except DOWN as e:
            self._down('add', e)
            return True            # "it was new": callers then carry on without a counter to increment

    def incr(self, key, delta=1, version=None):
        try:
            return super().incr(key, delta, version)
        except DOWN as e:
            self._down('incr', e)
            return 0

    def delete(self, key, version=None):
        try:
            return super().delete(key, version)
        except DOWN as e:
            self._down('delete', e)
            return False
