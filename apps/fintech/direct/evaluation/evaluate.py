"""Score the matcher (and two naive baselines) on labelled cases. Pure Python, no database."""
import hashlib
import json
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from apps.fintech.direct import matcher as m

DATA = Path(__file__).parent / "data"
D = Decimal


class FrozenDataChanged(Exception):
    pass


def sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def config_hash() -> str:
    cfg = json.dumps({"w": m.WEIGHTS, "auto_min": m.AUTO_MIN_SCORE, "margin": m.AUTO_MARGIN, "suggest_min": m.SUGGEST_MIN_SCORE,
                      "min_strong": m.MIN_STRONG_FOR_AUTO, "jb": str(m.JUST_BEFORE_WINDOW)}, sort_keys=True)
    return hashlib.sha256(cfg.encode()).hexdigest()[:12]


def load(name: str) -> list[dict]:
    frozen = json.loads((DATA / "FROZEN.json").read_text())
    if name == "holdout":
        if sha256(DATA / "holdout.json") != frozen["holdout"]["sha256"]:
            raise FrozenDataChanged("holdout.json no longer matches FROZEN.json")
        if sha256(Path(__file__).parent / "generator.py") != frozen["generator_sha256"]:
            raise FrozenDataChanged("generator.py changed after the hold-out set was frozen")
    return json.loads((DATA / f"{name}.json").read_text())


def _views(case):
    p = case["payment"]
    pv = m.PaymentView(0, p["trx_id"], D(p["amount"]), p["sender_phone"], datetime.fromisoformat(p["received_at"]))
    ovs = [m.OrderView(o["id"], o["number"], o["customer_phone"], o["claimed_trx_id"], D(o["outstanding"]),
                       datetime.fromisoformat(o["created_at"])) for o in case["orders"]]
    return pv, ovs


# ---- engines under test: each returns ("AUTO", order_id) | ("SUGGEST", [ids]) | ("NONE", None)
def engine_matcher(case):
    pv, ovs = _views(case)
    d = m.decide(pv, ovs)
    if d.action == "AUTO":
        return "AUTO", d.candidates[0].order_id, [c.order_id for c in d.candidates]
    return d.action, None, [c.order_id for c in d.candidates]


def baseline_amount_only(case):
    pv, ovs = _views(case)
    hit = [o for o in ovs if o.outstanding == pv.amount]
    return ("AUTO", hit[0].id, [o.id for o in hit]) if len(hit) == 1 else ("NONE", None, [])


def baseline_amount_and_phone(case):
    pv, ovs = _views(case)
    hit = [o for o in ovs if o.outstanding == pv.amount and o.customer_phone == pv.sender_phone]
    return ("AUTO", hit[0].id, [o.id for o in hit]) if len(hit) == 1 else ("NONE", None, [])


ENGINES = {"matcher": engine_matcher, "baseline: exact amount only": baseline_amount_only,
           "baseline: amount + phone": baseline_amount_and_phone}


def score(cases: list[dict], engine) -> dict:
    n_auto = auto_correct = auto_on_none = auto_on_amb = auto_wrong_order = 0
    clear = [c for c in cases if c["truth_order_id"] is not None and not c["ambiguous"]]
    nones = [c for c in cases if c["truth_order_id"] is None]
    ambs = [c for c in cases if c["ambiguous"]]
    found = clear_auto = 0
    per = defaultdict(lambda: {"n": 0, "clear": 0, "auto": 0, "auto_correct": 0, "found": 0})
    for c in cases:
        action, chosen, top = engine(c)
        s = per[c["scenario"]]
        s["n"] += 1
        truth = c["truth_order_id"]
        is_clear = truth is not None and not c["ambiguous"]
        s["clear"] += is_clear
        if action == "AUTO":
            n_auto += 1
            s["auto"] += 1
            if c["ambiguous"]:
                auto_on_amb += 1
            elif truth is None:
                auto_on_none += 1
            elif chosen != truth:
                auto_wrong_order += 1
            else:
                auto_correct += 1
                s["auto_correct"] += 1
        if is_clear:
            if action == "AUTO" and chosen == truth:
                found += 1
                clear_auto += 1
                s["found"] += 1
            elif truth in top[:3]:
                found += 1
                s["found"] += 1
    pct = lambda a, b: round(100 * a / b, 2) if b else None  # noqa: E731
    return {
        "cases": len(cases), "clear_matchable": len(clear), "none_cases": len(nones), "ambiguous_cases": len(ambs),
        "auto_applied": n_auto,
        "auto_precision_%": pct(auto_correct, n_auto),
        "auto_coverage_on_clear_%": pct(clear_auto, len(clear)),
        "found_(auto_or_top3)_on_clear_%": pct(found, len(clear)),
        "wrong_auto_total": n_auto - auto_correct,
        "wrong_auto_breakdown": {"wrong_order": auto_wrong_order, "on_unrelated_payment": auto_on_none, "on_ambiguous_case": auto_on_amb},
        "false_auto_rate_on_unrelated_%": pct(auto_on_none, len(nones)),
        "unsafe_auto_rate_on_ambiguous_%": pct(auto_on_amb, len(ambs)),
        "per_scenario": {k: {**v, "auto_precision_%": pct(v["auto_correct"], v["auto"]), "found_%": pct(v["found"], v["clear"])} for k, v in sorted(per.items())},
    }


def run(name: str) -> dict:
    cases = load(name)
    return {label: score(cases, fn) for label, fn in ENGINES.items()}
