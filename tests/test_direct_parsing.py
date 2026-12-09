from decimal import Decimal

from django.test import SimpleTestCase

from apps.fintech.direct.parsing import PARSER_VERSION, normalize, parse_message, split_messages

D = Decimal
BK = "You have received Tk 1,250.50 from 01712345678. Fee Tk 0.00. Balance Tk 9,000.00. TrxID 9g7a1b2c3d at 05/12/2026 14:32"


class ParserTests(SimpleTestCase):
    def test_bkash_template(self):
        o = parse_message(BK)
        self.assertEqual(o.kind, "RECEIVED")
        p = o.payment
        self.assertEqual((p.provider, p.trx_id, p.amount, p.sender_phone), ("BKASH", "9G7A1B2C3D", D("1250.50"), "01712345678"))
        self.assertEqual((p.received_at.day, p.received_at.month, p.received_at.hour, p.received_at.minute), (5, 12, 14, 32))
        self.assertEqual(p.parser, "bkash.received.v1")

    def test_nagad_and_rocket_templates(self):
        n = parse_message("Money Received. Amount: Tk 500.00 Sender: 01811111111 Fee: Tk 0 TxnID: AB12CD34EF 05/12/2026 10:05")
        self.assertEqual((n.kind, n.payment.provider, n.payment.amount), ("RECEIVED", "NAGAD", D("500.00")))
        r = parse_message("Tk 300.00 received from 01911111111. Txn ID: RK99887766 Balance Tk 10 05-12-2026 11:00")
        self.assertEqual((r.kind, r.payment.provider, r.payment.trx_id), ("RECEIVED", "ROCKET", "RK99887766"))

    def test_bangla_digits_and_plus88_phone(self):
        o = parse_message("You have received Tk ১,২৫০.০০ from +8801712345678. TrxID ABC12345XY at ০৫/১২/২০২৬ ১৪:৩২")
        self.assertEqual(o.kind, "RECEIVED")
        self.assertEqual((o.payment.amount, o.payment.sender_phone), (D("1250.00"), "01712345678"))
        self.assertEqual(o.payment.received_at.hour, 14)

    def test_generic_fallback_reads_free_text(self):
        o = parse_message("Payment received Tk 750 via Nagad. TxnID: zz55aa77bb from 01611111111")
        self.assertEqual((o.kind, o.payment.provider, o.payment.amount, o.payment.trx_id, o.payment.parser),
                         ("RECEIVED", "NAGAD", D("750"), "ZZ55AA77BB", "generic.v1"))
        self.assertIsNone(o.payment.received_at)  # no time in the text: the importer will flag it as inferred

    def test_money_sent_is_ignored_not_an_error(self):
        for t in ["You have sent Tk 500.00 to 01711111111. TrxID AAAA1111BB",
                  "Cash Out Tk 2,000.00 successful. TrxID CC22DD33EE",
                  "Bill pay Tk 800 done. Txn ID EE11FF22GG"]:
            self.assertEqual(parse_message(t).kind, "IGNORED", t)

    def test_unreadable_goes_to_review_queue(self):
        self.assertEqual(parse_message("hello are you there").kind, "UNPARSED")
        o = parse_message("You have received money from 01711111111")
        self.assertEqual((o.kind, o.reason), ("UNPARSED", "could not find an amount"))
        o = parse_message("You have received Tk 500 from 01711111111")
        self.assertEqual((o.kind, o.reason), ("UNPARSED", "could not find a transaction ID"))

    def test_absurd_amounts_are_not_trusted(self):
        self.assertEqual(parse_message("You have received Tk 0 from 01711111111. TrxID AB12CD34").kind, "UNPARSED")
        self.assertEqual(parse_message("You have received Tk 99,999,999,999 from 01711111111. TrxID AB12CD34").kind, "UNPARSED")

    def test_normalize(self):
        self.assertEqual(normalize("৳১২৩​  x"), "৳123 x")

    def test_split_messages(self):
        a, b = BK, BK.replace("9g7a1b2c3d", "ZZ99YY88XX")
        self.assertEqual(len(split_messages(f"{a}\n\n{b}")), 2)
        self.assertEqual(len(split_messages(f"{a}\n{b}")), 2)       # one per line
        self.assertEqual(len(split_messages(a)), 1)
        self.assertEqual(split_messages("   "), [])

    def test_version_constant_present(self):
        self.assertTrue(PARSER_VERSION)


class TimeZoneTests(SimpleTestCase):
    """Hubbly runs in UTC; a mobile-money message's own time is Bangladesh time (UTC+6). It is read as that, whatever the server's zone."""

    def test_a_message_time_is_bangladesh_time_not_the_servers(self):
        from datetime import timedelta, timezone as tz
        p = parse_message(BK).payment                         # "... at 05/12/2026 14:32"
        self.assertEqual(p.received_at.utcoffset(), timedelta(hours=6))
        self.assertEqual(p.received_at.astimezone(tz.utc).strftime("%Y-%m-%d %H:%M"), "2026-12-05 08:32")

    def test_it_does_not_change_when_the_server_zone_does(self):
        from django.test import override_settings
        with override_settings(TIME_ZONE="America/New_York"):
            self.assertEqual(parse_message(BK).payment.received_at.utcoffset().total_seconds(), 6 * 3600)
