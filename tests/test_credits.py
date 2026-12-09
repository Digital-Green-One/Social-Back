"""Credits: top up by paying the platform's own bKash/Nagad number (proved by the platform's own payment SMS, pasted by staff), spend on
boosting a listing, the Sponsored strip, and the staff tools. The ledger invariants (idempotent, append-only, balance == sum of entries)."""
import io
import threading
import time
from datetime import timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.models import User
from apps.credits import ledger, services
from apps.credits.models import Boost, CreditAccount, CreditEntry, TopUp
from apps.friends.services import block_user
from apps.marketplace.models import Listing
from apps.notifications.models import Notification
from apps.fintech.models import PaymentRecord
from apps.notifications.services import system_user

from .base import Base, png

ON = dict(FINTECH_ENABLED=True, FINTECH_DIRECT_ENABLED=True, CREDITS_ENABLED=True,
          PLATFORM_BKASH_NUMBER='01999999999', PLATFORM_NAGAD_NUMBER='', CREDITS_TOPUP_MIN=100, CREDITS_TOPUP_MAX=5000, CREDITS_MAX_BALANCE=20000,
          BOOST_PRICES='1:50,3:120,7:250', BOOST_MAX_AHEAD_DAYS=30, SPONSORED_COUNT=4)


@override_settings(**ON)
class CreditCase(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.staff = self.make_user('staff', is_staff=True)
        self.ca, self.cb, self.cc, self.cs = (self.client_for(u) for u in (self.amy, self.bob, self.cat, self.staff))

    # --- helpers
    def sell(self, client=None, title='Phone', price='5000', currency='BDT', category='Electronics'):
        r = (client or self.ca).post('/api/marketplace/listings/', {'title': title, 'price': price, 'currency': currency, 'category': category,
                                                                   'condition': 'good', 'media': [png()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data['id']

    def topup(self, client=None, amount=500):
        r = (client or self.ca).post('/api/credits/topups/', {'amount': amount}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data

    def claim(self, tid, trx='ABC1234XYZ', client=None):
        return (client or self.ca).post(f'/api/credits/topups/{tid}/claim/', {'trx_id': trx, 'sender_phone': '01822222222'}, format='json')

    def sms(self, amount=500, trx='ABC1234XYZ', phone='01822222222'):
        """What the platform's phone received, with a message time on Bangladesh's clock shortly after the top-up was started."""
        when = (timezone.now() + timedelta(minutes=1)).astimezone(ZoneInfo('Asia/Dhaka')).strftime('%d/%m/%Y %H:%M')
        return f'You have received Tk {amount:,}.00 from {phone}. Fee Tk 0.00. Balance Tk 9,000.00. TrxID {trx} at {when}'

    def paste(self, text):
        r = self.cs.post('/api/credits/admin/sms/', {'text': text}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        return r.data

    def fund(self, user=None, amount=500):
        """Credit someone through the real path (top-up, claim, staff paste the platform's message)."""
        user = user or self.amy
        client = self.client_for(user)
        t = self.topup(client, amount)
        trx = f'FUND{user.pk}{t["id"]}ABC'
        self.claim(t['id'], trx, client)
        self.paste(self.sms(amount, trx))
        self.assertEqual(client.get(f'/api/credits/topups/{t["id"]}/').data['status'], 'paid')

    def balance(self, user=None):
        return ledger.balance(user or self.amy)

    def boost(self, lid, days=1, rid='req-0000001', client=None):
        return (client or self.ca).post(f'/api/credits/listings/{lid}/boost/', {'days': days, 'request_id': rid}, format='json')

    def assertBooksAgree(self):
        self.assertEqual(ledger.mismatches(), [])


# ------------------------------------------------------------------------------------------------------------------ switches
class SwitchTests(Base):
    def setUp(self):
        self.amy = self.make_user('amy')
        self.ca = self.client_for(self.amy)

    def test_nothing_is_on_by_default(self):
        self.assertEqual(self.ca.get('/api/credits/').data['enabled'], False)
        self.assertEqual(self.ca.post('/api/credits/topups/', {'amount': 500}, format='json').status_code, 400)
        self.assertEqual(self.ca.get('/api/credits/sponsored/').data['results'], [])

    def test_the_marketplace_options_say_whether_credits_are_on(self):
        self.assertEqual(self.ca.get('/api/marketplace/options/').data['credits_enabled'], False)
        with override_settings(**ON):
            self.assertEqual(self.ca.get('/api/marketplace/options/').data['credits_enabled'], True)

    @override_settings(FINTECH_DIRECT_ENABLED=False, CREDITS_ENABLED=True, FINTECH_MODE='live')
    def test_credits_need_a_way_to_pay(self):
        # no direct engine and (in live mode, with no gateway credentials) no practice gateway either: nothing to pay through
        self.assertEqual(self.ca.get('/api/credits/').data['enabled'], False)

    def test_staff_endpoints_refuse_everyone_else(self):
        self.assertEqual(self.client.get('/api/credits/admin/summary/').status_code, 401)
        for url in ('/api/credits/admin/summary/', '/api/credits/admin/topups/'):
            self.assertEqual(self.ca.get(url).status_code, 403, url)
        for url in ('/api/credits/admin/sms/', '/api/credits/admin/adjust/', '/api/credits/admin/topups/1/confirm/'):
            self.assertEqual(self.ca.post(url, {}, format='json').status_code, 403, url)


# ------------------------------------------------------------------------------------------------------------------ the ledger
class LedgerTests(Base):
    def setUp(self):
        self.amy, self.bob = self.make_user('amy'), self.make_user('bob')

    def test_an_entry_posts_once_per_ref(self):
        e1, made1 = ledger.post(self.amy, 500, 'topup', 'topup:x')
        e2, made2 = ledger.post(self.amy, 500, 'topup', 'topup:x')
        self.assertEqual((made1, made2, e1.pk, e2.pk, ledger.balance(self.amy)), (True, False, e1.pk, e1.pk, 500))
        self.assertEqual(CreditEntry.objects.count(), 1)

    def test_each_entry_records_the_balance_after_it(self):
        ledger.post(self.amy, 500, 'topup', 'a')
        ledger.post(self.amy, -120, 'spend', 'b')
        self.assertEqual(list(CreditEntry.objects.order_by('id').values_list('amount', 'balance_after')), [(500, 500), (-120, 380)])

    def test_spending_cannot_go_below_zero_and_says_by_how_much(self):
        ledger.post(self.amy, 100, 'topup', 'a')
        with self.assertRaises(ledger.InsufficientCredits) as cm:
            ledger.post(self.amy, -130, 'spend', 'b')
        self.assertEqual(cm.exception.shortfall, 30)
        self.assertEqual((ledger.balance(self.amy), CreditEntry.objects.count()), (100, 1))

    def test_a_reversal_may_go_below_zero(self):
        ledger.post(self.amy, 100, 'topup', 'a')
        ledger.post(self.amy, -100, 'spend', 'b')
        ledger.post(self.amy, -100, 'reversal', 'c', floor=False)
        self.assertEqual(ledger.balance(self.amy), -100)

    def test_a_zero_entry_is_refused(self):
        with self.assertRaises(ValueError):
            ledger.post(self.amy, 0, 'adjust', 'z')
        with self.assertRaises(IntegrityError), transaction.atomic():
            CreditEntry.objects.create(user=self.amy, amount=0, kind='adjust', ref='z2', balance_after=0)

    def test_balances_always_equal_the_sum_of_entries_and_the_check_notices_when_not(self):
        ledger.post(self.amy, 500, 'topup', 'a')
        ledger.post(self.amy, -50, 'spend', 'b')
        ledger.post(self.bob, 200, 'topup', 'c')
        self.assertEqual(ledger.mismatches(), [])
        out = io.StringIO()
        call_command('check_credits', stdout=out)
        self.assertIn('reconcile', out.getvalue())
        CreditAccount.objects.filter(user=self.bob).update(balance=999)             # someone edits a balance by hand
        self.assertEqual([m['user_id'] for m in ledger.mismatches()], [self.bob.pk])
        with self.assertRaises(CommandError):
            call_command('check_credits', stderr=io.StringIO())


class ConcurrentSpendTests(TransactionTestCase):
    """Two spends racing for the same credit: exactly one may win. Needs row locks, which SQLite does not have, so it runs on PostgreSQL only
    (like PayMatch's locking tests); on SQLite the serialisation is not proven by this suite."""

    def test_two_spends_cannot_both_take_the_same_credit(self):
        if connection.vendor != 'postgresql':
            self.skipTest('row locks (select_for_update) need PostgreSQL')
        user = User.objects.create_user(username='racer', email='r@example.com', password='pass-12345-xyz')
        ledger.post(user, 100, 'topup', 'seed')
        results = []

        def spend(n):
            try:
                ledger.post(user, -60, 'spend', f'race-{n}')
                results.append('ok')
            except ledger.InsufficientCredits:
                results.append('refused')
            finally:
                connection.close()
        threads = [threading.Thread(target=spend, args=(n,)) for n in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(results), ['ok', 'refused'])
        self.assertEqual(ledger.balance(user), 40)


# ------------------------------------------------------------------------------------------------------------------ top up
class TopUpTests(CreditCase):
    def test_a_top_up_says_where_to_pay_and_credits_nothing_yet(self):
        d = self.topup(amount=500)
        self.assertEqual((d['status'], d['amount'], d['user']['username']), ('pending', 500, 'amy'))
        self.assertEqual(d['instructions']['pay_to'], {'bkash': '01999999999', 'nagad': ''})
        self.assertTrue(d['instructions']['reference'].startswith('hc_') and d['instructions']['reference'] == TopUp.objects.get().ref)
        self.assertEqual(self.balance(), 0)                                  # nothing is credited before the money is proven

    def test_the_amount_must_be_in_range(self):
        for bad in (99, 5001, 0, -5, 'abc', None, 12.5):
            r = self.ca.post('/api/credits/topups/', {'amount': bad}, format='json')
            self.assertEqual(r.status_code, 400, bad)
        self.assertFalse(TopUp.objects.exists())

    def test_the_balance_cap_keeps_credit_a_voucher_not_savings(self):
        ledger.post(self.amy, 19800, 'adjust', 'big')
        r = self.ca.post('/api/credits/topups/', {'amount': 500}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertIn('amount', r.data)
        self.assertEqual(self.ca.post('/api/credits/topups/', {'amount': 200}, format='json').status_code, 201)

    def test_asking_again_for_the_same_amount_keeps_the_same_top_up(self):
        a, b = self.topup(amount=500), self.topup(amount=500)
        self.assertEqual(a['id'], b['id'])
        self.assertEqual(TopUp.objects.count(), 1)

    def test_a_different_amount_replaces_the_open_one(self):
        old = self.topup(amount=500)
        new = self.topup(amount=1000)
        self.assertNotEqual(old['id'], new['id'])
        self.assertEqual((TopUp.objects.get(pk=old['id']).status, TopUp.objects.get(pk=new['id']).status), ('cancelled', 'pending'))

    def test_a_claim_before_the_money_shows_waits(self):
        t = self.topup()
        d = self.claim(t['id']).data
        self.assertEqual((d['status'], d['claim_state'], d['trx_id']), ('pending', 'NOT_RECEIVED', 'ABC1234XYZ'))
        self.assertEqual(self.balance(), 0)

    def test_a_claim_alone_credits_nothing_and_the_platforms_own_message_completes_it_once(self):
        t = self.topup(amount=500)
        self.claim(t['id'])
        self.assertEqual(self.balance(), 0)
        r = self.paste(self.sms(500))
        self.assertEqual((r['created'], r['auto_applied']), (1, 1))
        d = self.ca.get(f'/api/credits/topups/{t["id"]}/').data
        self.assertEqual((d['status'], d['evidence'], d['claim_state']), ('paid', 'PAYMENT_RECORD', 'CONFIRMED'))
        self.assertEqual(self.balance(), 500)
        e = CreditEntry.objects.get()
        self.assertEqual((e.kind, e.amount, e.balance_after, e.ref), ('topup', 500, 500, f'topup:{TopUp.objects.get().ref}'))
        self.assertEqual(self.claim(t['id']).status_code, 400)               # already paid: no second credit
        self.assertEqual(self.paste(self.sms(500))['duplicates'], 1)          # the same message again: nothing more
        self.assertEqual((self.balance(), CreditEntry.objects.count()), (500, 1))
        self.assertEqual(PaymentRecord.objects.get().seller_id, system_user().pk)
        self.assertBooksAgree()

    def test_the_message_first_then_the_claim_also_completes_it(self):
        t = self.topup(amount=500)
        self.paste(self.sms(500))
        self.assertEqual(self.balance(), 0)
        self.claim(t['id'])
        self.assertEqual(self.balance(), 500)

    def test_the_person_is_told_by_hubbly_itself(self):
        self.fund(self.amy, 500)
        n = Notification.objects.get(recipient=self.amy, verb='credits_added')
        self.assertEqual((n.message, n.actor.username, n.actor.is_active), ('Hubbly added credit to your account', 'hubbly.system', False))

    def test_only_the_owner_can_see_or_claim_a_top_up(self):
        t = self.topup()
        self.assertEqual(self.cb.get(f'/api/credits/topups/{t["id"]}/').status_code, 404)
        self.assertEqual(self.claim(t['id'], client=self.cb).status_code, 404)

    def test_the_credits_page_lists_the_rules_and_the_open_top_up(self):
        self.topup(amount=300)
        d = self.ca.get('/api/credits/').data
        self.assertEqual((d['enabled'], d['balance'], d['pending']['amount']), (True, 0, 300))
        self.assertEqual(d['topup'], {'min': 100, 'max': 5000, 'max_balance': 20000})
        self.assertEqual(d['boost_prices'], [{'days': 1, 'credits': 50}, {'days': 3, 'credits': 120}, {'days': 7, 'credits': 250}])

    def test_the_database_allows_one_open_top_up_per_person(self):
        self.topup()
        with self.assertRaises(IntegrityError), transaction.atomic():
            TopUp.objects.create(user=self.amy, amount=200)


# ------------------------------------------------------------------------------------------------------------------ the webhook
class TopUpProofTests(CreditCase):
    """What can and cannot credit an account."""

    def setUp(self):
        super().setUp()
        self.t = self.topup(amount=500)
        self.ref = TopUp.objects.get().ref

    def test_a_wrong_amount_credits_nothing_and_says_so(self):
        d = self.claim(self.t['id']).data
        self.paste(self.sms(5000))
        d = self.ca.get(f'/api/credits/topups/{self.t["id"]}/').data
        self.assertEqual((self.balance(), d['status'], d['claim_state']), (0, 'pending', 'AMOUNT_MISMATCH'))

    def test_a_payment_from_another_phone_is_flagged_and_credits_nothing(self):
        self.claim(self.t['id'])
        self.paste(self.sms(500, phone='01877777777'))
        d = self.ca.get(f'/api/credits/topups/{self.t["id"]}/').data
        self.assertEqual((self.balance(), d['claim_state']), (0, 'OTHER_PAYER'))

    def test_one_payment_cannot_credit_two_people(self):
        t2 = self.topup(self.cb, 500)
        self.claim(self.t['id'])
        self.claim(t2['id'], client=self.cb)                                    # the same TrxID claimed twice
        self.paste(self.sms(500))
        self.assertEqual((self.balance(self.amy), self.balance(self.bob)), (0, 0))
        self.assertEqual(self.cb.get(f'/api/credits/topups/{t2["id"]}/').data['claim_state'], 'DUPLICATE_CLAIM')

    def test_a_sellers_own_messages_never_credit_anyone(self):
        """Only the platform's own records count for a top-up: a seller pasting a matching message into their own account changes nothing."""
        from apps.fintech.direct import sales
        sales.set_numbers(self.amy, '01811111111', '')
        self.claim(self.t['id'])
        sales.import_sms(self.amy, self.sms(500))
        self.assertEqual((self.balance(), TopUp.objects.get().status), (0, 'pending'))

    def test_the_claim_can_only_be_changed_a_few_times(self):
        for i in range(4):
            self.assertEqual(self.claim(self.t['id'], f'TRX00000{i}').status_code, 200)
        self.assertEqual(self.claim(self.t['id'], 'TRX000009').status_code, 400)

    def test_a_malformed_claim_is_refused(self):
        self.assertEqual(self.claim(self.t['id'], 'x!').status_code, 400)
        r = self.ca.post(f'/api/credits/topups/{self.t["id"]}/claim/', {'trx_id': 'ABC1234XYZ', 'sender_phone': '123'}, format='json')
        self.assertEqual(r.status_code, 400)

    def test_a_reversal_takes_the_credit_back(self):
        self.cs.post(f'/api/credits/admin/topups/{self.t["id"]}/confirm/')
        self.assertEqual(self.balance(), 500)
        services.mark_reversed(TopUp.objects.get())
        self.assertEqual((self.balance(), TopUp.objects.get().status), (0, 'reversed'))
        self.assertTrue(Notification.objects.filter(recipient=self.amy, verb='credits_reversed').exists())
        self.assertEqual(list(CreditEntry.objects.order_by('id').values_list('kind', 'amount')), [('topup', 500), ('reversal', -500)])
        self.assertBooksAgree()

    def test_a_reversal_after_the_credit_was_spent_leaves_a_negative_balance_that_blocks_spending(self):
        lid = self.sell()
        self.cs.post(f'/api/credits/admin/topups/{self.t["id"]}/confirm/')
        self.assertEqual(self.boost(lid, 7).status_code, 201)            # 250 spent, 250 left
        services.mark_reversed(TopUp.objects.get())
        self.assertEqual(self.balance(), -250)
        r = self.boost(lid, 1, rid='req-0000002')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.data['shortfall'], '300')
        self.assertEqual(self.client_for(self.staff).get('/api/credits/admin/summary/').data['negative'], 1)
        self.assertBooksAgree()

    def test_a_reversal_of_an_unpaid_top_up_changes_nothing(self):
        self.assertFalse(services.mark_reversed(TopUp.objects.get()))
        self.assertEqual((self.balance(), TopUp.objects.get().status), (0, 'pending'))


# ------------------------------------------------------------------------------------------------------------------ staff
class StaffTests(CreditCase):
    def test_staff_paste_the_platform_messages_and_the_top_up_completes(self):
        t = self.topup(amount=500)
        self.claim(t['id'])
        r = self.cs.post('/api/credits/admin/sms/', {'text': self.sms(500)}, format='json')
        self.assertEqual((r.status_code, r.data['auto_applied']), (200, 1))
        self.assertEqual(self.balance(), 500)

    def test_a_message_that_cannot_be_read_is_shown_back(self):
        r = self.paste('hello, your parcel is on the way')
        self.assertEqual(r['created'], 0)
        self.assertEqual(r['unparsed'] + r['ignored'], 1)

    def test_pasting_nothing_or_too_much_is_refused(self):
        self.assertEqual(self.cs.post('/api/credits/admin/sms/', {'text': ' \n\n '}, format='json').status_code, 400)
        self.assertEqual(self.cs.post('/api/credits/admin/sms/', {'text': '\n\n'.join(f'm{i}' for i in range(51))}, format='json').status_code, 400)

    def test_staff_can_confirm_a_top_up_by_hand_and_it_is_labelled_so(self):
        t = self.topup(amount=500)
        d = self.cs.post(f'/api/credits/admin/topups/{t["id"]}/confirm/').data
        self.assertEqual((d['status'], d['evidence']), ('paid', 'SELLER_CONFIRMED'))
        self.assertEqual(self.balance(), 500)

    def test_the_open_top_ups_are_listed_for_staff(self):
        self.topup(self.ca, 500)
        self.topup(self.cb, 200)
        d = self.cs.get('/api/credits/admin/topups/').data['results']
        self.assertEqual(sorted((x['user']['username'], x['amount']) for x in d), [('amy', 500), ('bob', 200)])
        self.fund(self.cat, 300)
        self.assertEqual(len(self.cs.get('/api/credits/admin/topups/').data['results']), 2)
        self.assertEqual(len(self.cs.get('/api/credits/admin/topups/?status=paid').data['results']), 1)

    def old(self, topup_id, hours=72):
        TopUp.objects.filter(pk=topup_id).update(created_at=timezone.now() - timedelta(hours=hours))

    def test_abandoned_top_ups_stay_out_of_the_staff_list_and_count_unless_asked_for(self):
        stale = self.topup(self.ca, 500)['id']                                   # never claimed, three days old
        claimed = self.topup(self.cb, 200)['id']                                 # claimed, three days old: someone is waiting
        self.claim(claimed, client=self.cb)
        fresh = self.topup(self.cc, 300)['id']
        for i in (stale, claimed):
            self.old(i)
        ids = lambda url: sorted(x['id'] for x in self.cs.get(url).data['results'])
        self.assertEqual(ids('/api/credits/admin/topups/'), sorted([claimed, fresh]))
        self.assertEqual(ids('/api/credits/admin/topups/?all=1'), sorted([stale, claimed, fresh]))
        self.assertEqual(self.cs.get('/api/credits/admin/summary/').data['pending_topups'], 2)

    def test_opening_credits_cancels_your_own_abandoned_top_up_but_not_a_claimed_one(self):
        stale = self.topup(self.ca, 500)['id']
        self.old(stale)
        self.assertIsNone(self.ca.get('/api/credits/').data['pending'])
        self.assertEqual(TopUp.objects.get(pk=stale).status, 'cancelled')
        claimed = self.topup(self.ca, 300)['id']
        self.claim(claimed)
        self.old(claimed)
        self.assertEqual(self.ca.get('/api/credits/').data['pending']['id'], claimed)

    def test_a_staff_adjustment_is_recorded_with_who_and_why(self):
        r = self.cs.post('/api/credits/admin/adjust/', {'user_id': self.amy.pk, 'amount': 120, 'note': 'Goodwill refund for ticket 42'}, format='json')
        self.assertEqual((r.status_code, r.data['amount'], r.data['balance_after']), (201, 120, 120))
        e = CreditEntry.objects.get()
        self.assertEqual((e.kind, e.created_by_id, e.note), ('adjust', self.staff.pk, 'Goodwill refund for ticket 42'))
        self.cs.post('/api/credits/admin/adjust/', {'user_id': self.amy.pk, 'amount': -200, 'note': 'Correction'}, format='json')
        self.assertEqual(self.balance(), -80)                                # staff may correct below zero
        self.assertBooksAgree()

    def test_a_staff_adjustment_needs_a_note_a_real_person_and_a_real_amount(self):
        for body in ({'user_id': self.amy.pk, 'amount': 5, 'note': ''}, {'user_id': self.amy.pk, 'amount': 0, 'note': 'x'},
                     {'user_id': self.amy.pk, 'amount': 10 ** 7, 'note': 'x'}, {'amount': 5, 'note': 'x'}):
            self.assertEqual(self.cs.post('/api/credits/admin/adjust/', body, format='json').status_code, 400, body)
        self.assertEqual(self.cs.post('/api/credits/admin/adjust/', {'user_id': 99999, 'amount': 5, 'note': 'x'}, format='json').status_code, 404)

    def test_the_summary_shows_what_is_owed_and_whether_the_books_agree(self):
        self.fund(self.amy, 500)
        self.fund(self.bob, 200)
        self.topup(self.cc, 100)
        d = self.cs.get('/api/credits/admin/summary/').data
        self.assertEqual((d['outstanding'], d['accounts'], d['negative'], d['pending_topups'], d['reconciles']), (700, 2, 0, 1, True))


# ------------------------------------------------------------------------------------------------------------------ boost
class BoostTests(CreditCase):
    def setUp(self):
        super().setUp()
        self.lid = self.sell()
        self.fund(self.amy, 500)

    def test_boosting_spends_the_price_and_starts_a_run(self):
        r = self.boost(self.lid, 3)
        self.assertEqual((r.status_code, r.data['boost']['days'], r.data['boost']['credits'], r.data['balance'], r.data['active']), (201, 3, 120, 380, True))
        b = Boost.objects.get()
        self.assertAlmostEqual((b.ends_at - timezone.now()).total_seconds(), 3 * 86400, delta=30)
        e = CreditEntry.objects.get(kind='spend')
        self.assertEqual((e.amount, e.balance_after, b.entry_id), (-120, 380, e.pk))
        self.assertBooksAgree()

    def test_the_same_request_twice_charges_once(self):
        a, b = self.boost(self.lid, 3, rid='click-00000001'), self.boost(self.lid, 3, rid='click-00000001')
        self.assertEqual((a.status_code, b.status_code, a.data['boost']['id'], b.data['boost']['id']), (201, 201, b.data['boost']['id'], a.data['boost']['id']))
        self.assertEqual((self.balance(), Boost.objects.count()), (380, 1))

    def test_boosting_again_while_running_adds_days_to_the_end(self):
        first = self.boost(self.lid, 3, rid='req-0000001').data['boost']
        second = self.boost(self.lid, 3, rid='req-0000002').data['boost']
        gap = (Boost.objects.get(pk=second['id']).ends_at - Boost.objects.get(pk=first['id']).ends_at)
        self.assertAlmostEqual(gap.total_seconds(), 3 * 86400, delta=5)
        self.assertEqual(self.balance(), 260)

    def test_a_listing_cannot_be_paid_for_too_far_ahead(self):
        ledger.post(self.amy, 2000, 'adjust', 'more')
        for i in range(4):
            self.assertEqual(self.boost(self.lid, 7, rid=f'req-000000{i}').status_code, 201)           # 28 days
        r = self.boost(self.lid, 7, rid='req-0000009')
        self.assertEqual(r.status_code, 400)
        self.assertIn('30 days', r.data['detail'])
        self.assertEqual(self.boost(self.lid, 1, rid='req-0000010').status_code, 201)                    # 29 is fine

    def test_not_enough_credit_says_how_much_more_and_charges_nothing(self):
        ledger.post(self.amy, -400, 'adjust', 'drain', floor=False)                                       # 100 left
        r = self.boost(self.lid, 7)
        self.assertEqual((r.status_code, r.data['shortfall']), (400, '150'))
        self.assertEqual((self.balance(), Boost.objects.count()), (100, 0))

    def test_only_listed_lengths_and_a_request_id_are_accepted(self):
        for body in ({'days': 2, 'request_id': 'req-0000001'}, {'days': 'x', 'request_id': 'req-0000001'}, {'days': 1}, {'days': 1, 'request_id': 'short'},
                     {'days': 1, 'request_id': 'has spaces here!'}):
            self.assertEqual(self.ca.post(f'/api/credits/listings/{self.lid}/boost/', body, format='json').status_code, 400, body)
        self.assertEqual(self.balance(), 500)

    def test_only_the_seller_can_boost_or_look(self):
        self.fund(self.bob, 500)
        self.assertEqual(self.boost(self.lid, 1, client=self.cb).status_code, 403)
        self.assertEqual(self.cb.get(f'/api/credits/listings/{self.lid}/boost/').status_code, 403)
        self.assertEqual(self.balance(self.bob), 500)

    def test_a_sold_listing_cannot_be_boosted(self):
        self.ca.patch(f'/api/marketplace/listings/{self.lid}/', {'status': 'sold'}, format='json')
        r = self.boost(self.lid, 1)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.balance(), 500)

    def test_the_status_says_whether_it_runs_and_how_many_people_looked_since(self):
        d = self.ca.get(f'/api/credits/listings/{self.lid}/boost/').data
        self.assertEqual((d['active'], d['can_boost'], d['balance']), (False, True, 500))
        self.boost(self.lid, 3)
        for c in (self.cb, self.cc, self.cb):
            c.get(f'/api/marketplace/listings/{self.lid}/')
        self.ca.get(f'/api/marketplace/listings/{self.lid}/')                      # the seller's own look does not count
        d = self.ca.get(f'/api/credits/listings/{self.lid}/boost/').data
        self.assertEqual((d['active'], d['views_since']), (True, 3))
        self.assertTrue(d['ends_at'])

    def test_the_views_since_count_survives_adding_days(self):
        self.boost(self.lid, 1, rid='req-0000001')
        self.cb.get(f'/api/marketplace/listings/{self.lid}/')
        self.boost(self.lid, 1, rid='req-0000002')
        self.cc.get(f'/api/marketplace/listings/{self.lid}/')
        self.assertEqual(self.ca.get(f'/api/credits/listings/{self.lid}/boost/').data['views_since'], 2)

    def test_when_credits_are_off_there_is_nothing_to_buy(self):
        with override_settings(CREDITS_ENABLED=False):
            self.assertEqual(self.ca.get(f'/api/credits/listings/{self.lid}/boost/').data, {'enabled': False})
            self.assertEqual(self.boost(self.lid, 1).status_code, 400)


# ------------------------------------------------------------------------------------------------------------------ sponsored
class SponsoredTests(CreditCase):
    def setUp(self):
        super().setUp()
        self.fund(self.amy, 5000)

    def boosted(self, title, category='Electronics', client=None, rid=None):
        lid = self.sell(client, title=title, category=category)
        self.assertEqual(self.boost(lid, 1, rid=rid or f'rid-{title}-0001', client=client).status_code, 201)
        return lid

    def ids(self, url='/api/credits/sponsored/', client=None):
        r = (client or self.cb).get(url)
        self.assertEqual(r.status_code, 200)
        return sorted(p['id'] for p in r.data['results'])

    def test_only_listings_with_a_running_boost_appear(self):
        a = self.boosted('Boosted')
        self.sell(title='Plain')
        self.assertEqual(self.ids(), [a])

    def test_an_ended_boost_and_a_sold_listing_drop_out(self):
        a, b = self.boosted('Ends'), self.boosted('Sells')
        Boost.objects.filter(listing__post_id=a).update(ends_at=timezone.now() - timedelta(seconds=1))
        self.ca.patch(f'/api/marketplace/listings/{b}/', {'status': 'sold'}, format='json')
        self.assertEqual(self.ids(), [])

    def test_a_category_can_be_asked_for(self):
        a, b = self.boosted('Phone'), self.boosted('Bike', 'Sports')
        self.assertEqual(self.ids('/api/credits/sponsored/?category=Sports'), [b])
        self.assertEqual(self.ids(), sorted([a, b]))

    def test_at_most_the_configured_number_are_shown_and_a_listing_appears_once(self):
        made = [self.boosted(f'L{i}') for i in range(5)]
        self.boost(made[0], 1, rid='again-00000001')                                  # a second purchase on the same listing
        with override_settings(SPONSORED_COUNT=3):
            got = [p['id'] for p in self.cb.get('/api/credits/sponsored/').data['results']]
        self.assertEqual((len(got), len(set(got)), set(got) <= set(made)), (3, 3, True))

    def test_a_blocked_sellers_listing_is_not_shown(self):
        a = self.boosted('Hidden')
        block_user(self.bob, self.amy)
        self.assertEqual(self.ids(client=self.cb), [])
        self.assertEqual(self.ids(client=self.cc), [a])

    def test_the_cards_say_what_a_normal_listing_card_says(self):
        self.boosted('Card')
        p = self.cb.get('/api/credits/sponsored/').data['results'][0]
        self.assertEqual((p['listing']['title'], p['listing']['currency'], p['author']['username']), ('Card', 'BDT', 'amy'))

    def test_the_number_of_queries_does_not_grow_with_the_number_of_boosted_listings(self):
        self.boosted('One')

        def count():
            with CaptureQueriesContext(connection) as ctx:
                r = self.cb.get('/api/credits/sponsored/')
            self.assertEqual(r.status_code, 200)
            return len(ctx), len(r.data['results'])
        one = count()
        for i in range(3):
            self.boosted(f'More{i}')
        many = count()
        self.assertEqual((one[1], many[1]), (1, 4))
        self.assertEqual(one[0], many[0])

    def test_the_main_listing_order_is_untouched_by_boosts(self):
        a = self.sell(title='Older')
        b = self.sell(title='Newer')
        self.boost(a, 1, rid='old-00000001')
        ids = [p['id'] for p in self.cb.get('/api/marketplace/listings/').data['results']]
        self.assertEqual(ids[:2], [b, a])

    def test_it_needs_a_login(self):
        self.assertEqual(self.client.get('/api/credits/sponsored/').status_code, 401)
