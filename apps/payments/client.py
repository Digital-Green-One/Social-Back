"""The signed HTTP client for the payments service (PayMatch, /api/partners/v1/). Standard library only.

Each request carries the key id, a timestamp and an HMAC over "<timestamp>\\n<METHOD>\\n<path>\\n<sha256 of the body>", keyed with
PAY_SECRET. A network problem or a 5xx is reported as PayError(503) and never raised as a crash: a payment screen must say
"try again", not 500."""
import hashlib
import hmac
import json
import logging
import time
import urllib.error
import urllib.request

from django.conf import settings

log = logging.getLogger('apps.payments')
BASE = '/api/partners/v1/sellers/'


class PayError(Exception):
    def __init__(self, message, code='PAY_ERROR', status=400):
        super().__init__(message)
        self.message, self.code, self.status = message, code, status


def sign(secret, ts, method, path, body):
    msg = f'{ts}\n{method.upper()}\n{path}\n{hashlib.sha256(body).hexdigest()}'.encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


class PayClient:
    def __init__(self, url=None, key_id=None, secret=None, timeout=None):
        self.url = (url or settings.PAY_URL).rstrip('/')
        self.key_id, self.secret = key_id or settings.PAY_KEY_ID, secret or settings.PAY_SECRET
        self.timeout = timeout or settings.PAY_TIMEOUT

    def _call(self, method, path, body=None):
        raw = b'' if body is None else json.dumps(body, separators=(',', ':')).encode()
        ts = int(time.time())
        req = urllib.request.Request(self.url + path, data=raw if body is not None else None, method=method, headers={
            'Content-Type': 'application/json', 'X-Partner-Key': self.key_id, 'X-Partner-Timestamp': str(ts),
            'X-Partner-Signature': sign(self.secret, ts, method, path, raw)})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:      # noqa: S310 - the URL is our own configuration
                text = r.read()
                return json.loads(text) if text else {}
        except urllib.error.HTTPError as e:
            try:
                data = json.loads(e.read() or b'{}')
            except ValueError:
                data = {}
            if e.code >= 500:
                log.warning('payments service answered %s for %s %s', e.code, method, path)
                raise PayError('The payments service is not available right now. Try again in a moment.', 'PAY_UNAVAILABLE', 503)
            raise PayError(data.get('detail') or 'The payments service refused the request.', data.get('code', 'PAY_ERROR'), e.code)
        except (urllib.error.URLError, TimeoutError, OSError):
            log.warning('payments service unreachable for %s %s', method, path, exc_info=True)
            raise PayError('The payments service is not available right now. Try again in a moment.', 'PAY_UNAVAILABLE', 503)

    # --- the calls
    def link_seller(self, seller_id, name, bkash='', nagad=''):
        return self._call('PUT', f'{BASE}{seller_id}/', {'name': name, 'bkash_number': bkash, 'nagad_number': nagad})

    def create_order(self, seller_id, ref, buyer_id, buyer_name, title, amount):
        return self._call('POST', f'{BASE}{seller_id}/orders/', {'ref': ref, 'buyer': {'id': str(buyer_id), 'name': buyer_name},
                                                                'title': title, 'amount': str(amount)})

    def order(self, seller_id, ref):
        return self._call('GET', f'{BASE}{seller_id}/orders/{ref}/')

    def claim(self, seller_id, ref, trx_id, sender_phone):
        return self._call('POST', f'{BASE}{seller_id}/orders/{ref}/claim/', {'trx_id': trx_id, 'sender_phone': sender_phone})

    def confirm(self, seller_id, ref):
        return self._call('POST', f'{BASE}{seller_id}/orders/{ref}/confirm/')

    def cancel(self, seller_id, ref):
        return self._call('POST', f'{BASE}{seller_id}/orders/{ref}/cancel/')

    def sms(self, seller_id, messages):
        return self._call('POST', f'{BASE}{seller_id}/sms/', {'messages': messages})


def get_client():
    return PayClient()


def verify_webhook(secret, body, header, now=None, tolerance=300):
    """PayMatch signs deliveries as  X-PayMatch-Signature: t=<unix>,v1=<hmac-sha256 of "<t>." + raw body>. Constant-time compare over
    the raw bytes, and a stale timestamp is refused (replay). Returns True or False; the reason is deliberately not given to the caller."""
    if not header or not secret:
        return False
    ts, sigs = None, []
    for part in header.split(','):
        k, _, v = part.strip().partition('=')
        if k == 't' and v.isdigit():
            ts = int(v)
        elif k == 'v1' and v:
            sigs.append(v)
    if ts is None or not sigs:
        return False
    expected = hmac.new(secret.encode(), f'{ts}.'.encode() + body, hashlib.sha256).hexdigest()
    ok = any([hmac.compare_digest(expected, s) for s in sigs])
    return ok and abs((time.time() if now is None else now) - ts) <= tolerance
