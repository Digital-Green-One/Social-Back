import json
from datetime import datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.fintech.direct.evaluation import evaluate as ev

LOG = Path(ev.DATA) / "holdout_runs.log"


class Command(BaseCommand):
    help = "Score the matcher. Tune on --set dev. --set holdout is the frozen test set: every run is logged."

    def add_arguments(self, p):
        p.add_argument("--set", choices=["dev", "holdout"], default="dev")
        p.add_argument("--scenarios", action="store_true", help="show per-scenario breakdown")
        p.add_argument("--json", action="store_true")

    def handle(self, *a, **o):
        try:
            res = ev.run(o["set"])
        except ev.FrozenDataChanged as e:
            raise CommandError(f"REFUSING to score the hold-out set: {e}")
        if o["set"] == "holdout":
            with open(LOG, "a") as f:
                m = res["matcher"]
                f.write(f"{datetime.now().isoformat(timespec='seconds')} config={ev.config_hash()} "
                        f"auto_precision={m['auto_precision_%']} auto_coverage={m['auto_coverage_on_clear_%']} found={m['found_(auto_or_top3)_on_clear_%']}\n")
        if o["json"]:
            self.stdout.write(json.dumps(res, indent=2))
            return
        self.stdout.write(f"== {o['set']} set  (matcher config {ev.config_hash()}) ==")
        for label, r in res.items():
            self.stdout.write(f"\n{label}")
            for k in ("cases", "auto_applied", "auto_precision_%", "auto_coverage_on_clear_%", "found_(auto_or_top3)_on_clear_%",
                      "wrong_auto_total", "wrong_auto_breakdown", "false_auto_rate_on_unrelated_%", "unsafe_auto_rate_on_ambiguous_%"):
                self.stdout.write(f"  {k:36} {r[k]}")
            if o["scenarios"] and label == "matcher":
                self.stdout.write("  per scenario (n | auto | auto-correct | auto precision % | found % of clear cases; None = n/a):")
                for k, v in r["per_scenario"].items():
                    self.stdout.write(f"    {k:32} {v['n']:4} {v['auto']:4} {v['auto_correct']:4}   {str(v['auto_precision_%']):>6}   {str(v['found_%']):>6}")
