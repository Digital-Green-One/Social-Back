"""Credits through a payment gateway (ADR 0021): the practice gateway end to end, SSLCommerz against replayed copies of its documented
answers, the browser return and IPN, the refund, and the guards (a gateway never funds a practice wallet)."""
import json
import urllib.parse
from decimal import Decimal
from unittest import mock

from django.test import Client, override_settings

from apps.credits import ledger, services
from apps.credits.models import CreditEntry, TopUp
from apps.fintech import providers
from apps.fintech.providers import ProviderError
from apps.fintech.providers.sslcommerz import SslCommerz

from .base import Base
from .test_credits import ON

SSL = dict(SSLCOMMERZ_STORE_ID='teststore', SSLCOMMERZ_STORE_PASSWD='secret', SSLCOMMERZ_SANDBOX=True, API_PUBLIC_URL='https://api.example.test',
           FRONTEND_URL='https://web.example.test')


class FakeNet:
    """Stands in for the network: records each call and answers with what SSLCommerz's documentation shows."""

    def __init__(self):
        self.calls, self.rows, self.session, self.refund_out, self.refund_status_out = [], [], None, None, None
        self.down = False

    def __call__(self, method, url, data=None):
        self.calls.append((method, url, data))
        if self.down:
            raise ProviderError('The payment gateway did not answer.', 'UNREACHABLE')
        if 'gwprocess' in url:
            return self.session or {'status': 'SUCCESS', 'sessionkey': 'SK123', 'GatewayPageURL': 'https://sandbox.sslcommerz.com/EasyCheckOut/SK123'}
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        if 'bank_tran_id' in q:
            return self.refund_out or {'APIConnect': 'DONE', 'bank_tran_id': q['bank_tran_id'], 'trans_id': 'T1', 'refund_ref_id': 'RR1', 'status': 'success'}
        if 'refund_ref_id' in q:
            return {'APIConnect': 'DONE', 'refund_ref_id': q['refund_ref_id'], 'status': self.refund_status_out or 'processing'}
        return {'APIConnect': 'DONE', 'no_of_trans_found': len(self.rows), 'element': self.rows}

    def paid(self, ref, amount, **kw):
        row = {'status': 'VALID', 'val_id': 'V1', 'tran_id': ref, 'amount': f'{amount}.00', 'currency_type': 'BDT', 'currency_amount': f'{amount}.00',
               'bank_tran_id': 'BANK1', 'risk_level': '0', 'risk_title': 'Safe'}
        row.update(kw)
        self.rows = [row]


@override_settings(**ON)
class PracticeGatewayTests(Base):
    """The practice gateway: the same path a real one takes, with a button standing in for the person paying."""

    def setUp(self):
        self.amy, self.staff = self.make_user('amy'), self.make_user('staff', is_staff=True)
        self.ca, self.cs = self.client_for(self.amy), self.client_for(self.staff)

    def start(self, amount=500, provider='fake'):
        r = self.ca.post('/api/credits/topups/', {'amount': amount, 'method': 'gateway', 'provider': provider}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def test_the_page_is_told_which_gateways_exist(self):
        d = self.ca.get('/api/credits/').data
        self.assertEqual([g['name'] for g in d['gateways']], ['fake'])
        self.assertTrue(d['practice'])
        self.assertTrue(d['sms'])

    def test_paying_at_the_gateway_credits_once(self):
        t = self.start()
        self.assertEqual((t['method'], t['status'], ledger.balance(self.amy)), ('gateway', 'pending', 0))
        r = self.ca.post(f'/api/credits/topups/{t["id"]}/practice/', {'outcome': 'success'}, format='json')
        self.assertEqual((r.status_code, r.data['status']), (200, 'paid'), r.content)
        self.assertEqual(ledger.balance(self.amy), 500)
        self.assertEqual(r.data['evidence'], 'GATEWAY')
        for _ in range(3):                                   # the page polling, a return, an IPN: still one credit
            self.ca.get(f'/api/credits/topups/{t["id"]}/')
        self.assertEqual(CreditEntry.objects.filter(kind='topup').count(), 1)
        self.assertEqual(ledger.balance(self.amy), 500)

    def test_a_failed_payment_credits_nothing_and_can_be_retried(self):
        t = self.start()
        self.ca.post(f'/api/credits/topups/{t["id"]}/practice/', {'outcome': 'fail'}, format='json')
        self.assertEqual(ledger.balance(self.amy), 0)
        self.assertEqual(self.ca.get(f'/api/credits/topups/{t["id"]}/').data['status'], 'pending')
        t2 = self.start()                                    # a new payment replaces the abandoned one
        self.assertNotEqual(t2['id'], t['id'])
        self.assertEqual(TopUp.objects.get(pk=t['id']).status, 'cancelled')

    def test_starting_over_never_throws_away_a_payment_that_already_arrived(self):
        t = self.start()
        from apps.fintech.models import FakeCharge
        FakeCharge.objects.filter(provider_ref=TopUp.objects.get(pk=t['id']).provider_ref).update(state='paid')     # paid; no notice has arrived yet
        self.start(300)
        self.assertEqual(TopUp.objects.get(pk=t['id']).status, 'paid')
        self.assertEqual(ledger.balance(self.amy), 500)

    def test_cancel_checks_the_gateway_first(self):
        t = self.start()
        from apps.fintech.models import FakeCharge
        FakeCharge.objects.filter(provider_ref=TopUp.objects.get(pk=t['id']).provider_ref).update(state='paid')
        r = self.ca.post(f'/api/credits/topups/{t["id"]}/cancel/')
        self.assertEqual(r.data['status'], 'paid')
        t2 = self.start(200)
        r = self.ca.post(f'/api/credits/topups/{t2["id"]}/cancel/')
        self.assertEqual(r.data['status'], 'cancelled')

    def test_a_payment_after_cancelling_is_still_credited(self):
        t = self.start()
        self.ca.post(f'/api/credits/topups/{t["id"]}/cancel/')
        row = TopUp.objects.get(pk=t['id'])
        from apps.fintech.models import FakeCharge
        FakeCharge.objects.filter(provider_ref=row.provider_ref).update(state='paid')
        services.settle_gateway(row)
        self.assertEqual((TopUp.objects.get(pk=t['id']).status, ledger.balance(self.amy)), ('paid', 500))

    def test_a_different_amount_is_never_credited(self):
        t = self.start()
        row = TopUp.objects.get(pk=t['id'])
        from apps.fintech.models import FakeCharge
        FakeCharge.objects.filter(provider_ref=row.provider_ref).update(state='paid', amount=Decimal('50'))
        services.settle_gateway(row)
        row.refresh_from_db()
        self.assertEqual((row.status, row.flag, ledger.balance(self.amy)), ('pending', 'RISK_REVIEW', 0))

    def test_practice_buttons_are_only_for_the_owner_and_only_in_practice_mode(self):
        t = self.start()
        other = self.client_for(self.make_user('bob'))
        self.assertEqual(other.post(f'/api/credits/topups/{t["id"]}/practice/', {'outcome': 'success'}, format='json').status_code, 404)
        with override_settings(FINTECH_MODE='live'):
            self.assertEqual(self.ca.post(f'/api/credits/topups/{t["id"]}/practice/', {'outcome': 'success'}, format='json').status_code, 404)
        self.assertEqual(ledger.balance(self.amy), 0)

    def test_an_unknown_or_unconfigured_gateway_is_refused(self):
        for name in ('', 'nope', 'sslcommerz'):
            r = self.ca.post('/api/credits/topups/', {'amount': 500, 'method': 'gateway', 'provider': name}, format='json')
            self.assertEqual(r.status_code, 400, name)
        self.assertEqual(TopUp.objects.count(), 0)

    def test_amount_limits_apply_to_the_gateway_too(self):
        for amount in (50, 999999):
            self.assertEqual(self.ca.post('/api/credits/topups/', {'amount': amount, 'method': 'gateway', 'provider': 'fake'}, format='json').status_code, 400)

    def test_a_claimed_bkash_topup_is_not_thrown_away_by_starting_a_gateway_one(self):
        t = self.ca.post('/api/credits/topups/', {'amount': 500}, format='json').data
        self.ca.post(f'/api/credits/topups/{t["id"]}/claim/', {'trx_id': 'ABC1234XYZ', 'sender_phone': '01822222222'}, format='json')
        r = self.ca.post('/api/credits/topups/', {'amount': 500, 'method': 'gateway', 'provider': 'fake'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(TopUp.objects.get(pk=t['id']).status, 'pending')

    def test_a_gateway_topup_is_never_settled_by_a_message_or_a_staff_click(self):
        t = self.start()
        r = self.cs.post(f'/api/credits/admin/topups/{t["id"]}/confirm/')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(ledger.balance(self.amy), 0)

    def test_staff_may_approve_a_flagged_payment_by_hand(self):
        t = self.start()
        TopUp.objects.filter(pk=t['id']).update(flag='RISK_REVIEW')
        self.assertIn(t['id'], [x['id'] for x in self.cs.get('/api/credits/admin/topups/').data['results']])      # shows up for staff
        r = self.cs.post(f'/api/credits/admin/topups/{t["id"]}/confirm/')
        self.assertEqual((r.status_code, r.data['status'], r.data['evidence']), (200, 'paid', 'SELLER_CONFIRMED'), r.content)
        self.assertEqual(TopUp.objects.get(pk=t['id']).flag, '')

    def test_an_unflagged_gateway_payment_stays_out_of_the_staff_queue(self):
        t = self.start()
        self.assertNotIn(t['id'], [x['id'] for x in self.cs.get('/api/credits/admin/topups/').data['results']])

    def test_refund_takes_the_credit_back_and_finishes(self):
        t = self.start()
        self.ca.post(f'/api/credits/topups/{t["id"]}/practice/', {'outcome': 'success'}, format='json')
        r = self.cs.post(f'/api/credits/admin/topups/{t["id"]}/refund/')
        self.assertEqual((r.status_code, r.data['status']), (200, 'refunded'), r.content)       # the practice gateway completes at once
        self.assertEqual(ledger.balance(self.amy), 0)
        self.assertEqual(CreditEntry.objects.filter(kind='reversal').count(), 1)
        self.assertEqual(self.cs.post(f'/api/credits/admin/topups/{t["id"]}/refund/').status_code, 400)       # not twice
        self.assertEqual(ledger.balance(self.amy), 0)
        self.assertEqual(ledger.mismatches(), [])

    def test_refund_is_refused_once_the_credit_is_spent_and_only_for_staff(self):
        t = self.start()
        self.ca.post(f'/api/credits/topups/{t["id"]}/practice/', {'outcome': 'success'}, format='json')
        self.assertEqual(self.ca.post(f'/api/credits/admin/topups/{t["id"]}/refund/').status_code, 403)
        ledger.post(self.amy, -300, CreditEntry.SPEND, 'spend:x')
        r = self.cs.post(f'/api/credits/admin/topups/{t["id"]}/refund/')
        self.assertEqual(r.status_code, 400)
        self.assertEqual((TopUp.objects.get(pk=t['id']).status, ledger.balance(self.amy)), ('paid', 200))

    def test_a_bkash_topup_cannot_be_refunded_through_a_gateway(self):
        t = self.ca.post('/api/credits/topups/', {'amount': 500}, format='json').data
        TopUp.objects.filter(pk=t['id']).update(status='paid')
        self.assertEqual(self.cs.post(f'/api/credits/admin/topups/{t["id"]}/refund/').status_code, 400)

    def test_a_gateway_that_cancels_the_refund_is_flagged_not_assumed(self):
        t = self.start()
        self.ca.post(f'/api/credits/topups/{t["id"]}/practice/', {'outcome': 'success'}, format='json')
        with mock.patch.object(providers.FakeProvider, 'refund_status', return_value='cancelled'):
            r = self.cs.post(f'/api/credits/admin/topups/{t["id"]}/refund/')
        self.assertEqual((r.data['status'], r.data['flag']), ('refunding', 'REFUND_REVIEW'))
        self.assertIn(t['id'], [x['id'] for x in self.cs.get('/api/credits/admin/topups/?status=refunding').data['results']])

    def test_a_refunding_topup_is_never_credited_again(self):
        t = self.start()
        self.ca.post(f'/api/credits/topups/{t["id"]}/practice/', {'outcome': 'success'}, format='json')
        with mock.patch.object(providers.FakeProvider, 'refund_status', return_value='processing'):
            self.cs.post(f'/api/credits/admin/topups/{t["id"]}/refund/')
        row = TopUp.objects.get(pk=t['id'])
        self.assertEqual(row.status, 'refunding')
        self.assertFalse(services.mark_paid(row, 'GATEWAY'))
        self.assertEqual(ledger.balance(self.amy), 0)

    def test_the_wallet_can_only_be_funded_by_the_practice_provider(self):
        """A real gateway session must never fill a practice wallet (or any wallet that is not backed by a custody provider)."""
        with override_settings(FINTECH_ENABLED=True, **SSL):
            r = self.ca.post('/api/fintech/topups/', {'amount': 500, 'provider': 'sslcommerz'}, format='json')
            self.assertEqual(r.status_code, 400, r.content)
            self.assertEqual(self.ca.post('/api/fintech/topups/', {'amount': 500, 'provider': 'fake'}, format='json').status_code, 201)
        with override_settings(FINTECH_ENABLED=True, FINTECH_MODE='live', **SSL):
            self.assertEqual(self.ca.post('/api/fintech/topups/', {'amount': 500, 'provider': 'sslcommerz'}, format='json').status_code, 400)
        r = Client().post('/api/fintech/webhooks/sslcommerz/', 'tran_id=x', content_type='application/x-www-form-urlencoded')
        self.assertEqual(r.status_code, 404)


@override_settings(**ON, **SSL)
class SslCommerzTests(Base):
    """SSLCommerz against replayed copies of the answers its documentation shows (it has not yet run against the real sandbox)."""

    def setUp(self):
        self.amy, self.staff = self.make_user('amy'), self.make_user('staff', is_staff=True)
        self.ca, self.cs = self.client_for(self.amy), self.client_for(self.staff)
        self.net = FakeNet()
        patcher = mock.patch.object(SslCommerz, 'transport', staticmethod(self.net))
        patcher.start()
        self.addCleanup(patcher.stop)

    def start(self, amount=500):
        r = self.ca.post('/api/credits/topups/', {'amount': amount, 'method': 'gateway', 'provider': 'sslcommerz'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def row(self, t):
        return TopUp.objects.get(pk=t['id'])

    def test_it_is_off_without_credentials(self):
        with override_settings(SSLCOMMERZ_STORE_ID='', SSLCOMMERZ_STORE_PASSWD=''):
            self.assertEqual([g['name'] for g in self.ca.get('/api/credits/').data['gateways']], ['fake'])
            self.assertEqual(self.ca.post('/api/credits/topups/', {'amount': 500, 'method': 'gateway', 'provider': 'sslcommerz'}, format='json').status_code, 400)

    def test_in_live_mode_only_the_real_gateway_is_offered(self):
        with override_settings(FINTECH_MODE='live'):
            self.assertEqual([g['name'] for g in self.ca.get('/api/credits/').data['gateways']], ['sslcommerz'])
            self.assertFalse(self.ca.get('/api/credits/').data['practice'])

    def test_start_sends_the_documented_session_request(self):
        t = self.start()
        method, url, form = self.net.calls[0]
        self.assertEqual((method, url), ('POST', 'https://sandbox.sslcommerz.com/gwprocess/v4/api.php'))
        row = self.row(t)
        self.assertEqual((form['store_id'], form['store_passwd'], form['tran_id'], form['total_amount'], form['currency']),
                         ('teststore', 'secret', row.ref, '500.00', 'BDT'))
        self.assertEqual(form['success_url'], f'https://api.example.test/api/credits/return/{row.ref}/success/')
        self.assertEqual(form['ipn_url'], 'https://api.example.test/api/credits/webhooks/sslcommerz/')
        self.assertLessEqual(len(form['tran_id']), 30)                  # the documented limit
        self.assertEqual((t['redirect_url'], row.provider_ref), ('https://sandbox.sslcommerz.com/EasyCheckOut/SK123', 'SK123'))
        self.assertNotIn('secret', json.dumps(t))                       # the store password never reaches the browser

    def test_live_mode_uses_the_live_host(self):
        with override_settings(SSLCOMMERZ_SANDBOX=False, FINTECH_MODE='live'):
            self.start()
        self.assertTrue(self.net.calls[0][1].startswith('https://securepay.sslcommerz.com/gwprocess/v4/api.php'))

    def test_a_refused_session_starts_nothing(self):
        self.net.session = {'status': 'FAILED', 'failedreason': 'Invalid Information'}
        r = self.ca.post('/api/credits/topups/', {'amount': 500, 'method': 'gateway', 'provider': 'sslcommerz'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(TopUp.objects.count(), 0)

    def test_the_gateway_being_down_starts_nothing(self):
        self.net.down = True
        r = self.ca.post('/api/credits/topups/', {'amount': 500, 'method': 'gateway', 'provider': 'sslcommerz'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(TopUp.objects.count(), 0)

    def test_the_browser_return_credits_only_after_asking_the_gateway(self):
        t = self.start()
        row = self.row(t)
        c = Client()
        r = c.post(f'/api/credits/return/{row.ref}/success/', {'status': 'VALID', 'amount': '500.00', 'tran_id': row.ref})     # says it is paid; gateway does not
        self.assertEqual((r.status_code, r['Location']), (303, f'https://web.example.test/credits?topup={row.ref}'))
        self.assertEqual(ledger.balance(self.amy), 0)
        self.net.paid(row.ref, 500)
        c.post(f'/api/credits/return/{row.ref}/success/')
        self.assertEqual((self.row(t).status, ledger.balance(self.amy), self.row(t).bank_ref), ('paid', 500, 'BANK1'))
        query = [u for m, u, d in self.net.calls if 'merchantTransIDvalidationAPI' in u][-1]
        self.assertIn(f'tran_id={row.ref}', query)

    def test_an_ipn_is_only_a_nudge(self):
        t = self.start()
        row = self.row(t)
        c = Client()
        body = urllib.parse.urlencode({'status': 'VALID', 'tran_id': row.ref, 'val_id': 'V1', 'amount': '500.00'})
        r = c.post('/api/credits/webhooks/sslcommerz/', body, content_type='application/x-www-form-urlencoded')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(ledger.balance(self.amy), 0)                   # the IPN claimed VALID; the gateway's own answer says nothing yet
        self.net.paid(row.ref, 500)
        for _ in range(2):                                              # delivered twice: one credit
            self.assertEqual(c.post('/api/credits/webhooks/sslcommerz/', body, content_type='application/x-www-form-urlencoded').status_code, 200)
        self.assertEqual(ledger.balance(self.amy), 500)

    def test_junk_and_unknown_ipns_are_harmless(self):
        c = Client()
        self.assertEqual(c.get('/api/credits/webhooks/sslcommerz/').status_code, 405)
        self.assertEqual(c.post('/api/credits/webhooks/sslcommerz/', 'nope=1', content_type='application/x-www-form-urlencoded').status_code, 400)
        unknown = c.post('/api/credits/webhooks/sslcommerz/', 'tran_id=hc_nothing', content_type='application/x-www-form-urlencoded')
        self.assertEqual(unknown.json(), {'result': 'unknown'})
        self.assertEqual(c.post('/api/credits/webhooks/fake/', '{}', content_type='application/json').status_code, 404)
        self.assertEqual(c.post('/api/credits/webhooks/nope/', '{}', content_type='application/json').status_code, 404)

    def test_the_gateway_down_during_a_ipn_is_retried_not_acknowledged(self):
        t = self.start()
        self.net.down = True
        body = urllib.parse.urlencode({'tran_id': self.row(t).ref})
        self.assertEqual(Client().post('/api/credits/webhooks/sslcommerz/', body, content_type='application/x-www-form-urlencoded').status_code, 503)

    def test_a_row_for_another_payment_or_amount_or_currency_is_never_credited(self):
        t = self.start()
        ref = self.row(t).ref
        for rows in ([dict(tran_id='hc_someone_else', status='VALID', amount='500.00', currency_amount='500.00', currency_type='BDT')],
                     [dict(tran_id=ref, status='VALID', amount='500.00', currency_amount='50.00', currency_type='BDT')],
                     [dict(tran_id=ref, status='VALID', amount='500.00', currency_amount='500.00', currency_type='USD')],
                     [dict(tran_id=ref, status='FAILED', amount='500.00', currency_amount='500.00', currency_type='BDT')],
                     [dict(tran_id=ref, status='PENDING', amount='500.00', currency_amount='500.00', currency_type='BDT')]):
            self.net.rows = rows
            self.ca.get(f'/api/credits/topups/{t["id"]}/')
            self.assertEqual(ledger.balance(self.amy), 0, rows)
        self.assertEqual(self.row(t).status, 'pending')

    def test_validated_counts_as_paid_and_an_attempt_list_is_read_in_full(self):
        t = self.start()
        ref = self.row(t).ref
        self.net.rows = [dict(tran_id=ref, status='FAILED', amount='500.00', currency_amount='500.00', currency_type='BDT'),
                         dict(tran_id=ref, status='VALIDATED', amount='500.00', currency_amount='500.00', currency_type='BDT', bank_tran_id='B2', risk_level='0')]
        self.ca.get(f'/api/credits/topups/{t["id"]}/')
        self.assertEqual((self.row(t).status, ledger.balance(self.amy)), ('paid', 500))

    def test_a_risky_payment_waits_for_a_person(self):
        t = self.start()
        self.net.paid(self.row(t).ref, 500, risk_level='1', risk_title='Risky')
        self.ca.get(f'/api/credits/topups/{t["id"]}/')
        row = self.row(t)
        self.assertEqual((row.status, row.flag, ledger.balance(self.amy)), ('pending', 'RISK_REVIEW', 0))
        self.assertIn(t['id'], [x['id'] for x in self.cs.get('/api/credits/admin/topups/').data['results']])
        r = self.cs.post(f'/api/credits/admin/topups/{t["id"]}/confirm/')
        self.assertEqual((r.data['status'], ledger.balance(self.amy)), ('paid', 500))

    def test_the_credits_page_survives_the_gateway_being_down(self):
        self.start()
        self.net.down = True
        r = self.ca.get('/api/credits/')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['pending']['status'], 'pending')

    def test_refund_uses_the_bank_reference_and_a_unique_refund_id(self):
        t = self.start()
        ref = self.row(t).ref
        self.net.paid(ref, 500)
        self.ca.get(f'/api/credits/topups/{t["id"]}/')
        r = self.cs.post(f'/api/credits/admin/topups/{t["id"]}/refund/')
        self.assertEqual((r.status_code, r.data['status']), (200, 'refunding'), r.content)
        self.assertEqual(ledger.balance(self.amy), 0)                    # taken back at once so it cannot be spent meanwhile
        url = [u for m, u, d in self.net.calls if 'bank_tran_id' in u][0]
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        self.assertEqual((q['bank_tran_id'], q['refund_trans_id'], q['refund_amount']), ('BANK1', 'rf_' + ref, '500.00'))
        self.assertEqual(self.row(t).refund_ref, 'RR1')
        self.net.refund_status_out = 'refunded'
        self.assertEqual(self.ca.get(f'/api/credits/topups/{t["id"]}/').data['status'], 'refunded')

    def test_a_refused_refund_changes_nothing(self):
        t = self.start()
        self.net.paid(self.row(t).ref, 500)
        self.ca.get(f'/api/credits/topups/{t["id"]}/')
        self.net.refund_out = {'APIConnect': 'DONE', 'status': 'failed', 'errorReason': 'no'}
        self.assertEqual(self.cs.post(f'/api/credits/admin/topups/{t["id"]}/refund/').status_code, 400)
        self.assertEqual((self.row(t).status, ledger.balance(self.amy)), ('paid', 500))
        self.net.refund_out = {'APIConnect': 'INACTIVE'}
        self.assertEqual(self.cs.post(f'/api/credits/admin/topups/{t["id"]}/refund/').status_code, 400)
        self.assertEqual((self.row(t).status, ledger.balance(self.amy)), ('paid', 500))
        self.assertEqual(ledger.mismatches(), [])
