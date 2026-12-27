"""The Verified seller mark: who can give it, where it shows, that the proof photo stays private and goes away, and that it cannot be carried to a new name."""
from django.core.files.storage import default_storage

from apps.accounts.models import SellerCheck
from apps.moderation.models import ModerationLog

from .base import Base, png

ME, STAFF = '/api/users/me/seller-check/', '/api/admin/seller-checks/'


class SellerCheckTests(Base):
    def setUp(self):
        self.amy, self.bob, self.mod = self.make_user('amy'), self.make_user('bob'), self.make_user('mod', is_staff=True)
        self.ca, self.cb, self.cm = (self.client_for(u) for u in (self.amy, self.bob, self.mod))

    def send(self, client=None, **kw):
        return (client or self.ca).post(ME, {'shop_name': 'Amy Crafts', 'photo': png(), **kw}, format='multipart')

    def decide(self, approve, reason='', client=None):
        return (client or self.cm).post(f'{STAFF}{SellerCheck.objects.get(user=self.amy).pk}/', {'approve': approve, 'reason': reason}, format='json')

    def marked(self):
        return self.cb.get('/api/users/amy/').data['verified_seller']

    def test_asked_checked_and_shown(self):
        self.assertEqual(self.ca.get(ME).data['status'], 'none')
        r = self.send()
        self.assertEqual((r.status_code, r.data), (200, {'status': 'pending', 'shop_name': 'Amy Crafts', 'reason': ''}))
        self.assertFalse(self.marked())
        photo = SellerCheck.objects.get().photo.name
        self.assertEqual(self.cm.get(STAFF).data['results'][0]['photo'], default_storage.url(photo))
        self.assertEqual(self.decide(True).status_code, 200)
        self.assertTrue(self.marked())
        self.assertFalse(default_storage.exists(photo), 'the proof is deleted once decided')
        self.assertEqual(self.ca.get('/api/notifications/').data['results'][0]['verb'], 'seller_verified')
        self.assertEqual(ModerationLog.objects.first().action, 'seller_verified')
        pid = self.ca.post('/api/marketplace/listings/', {'title': 'Pot', 'price': '1', 'category': 'Other', 'media': [png()]}, format='multipart').data['id']
        self.assertTrue(self.cb.get(f'/api/marketplace/listings/{pid}/').data['author']['verified_seller'])
        self.assertTrue(self.client_class().get(f'/api/public/listings/{pid}/').data['seller']['verified_seller'])

    def test_a_no_needs_a_reason_and_can_be_tried_again(self):
        self.send()
        self.assertEqual(self.decide(False).status_code, 400)
        self.assertEqual(self.decide(False, 'The photo is dark.').status_code, 200)
        self.assertEqual((self.ca.get(ME).data['status'], self.ca.get(ME).data['reason']), ('declined', 'The photo is dark.'))
        self.assertEqual(self.decide(True).status_code, 400, 'already decided')
        self.assertEqual(self.send().data['status'], 'pending')

    def test_staff_can_take_it_back(self):
        self.send()
        self.decide(True)
        self.assertEqual(self.send().status_code, 400, 'nothing to ask for')
        self.assertEqual(self.decide(False, 'Shop closed').status_code, 200)
        self.assertFalse(self.marked())

    def test_only_other_staff_decide(self):
        self.send()
        self.assertEqual((self.cb.get(STAFF).status_code, self.decide(True, client=self.cb).status_code), (403, 403))
        self.amy.is_staff = True
        self.amy.save()
        self.assertEqual(self.decide(True, client=self.ca).status_code, 403)

    def test_a_new_name_loses_the_mark(self):
        self.send()
        self.decide(True)
        self.amy.refresh_from_db()                 # the test client keeps one user object; a real request loads it each time
        self.ca.patch('/api/users/me/', {'first_name': 'Amy', 'bio': 'hi'}, format='json')
        self.assertTrue(self.marked(), 'same name')
        self.ca.patch('/api/users/me/', {'first_name': 'Aarong'}, format='json')
        self.assertFalse(self.marked())
        self.assertEqual(self.ca.get(ME).data['status'], 'declined')

    def test_sending_again_or_leaving_removes_the_old_photo(self):
        self.send()
        first = SellerCheck.objects.get().photo.name
        self.send()
        second = SellerCheck.objects.get().photo.name
        self.assertEqual((default_storage.exists(first), default_storage.exists(second)), (False, True))
        self.ca.delete('/api/users/me/', {'password': 'pass-12345-xyz'}, format='json')
        self.assertFalse(default_storage.exists(second))
