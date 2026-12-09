"""The platform's own phone can forward its payment SMS too, so credit top-ups need nobody to paste. Same safety rule as a seller's phone."""
from django.test import override_settings

from apps.credits import ledger
from apps.credits.models import TopUp
from apps.fintech.models import PaymentRecord

from .base import Base
from .test_credits import ON
from .test_fintech_direct_api import sms

HOOK = '/api/fintech/direct/sms-hook/'
KEY = '/api/credits/admin/sms-key/'


@override_settings(**ON, API_PUBLIC_URL='https://api.example.test', FINTECH_SMS_SENDERS=['bKash', 'NAGAD'])
class PlatformHookTests(Base):
    def setUp(self):
        self.amy, self.staff = self.make_user('amy'), self.make_user('staff', is_staff=True)
        self.ca, self.cs = self.client_for(self.amy), self.client_for(self.staff)
        self.key = self.cs.post(KEY).data['key']

    def topup(self, trx='ABC1234XYZ', amount=500):
        t = self.ca.post('/api/credits/topups/', {'amount': amount}, format='json').data
        self.ca.post(f'/api/credits/topups/{t["id"]}/claim/', {'trx_id': trx, 'sender_phone': '01822222222'}, format='json')
        return t['id']

    def forward(self, text, sender='bKash', key=None):
        return self.client.post(HOOK, {'text': text, 'sender': sender}, format='json', HTTP_X_HUBBLY_KEY=key or self.key)

    def test_only_staff_manage_the_platform_key(self):
        self.assertEqual(self.ca.get(KEY).status_code, 403)
        self.assertEqual(self.ca.post(KEY).status_code, 403)
        self.assertEqual(self.client.get(KEY).status_code, 401)
        d = self.cs.get(KEY).data
        self.assertEqual((d['has_key'], d['hint'] == self.key[:8], 'key' in d), (True, True, False))

    def test_a_payment_to_the_platform_number_credits_the_top_up_by_itself(self):
        t = self.topup()
        r = self.forward(sms('500.00', '01822222222', 'ABC1234XYZ'))
        self.assertEqual((r.status_code, r.json()['auto_applied']), (200, 1), r.content)
        self.assertEqual((TopUp.objects.get(pk=t).status, ledger.balance(self.amy)), ('paid', 500))
        self.assertEqual(PaymentRecord.objects.get().source, 'FWD')

    def test_a_fake_message_from_an_ordinary_number_never_credits_anyone(self):
        t = self.topup()
        r = self.forward(sms('500.00', '01822222222', 'ABC1234XYZ'), sender='01711223344')
        self.assertEqual((r.json()['auto_applied'], r.json()['needs_review']), (0, 1))
        self.assertEqual((TopUp.objects.get(pk=t).status, ledger.balance(self.amy)), ('pending', 0))
        self.cs.post(f'/api/credits/admin/topups/{t}/confirm/')                     # staff may still decide by hand
        self.assertEqual(ledger.balance(self.amy), 500)

    def test_codes_and_promotions_are_ignored_and_a_retry_counts_once(self):
        self.topup()
        self.assertEqual(self.forward('Your code is 123456').json()['recorded'], 0)
        text = sms('500.00', '01822222222', 'ABC1234XYZ')
        self.forward(text)
        self.assertEqual(self.forward(text).json()['duplicates'], 1)
        self.assertEqual(ledger.balance(self.amy), 500)

    def test_a_sellers_key_never_touches_the_platforms_records_and_the_reverse(self):
        self.ca.put('/api/fintech/direct/seller/', {'bkash_number': '01811111111'}, format='json')
        seller_key = self.ca.post('/api/fintech/direct/seller/sms-key/').data['key']
        self.client.post(HOOK, {'text': sms('700.00', '01999999990', 'ZZ11YY22XX'), 'sender': 'bKash'}, format='json', HTTP_X_HUBBLY_KEY=seller_key)
        self.forward(sms('600.00', '01999999991', 'QQ11WW22EE'))
        self.assertEqual({r.trx_id: r.seller_id for r in PaymentRecord.objects.all()},
                         {'ZZ11YY22XX': self.amy.pk, 'QQ11WW22EE': PaymentRecord.objects.get(trx_id='QQ11WW22EE').seller_id})
        from apps.credits import services
        self.assertEqual(PaymentRecord.objects.get(trx_id='QQ11WW22EE').seller_id, services.platform().pk)

    def test_revoking_stops_it_and_credits_must_be_on(self):
        self.cs.delete(KEY)
        self.assertEqual(self.forward('hi').status_code, 401)
        key = self.cs.post(KEY).data['key']
        with override_settings(CREDITS_ENABLED=False):
            self.assertEqual(self.forward('hi', key=key).status_code, 400)
