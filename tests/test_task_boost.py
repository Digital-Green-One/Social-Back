"""Boosting a task: the poster spends credit to show an open task in the Boosted strip (same prices and rules as a listing boost)."""
from datetime import timedelta

from django.utils import timezone

from apps.credits import ledger
from apps.credits.models import CreditEntry
from apps.marketplace.models import Task
from django.test import override_settings

from .base import Base
from .test_credits import ON


@override_settings(**ON)
class TaskBoostTests(Base):
    def setUp(self):
        self.pam, self.hal = self.make_user('pam'), self.make_user('hal')
        self.cp, self.ch = self.client_for(self.pam), self.client_for(self.hal)
        self.tid = self.cp.post('/api/marketplace/tasks/', {'title': 'Carry a sofa', 'details': 'x', 'budget': '800', 'city': 'Dhaka', 'area': 'Dhanmondi',
                                                            'hours': 2}, format='json').data['id']
        ledger.post(self.pam, 300, CreditEntry.TOPUP, 'topup:t1')

    def boost(self, days=1, rid='req-0000001', client=None, tid=None):
        return (client or self.cp).post(f'/api/credits/tasks/{tid or self.tid}/boost/', {'days': days, 'request_id': rid}, format='json')

    def test_boosting_spends_the_price_and_the_task_shows_in_the_strip(self):
        r = self.boost(3)
        self.assertEqual((r.status_code, r.data['active'], r.data['balance']), (201, True, 180), r.content)
        strip = self.ch.get('/api/credits/tasks/sponsored/?city=Dhaka').data['results']
        self.assertEqual([t['id'] for t in strip], [self.tid])
        self.assertTrue(strip[0]['boosted'])
        self.assertEqual(self.ch.get('/api/credits/tasks/sponsored/?city=Sylhet').data['results'], [])

    def test_a_retry_with_the_same_request_id_charges_once_and_buying_more_adds_days(self):
        self.boost(1)
        self.boost(1)
        self.assertEqual(ledger.balance(self.pam), 250)
        first = Task.objects.get(pk=self.tid).boosted_until
        self.boost(1, rid='req-0000002')
        self.assertEqual(Task.objects.get(pk=self.tid).boosted_until, first + timedelta(days=1))

    def test_only_the_poster_only_while_open_and_only_with_enough_credit(self):
        self.assertEqual(self.boost(1, client=self.ch).status_code, 403)
        self.assertEqual(self.ch.get(f'/api/credits/tasks/{self.tid}/boost/').status_code, 403)
        self.assertEqual(self.boost(2).status_code, 400)                                  # not a listed duration
        ledger.post(self.pam, -290, CreditEntry.SPEND, 'spend:drain')
        short = self.boost(7)
        self.assertEqual((short.status_code, int(short.data['shortfall'])), (400, 240))
        self.assertEqual(ledger.balance(self.pam), 10)                                    # nothing was taken
        ledger.post(self.pam, 300, CreditEntry.TOPUP, 'topup:t2')
        Task.objects.filter(pk=self.tid).update(status=Task.CANCELLED)
        self.assertEqual(self.boost(1, rid='req-0000009').status_code, 400)

    def test_an_expired_boost_and_an_assigned_task_leave_the_strip(self):
        self.boost(1)
        Task.objects.filter(pk=self.tid).update(boosted_until=timezone.now() - timedelta(minutes=1))
        self.assertEqual(self.ch.get('/api/credits/tasks/sponsored/').data['results'], [])
        Task.objects.filter(pk=self.tid).update(boosted_until=timezone.now() + timedelta(days=1), status=Task.ASSIGNED)
        self.assertEqual(self.ch.get('/api/credits/tasks/sponsored/').data['results'], [])

    def test_status_endpoint_and_credits_off(self):
        d = self.cp.get(f'/api/credits/tasks/{self.tid}/boost/').data
        self.assertEqual((d['enabled'], d['can_boost'], d['active'], d['balance']), (True, True, False, 300))
        with override_settings(CREDITS_ENABLED=False):
            self.assertEqual(self.cp.get(f'/api/credits/tasks/{self.tid}/boost/').data, {'enabled': False})
            self.assertEqual(self.ch.get('/api/credits/tasks/sponsored/').data['results'], [])
