"""Local tasks: post a job in your city, available helpers nearby are told, helpers bid, the poster picks one, the job closes with the poster's
handover code (or the helper's word), and both can review. Nothing here holds money."""
from django.test import override_settings

from apps.fintech.models import Order
from apps.marketplace.models import Bid, Task
from apps.notifications.models import Notification
from apps.reviews.services import bought_from

from .base import Base
from .test_fintech_direct_api import ON


@override_settings(**ON)
class TaskTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat, self.dan = (self.make_user(n) for n in ('amy', 'bob', 'cat', 'dan'))
        self.ca, self.cb, self.cc, self.cd = (self.client_for(u) for u in (self.amy, self.bob, self.cat, self.dan))
        for u, city, free in ((self.bob, 'Dhaka', True), (self.cat, 'Dhaka', False), (self.dan, 'Sylhet', True)):
            u.city, u.available_now = city, free
            u.save()

    def post_task(self, client=None, **kw):
        body = {'title': 'Carry a sofa', 'details': 'Two floors, no lift', 'budget': '800', 'city': 'Dhaka', 'area': 'Dhanmondi', 'hours': 2, **kw}
        return (client or self.ca).post('/api/marketplace/tasks/', body, format='json')

    def bid(self, tid, client, amount='700', message='I can come at 5'):
        return client.post(f'/api/marketplace/tasks/{tid}/bids/', {'amount': amount, 'message': message}, format='json')

    def assigned(self, amount='700'):
        tid = self.post_task().data['id']
        self.bid(tid, self.cb, amount)
        bid = Bid.objects.get(task_id=tid, helper=self.bob)
        r = self.ca.post(f'/api/marketplace/bids/{bid.pk}/accept/')
        self.assertEqual(r.status_code, 200, r.content)
        return tid, r.data

    # ---- posting and telling people
    def test_posting_a_task_tells_only_available_helpers_in_that_city(self):
        r = self.post_task()
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.data['status'], r.data['currency'], r.data['you'], r.data['bids_count']), ('open', 'BDT', 'poster', 0))
        got = lambda u: Notification.objects.filter(recipient=u, verb='task_nearby', task_id=r.data['id']).exists()
        self.assertTrue(got(self.bob))                 # available, same city
        self.assertFalse(got(self.cat))                # same city but not available
        self.assertFalse(got(self.dan))                # available but elsewhere
        self.assertFalse(got(self.amy))                # not the poster

    def test_a_task_needs_a_title_a_budget_and_a_known_city(self):
        self.assertEqual(self.post_task(title='  ').status_code, 400)
        self.assertEqual(self.post_task(budget='0').status_code, 400)
        self.assertEqual(self.post_task(city='Atlantis').status_code, 400)
        self.assertEqual(self.post_task(hours=9).status_code, 400)
        self.assertEqual(self.client.post('/api/marketplace/tasks/', {}, format='json').status_code, 401)

    def test_there_is_a_limit_on_open_tasks(self):
        for _ in range(Task.MAX_OPEN_PER_POSTER):
            self.assertEqual(self.post_task().status_code, 201)
        self.assertEqual(self.post_task().status_code, 400)

    def test_tasks_need_the_payment_layer_to_be_on(self):
        with override_settings(FINTECH_DIRECT_ENABLED=False):
            self.assertEqual(self.post_task().status_code, 400)
            self.assertFalse(self.cb.get('/api/marketplace/options/').data['tasks_enabled'])
        self.assertTrue(self.cb.get('/api/marketplace/options/').data['tasks_enabled'])

    # ---- finding tasks
    def test_the_list_shows_open_tasks_and_filters_by_city(self):
        dhaka, sylhet = self.post_task().data['id'], self.post_task(city='Sylhet', title='Fix a router').data['id']
        ids = lambda q, c=None: {t['id'] for t in (c or self.cb).get(f'/api/marketplace/tasks/?{q}').data['results']}
        self.assertEqual(ids(''), {dhaka, sylhet})
        self.assertEqual(ids('city=Dhaka'), {dhaka})
        self.assertEqual(ids('q=router'), {sylhet})
        self.assertEqual(ids('mine=1', self.ca), {dhaka, sylhet})
        self.assertEqual(ids('mine=1'), set())
        self.ca.post(f'/api/marketplace/tasks/{dhaka}/cancel/')
        self.assertEqual(ids(''), {sylhet})                         # a cancelled task is not on offer

    def test_a_blocked_person_cannot_see_the_task(self):
        tid = self.post_task().data['id']
        from apps.friends.models import Block
        Block.objects.create(blocker=self.amy, blocked=self.bob)
        self.assertEqual(self.cb.get(f'/api/marketplace/tasks/{tid}/').status_code, 404)
        self.assertEqual(self.bid(tid, self.cb).status_code, 404)

    # ---- bidding
    def test_a_helper_bids_and_changes_the_bid_and_the_poster_is_told_once(self):
        tid = self.post_task().data['id']
        self.assertEqual(self.bid(tid, self.cb, '700').status_code, 201)
        self.assertEqual(self.bid(tid, self.cb, '650', 'Better price').status_code, 201)
        self.assertEqual(Bid.objects.filter(task_id=tid).count(), 1)
        self.assertEqual(Bid.objects.get(task_id=tid).amount, 650)
        self.assertEqual(Notification.objects.filter(recipient=self.amy, verb='task_bid').count(), 1)      # not one per edit
        mine = self.cb.get(f'/api/marketplace/tasks/{tid}/').data
        self.assertEqual((mine['you'], mine['my_bid']['amount'], mine['bids']), (None, '650.00', []))      # a helper never sees other offers

    def test_the_poster_sees_every_offer_with_the_helpers_track_record(self):
        tid = self.post_task().data['id']
        self.bid(tid, self.cb, '700')
        self.bid(tid, self.cc, '600')
        d = self.ca.get(f'/api/marketplace/tasks/{tid}/').data
        self.assertEqual([b['amount'] for b in d['bids']], ['600.00', '700.00'])                          # cheapest first
        self.assertEqual({'average', 'count'}, set(d['bids'][0]['rating']))
        self.assertIn('verified_sales', d['bids'][0])

    def test_you_cannot_bid_on_your_own_task_or_a_closed_one_or_for_nothing(self):
        tid = self.post_task().data['id']
        self.assertEqual(self.bid(tid, self.ca).status_code, 400)
        self.assertEqual(self.bid(tid, self.cb, '0').status_code, 400)
        self.ca.post(f'/api/marketplace/tasks/{tid}/cancel/')
        self.assertEqual(self.bid(tid, self.cb).status_code, 400)

    def test_a_helper_can_withdraw_and_the_poster_can_decline(self):
        tid = self.post_task().data['id']
        self.bid(tid, self.cb)
        self.bid(tid, self.cc)
        b1, b2 = Bid.objects.get(task_id=tid, helper=self.bob), Bid.objects.get(task_id=tid, helper=self.cat)
        self.assertEqual(self.cc.post(f'/api/marketplace/bids/{b1.pk}/withdraw/').status_code, 404)       # not yours, not visible
        self.assertEqual(self.cb.post(f'/api/marketplace/bids/{b1.pk}/withdraw/').status_code, 200)
        self.assertEqual(self.cb.post(f'/api/marketplace/bids/{b2.pk}/decline/').status_code, 404)
        self.assertEqual(self.ca.post(f'/api/marketplace/bids/{b2.pk}/decline/').status_code, 200)
        self.assertEqual(self.ca.get(f'/api/marketplace/tasks/{tid}/').data['bids'][0]['status'], 'declined')
        self.assertEqual(self.ca.get(f'/api/marketplace/tasks/{tid}/').data['bids_count'], 0)

    # ---- choosing a helper
    def test_accepting_an_offer_assigns_the_task_and_makes_an_order(self):
        tid, d = self.assigned('700')
        self.assertEqual((d['status'], d['helper']['username']), ('assigned', 'bob'))
        o = d['order']
        self.assertEqual((o['amount'], o['currency'], o['status'], o['task_id'], o['listing_id']), ('700.00', 'BDT', 'awaiting', tid, None))
        self.assertRegex(o['handover_code'], r'^\d{6}$')                                                  # the poster holds the code
        self.assertTrue(Notification.objects.filter(recipient=self.bob, verb='task_bid_accepted', task_id=tid).exists())
        order = Order.objects.get(task_id=tid)
        self.assertEqual((order.buyer, order.seller, order.listing), (self.amy, self.bob, None))

    def test_the_other_offers_wait_and_only_the_poster_can_choose(self):
        tid = self.post_task().data['id']
        self.bid(tid, self.cb)
        self.bid(tid, self.cc)
        b1, b2 = Bid.objects.get(task_id=tid, helper=self.bob), Bid.objects.get(task_id=tid, helper=self.cat)
        self.assertEqual(self.cb.post(f'/api/marketplace/bids/{b1.pk}/accept/').status_code, 403)         # a helper cannot pick themselves
        self.assertEqual(self.ca.post(f'/api/marketplace/bids/{b1.pk}/accept/').status_code, 200)
        self.assertEqual(Bid.objects.get(pk=b2.pk).status, 'closed')
        self.assertEqual(self.ca.post(f'/api/marketplace/bids/{b2.pk}/accept/').status_code, 400)         # one helper per task

    def test_the_order_is_seen_only_by_the_poster_and_the_helper(self):
        tid, _ = self.assigned()
        self.assertIsNotNone(self.cb.get(f'/api/marketplace/tasks/{tid}/').data['order'])
        self.assertIsNone(self.cc.get(f'/api/marketplace/tasks/{tid}/').data['order'])
        order = Order.objects.get(task_id=tid)
        self.assertEqual(self.cc.get(f'/api/fintech/direct/orders/{order.pk}/').status_code, 404)

    # ---- doing the job
    def test_the_handover_code_closes_the_job(self):
        tid, d = self.assigned()
        code, oid = d['order']['handover_code'], d['order']['id']
        self.assertIsNone(self.cb.get(f'/api/marketplace/tasks/{tid}/').data['order']['handover_code'])   # the helper must hear it from the poster
        r = self.cb.post(f'/api/fintech/direct/orders/{oid}/handover/', {'code': code}, format='json')
        self.assertEqual((r.status_code, r.data['evidence']), (200, 'HANDOVER_CODE'), r.content)
        self.assertEqual(Task.objects.get(pk=tid).status, 'done')
        self.assertTrue(Notification.objects.filter(recipient=self.bob, verb='task_done', task_id=tid).exists())
        self.assertEqual(self.cb.get('/api/users/bob/').data['seller']['verified_sales'], 1)             # a job counts on the helper's record

    def test_a_finished_job_lets_the_poster_review_the_helper(self):
        self.assertFalse(bought_from(self.amy, self.bob))
        tid, d = self.assigned()
        self.cb.post(f'/api/fintech/direct/orders/{d["order"]["id"]}/confirm/')
        self.assertTrue(bought_from(self.amy, self.bob))
        r = self.ca.put('/api/users/bob/reviews/mine/', {'rating': 5, 'comment': 'Quick and careful'}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(r.data['verified_purchase'])

    def test_the_task_is_not_closed_by_the_listing_expiry_job(self):
        from datetime import timedelta
        from django.utils import timezone
        from apps.fintech.direct import sales
        tid, d = self.assigned()
        Order.objects.filter(task_id=tid).update(created_at=timezone.now() - timedelta(days=30))
        self.assertEqual((sales.expire_unclaimed(), sales.remind_unclaimed()), (0, 0))
        self.assertEqual(Order.objects.get(task_id=tid).status, 'awaiting')

    # ---- it falls through
    def test_the_poster_can_cancel_the_order_and_choose_again(self):
        tid, d = self.assigned()
        self.assertEqual(self.ca.post(f'/api/fintech/direct/orders/{d["order"]["id"]}/cancel/').status_code, 200)
        t = self.ca.get(f'/api/marketplace/tasks/{tid}/').data
        self.assertEqual((t['status'], t['helper'], t['order']), ('open', None, None))
        self.assertEqual(Bid.objects.get(task_id=tid, helper=self.bob).status, 'declined')

    def test_other_offers_come_back_when_the_chosen_helper_steps_back(self):
        tid = self.post_task().data['id']
        self.bid(tid, self.cb, '700')
        self.bid(tid, self.cc, '900')
        self.ca.post(f'/api/marketplace/bids/{Bid.objects.get(task_id=tid, helper=self.bob).pk}/accept/')
        self.assertEqual(self.cb.post(f'/api/marketplace/tasks/{tid}/step-back/').status_code, 200)
        d = self.ca.get(f'/api/marketplace/tasks/{tid}/').data
        self.assertEqual(d['status'], 'open')
        self.assertEqual({b['helper']['username']: b['status'] for b in d['bids']}, {'bob': 'declined', 'cat': 'pending'})
        self.assertTrue(Notification.objects.filter(recipient=self.amy, verb='task_helper_left', task_id=tid).exists())
        self.assertEqual(self.cc.post(f'/api/marketplace/tasks/{tid}/step-back/').status_code, 400)       # only the chosen helper can

    def test_a_paid_job_cannot_be_cancelled_or_dropped(self):
        tid, d = self.assigned()
        self.cb.post(f'/api/fintech/direct/orders/{d["order"]["id"]}/confirm/')
        self.assertEqual(self.ca.post(f'/api/marketplace/tasks/{tid}/cancel/').status_code, 400)
        self.assertEqual(self.cb.post(f'/api/marketplace/tasks/{tid}/step-back/').status_code, 400)

    def test_cancelling_an_assigned_task_tells_the_helper_and_closes_the_order(self):
        tid, d = self.assigned()
        self.assertEqual(self.cc.post(f'/api/marketplace/tasks/{tid}/cancel/').status_code, 403)
        self.assertEqual(self.ca.post(f'/api/marketplace/tasks/{tid}/cancel/').status_code, 200)
        self.assertEqual((Task.objects.get(pk=tid).status, Order.objects.get(task_id=tid).status), ('cancelled', 'cancelled'))
        self.assertTrue(Notification.objects.filter(recipient=self.bob, verb='task_cancelled').exists())

    # ---- people nearby
    def test_availability_is_a_profile_setting_and_people_can_be_found_by_city(self):
        self.assertEqual(self.ca.patch('/api/users/me/', {'available_now': True, 'city': 'Dhaka'}, format='json').status_code, 200)
        self.assertTrue(self.ca.get('/api/users/me/').data['available_now'])
        names = lambda q: {u['username'] for u in self.cc.get(f'/api/users/?{q}').data['results']}
        self.assertEqual(names('city=Dhaka&available=1'), {'amy', 'bob'})
        self.assertEqual(names('city=Dhaka'), {'amy', 'bob', 'cat'})
        self.assertEqual(names('city=Sylhet&available=1'), {'dan'})
