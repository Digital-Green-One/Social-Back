"""Which cache the API uses. Rate limits (`WRITE_THROTTLE`, `AUTH_THROTTLE`) and the failed-login lock live in the default
cache. Per-process memory is right for one worker (development, tests) but each extra worker would keep its own counters,
so the limits would multiply with the worker count. With REDIS_URL set (the same Redis that carries live pushes) every
worker shares one set of counters.

Kept free of Django cache imports so settings load even where the redis package is not installed; the backend named here is
only imported when it is used."""


def build_caches(env):
    url = (env.get('REDIS_URL') or '').strip()
    if not url:
        return {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
    return {'default': {
        'BACKEND': 'apps.core.cache.ResilientRedisCache',
        'LOCATION': url,
        'KEY_PREFIX': 'hubbly',
        # A dead Redis must cost a request a fraction of a second, not hang it (see ResilientRedisCache).
        'OPTIONS': {'socket_connect_timeout': 0.5, 'socket_timeout': 0.5},
    }}
