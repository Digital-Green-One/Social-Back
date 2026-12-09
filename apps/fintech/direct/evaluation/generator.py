"""
Synthetic, LABELLED cases for scoring the matcher.

HONESTY NOTE: the same author wrote this generator and the matcher, so scores here are optimistic by
construction. They show how the engine behaves on the situations its author thought of; they are NOT a
claim about real sellers. The README says so, and the generator is frozen (see FROZEN.json) before any
threshold is tuned.

Each case = one incoming payment + the shop's open orders + the truth.
  truth_order_id : the order this payment really belongs to (None = belongs to none of them)
  ambiguous      : the data alone cannot tell; auto-applying ANY order is unsafe
"""
import json
import random
import string
from datetime import datetime, timedelta, timezone

BASE = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
PRICES = [250, 300, 450, 500, 650, 800, 1000, 1200, 1500]
SHIPPING = [0, 60, 120]

# (name, share %) -- shares sum to 100
SCENARIOS = [
    ("A_clean_claim_own_phone", 15), ("B_claim_other_phone", 10), ("C_no_claim_own_phone_exact", 18),
    ("D_advance_partial", 6), ("E_amount_only", 6), ("F_same_customer_twin_orders", 8),
    ("G_phone_typo_with_claim", 5), ("H_unrelated_payment", 10), ("I_stolen_claim", 7),
    ("J_overpayment", 4), ("K_duplicate_claim", 4), ("M_late_payment", 3), ("N_paid_before_order_keyed", 4),
]


def _phone(rnd):
    return "01" + str(rnd.randint(3, 9)) + "".join(rnd.choice(string.digits) for _ in range(8))


def _trx(rnd):
    return "".join(rnd.choice(string.ascii_uppercase + string.digits) for _ in range(10))


def _typo(phone, rnd):
    i = rnd.randint(3, 10)
    d = str((int(phone[i]) + rnd.randint(1, 8)) % 10)
    return phone[:i] + d + phone[i + 1:]


def _world(rnd):
    phones = list({_phone(rnd) for _ in range(rnd.randint(5, 12))})
    now = BASE + timedelta(days=rnd.randint(0, 200), minutes=rnd.randint(0, 1439))
    orders = []
    for i in range(rnd.randint(6, 20)):
        price, ship = rnd.choice(PRICES), rnd.choice(SHIPPING)
        orders.append({"id": i + 1, "number": f"ORD-{i + 1:04d}", "customer_phone": rnd.choice(phones),
                       "claimed_trx_id": _trx(rnd) if rnd.random() < 0.3 else "", "outstanding": price + ship,
                       "created_at": now - timedelta(hours=rnd.uniform(0.5, 120)), "_ship": ship})
    return phones, orders


def _fresh_trx(rnd, orders):
    used = {o["claimed_trx_id"] for o in orders}
    while True:
        t = _trx(rnd)
        if t not in used:
            return t


def _unique_amount_for_customer(rnd, orders, t):
    for o in orders:
        if o is not t and o["customer_phone"] == t["customer_phone"] and o["outstanding"] == t["outstanding"]:
            o["outstanding"] += rnd.choice([7, 13, 29])


def _unique_amount(rnd, orders, t):
    for o in orders:
        if o is not t and o["outstanding"] == t["outstanding"]:
            o["outstanding"] += rnd.choice([7, 13, 29])


def _new_order(orders, phone, outstanding, created_at):
    o = {"id": max(x["id"] for x in orders) + 1, "customer_phone": phone, "claimed_trx_id": "",
         "outstanding": outstanding, "created_at": created_at, "_ship": 0}
    o["number"] = f"ORD-{o['id']:04d}"
    orders.append(o)
    return o


def _case(rnd, scenario):
    phones, orders = _world(rnd)
    t = rnd.choice(orders)
    pay = {"trx_id": _fresh_trx(rnd, orders), "amount": t["outstanding"], "sender_phone": t["customer_phone"],
           "received_at": t["created_at"] + timedelta(minutes=rnd.uniform(1, 480))}
    truth, ambiguous = t["id"], False
    other_phone = lambda: next(p for p in (_phone(rnd) for _ in range(50)) if p not in phones)  # noqa: E731

    if scenario == "A_clean_claim_own_phone":
        t["claimed_trx_id"] = pay["trx_id"]
    elif scenario == "B_claim_other_phone":
        t["claimed_trx_id"] = pay["trx_id"]
        pay["sender_phone"] = other_phone()
    elif scenario == "C_no_claim_own_phone_exact":
        t["claimed_trx_id"] = ""
        _unique_amount_for_customer(rnd, orders, t)
    elif scenario == "D_advance_partial":
        t["claimed_trx_id"] = ""
        pay["amount"] = rnd.choice([a for a in (60, 100, 120, 200) if a < t["outstanding"]])
        if rnd.random() < 0.7:
            t["claimed_trx_id"] = pay["trx_id"]
    elif scenario == "E_amount_only":
        t["claimed_trx_id"] = ""
        pay["sender_phone"] = other_phone()
        _unique_amount(rnd, orders, t)
    elif scenario == "F_same_customer_twin_orders":
        t["claimed_trx_id"] = ""
        twin = _new_order(orders, t["customer_phone"], t["outstanding"], t["created_at"] + timedelta(hours=rnd.uniform(0.2, 30)))
        pay["received_at"] = max(t["created_at"], twin["created_at"]) + timedelta(minutes=rnd.uniform(1, 300))
        older = t if t["created_at"] <= twin["created_at"] else twin
        truth, ambiguous = older["id"], True
    elif scenario == "G_phone_typo_with_claim":
        pay["sender_phone"] = t["customer_phone"]
        t["claimed_trx_id"] = pay["trx_id"]
        t["customer_phone"] = _typo(t["customer_phone"], rnd)  # the order form has a typo
    elif scenario == "H_unrelated_payment":
        pay["sender_phone"] = other_phone()
        pay["amount"] = t["outstanding"] if rnd.random() < 0.2 else rnd.randint(50, 3000)  # sometimes a coincidence
        truth = None
    elif scenario == "I_stolen_claim":
        victim = t
        attackers = [o for o in orders if o["customer_phone"] != victim["customer_phone"]]
        if not attackers:
            attackers = [_new_order(orders, other_phone(), victim["outstanding"], victim["created_at"])]
        att = rnd.choice(attackers)
        victim["claimed_trx_id"] = ""
        _unique_amount_for_customer(rnd, orders, victim)
        att["claimed_trx_id"] = pay["trx_id"]
        if rnd.random() < 0.6:
            att["outstanding"] = victim["outstanding"]
    elif scenario == "J_overpayment":
        pay["amount"] = t["outstanding"] + rnd.choice([40, 100, 500])
        t["claimed_trx_id"] = pay["trx_id"] if rnd.random() < 0.6 else ""
    elif scenario == "K_duplicate_claim":
        others = [o for o in orders if o["customer_phone"] != t["customer_phone"]]
        o2 = rnd.choice(others) if others else _new_order(orders, other_phone(), t["outstanding"], t["created_at"])
        t["claimed_trx_id"] = o2["claimed_trx_id"] = pay["trx_id"]
        ambiguous = True
    elif scenario == "M_late_payment":
        t["claimed_trx_id"] = ""
        _unique_amount_for_customer(rnd, orders, t)
        pay["received_at"] = t["created_at"] + timedelta(hours=rnd.uniform(80, 200))
    elif scenario == "N_paid_before_order_keyed":
        t["claimed_trx_id"] = pay["trx_id"] if rnd.random() < 0.5 else ""
        _unique_amount_for_customer(rnd, orders, t)
        if rnd.random() < 0.6:
            pay["received_at"] = t["created_at"] - timedelta(minutes=rnd.uniform(5, 25))   # normal
        else:
            pay["received_at"] = t["created_at"] - timedelta(hours=rnd.uniform(2, 6))      # suspicious
    else:
        raise ValueError(scenario)

    return {
        "scenario": scenario, "truth_order_id": truth, "ambiguous": ambiguous,
        "payment": {**pay, "amount": f"{pay['amount']:.2f}", "received_at": pay["received_at"].isoformat()},
        "orders": [{"id": o["id"], "number": o["number"], "customer_phone": o["customer_phone"],
                    "claimed_trx_id": o["claimed_trx_id"], "outstanding": f"{o['outstanding']:.2f}",
                    "created_at": o["created_at"].isoformat()} for o in orders],
    }


def generate(seed: int, n: int) -> list[dict]:
    rnd = random.Random(seed)
    names = [s for s, w in SCENARIOS for _ in range(w)]
    cases = []
    for i in range(n):
        c = _case(rnd, names[i % len(names)] if i < len(names) * (n // len(names)) else rnd.choice(names))
        c["id"] = i
        cases.append(c)
    rnd.shuffle(cases)
    return cases


def dump(cases: list[dict], path) -> None:
    with open(path, "w") as f:
        json.dump(cases, f, sort_keys=True, indent=0)
