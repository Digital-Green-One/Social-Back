"""Hubbly's fintech layer: a double-entry ledger that mirrors what providers hold, and deposits through a provider (the practice one here).
The ledger invariants are the point: journals add up to zero, balances equal their entries, a replay posts once."""
import io
import threading
from decimal import Decimal
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase, override_settings

from apps.accounts.models import User
from apps.fintech import ledger, providers, services
from apps.fintech.models import Account, Entry, FakeCharge, Intent, Journal
from apps.fintech.providers import ProviderError

from .base import Base

ON = dict(FINTECH_ENABLED=True, FINTECH_MODE='practice', FINTECH_TOPUP_MIN=50, FINTECH_TOPUP_MAX=50000, FINTECH_MAX_BALANCE=200000)
D = Decimal


class LedgerTests(Base):
    def setUp(self):
        self.amy, self.bob = self.make_user('amy'), self.make_user('bob')

    def deposit(self, user, amount, ref):
        return ledger.post(ref, 'deposit', [(ledger.wallet(user), D(amount)), (ledger.clearing('fake'), -D(amount))])

    def test_a_journal_posts_both_sides_and_the_books_balance(self):
        j, made = self.deposit(self.amy, '500', 'd1')
        self.assertTrue(made)
        self.assertEqual((ledger.balance(self.amy), ledger.clearing('fake').balance), (D('500'), D('-500')))
        self.assertEqual(sorted(e.amount for e in j.entries.all()), [D('-500'), D('500')])
        self.assertEqual(ledger.mismatches(), [])

    def test_a_replay_posts_once(self):
        a, made1 = self.deposit(self.amy, '500', 'd1')
        b, made2 = self.deposit(self.amy, '500', 'd1')
        self.assertEqual((made1, made2, a.pk == b.pk, ledger.balance(self.amy), Entry.objects.count()), (True, False, True, D('500'), 2))

    def test_an_unbalanced_empty_or_mixed_currency_journal_is_refused(self):
        w, c = ledger.wallet(self.amy), ledger.clearing('fake')
        for lines in ([(w, D('10')), (c, D('-9'))], [], [(w, D('0'))]):
            with self.assertRaises(ValueError):
                ledger.post('bad', 'deposit', lines)
        usd = ledger.account('provider:fake:clearing:USD', 'clearing', None, 'USD')
        with self.assertRaises(ValueError):
            ledger.post('mixed', 'deposit', [(w, D('10')), (usd, D('-10'))])
        self.assertFalse(Journal.objects.exists())

    def test_a_wallet_cannot_go_below_zero_and_nothing_is_written_when_it_tries(self):
        self.deposit(self.amy, '100', 'd1')
        with self.assertRaises(ledger.InsufficientFunds) as cm:
            ledger.post('spend', 'purchase', [(ledger.wallet(self.amy), D('-130')), (ledger.fees(), D('130'))])
        self.assertEqual(cm.exception.shortfall, D('30'))
        self.assertEqual((ledger.balance(self.amy), Journal.objects.count(), ledger.fees().balance), (D('100'), 1, D('0')))

    def test_no_journal_of_any_kind_can_overdraw_a_wallet(self):
        self.deposit(self.amy, '100', 'd1')
        w = ledger.wallet(self.amy)
        with self.assertRaises(ledger.InsufficientFunds):
            ledger.post('rev', 'reversal', [(w, D('-150')), (ledger.clearing('fake'), D('150'))])
        self.assertEqual((ledger.balance(self.amy), ledger.mismatches()), (D('100'), []))

    def test_amounts_are_kept_to_the_cent(self):
        self.deposit(self.amy, '10.005', 'd1')
        self.assertEqual(ledger.balance(self.amy), D('10.01'))

    def test_the_database_itself_refuses_a_negative_wallet_and_a_zero_entry(self):
        w = ledger.wallet(self.amy)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Account.objects.filter(pk=w.pk).update(balance=D('-1'))
        j = Journal.objects.create(ref='z', kind='x')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Entry.objects.create(journal=j, account=w, amount=D('0'), balance_after=D('0'))

    def test_one_wallet_per_person_and_currency(self):
        self.assertEqual(ledger.wallet(self.amy).pk, ledger.wallet(self.amy).pk)
        self.assertEqual(Account.objects.filter(user=self.amy).count(), 1)
        self.assertNotEqual(ledger.wallet(self.amy, 'USD').pk, ledger.wallet(self.amy).pk)

    def test_the_check_notices_tampering_and_the_command_fails(self):
        self.deposit(self.amy, '100', 'd1')
        out = io.StringIO()
        call_command('check_fintech', stdout=out)
        self.assertIn('consistent', out.getvalue())
        Account.objects.filter(pk=ledger.wallet(self.amy).pk).update(balance=D('999'))            # someone edits a balance by hand
        kinds = {m['problem'] for m in ledger.mismatches()}
        self.assertEqual(kinds, {'balance', 'books'})
        with self.assertRaises(CommandError):
            call_command('check_fintech', stderr=io.StringIO())
        Entry.objects.filter(amount=D('100')).update(amount=D('90'))                              # or an entry
        self.assertIn('journal', {m['problem'] for m in ledger.mismatches()})


class ConcurrentTests(TransactionTestCase):
    """Two events racing for the same wallet: only one may spend it. Needs row locks, so PostgreSQL only (skipped on SQLite, where this
    suite therefore does not prove the serialisation)."""

    def test_two_spends_cannot_both_take_the_same_money(self):
        if connection.vendor != 'postgresql':
            self.skipTest('row locks (select_for_update) need PostgreSQL')
        user = User.objects.create_user(username='racer', email='r@example.com', password='pass-12345-xyz')
        ledger.post('seed', 'deposit', [(ledger.wallet(user), D('100')), (ledger.clearing('fake'), D('-100'))])
        results = []

        def spend(n):
            try:
                ledger.post(f'race-{n}', 'purchase', [(ledger.wallet(user), D('-60')), (ledger.fees(), D('60'))])
                results.append('ok')
            except ledger.InsufficientFunds:
                results.append('refused')
            finally:
                connection.close()
        ts = [threading.Thread(target=spend, args=(n,)) for n in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual((sorted(results), ledger.balance(user)), (['ok', 'refused'], D('40')))


class SwitchTests(Base):
    def setUp(self):
        self.amy = self.make_user('amy')
        self.ca = self.client_for(self.amy)

    def test_everything_is_off_by_default(self):
        self.assertEqual(self.ca.get('/api/fintech/').data, {'enabled': False})
        self.assertEqual(self.ca.post('/api/fintech/topups/', {'amount': '100'}, format='json').status_code, 400)
        self.assertEqual(self.client.get('/api/fintech/').status_code, 401)

    def test_the_marketplace_options_say_whether_the_wallet_is_on(self):
        self.assertEqual(self.ca.get('/api/marketplace/options/').data['fintech_enabled'], False)
        with override_settings(FINTECH_ENABLED=True):
            self.assertEqual(self.ca.get('/api/marketplace/options/').data['fintech_enabled'], True)

    def test_the_staff_summary_is_for_staff(self):
        self.assertEqual(self.ca.get('/api/fintech/admin/summary/').status_code, 403)
        self.assertEqual(self.client_for(self.make_user('boss', is_staff=True)).get('/api/fintech/admin/summary/').status_code, 200)


@override_settings(**ON)
class DepositTests(Base):
    def setUp(self):
        self.amy, self.bob = self.make_user('amy'), self.make_user('bob')
        self.ca, self.cb = self.client_for(self.amy), self.client_for(self.bob)

    def start(self, amount='500', client=None):
        r = (client or self.ca).post('/api/fintech/topups/', {'amount': amount}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def pay(self, i, outcome='success', client=None):
        return (client or self.ca).post(f'/api/fintech/topups/{i["id"]}/practice/', {'outcome': outcome}, format='json')

    def test_a_deposit_starts_pending_with_the_provider(self):
        d = self.start('500')
        self.assertEqual((d['status'], d['provider'], d['amount'], d['currency']), ('pending', 'fake', '500.00', 'BDT'))
        i = Intent.objects.get()
        self.assertTrue(i.ref.startswith('fi_') and i.provider_ref == 'fk_' + i.ref)
        self.assertEqual(ledger.balance(self.amy), D('0'))                         # nothing counts until the provider says so

    def test_paying_at_the_provider_credits_the_wallet_and_mirrors_it_in_clearing(self):
        d = self.pay(self.start('500')).data
        self.assertEqual(d['status'], 'succeeded')
        self.assertEqual((ledger.balance(self.amy), ledger.clearing('fake').balance), (D('500'), D('-500')))
        self.assertEqual(ledger.mismatches(), [])
        page = self.ca.get('/api/fintech/').data
        self.assertEqual((page['balance'], page['entries'][0]['kind'], page['entries'][0]['amount'], page['open']), ('500.00', 'deposit', '500.00', []))

    def test_settling_again_credits_nothing_more(self):
        i = self.start('500')
        self.pay(i)
        for _ in range(3):
            self.assertEqual(self.ca.get(f'/api/fintech/topups/{i["id"]}/').data['status'], 'succeeded')
        services.settle(Intent.objects.get())
        self.assertEqual((ledger.balance(self.amy), Journal.objects.count()), (D('500'), 1))

    def test_a_failed_payment_credits_nothing(self):
        d = self.pay(self.start('500'), 'fail').data
        self.assertEqual((d['status'], bool(d['failure'])), ('failed', True))
        self.assertEqual((ledger.balance(self.amy), Journal.objects.count()), (D('0'), 0))

    def test_a_provider_reporting_a_different_amount_credits_nothing(self):
        i = self.start('500')
        row = Intent.objects.get()
        providers.get('fake').simulate(row, 'success', amount=D('5000'))
        d = self.ca.get(f'/api/fintech/topups/{i["id"]}/').data
        self.assertEqual(d['status'], 'failed')
        self.assertIn('different amount', d['failure'])
        self.assertEqual(ledger.balance(self.amy), D('0'))

    def test_the_browser_coming_back_proves_nothing(self):
        i = self.start('500')
        self.assertEqual(self.ca.get(f'/api/fintech/topups/{i["id"]}/').data['status'], 'pending')      # the provider has not said paid
        self.assertEqual(ledger.balance(self.amy), D('0'))

    def test_limits_and_the_balance_cap(self):
        for bad in ('49.99', '50001', '0', '-5', 'abc'):
            self.assertEqual(self.ca.post('/api/fintech/topups/', {'amount': bad}, format='json').status_code, 400, bad)
        ledger.post('big', 'deposit', [(ledger.wallet(self.amy), D('199900')), (ledger.clearing('fake'), D('-199900'))])
        self.assertEqual(self.ca.post('/api/fintech/topups/', {'amount': '200'}, format='json').status_code, 400)
        self.assertEqual(self.ca.post('/api/fintech/topups/', {'amount': '100'}, format='json').status_code, 201)
        self.assertEqual(Intent.objects.count(), 1)

    def test_an_unknown_provider_is_refused(self):
        r = self.ca.post('/api/fintech/topups/', {'amount': '100', 'provider': 'nope'}, format='json')
        self.assertEqual((r.status_code, 'provider' in r.data), (400, True))

    def test_a_pending_deposit_can_be_cancelled_but_not_after_it_succeeded(self):
        i = self.start('500')
        self.assertEqual(self.ca.post(f'/api/fintech/topups/{i["id"]}/cancel/').data['status'], 'cancelled')
        j = self.start('300')
        self.pay(j)
        self.assertEqual(self.ca.post(f'/api/fintech/topups/{j["id"]}/cancel/').data['status'], 'succeeded')

    def test_a_cancelled_deposit_cannot_be_paid_later(self):
        i = self.start('500')
        self.ca.post(f'/api/fintech/topups/{i["id"]}/cancel/')
        self.pay(i)
        self.assertEqual((Intent.objects.get().status, ledger.balance(self.amy)), ('cancelled', D('0')))

    def test_nobody_else_can_see_or_pay_or_cancel_it(self):
        i = self.start('500')
        self.assertEqual(self.cb.get(f'/api/fintech/topups/{i["id"]}/').status_code, 404)
        self.assertEqual(self.pay(i, client=self.cb).status_code, 404)
        self.assertEqual(self.cb.post(f'/api/fintech/topups/{i["id"]}/cancel/').status_code, 404)

    def test_when_the_provider_is_down_there_is_no_leftover_deposit(self):
        with mock.patch.object(providers.FakeProvider, 'start', side_effect=ProviderError('down')):
            r = self.ca.post('/api/fintech/topups/', {'amount': '500'}, format='json')
        self.assertEqual(r.status_code, 503)
        self.assertFalse(Intent.objects.exists())

    def test_when_the_provider_is_down_the_wallet_page_still_loads_and_a_check_says_try_again(self):
        i = self.start('500')
        with mock.patch.object(providers.FakeProvider, 'verify', side_effect=ProviderError('down')):
            self.assertEqual(self.ca.get('/api/fintech/').status_code, 200)
            self.assertEqual(self.ca.get(f'/api/fintech/topups/{i["id"]}/').status_code, 503)
        self.assertEqual(Intent.objects.get().status, 'pending')

    def test_real_money_mode_refuses_the_practice_provider(self):
        i = self.start('500')
        with override_settings(FINTECH_MODE='live'):
            self.assertEqual(self.pay(i).status_code, 403)
            self.assertEqual(self.ca.post('/api/fintech/topups/', {'amount': '100'}, format='json').status_code, 400)
            self.assertEqual(self.ca.get('/api/fintech/').data['providers'], [])
        self.assertEqual(ledger.balance(self.amy), D('0'))

    def test_the_staff_summary_reports_the_books(self):
        self.pay(self.start('500'))
        staff = self.client_for(self.make_user('boss', is_staff=True))
        d = staff.get('/api/fintech/admin/summary/').data
        self.assertEqual((d['wallets_total'], d['wallets'], d['books_ok'], d['mode']), ('500.00', 1, True, 'practice'))
        Account.objects.filter(pk=ledger.wallet(self.amy).pk).update(balance=D('1'))
        d = staff.get('/api/fintech/admin/summary/').data
        self.assertEqual(d['books_ok'], False)
        self.assertTrue(d['problems'])
