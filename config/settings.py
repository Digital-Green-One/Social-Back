"""Django settings. Configuration comes from environment variables (optionally a .env file)."""
import os
import sys
from datetime import timedelta
from pathlib import Path

from .caches import build_caches
from .storage import build_storages, serves_media_locally

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path):
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv(BASE_DIR / '.env')


def env_list(name, default=''):
    return [x.strip() for x in os.environ.get(name, default).split(',') if x.strip()]


TESTING = 'test' in sys.argv
DEBUG = os.environ.get('DEBUG', 'true').lower() == 'true'
SECRET_KEY = os.environ.get('SECRET_KEY', '')
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError('SECRET_KEY must be set when DEBUG is false')
    SECRET_KEY = 'dev-only-insecure-key-change-me-0123456789'
ALLOWED_HOSTS = env_list('ALLOWED_HOSTS', 'localhost,127.0.0.1')

INSTALLED_APPS = [
    'daphne',   # first: makes `runserver` serve ASGI (HTTP + WebSockets) with the same command as before
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'channels',
    'rest_framework',
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',
    'apps.core',
    'apps.accounts',
    'apps.friends',
    'apps.posts',
    'apps.communities',
    'apps.marketplace',
    'apps.stories',
    'apps.chat',
    'apps.notifications',
    'apps.moderation',
    'apps.reviews',
    'apps.credits',
    'apps.fintech',
]

MIDDLEWARE = [
    'apps.core.observability.RequestLogMiddleware',   # outermost: times the whole request, stamps request id
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',      # serves the admin's static files without nginx
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'
TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [],
    'APP_DIRS': True,
    'OPTIONS': {'context_processors': [
        'django.template.context_processors.request',
        'django.contrib.auth.context_processors.auth',
        'django.contrib.messages.context_processors.messages',
    ]},
}]
WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'

# Channel layer = how one process tells the process holding the recipient's WebSocket. In-memory is correct for a
# single process (dev, tests); with several workers/containers set REDIS_URL so they share one layer.
if os.environ.get('REDIS_URL'):
    CHANNEL_LAYERS = {'default': {'BACKEND': 'channels_redis.core.RedisChannelLayer',
                                  'CONFIG': {'hosts': [os.environ['REDIS_URL']]}}}
else:
    CHANNEL_LAYERS = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}

# Rate-limit counters and the failed-login lock: per-process memory, or Redis shared by every worker when REDIS_URL is set.
CACHES = build_caches(os.environ)

if os.environ.get('DB_ENGINE', 'sqlite') == 'postgres':
    DATABASES = {'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ.get('DB_NAME', 'hubbly'),
        'USER': os.environ.get('DB_USER', 'postgres'),
        'PASSWORD': os.environ.get('DB_PASSWORD', ''),
        'HOST': os.environ.get('DB_HOST', 'localhost'),
        'PORT': os.environ.get('DB_PORT', '5432'),
    }}
else:
    # IMMEDIATE: a transaction takes SQLite's write lock when it starts and waits its turn (up to `timeout`), instead of failing with "database
    # is locked" when another request writes between its first read and its first write (a refund while another tab polls). Dev/small installs only.
    DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': os.environ.get('SQLITE_PATH', BASE_DIR / 'db.sqlite3'),
                             'OPTIONS': {'transaction_mode': 'IMMEDIATE', 'timeout': 20}}}

AUTH_USER_MODEL = 'accounts.User'
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 8}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
# Where uploads are stored: local disk (default) or an S3-compatible bucket, chosen by STORAGE_BACKEND (see config/storage.py).
STORAGES = build_storages(os.environ)
# Serve uploads from Django itself (fine for demos/small installs; use nginx or object storage at scale). With an object
# store the browser fetches files from the bucket/CDN, so there is nothing for Django to serve.
SERVE_MEDIA = (os.environ.get('SERVE_MEDIA', 'true' if DEBUG else 'false').lower() == 'true'
               and serves_media_locally(os.environ))
MEDIA_URL = '/media/'
MEDIA_ROOT = Path(os.environ.get('MEDIA_ROOT', BASE_DIR / 'media'))
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
if TESTING:
    import tempfile
    MEDIA_ROOT = Path(tempfile.mkdtemp(prefix='hubbly-test-media-'))

# Uploads (per-file limits are enforced in core.validators)
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024        # non-file request body
DATA_UPLOAD_MAX_NUMBER_FILES = 12

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': ['rest_framework_simplejwt.authentication.JWTAuthentication'],
    'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.IsAuthenticated'],
    'DEFAULT_PAGINATION_CLASS': 'apps.core.pagination.StandardPage',
    'DEFAULT_PARSER_CLASSES': [
        'rest_framework.parsers.JSONParser',
        'rest_framework.parsers.MultiPartParser',
        'rest_framework.parsers.FormParser',
    ],
    'DEFAULT_RENDERER_CLASSES': ['rest_framework.renderers.JSONRenderer'],
    'DEFAULT_THROTTLE_CLASSES': ['apps.core.throttles.WriteThrottle'],
    # How many trusted reverse proxies sit in front of the API (each one appends the address it saw to X-Forwarded-For).
    # Unset: DRF trusts the whole header, which a client can forge. Next.js's built-in /api proxy does NOT append, so
    # leave this unset behind it; set it only when nginx/Caddy/a load balancer in front does. See .env.example.
    'NUM_PROXIES': int(os.environ['NUM_PROXIES']) if os.environ.get('NUM_PROXIES', '').strip() else None,
    'DEFAULT_THROTTLE_RATES': {
        # A seller's phone forwarding payment SMS to the hook, per key.
        'sms_hook': '100000/min' if TESTING else os.environ.get('SMS_HOOK_THROTTLE', '120/min'),
        'auth': '1000/min' if TESTING else os.environ.get('AUTH_THROTTLE', '30/min'),
        'write': '100000/min' if TESTING else os.environ.get('WRITE_THROTTLE', '120/min'),
        # Making a group chat or adding people to one puts strangers in front of other people: slower than ordinary writes.
        'group_chat': '100000/min' if TESTING else os.environ.get('GROUP_CHAT_THROTTLE', '30/hour'),
        # Sending a verification email costs real money and can annoy a stranger: very slow.
        'email': '100000/min' if TESTING else os.environ.get('EMAIL_THROTTLE', '5/hour'),
        # Link previews for people who are not signed in (shared links in chats and feeds): reads of single public items.
        'public': '100000/min' if TESTING else os.environ.get('PUBLIC_THROTTLE', '600/min'),
    },
}

# Link previews (ADR 0017): a few sign-in-free endpoints (/api/public/...) that give the web server the title, picture and price of
# PUBLIC items so a shared link shows a card in WhatsApp, Facebook, Google and so on. Nothing else is ever exposed to a
# visitor who is not signed in. PUBLIC_PREVIEWS=false switches them off (the web pages then use their generic title).
PUBLIC_PREVIEWS = os.environ.get('PUBLIC_PREVIEWS', 'true').lower() == 'true'

# Failed sign-ins allowed per account name before it is locked for the window (seconds). Counted per account, not per
# address, because the address can be forged behind the Next.js proxy (see LoginView).
LOGIN_FAILURE_LIMIT = 1000 if TESTING else int(os.environ.get('LOGIN_FAILURE_LIMIT', '10'))
LOGIN_FAILURE_WINDOW = int(os.environ.get('LOGIN_FAILURE_WINDOW', '900'))

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=int(os.environ.get('ACCESS_MINUTES', '30'))),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
}

CORS_ALLOWED_ORIGINS = env_list('CORS_ALLOWED_ORIGINS', 'http://localhost:3000,http://127.0.0.1:3000')
CSRF_TRUSTED_ORIGINS = env_list('CSRF_TRUSTED_ORIGINS', '')

if not DEBUG:
    SECURE_CONTENT_TYPE_NOSNIFF = True
    # Behind a TLS-terminating proxy (nginx, Caddy, a cloud load balancer) set HTTPS_ONLY=true.
    if os.environ.get('HTTPS_ONLY', 'false').lower() == 'true':
        SESSION_COOKIE_SECURE = True
        CSRF_COOKIE_SECURE = True
        SECURE_SSL_REDIRECT = True
        # The container's own probe is plain http on localhost; redirecting it to https would mark a healthy API unhealthy.
        SECURE_REDIRECT_EXEMPT = [r'^api/health/$']
        SECURE_HSTS_SECONDS = 31536000
        SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Email. Real sending needs credentials: set EMAIL_HOST, EMAIL_HOST_USER and EMAIL_HOST_PASSWORD (and EMAIL_PORT / EMAIL_USE_TLS /
# DEFAULT_FROM_EMAIL for your provider). Until they are set the server sends nothing: the email features (verification links,
# notification digests) switch themselves off and the app works without them. Password reset still prints its link in the API
# terminal in development, as before. EMAIL_ENABLED=false forces email off even when the credentials are present.
EMAIL_HOST = os.environ.get('EMAIL_HOST', 'localhost')
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587' if os.environ.get('EMAIL_HOST') else '25'))
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = os.environ.get('EMAIL_USE_TLS', 'true' if os.environ.get('EMAIL_HOST') else 'false').lower() == 'true'
EMAIL_ENABLED = (os.environ['EMAIL_ENABLED'].lower() in ('1', 'true', 'yes', 'on') if 'EMAIL_ENABLED' in os.environ
                 else bool(os.environ.get('EMAIL_HOST') and EMAIL_HOST_USER and EMAIL_HOST_PASSWORD))
if TESTING:
    EMAIL_ENABLED = False      # the suite must give the same result with or without credentials in the environment; tests that need email switch it on
EMAIL_BACKEND = os.environ.get('EMAIL_BACKEND', 'django.core.mail.backends.smtp.EmailBackend' if EMAIL_ENABLED
                               else 'django.core.mail.backends.console.EmailBackend')
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'Hubbly <no-reply@hubbly.local>')
# Digest emails (python manage.py send_notification_emails, run every few minutes by cron or the compose `mailer` service):
# wait this long before emailing about something still unread, send a person at most one every N minutes, and never mention
# anything older than the window (so switching email on later does not flood people with old news).
EMAIL_DIGEST_GRACE_MINUTES = int(os.environ.get('EMAIL_DIGEST_GRACE_MINUTES', '10'))
EMAIL_DIGEST_MIN_GAP_MINUTES = int(os.environ.get('EMAIL_DIGEST_MIN_GAP_MINUTES', '60'))
EMAIL_DIGEST_WINDOW_HOURS = int(os.environ.get('EMAIL_DIGEST_WINDOW_HOURS', '24'))
DEFAULT_CURRENCY = os.environ.get('DEFAULT_CURRENCY', 'USD')    # what a new listing is priced in unless the seller picks another

# Credits (ADR 0019): prepaid, non-withdrawable service credit (1 credit = 1 taka) that pays for boosting a listing. People top up by
# paying the PLATFORM's own bKash/Nagad number, verified by the same direct-payment engine as a sale. Needs the fintech layer to be on.
PLATFORM_BKASH_NUMBER = os.environ.get('PLATFORM_BKASH_NUMBER', '')
PLATFORM_NAGAD_NUMBER = os.environ.get('PLATFORM_NAGAD_NUMBER', '')
# A payment gateway (ADR 0021) is the second way to top up: the person pays the gateway, which pays Hubbly's merchant account. Credit is Hubbly's own
# service, so that money is Hubbly's sale, never a customer balance. Off until the store credentials are set.
SSLCOMMERZ_STORE_ID = os.environ.get('SSLCOMMERZ_STORE_ID', '')
SSLCOMMERZ_STORE_PASSWD = os.environ.get('SSLCOMMERZ_STORE_PASSWD', '')
SSLCOMMERZ_SANDBOX = os.environ.get('SSLCOMMERZ_SANDBOX', 'true').lower() in ('1', 'true', 'yes', 'on')     # false = the live (securepay) host
API_PUBLIC_URL = os.environ.get('API_PUBLIC_URL', 'http://localhost:8000').rstrip('/')      # where a gateway can reach this API (return + IPN urls)
CREDITS_ENABLED = (os.environ['CREDITS_ENABLED'].lower() in ('1', 'true', 'yes', 'on') if 'CREDITS_ENABLED' in os.environ
                   else bool(os.environ.get('FINTECH_ENABLED', 'false').lower() in ('1', 'true', 'yes', 'on')
                             and (PLATFORM_BKASH_NUMBER or PLATFORM_NAGAD_NUMBER or (SSLCOMMERZ_STORE_ID and SSLCOMMERZ_STORE_PASSWD))))
if TESTING:
    CREDITS_ENABLED = False
CREDITS_TOPUP_MIN = int(os.environ.get('CREDITS_TOPUP_MIN', '100'))
CREDITS_TOPUP_MAX = int(os.environ.get('CREDITS_TOPUP_MAX', '5000'))
CREDITS_MAX_BALANCE = int(os.environ.get('CREDITS_MAX_BALANCE', '20000'))      # a cap keeps credit a service voucher, not savings
BOOST_PRICES = os.environ.get('BOOST_PRICES', '1:50,3:120,7:250')              # "days:credits,..."
BOOST_MAX_AHEAD_DAYS = int(os.environ.get('BOOST_MAX_AHEAD_DAYS', '30'))        # a listing cannot be paid ahead further than this
SPONSORED_COUNT = int(os.environ.get('SPONSORED_COUNT', '4'))

# Fintech layer (ADR 0020): Hubbly orchestrates and records; real providers hold and move the money. Off by default. FINTECH_MODE=practice uses
# play money (a practice provider); 'live' refuses the practice provider and needs a real provider to be configured.
FINTECH_ENABLED = os.environ.get('FINTECH_ENABLED', 'false').lower() in ('1', 'true', 'yes', 'on')
FINTECH_MODE = os.environ.get('FINTECH_MODE', 'practice')
# Paying a seller's own bKash/Nagad number, proved by the seller's payment SMS (real money, never held by Hubbly). On whenever the fintech layer is.
FINTECH_DIRECT_ENABLED = os.environ.get('FINTECH_DIRECT_ENABLED', 'true').lower() in ('1', 'true', 'yes', 'on')
# Sender names a forwarded payment SMS must come from to be settled automatically (a fake "You have received Tk..." text from an ordinary number
# must never sell a listing). Compared ignoring case and punctuation. UNVERIFIED defaults: check what your phone shows as the sender.
FINTECH_DIRECT_REMIND_HOURS = int(os.environ.get('FINTECH_DIRECT_REMIND_HOURS', '24'))      # nudge a buyer once if they have not said they paid after this many hours (0 = never)
FINTECH_DIRECT_EXPIRE_DAYS = int(os.environ.get('FINTECH_DIRECT_EXPIRE_DAYS', '3'))      # an order nobody has claimed to pay is closed after this many days (0 = never)
FINTECH_SMS_SENDERS = [x.strip() for x in os.environ.get('FINTECH_SMS_SENDERS', 'bKash,NAGAD').split(',') if x.strip()]
if TESTING:
    FINTECH_ENABLED = False
FINTECH_TOPUP_MIN = int(os.environ.get('FINTECH_TOPUP_MIN', '50'))
FINTECH_TOPUP_MAX = int(os.environ.get('FINTECH_TOPUP_MAX', '50000'))
FINTECH_MAX_BALANCE = int(os.environ.get('FINTECH_MAX_BALANCE', '200000'))
FINTECH_CURRENCY = os.environ.get('FINTECH_CURRENCY', 'BDT')
FINTECH_FEE_PERCENT = os.environ.get('FINTECH_FEE_PERCENT', '2.0')            # taken from the seller's side when an order is released
FINTECH_SHIP_DAYS = int(os.environ.get('FINTECH_SHIP_DAYS', '7'))             # a seller who has not shipped by then: the buyer is refunded
FINTECH_RELEASE_DAYS = int(os.environ.get('FINTECH_RELEASE_DAYS', '7'))       # a buyer who has not confirmed or disputed by then: the seller is paid
FINTECH_WEBHOOK_SECRET = os.environ.get('FINTECH_WEBHOOK_SECRET', '')         # signs the practice provider's webhooks (real providers have their own)

# Where password-reset links point (the Next.js app).
FRONTEND_URL = os.environ.get('FRONTEND_URL', 'http://localhost:3000').rstrip('/')

# Audio/video calls (WebRTC). STUN lets two browsers discover their public addresses; a TURN relay is the fallback when
# a direct connection is impossible (symmetric NAT, strict firewalls: roughly one call in five). The default STUN is a
# public server (it sees the callers' IP addresses): run your own coturn for production, which also serves STUN.
# TURN uses coturn's time-limited REST credentials: `use-auth-secret` + `static-auth-secret=$TURN_SECRET`.
STUN_URLS = env_list('STUN_URLS', 'stun:stun.l.google.com:19302')
TURN_URLS = env_list('TURN_URLS', '')          # e.g. turn:turn.example.com:3478?transport=udp,turn:turn.example.com:3478?transport=tcp
TURN_SECRET = os.environ.get('TURN_SECRET', '')
TURN_TTL = int(os.environ.get('TURN_TTL', '3600'))   # seconds a credential stays valid
# Group calls are a peer-to-peer mesh: everyone encodes and uploads one stream per other person, so cost grows with n^2.
# Six is a sensible ceiling for ordinary laptops and home uplinks; beyond that you need an SFU (see docs/adr/0008).
GROUP_CALL_MAX = int(os.environ.get('GROUP_CALL_MAX', '6'))
GROUP_CALL_STALE_SECONDS = 120      # a room member whose socket stopped pinging this long ago is treated as gone
# When a call starts, members are notified (bell + a live prompt for those online). That is one row per member, so it is
# bounded: at most GROUP_CALL_NOTIFY_MAX members (newest memberships first) and at most once per cooldown per group, so a
# member cannot ping a large group by starting and stopping calls. The group page banner still works for everyone.
GROUP_CALL_NOTIFY_MAX = int(os.environ.get('GROUP_CALL_NOTIFY_MAX', '1000'))
GROUP_CALL_NOTIFY_COOLDOWN_SECONDS = int(os.environ.get('GROUP_CALL_NOTIFY_COOLDOWN_SECONDS', '600'))
# Group chats (Messages): people in one, creator included. Calling inside a group chat is still capped by GROUP_CALL_MAX.
GROUP_CHAT_MAX_MEMBERS = int(os.environ.get('GROUP_CHAT_MAX_MEMBERS', '20'))
# Reels: short vertical videos. The longest one allowed, in seconds (read from the video's own header, see core/mediainfo.py).
REEL_MAX_SECONDS = int(os.environ.get('REEL_MAX_SECONDS', '60'))
PASSWORD_RESET_TIMEOUT = 60 * 60  # reset links last one hour

# Logging: one line per record, request id on every line (see apps/core/observability.py).
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {'request_id': {'()': 'apps.core.observability.RequestIdFilter'}},
    'formatters': {'plain': {'format': '%(asctime)s %(levelname)s rid=%(request_id)s %(name)s %(message)s'}},
    'handlers': {'console': {'class': 'logging.StreamHandler', 'formatter': 'plain', 'filters': ['request_id']}},
    'loggers': {
        'apps': {'handlers': ['console'], 'level': 'WARNING' if TESTING else os.environ.get('LOG_LEVEL', 'INFO'), 'propagate': False},
        'django.request': {'handlers': ['console'], 'level': 'ERROR', 'propagate': False},
    },
}
