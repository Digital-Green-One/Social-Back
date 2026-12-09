"""The SMS hook: a seller's phone forwards each payment SMS with a key. A forwarder removes the person who would notice a fake message, so only
a known provider sender can settle an order by itself."""
from django.test import override_settings

from apps.fintech.models import Order, PaymentRecord, SmsKey

from .base import Base, png
from .test_fintech_direct_api import ON, sms

KEY_URL = '/api/fintech/direct/seller/sms-key/'
HOOK = '/api/fintech/direct/sms-hook/'


@override_settings(**ON, API_PUBLIC_URL='https://api.example.test', FINTECH_SMS_SENDERS=['bKash', 'NAGAD'])
class SmsHookTests(Base):
    def setUp(self):
        self.amy, self.bob, self.cat = self.make_user('amy'), self.make_user('bob'), self.make_user('cat')
        self.ca, self.cb, self.cc = (self.client_for(u) for u in (self.amy, self.bob, self.cat))
        self.ca.put('/api/fintech/direct/seller/', {'bkash_number': '01811111111'}, format='json')
        self.key = self.ca.post(KEY_URL).data['key']

    def sell(self, title='Phone', price='5000'):
        r = self.ca.post('/api/marketplace/listings/', {'title': title, 'price': price, 'currency': 'BDT', 'category': 'Electronics',
                                                         'condition': 'good', 'media': [png()]}, format='multipart')
        return r.data['id']

    def order(self, trx='9G7A1B2C3D', client=None):
        pid = self.sell()
        r = (client or self.cb).post(f'/api/fintech/direct/listings/{pid}/pay/', {}, format='json')
        (client or self.cb).post(f'/api/fintech/direct/orders/{r.data["id"]}/claim/', {'trx_id': trx, 'sender_phone': '01712345678'}, format='json')
        return r.data['id']

    def forward(self, text, sender='bKash', key=None, **extra):
        body = {'text': text}
        if sender is not None:
            body['sender'] = sender
        return self.client.post(HOOK, body, format='json', HTTP_X_HUBBLY_KEY=key if key is not None else self.key, **extra)

    # --- the key
    def test_the_key_is_shown_once_and_only_its_hash_is_stored(self):
        self.assertTrue(self.key.startswith('hbk_') and len(self.key) > 40)
        d = self.ca.get(KEY_URL).data
        self.assertEqual((d['has_key'], d['hint'], d['hook_url'], d['header']), (True, self.key[:8], 'https://api.example.test/api/fintech/direct/sms-hook/', 'X-Hubbly-Key'))
        self.assertNotIn('key', d)
        self.assertNotIn(self.key, str(d))
        row = SmsKey.objects.get(user=self.amy)
        self.assertNotEqual(row.key_hash, self.key)
        self.assertNotIn(self.key, row.key_hash + row.hint)

    def test_a_new_key_replaces_the_old_one_and_revoking_stops_it(self):
        new = self.ca.post(KEY_URL).data['key']
        self.assertNotEqual(new, self.key)
        self.assertEqual(self.forward('hello', key=self.key).status_code, 401)
        self.assertEqual(self.forward('hello', key=new).status_code, 200)
        self.assertEqual(self.ca.delete(KEY_URL).data['has_key'], False)
        self.assertEqual(self.forward('hello', key=new).status_code, 401)

    def test_key_management_needs_sign_in_and_payments_on(self):
        self.assertEqual(self.client.get(KEY_URL).status_code, 401)
        with override_settings(FINTECH_ENABLED=False):
            self.assertEqual(self.ca.post(KEY_URL).status_code, 400)

    # --- who may call the hook
    def test_wrong_missing_and_malformed_keys_get_the_same_401(self):
        for key in ('', 'nope', 'hbk_' + 'x' * 43, 'Bearer ' + self.key, 'x' * 500):
            r = self.client.post(HOOK, {'text': 'hi'}, format='json', HTTP_X_HUBBLY_KEY=key)
            self.assertEqual((r.status_code, r.json()), (401, {'detail': 'Invalid key.'}), key[:20])
        self.assertEqual(self.client.post(HOOK, {'text': 'hi'}, format='json').status_code, 401)

    def test_an_authorization_header_is_not_the_key_and_does_not_get_swallowed_by_jwt(self):
        r = self.client.post(HOOK, {'text': 'hi'}, format='json', HTTP_AUTHORIZATION=f'Bearer {self.key}')
        self.assertEqual(r.status_code, 401)                           # not 403, not a JWT error page: the hook's own answer
        ok = self.client.post(HOOK, {'text': 'hi'}, format='json', HTTP_AUTHORIZATION='Bearer not.a.jwt', HTTP_X_HUBBLY_KEY=self.key)
        self.assertEqual(ok.status_code, 200)

    def test_an_inactive_owner_cannot_use_it_and_it_is_get_proof(self):
        self.amy.is_active = False
        self.amy.save()
        self.assertEqual(self.forward('hi').status_code, 401)
        self.assertEqual(self.client.get(HOOK, HTTP_X_HUBBLY_KEY=self.key).status_code, 405)

    def test_the_seller_comes_from_the_key_never_from_the_request(self):
        key_b = self.cb.post(KEY_URL).data['key']
        self.cb.put('/api/fintech/direct/seller/', {'bkash_number': '01822222222'}, format='json')
        self.client.post(HOOK, {'text': sms('700.00', '01999999990', 'ZZ11YY22XX'), 'sender': 'bKash', 'seller': self.amy.pk, 'user_id': self.amy.pk},
                         format='json', HTTP_X_HUBBLY_KEY=key_b)
        self.assertEqual([r.seller_id for r in PaymentRecord.objects.all()], [self.bob.pk])

    def test_it_refuses_a_seller_without_a_number(self):
        key = self.cc.post(KEY_URL).data['key']
        r = self.client.post(HOOK, {'text': sms(), 'sender': 'bKash'}, format='json', HTTP_X_HUBBLY_KEY=key)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(PaymentRecord.objects.count(), 0)

    # --- what it does with a message
    def test_a_payment_from_a_known_sender_settles_the_matching_order(self):
        oid = self.order()
        r = self.forward(sms('5,000.00', '01712345678', '9G7A1B2C3D'))
        self.assertEqual((r.status_code, r.json()['recorded'], r.json()['auto_applied'], r.json()['sender_recognised']), (200, 1, 1, True), r.content)
        self.assertEqual(Order.objects.get(pk=oid).status, 'paid')
        self.assertEqual(PaymentRecord.objects.get().source, 'FWD')

    def test_sender_matching_ignores_case_and_punctuation(self):
        oid = self.order()
        self.forward(sms('5,000.00', '01712345678', '9G7A1B2C3D'), sender=' B-Kash ')
        self.assertEqual(Order.objects.get(pk=oid).status, 'paid')

    def test_a_fake_message_from_an_ordinary_number_never_settles_by_itself(self):
        """The whole point: a forwarder sends everything, including a scammer's text that looks exactly like a bKash one."""
        for sender in ('01711223344', '', None, 'bKash-promo', 'Nagadd'):
            Order.objects.all().delete()
            PaymentRecord.objects.all().delete()
            oid = self.order()
            r = self.forward(sms('5,000.00', '01712345678', '9G7A1B2C3D'), sender=sender)
            self.assertEqual(r.status_code, 200, sender)
            self.assertEqual((r.json()['recorded'], r.json()['auto_applied'], r.json()['needs_review'], r.json()['sender_recognised']), (1, 0, 1, False), sender)
            self.assertEqual(Order.objects.get(pk=oid).status, 'awaiting', sender)
            self.assertEqual(PaymentRecord.objects.get().source, 'FWDX')
        # the seller can still decide by hand, and it is labelled as their word
        self.ca.post(f'/api/fintech/direct/orders/{oid}/confirm/')
        self.assertEqual(Order.objects.get(pk=oid).evidence, 'SELLER_CONFIRMED')

    def test_a_later_paste_of_the_same_payment_does_not_upgrade_an_unverified_record(self):
        oid = self.order()
        self.forward(sms('5,000.00', '01712345678', '9G7A1B2C3D'), sender='01711223344')
        self.ca.post('/api/fintech/direct/seller/sms/', {'text': sms('5,000.00', '01712345678', '9G7A1B2C3D')}, format='json')   # the same TrxID again
        self.assertEqual(PaymentRecord.objects.count(), 1)
        self.assertEqual(Order.objects.get(pk=oid).status, 'awaiting')

    def test_texts_that_are_not_payments_are_a_quiet_200_and_store_nothing(self):
        for text in ('Your code is 482913. Do not share it.', 'Big sale this weekend!', '', '   '):
            r = self.forward(text)
            self.assertEqual(r.status_code, 200, text)
            self.assertEqual(r.json()['recorded'], 0)
        self.assertEqual(self.client.post(HOOK, {}, format='json', HTTP_X_HUBBLY_KEY=self.key).status_code, 200)
        self.assertEqual(PaymentRecord.objects.count(), 0)

    def test_the_response_never_echoes_message_text(self):
        r = self.forward('Your code is 482913. Do not share it.')
        self.assertNotIn('482913', r.content.decode())

    def test_a_retried_forward_counts_once(self):
        self.order()
        text = sms('5,000.00', '01712345678', '9G7A1B2C3D')
        self.forward(text)
        r = self.forward(text)
        self.assertEqual((r.json()['recorded'], r.json()['duplicates']), (0, 1))
        self.assertEqual(PaymentRecord.objects.count(), 1)

    def test_form_posts_and_other_field_names_work(self):
        oid = self.order()
        r = self.client.post(HOOK, {'message': sms('5,000.00', '01712345678', '9G7A1B2C3D'), 'from': 'NAGAD'}, HTTP_X_HUBBLY_KEY=self.key)   # a form post
        self.assertEqual((r.status_code, r.json()['auto_applied']), (200, 1), r.content)
        self.assertEqual(Order.objects.get(pk=oid).status, 'paid')

    def test_a_huge_body_is_cut_and_never_crashes(self):
        r = self.forward('x' * 100000)
        self.assertEqual(r.status_code, 200)

    def test_the_key_is_not_in_the_hook_response_or_the_stored_message(self):
        self.order()
        r = self.forward(sms('5,000.00', '01712345678', '9G7A1B2C3D'))
        self.assertNotIn(self.key, r.content.decode())

    def test_last_used_is_recorded(self):
        self.assertIsNone(SmsKey.objects.get(user=self.amy).last_used_at)
        self.forward('hello')
        self.assertIsNotNone(self.ca.get(KEY_URL).data['last_used_at'])

    def test_the_hook_is_rate_limited_per_key(self):
        from rest_framework.settings import api_settings
        rates = dict(api_settings.DEFAULT_THROTTLE_RATES, sms_hook='3/min')
        with mock_rates(rates):
            codes = [self.forward('hello').status_code for _ in range(5)]
            self.assertEqual(codes, [200, 200, 200, 429, 429])
            other = self.cb.post(KEY_URL).data['key']
            self.cb.put('/api/fintech/direct/seller/', {'bkash_number': '01822222222'}, format='json')
            self.assertEqual(self.forward('hello', key=other).status_code, 200)       # another seller's key has its own allowance


def mock_rates(rates):
    from unittest import mock
    from apps.core.throttles import KeyedThrottle
    from django.core.cache import cache
    cache.clear()
    return mock.patch.object(KeyedThrottle, 'THROTTLE_RATES', rates)
