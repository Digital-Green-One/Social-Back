"""SSLCommerz (a Bangladeshi payment gateway: cards, bKash, Nagad, banking) behind the common Provider interface.

Built from SSLCommerz's v4 documentation (sandbox-gw.sslcommerz.com/docs, read Dec 2026) and exercised only against replayed copies of the
documented response shapes: it has NOT yet run against the real sandbox. Things the documentation does not settle are marked UNVERIFIED
below; run one sandbox payment end to end before switching it on for real money.

How it is used (ADR 0021): the gateway pays Hubbly's own merchant account, so it only ever sells Hubbly's own service (credits). It is never
a way to hold a person's balance. Whether a payment happened is decided by asking SSLCommerz (the transaction query by our `tran_id`),
never by what the browser or an IPN says."""
import json
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

from django.conf import settings

from .base import Provider, ProviderError, RefundResult, StartResult, VerifyResult

TIMEOUT = 15
SANDBOX, LIVE = 'https://sandbox.sslcommerz.com', 'https://securepay.sslcommerz.com'


def _send(method: str, url: str, data: dict | None = None) -> dict:
    """The one place that talks to the network (TLS verification stays on). Tests replace it with a function that replays documented answers."""
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode())
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise ProviderError('The payment gateway did not answer. Try again in a moment.', 'UNREACHABLE') from e


def _dec(v):
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError):
        return None


class SslCommerz(Provider):
    name = 'sslcommerz'
    label = 'Card, bKash, Nagad or bank (secure checkout)'
    transport = staticmethod(_send)

    @classmethod
    def configured(cls) -> bool:
        return bool(settings.SSLCOMMERZ_STORE_ID and settings.SSLCOMMERZ_STORE_PASSWD)

    # -- plumbing
    @property
    def host(self):
        return SANDBOX if settings.SSLCOMMERZ_SANDBOX else LIVE

    def _auth(self) -> dict:
        return {'store_id': settings.SSLCOMMERZ_STORE_ID, 'store_passwd': settings.SSLCOMMERZ_STORE_PASSWD}

    def _get(self, path: str, **params) -> dict:
        qs = urllib.parse.urlencode({**self._auth(), **params, 'v': '1', 'format': 'json'})
        return self.transport('GET', f'{self.host}/validator/api/{path}?{qs}')

    # -- start
    def start(self, payment) -> StartResult:
        user = payment.user
        base = settings.API_PUBLIC_URL
        name = (getattr(user, 'display_name', '') or user.get_username() or 'Hubbly user')[:50]
        form = {
            **self._auth(), 'total_amount': f'{Decimal(payment.amount):.2f}', 'currency': payment.currency, 'tran_id': payment.ref,
            'success_url': f'{base}/api/credits/return/{payment.ref}/success/', 'fail_url': f'{base}/api/credits/return/{payment.ref}/fail/',
            'cancel_url': f'{base}/api/credits/return/{payment.ref}/cancel/', 'ipn_url': f'{base}/api/credits/webhooks/{self.name}/',
            'emi_option': 0, 'cus_name': name,
            # The docs list these as mandatory, but Hubbly keeps email optional and has no postal address: neutral placeholders. UNVERIFIED
            # whether the sandbox accepts them; the logistic_* fields the table also lists are left out because its own samples omit them.
            'cus_email': user.email or f'user{user.pk}@noreply.invalid', 'cus_add1': 'N/A', 'cus_city': 'Dhaka', 'cus_postcode': '1000',
            'cus_country': 'Bangladesh', 'cus_phone': getattr(user, 'phone', '') or '01700000000',
            'shipping_method': 'NO', 'num_of_item': 1, 'product_name': 'Hubbly credits', 'product_category': 'Service',
            'product_profile': 'non-physical-goods',
        }
        out = self.transport('POST', f'{self.host}/gwprocess/v4/api.php', form)
        if out.get('status') != 'SUCCESS' or not out.get('GatewayPageURL'):
            raise ProviderError('The payment gateway could not start this payment. Try again in a moment.', 'START_FAILED')
        return StartResult(provider_ref=str(out.get('sessionkey', '')), redirect_url=out['GatewayPageURL'])

    # -- verify
    def verify(self, payment) -> VerifyResult:
        out = self._get('merchantTransIDvalidationAPI.php', tran_id=payment.ref)
        if out.get('APIConnect') != 'DONE':
            raise ProviderError('The payment gateway could not look this payment up.', str(out.get('APIConnect', 'FAILED')))
        rows = [r for r in out.get('element') or [] if str(r.get('tran_id', payment.ref)) == payment.ref]     # a row for someone else's tran_id is ignored
        for r in rows:
            if r.get('status') in ('VALID', 'VALIDATED'):
                # BDT amount of the payment. `currency_amount` is in `currency_type` (what the payer was charged), `amount` is in BDT.
                cur = str(r.get('currency_type') or r.get('currency') or '')
                amount = _dec(r.get('currency_amount') if r.get('currency_amount') not in (None, '') else r.get('amount'))
                return VerifyResult('paid', amount, cur, bank_ref=str(r.get('bank_tran_id') or ''), risky=str(r.get('risk_level')) == '1')
        return VerifyResult('open' if not rows or any(r.get('status') == 'PENDING' for r in rows) else 'failed')

    # -- IPN
    def parse_webhook(self, body, headers):
        """The IPN is only a nudge: it names a payment, and the caller then asks SSLCommerz (`verify`). The v4 documentation does not describe
        the `verify_sign` check (only the old v3.5 page does), so it is deliberately not relied on: a forged IPN can at worst make us ask
        the gateway a question whose answer it does not control."""
        try:
            form = urllib.parse.parse_qs(body.decode(), keep_blank_values=True)
            tran_id = form['tran_id'][0]
        except (UnicodeDecodeError, KeyError, IndexError):
            raise ProviderError('Malformed event.', 'BAD_EVENT')
        if not tran_id:
            raise ProviderError('Malformed event.', 'BAD_EVENT')
        return (form.get('val_id', [''])[0] or tran_id), tran_id

    # -- refund
    def refund(self, payment, amount, refund_id, remark) -> RefundResult:
        if not payment.bank_ref:
            return RefundResult('failed')
        out = self._get('merchantTransIDvalidationAPI.php', bank_tran_id=payment.bank_ref, refund_trans_id=refund_id,
                        refund_amount=f'{Decimal(amount):.2f}', refund_remarks=remark[:255])
        if out.get('APIConnect') != 'DONE':
            raise ProviderError('The payment gateway refused the refund request.', str(out.get('APIConnect', 'FAILED')))
        # success = initiated, processing = already initiated (so a retry is safe), failed = not initiated
        state = {'success': 'processing', 'processing': 'processing'}.get(str(out.get('status')), 'failed')
        return RefundResult(state, str(out.get('refund_ref_id') or ''))

    def refund_status(self, refund_ref) -> str:
        out = self._get('merchantTransIDvalidationAPI.php', refund_ref_id=refund_ref)
        if out.get('APIConnect') != 'DONE':
            raise ProviderError('The payment gateway could not look this refund up.', str(out.get('APIConnect', 'FAILED')))
        return {'refunded': 'refunded', 'cancelled': 'cancelled'}.get(str(out.get('status')), 'processing')
