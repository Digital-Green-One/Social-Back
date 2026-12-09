from unittest import mock

from django.test import SimpleTestCase

from apps.fintech.direct.evaluation import evaluate as ev


class EvaluationHarnessTests(SimpleTestCase):
    def test_holdout_is_frozen_and_verifies(self):
        self.assertEqual(len(ev.load("holdout")), 2000)  # raises FrozenDataChanged if data or generator changed

    def test_tampered_holdout_is_refused(self):
        with mock.patch.object(ev, "sha256", return_value="0" * 64):
            with self.assertRaises(ev.FrozenDataChanged):
                ev.load("holdout")

    def test_dev_scores_and_beats_naive_baselines(self):
        res = ev.run("dev")
        m, amt, amt_phone = res["matcher"], res["baseline: exact amount only"], res["baseline: amount + phone"]
        self.assertGreaterEqual(m["auto_precision_%"], 99.0)
        self.assertEqual(m["wrong_auto_breakdown"]["on_ambiguous_case"], 0)
        self.assertEqual(m["wrong_auto_breakdown"]["on_unrelated_payment"], 0)
        self.assertGreaterEqual(m["found_(auto_or_top3)_on_clear_%"], 98.0)
        self.assertGreater(m["auto_precision_%"], amt["auto_precision_%"])
        self.assertGreater(m["auto_precision_%"], amt_phone["auto_precision_%"])
        self.assertGreater(m["auto_coverage_on_clear_%"], 50.0)  # not "safe" by never doing anything
