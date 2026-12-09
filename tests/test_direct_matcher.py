from datetime import datetime, timedelta, timezone as tz
from decimal import Decimal

from django.test import SimpleTestCase

from apps.fintech.direct import matcher as m

D = Decimal
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=tz.utc)


def pay(trx="TRX1", amount="1000", phone="01711111111", dt=timedelta(hours=1)):
    return m.PaymentView(1, trx, D(amount), phone, T0 + dt)


def order(i, phone="01711111111", owed="1000", claim="", age=timedelta(0)):
    return m.OrderView(i, f"ORD-{i:04d}", phone, claim, D(owed), T0 + age)


class MatcherTests(SimpleTestCase):
    def test_phone_and_exact_amount_unique_is_auto(self):
        d = m.decide(pay(), [order(1), order(2, phone="01899999999", owed="500")])
        self.assertEqual((d.action, d.candidates[0].order_id), ("AUTO", 1))

    def test_amount_alone_is_never_auto(self):
        d = m.decide(pay(phone=""), [order(1, phone="01899999999")])
        self.assertEqual(d.action, "SUGGEST")
        self.assertIn("not enough independent evidence", d.reason)

    def test_two_identical_orders_need_a_human(self):
        d = m.decide(pay(), [order(1), order(2)])
        self.assertEqual(d.action, "SUGGEST")
        self.assertEqual([c.order_id for c in d.candidates], [1, 2])  # older first

    def test_overpayment_is_never_auto(self):
        d = m.decide(pay(amount="1500"), [order(1, claim="TRX1")])
        self.assertEqual(d.action, "SUGGEST")
        self.assertIn("AMOUNT_OVER", d.candidates[0].signals)

    def test_partial_payment_with_phone_and_claim_is_auto(self):
        d = m.decide(pay(amount="60"), [order(1, owed="1060", claim="TRX1")])
        self.assertEqual(d.action, "AUTO")
        self.assertIn("AMOUNT_PARTIAL", d.candidates[0].signals)

    def test_payment_before_order_existed_is_never_auto(self):
        d = m.decide(pay(dt=-timedelta(hours=2)), [order(1, claim="TRX1")])
        self.assertNotEqual(d.action, "AUTO")

    def test_payment_a_few_minutes_before_the_order_was_keyed_in_is_normal(self):
        d = m.decide(pay(dt=-timedelta(minutes=10)), [order(1, claim="TRX1")])
        self.assertEqual(d.action, "AUTO")
        self.assertIn("TIME_JUST_BEFORE", d.candidates[0].signals)

    def test_phone_typo_still_found_but_not_auto_alone(self):
        d = m.decide(pay(phone="01711111112"), [order(1)])
        self.assertIn("PHONE_NEAR", d.candidates[0].signals)
        self.assertEqual(d.action, "SUGGEST")

    def test_claim_with_typo_phone_is_auto(self):
        d = m.decide(pay(phone="01711111112"), [order(1, claim="TRX1")])
        self.assertEqual((d.action, d.candidates[0].order_id), ("AUTO", 1))

    def test_same_trxid_claimed_by_two_orders_is_never_auto(self):
        d = m.decide(pay(), [order(1, claim="TRX1"), order(2, phone="01822222222", claim="TRX1")])
        self.assertEqual(d.action, "SUGGEST")
        self.assertIn("several orders claim this TrxID", d.reason)
        self.assertNotIn("TRX_CLAIM", [s for c in d.candidates for s in c.signals])

    def test_claiming_someone_elses_real_trxid_does_not_win(self):
        """Customer B (other phone) claims customer A's genuine TrxID for the same amount."""
        a = order(1, phone="01711111111")
        b = order(2, phone="01822222222", claim="TRX1")
        d = m.decide(pay(phone="01711111111"), [a, b])
        self.assertNotEqual((d.action, d.candidates[0].order_id), ("AUTO", 2))
        self.assertEqual(d.candidates[0].order_id, 1)  # and the real payer is ranked first for the human
        b_signals = next(c for c in d.candidates if c.order_id == 2).signals
        self.assertIn("TRX_CLAIM_OTHER_PHONE", b_signals)

    def test_no_orders_or_no_match(self):
        self.assertEqual(m.decide(pay(), []).action, "NONE")
        self.assertEqual(m.decide(pay(amount="77", phone="01999999999"), [order(1, phone="01333333333", owed="5000")]).action, "NONE")

    def test_deterministic(self):
        orders = [order(i) for i in range(1, 6)]
        self.assertEqual([c.order_id for c in m.decide(pay(), orders).candidates],
                         [c.order_id for c in m.decide(pay(), list(reversed(orders))).candidates])
