"""The seller's money page: what is waiting for them, what they were paid, what matched nothing. Everyone sees only their own."""
from django.test import override_settings

from apps.fintech.models import Order

from .base import Base, png
from .test_fintech_direct_api import ON, sms

URL = '/api/fintech/direct/seller/summary/'


@override_settings(**ON)
class SellerSummaryTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))
        self.ca.put('/api/fintech/direct/seller/', {'bkash_number': '01811111111'}, format='json')

    def sell(self, title='Phone', price='5000'):
        r = self.ca.post('/api/marketplace/listings/', {'title': title, 'price': price, 'currency': 'BDT', 'category': 'Electronics',
                                                         'condition': 'good', 'media': [png()]}, format='multipart')
        self.assertEqual(r.status_code, 201, r.content)
        return r.data['id']

    def buy(self, pid, client, claim=None):
        r = client.post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        if claim:
            c = client.post(f'/api/fintech/direct/orders/{r.data["id"]}/claim/', {'trx_id': claim, 'sender_phone': '01712345678'}, format='json')
            self.assertEqual(c.status_code, 200, c.content)
        return r.data

    def test_login_is_required(self):
        self.assertEqual(self.client.get(URL).status_code, 401)

    def test_a_new_seller_sees_empty_totals_and_is_told_to_add_a_number(self):
        d = self.cb.get(URL).data
        self.assertEqual((d['has_number'], d['totals'], d['waiting'], d['sales'], d['unmatched']['count']), (False, [], [], [], 0))
        self.assertEqual(self.ca.get(URL).data['has_number'], True)

    def test_the_setup_steps_tick_off_as_the_seller_does_them(self):
        fresh = self.client_for(self.make_user('dan'))
        self.assertEqual(fresh.get(URL).data['setup'], {'number': False, 'listing': False, 'phone': False})
        fresh.put('/api/fintech/direct/seller/', {'bkash_number': '01822222222'}, format='json')
        self.assertEqual(fresh.get(URL).data['setup'], {'number': True, 'listing': False, 'phone': False})
        fresh.post('/api/marketplace/listings/', {'title': 'Lamp', 'price': '100', 'currency': 'BDT', 'category': 'Electronics',
                                                  'condition': 'good', 'media': [png()]}, format='multipart')
        fresh.post('/api/fintech/direct/seller/sms-key/')
        self.assertEqual(fresh.get(URL).data['setup'], {'number': True, 'listing': True, 'phone': True})
        self.assertEqual(self.cb.get(URL).data['setup'], {'number': False, 'listing': False, 'phone': False})      # someone else's steps are not yours

    def test_a_bad_number_is_refused_with_a_readable_message(self):
        r = self.cb.put('/api/fintech/direct/seller/', {'bkash_number': '12345'}, format='json')
        self.assertEqual(r.status_code, 400)
        self.assertFalse(self.cb.get(URL).data['has_number'])

    def test_what_is_waiting_comes_first_when_the_buyer_has_claimed(self):
        p1, p2 = self.sell('Phone'), self.sell('Bike', '3000')
        self.buy(p1, self.cb)                                    # said nothing yet
        self.buy(p2, self.cc, claim='ABC1234XYZ')                # says they paid
        d = self.ca.get(URL).data
        self.assertEqual([o['title'] for o in d['waiting']], ['Bike', 'Phone'])
        self.assertEqual((d['waiting'][0]['trx_id'], d['waiting'][0]['claim_state']), ('ABC1234XYZ', 'NOT_RECEIVED'))
        self.assertEqual(d['waiting'][1]['trx_id'], '')
        self.assertEqual(d['sales'], [])

    def test_a_paid_sale_moves_from_waiting_to_sales_and_into_the_totals(self):
        pid = self.sell()
        self.buy(pid, self.cb, claim='9G7A1B2C3D')
        r = self.ca.post('/api/fintech/direct/seller/sms/', {'text': sms('5,000.00', '01712345678', '9G7A1B2C3D')}, format='json')
        self.assertEqual(r.status_code, 200, r.content)
        d = self.ca.get(URL).data
        self.assertEqual(d['waiting'], [])
        self.assertEqual([(o['title'], o['evidence']) for o in d['sales']], [('Phone', 'PAYMENT_RECORD')])
        self.assertEqual(d['totals'], [{'currency': 'BDT', 'total': '5000.00', 'count': 1, 'last_30_days': '5000.00'}])
        self.assertEqual(d['unmatched']['count'], 0)

    def test_money_that_matched_nothing_is_listed(self):
        self.sell()
        self.ca.post('/api/fintech/direct/seller/sms/', {'text': sms('700.00', '01999999990', 'ZZ11YY22XX')}, format='json')
        u = self.ca.get(URL).data['unmatched']
        self.assertEqual((u['count'], u['recent'][0]['trx_id'], u['recent'][0]['amount']), (1, 'ZZ11YY22XX', '700.00'))

    def test_nobody_sees_another_sellers_numbers(self):
        pid = self.sell()
        self.buy(pid, self.cb, claim='ABC1234XYZ')
        self.ca.post('/api/fintech/direct/seller/sms/', {'text': sms('1.00', '01999999990', 'ZZ11YY22XX')}, format='json')
        for c in (self.cb, self.cc):                             # the buyer and a stranger have no sales of their own
            d = c.get(URL).data
            self.assertEqual((d['waiting'], d['sales'], d['totals'], d['unmatched']['count']), ([], [], [], 0))

    def test_by_hand_confirmation_is_labelled_and_a_practice_order_never_counts(self):
        pid = self.sell()
        o = self.buy(pid, self.cb)
        self.ca.post(f'/api/fintech/direct/orders/{o["id"]}/confirm/')
        d = self.ca.get(URL).data
        self.assertEqual([x['evidence'] for x in d['sales']], ['SELLER_CONFIRMED'])
        Order.objects.create(title='Play', buyer=self.amy, seller=self.amy, amount=999, funding='wallet', practice=True, status='released',
                             request_key='x:1')
        self.assertEqual(self.ca.get(URL).data['totals'][0]['total'], '5000.00')

    def test_the_list_is_capped(self):
        for i in range(25):
            self.buy(self.sell(f'Item {i}', '100'), self.cb)
            self.cb.post(f'/api/fintech/direct/orders/{Order.objects.latest("id").pk}/cancel/')     # frees the buyer for the next one
        pid = self.sell('Last')
        self.buy(pid, self.cc)
        self.assertLessEqual(len(self.ca.get(URL).data['waiting']), 20)


@override_settings(**ON)
class SalesCsvTests(Base):
    URL = '/api/fintech/direct/seller/sales.csv'

    def setUp(self):
        self.amy, self.bob = self.make_user('amy'), self.make_user('bob')
        self.ca, self.cb = self.client_for(self.amy), self.client_for(self.bob)
        self.ca.put('/api/fintech/direct/seller/', {'bkash_number': '01811111111'}, format='json')

    def sale(self, title, trx):
        pid = self.ca.post('/api/marketplace/listings/', {'title': title, 'price': '100', 'currency': 'BDT', 'category': 'Electronics',
                                                           'condition': 'good', 'media': [png()]}, format='multipart').data['id']
        oid = self.cb.post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json').data['id']
        self.cb.post(f'/api/fintech/direct/orders/{oid}/claim/', {'trx_id': trx, 'sender_phone': '01712345678'}, format='json')
        self.ca.post('/api/fintech/direct/seller/sms/', {'text': sms('100.00', '01712345678', trx)}, format='json')
        return oid

    def test_only_my_paid_sales_as_a_csv_with_formulas_neutralised(self):
        import csv, io
        self.sale('=HYPERLINK("http://x")', 'AA11BB22CC')
        r = self.ca.get(self.URL)
        self.assertEqual((r.status_code, r['Content-Type'].split(';')[0]), (200, 'text/csv'))
        rows = list(csv.reader(io.StringIO(r.content.decode())))
        self.assertEqual(rows[0][:3], ['order', 'paid_at', 'listing'])
        self.assertEqual((len(rows), rows[1][2], rows[1][4], rows[1][6], rows[1][7]), (2, "'=HYPERLINK(\"http://x\")", '100.00', 'paid', 'PAYMENT_RECORD'))
        self.assertEqual(len(list(csv.reader(io.StringIO(self.cb.get(self.URL).content.decode())))), 1)     # a buyer has no sales: header only
        self.assertEqual(self.client.get(self.URL).status_code, 401)
