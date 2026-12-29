"""Inventory reservation and multi-product profit against small integer oracles."""
from itertools import product
import random

import pytest

from plans.resonance_pc.src.services.prison.planner import plan
from plans.resonance_pc.src.services.resonance_pc_trade_settlement import settle_amounts


NOW = 1798551805
HERE = "云岫桥基地"
SHIRT, JEANS = 82900165, 82900248
CLOTH, THREAD, DENIM = 82900228, 82900244, 82900245


def bid(gid, price, qty=500, *, future=True):
    return {"goods_id": gid, "quantity": qty, "unit_price": price, "tax_basis": 0, "side": "sell",
            "city": HERE, "sell_tax_bps": 700, "expires_at": NOW + 180, "projection": future}


def case(inventory, rates, bids):
    return {"level": 60, "level_cap": 60, "xp": 0, "coins": 300000, "fatigue": 0, "fatigue_max": 896,
            "now": NOW, "city": HERE, "at_base": True, "train_limit": 500, "train_used": sum(inventory.values()),
            "product_used": 0, "product_limit": 120, "stock": {"train": {str(g): n for g, n in inventory.items()},
            "product": {}, "raw": {}}, "unit_costs": {str(g): n for g, n in rates.items()},
            "train_level": 1, "train_recipes": [85400146, 85400143], "train_output": "train",
            "input_warehouses": {"manufacture": ["train"], "deliver": ["product", "raw", "train"]},
            "capabilities": ["sell", "deliver", "collect_products", "manufacture"], "quotes": bids,
            "balance": 1800000, "daily_cost": 900}


def net(quantity, price):
    return settle_amounts(0, quantity * price, 0, 700).sell_total


def test_random_tiny_multi_product_search_matches_joint_exhaustive_oracle():
    rng = random.Random(115)
    for _ in range(45):
        cloth, thread, denim = (rng.randrange(1, 6) for _ in range(3))
        a, b, c = (rng.randrange(50, 900) for _ in range(3))
        price1, price2 = rng.randrange(120, 880), rng.randrange(200, 870)
        s = case({CLOTH: cloth, THREAD: thread, DENIM: denim}, {CLOTH: a, THREAD: b, DENIM: c},
                 [bid(SHIRT, price1), bid(JEANS, price2)])
        previous = -900
        for fatigue in (0, 2, 5, 6, 10):
            best = max((net(8 * i, price1) + net(7 * j, price2) - i*(a + b) - j*(b + c) - 900, -2*(i+j))
                       for i, j in product(range(cloth+1), range(denim+1))
                       if i + j <= thread and 2 * (i + j) <= fatigue)
            result = plan(s, budget={"fatigue": fatigue})
            m = result["metrics"]
            assert (m["estimated_net"], -m["spend"]["fatigue"]) == best
            assert best[0] >= previous and not m["truncated"]
            previous = best[0]


def test_onboard_inputs_sold_only_when_more_profitable_than_manufacture():
    s = case({CLOTH: 2, THREAD: 2, DENIM: 1}, {CLOTH: 180, THREAD: 250, DENIM: 40},
             [bid(SHIRT, 650), bid(JEANS, 690), bid(THREAD, 6000, 2, future=False)])
    result = plan(s, budget={"fatigue": 100})
    assert [m["operation"] for m in result["actions"]] == ["sell"]
    assert result["metrics"]["estimated_net"] == net(2, 6000) - 500 - 900
    s["quotes"][-1]["unit_price"] = 10
    result = plan(s, budget={"fatigue": 100})
    assert result["actions"][0]["operation"] == "manufacture"
    assert sum(m.get("inputs", {}).get(str(THREAD), 0) for m in result["actions"]) == 2


def reserved_order():
    s = case({SHIRT: 156}, {SHIRT: 109}, [bid(SHIRT, 597, 156, future=False)])
    s["orders"] = [dict(id=86900097, index=4, goods_id=SHIRT, required=180, state="insufficient", owned=156)]
    s["people"] = [{"uid": v, "leave_at": NOW + 86400, "state": "working"} for v in ("p1", "p2")]
    slots = [{"recipe_id": 84900040, "state": "running", "row": row, "column": 1, "count": n, "uid": f"p{row}",
              "finish_at": NOW + n * 3600} for row, n in ((1, 2), (2, 4))]
    s["workshops"] = [{"index": 1, "slots": slots, "capacity_check": True}]
    return s


def test_wait_for_known_better_order_without_booking_unconfirmed_income():
    s = reserved_order()
    result = plan(s, budget={})
    assert not result["actions"] and result["next_check_at"] == NOW + 7200
    assert result["metrics"]["estimated_coins"] == 0
    s["workshops"][0]["slots"][0].update(state="ready", collectable=8, exact=False, finish_at=NOW)
    result = plan(s, budget={})
    assert [r["operation"] for r in result["actions"]] == ["collect_products"]
    assert result["actions"][0]["bonus_allowance"] == {str(SHIRT): 8}
    assert result["metrics"]["estimated_coins"] == 0


@pytest.mark.parametrize("change", ["expired", "leave", "illness", "event", "higher_price", "not_a_product"])
def test_no_reservation_for_infeasible_or_worse_contract(change):
    s = reserved_order()
    slot = s["workshops"][0]["slots"][0]
    if change == "expired":
        s["orders"][0]["deadline"] = NOW + 7200
    elif change == "leave":
        s["people"][0]["leave_at"] = NOW + 100
    elif change == "illness":
        s["people"][0]["state"] = "sick"
    elif change == "event":
        slot["event"] = True
    elif change == "higher_price":
        s["quotes"][0]["unit_price"] = 900
    else:
        slot["recipe_id"] = 0
    result = plan(s, budget={})
    assert [r["operation"] for r in result["actions"]] == ["sell"]
    assert result["actions"][0]["quantity"] == 156


def test_unheld_board_price_never_sells_a_missing_physical_listing():
    s = case({SHIRT: 12}, {SHIRT: 0}, [bid(SHIRT, 600)])
    assert not plan(s, budget={"fatigue": 200})["actions"]


@pytest.mark.parametrize("tail", [40000, None])
def test_sell_profitable_fifo_prefix_only(tail):
    s = case({SHIRT: 40}, {}, [bid(SHIRT, 500, 40, future=False)])
    s["daily_cost"] = s["quotes"][0]["sell_tax_bps"] = 0
    history = {"lots": [{"warehouse": "train", "goods_id": SHIRT, "quantity": 20, "cost": cost}
                        for cost in (2000, tail)]}
    result = plan(s, budget={}, history=history)
    assert result["metrics"]["estimated_net"] == 8000
    assert [a["quantity"] for a in result["actions"]] == [20]
    history["lots"].reverse()
    assert not plan(s, budget={}, history=history)["actions"]


@pytest.mark.parametrize("n,ceiling,batches,quantity,profit", [
    (1, 5, [1], 5, 1274), (21, 500, [20, 1], 168, 58254)])
def test_partial_sale_and_ui_batch_limit_keep_all_costs(n, ceiling, batches, quantity, profit):
    s = case({CLOTH: n, THREAD: n}, {CLOTH: 825, THREAD: 401}, [bid(SHIRT, 500, ceiling)])
    s["daily_cost"] = s["quotes"][0]["sell_tax_bps"] = 0
    result = plan(s, budget={"fatigue": 100})
    assert [a["batches"] for a in result["actions"] if a["operation"] == "manufacture"] == batches
    assert result["actions"][-1]["quantity"] == quantity
    assert result["metrics"]["estimated_net"] == profit


@pytest.mark.parametrize("next_visit", [None, NOW + 3600, NOW + 8 * 86400])
def test_three_weeklies_keep_exact_stock_before_small_ordinary_orders(next_visit):
    from plans.resonance_pc.src.services.prison.catalog import load_catalog
    catalog = load_catalog()

    def entry(oid, index, kind):
        values = catalog[kind][str(oid)]
        fields = ("goods_id", "batch", "total") if kind == "weekly" else ("goods_id", "required")
        state = "unaccepted" if kind == "weekly" else "ready"
        return {"id": oid, "index": index, "progress": 0, "state": state, **{k: values[k] for k in fields}}

    week = [entry(i, j, "weekly") for j, i in enumerate((86900006, 86900007, 86900008), start=1)]
    ordinary = [entry(i, j, "orders") for j, i in enumerate((86900027, 86900028, 86900030), start=1)]
    stock = {r["goods_id"]: r["total"] for r in week}
    s = case(stock, {gid: 100 for gid in stock}, [])
    s.update(level=20, orders=ordinary, train_limit=4000, weekly=week, weekly_completed=0,
             weekly_deadline=NOW + 7*86400, next_visit_at=next_visit, weekly_tail_combined=True,
             capabilities=["weekly_accept", "weekly_deliver", "deliver"])
    result = plan(s, budget={})
    assert sum(m["operation"] == "weekly_deliver" for m in result["actions"]) == 60
    assert result["metrics"]["estimated_xp"] == 1075 and result["metrics"]["estimated_coins"] == 5524200
    assert not result["metrics"]["truncated"]


def test_weekly_exact_pooled_plan_does_not_guess_partial_stock_source():
    gid = 82900232
    s = case({gid: 200}, {gid: 100}, [])
    s.update(train_limit=1000, product_used=1000, product_limit=1000, capabilities=["weekly_deliver", "weekly_accept"],
             weekly_deadline=NOW + 86400, weekly_completed=0, weekly_tail_combined=True)
    s["stock"]["product"] = {str(gid): 1000}
    card = dict(id=86900006, index=1, goods_id=gid, batch=60, total=1200,
                state="unaccepted", progress=0, owned=1200)
    s["weekly"] = [card]
    r = plan(s, budget={})
    assert r["actions"][0]["operation"] == "weekly_accept"
    assert len(r["actions"]) == 21 and all(m["pooled"] for m in r["actions"][1:])
    assert r["metrics"]["estimated_net"] == 1616760 - 120000 - 900
    card["owned"] = 1201
    assert not plan(s, budget={})["actions"]
    s["stock"]["train"][str(gid)] += 1
    s["train_used"] += 1
    assert not plan(s, budget={})["actions"]


@pytest.mark.parametrize("level", [12, 60])
def test_no_buy_or_replacement_batch_when_in_progress_stock_fills_order(level):
    s = reserved_order()
    s.update(level=level, train_used=160, capabilities=["buy", "manufacture", "collect_products", "deliver"])
    s["stock"]["train"].update({str(CLOTH): 3, str(THREAD): 1})
    s["unit_costs"].update({str(CLOTH): 825, str(THREAD): 401})
    s["quotes"] = [dict(goods_id=THREAD, city=HERE, side="buy", unit_price=390, quantity=60,
                        buy_tax_bps=400, expires_at=NOW + 180)]
    result = plan(s, budget={"coins": 100000, "fatigue": 100})
    assert not result["actions"] and result["next_check_at"] == NOW + 7200
    s["workshops"] = []
    result = plan(s, budget={"coins": 100000, "fatigue": 100})
    assert [a["operation"] for a in result["actions"]] == ["buy", "manufacture", "deliver"]


def in_flight_goal(progress=3):
    s = reserved_order()
    s.update(level=12, xp=57, product_limit=300, population=3, beds=30, waiting_count=0, power_used=8650,
             power_limit=18000, quotes=[], unlocked_recipes=[84900040], tickets=6000, warrants=30, clarity=150,
             quests=[{"id": 81001582, "state": "active", "progress": progress}],
             capabilities=["collect_products", "staff", "capture", "admit", "schedule", "claim_task", "deliver"])
    s["stock"]["train"].update({str(CLOTH): 8, str(THREAD): 8})
    s["unit_costs"].update({str(CLOTH): 750, str(THREAD): 395})
    s["train_used"] += 16
    s["input_warehouses"]["schedule"] = ["raw", "product", "train"]
    for p in s["people"]:
        p["id"] = 86700041
    s["people"].append(dict(id=86700041, uid="idle-seat", leave_at=NOW + 86400, state="working"))
    s["workshops"][0]["slots"] += [
        {"row": 3, "column": 1, "level": 1, "state": "idle", "uid": "idle-seat"},
        {"row": 1, "column": 2, "level": 1, "state": "empty", "uid": ""},
    ]
    return s


@pytest.mark.parametrize("progress", [3, 4])
def test_in_flight_slots_cover_order_and_remaining_production_goal_without_extra_shift(progress):
    from plans.resonance_pc.src.services.prison.roster import crew_gap

    s = in_flight_goal(progress)
    result = plan(s, budget={"coins": 200000, "warrants": 10, "clarity": 150})
    assert not result["actions"]
    assert result["workforce"]["production_goals"] == [] and not crew_gap(result, s)
    assert result["metrics"]["estimated_xp"] == 0 and result["next_check_at"] == NOW + 7200


def test_two_hours_is_one_workshop_job_and_one_more_shift_satisfies_gap():
    s = in_flight_goal(2)
    r = plan(s, budget={})
    goal, = r["workforce"]["production_goals"]
    assert (goal["progress"], goal["pending"], goal["remaining"]) == (2, 2, 1)
    move, = r["actions"]
    assert move["operation"] == "schedule" and move["duration_seconds"] == 7200
    assert move["uid"] == "idle-seat" and r["workforce"]["needed"] == 0
    assert r["metrics"]["estimated_xp"] == 0
    # A new event cancels that job's assumed contribution but doesn't
    # change the actual quest counter or authorize an extra capture.
    s["workshops"][0]["slots"][0]["event"] = True
    goal, = plan(s, budget={})["workforce"]["production_goals"]
    assert goal["progress"] == 2 and goal["pending"] == 1 and goal["remaining"] == 2


def _listing(gid, price, n):
    return dict(city=HERE, side="buy", goods_id=gid, unit_price=price, quantity=n, buy_tax_bps=700,
                expires_at=NOW + 180)


def test_same_product_two_train_tiers_can_save_one_coin_by_consolidating_the_sale():
    s = case({CLOTH: 5, THREAD: 5, DENIM: 7}, {CLOTH: 373, THREAD: 981, DENIM: 169},
             [bid(SHIRT, 998, 57), bid(JEANS, 460, 35)])
    s.update(train_level=3, train_recipes=list(range(85400143, 85400149)))
    result = plan(s, budget={"fatigue": 11})
    assert result["metrics"]["estimated_net"] == 36881
    assert result["metrics"]["spend"]["fatigue"] == 8
    assert [m["quantity"] for m in result["actions"] if m["operation"] == "sell"] == [48]


@pytest.mark.parametrize("pieces,fatigue,cash", [(3, 6, 6000), (6, 12, 6000), (8, 16, 4000), (13, 25, 13000),
                                                (20, 40, 20000), (39, 60, 25000), (75, 96, 100000)])
def test_taxed_shared_purchases_exact_budgets_against_small_integer_oracle(pieces, fatigue, cash):
    s = case({}, {}, [_listing(CLOTH, 741, pieces), _listing(THREAD, 393, pieces),
                      _listing(DENIM, 268, pieces), bid(SHIRT, 710, 24), bid(JEANS, 625, 250)])
    s["capabilities"].append("buy")
    s["train_limit"] = 1200

    def buy(price, n):
        return (price * n * 107 + 50) // 100

    best = (-900, 0)
    for i, j in product(range(4), range(37)):
        costs = buy(741, i) + buy(393, i + j) + buy(268, j)
        if costs <= cash and i + j <= pieces and 2 * (i + j) <= fatigue:
            income = net(8 * i, 710) + net(min(250, 7 * j), 625)
            best = max(best, (income - costs - 900, -2 * (i + j)))
    result = plan(s, budget={"coins": cash, "fatigue": fatigue})
    metrics = result["metrics"]
    assert (metrics["estimated_net"], -metrics["spend"]["fatigue"]) == best
    assert metrics["spend"]["coins"] <= cash
    moves = result["actions"]
    assert sum(m["quantity"] for m in moves if m["operation"] == "buy" and m["goods_id"] == THREAD) <= pieces
    assert all(m["batches"] <= 20 for m in moves if m["operation"] == "manufacture")
    assert not any(m["operation"] == "sell" and m["goods_id"] not in (SHIRT, JEANS) for m in moves)


@pytest.mark.parametrize("onboard,raw,expected", [
    (1, 2, {"train": 1, "raw": 2}), (0, 4, {"raw": 3}), (1, 4, {"train": 3}), (10, 0, {"train": 3})
])
def test_active_base_train_formula_resolves_same_material_in_two_stores(onboard, raw, expected):
    s = case({SHIRT: 156, CLOTH: onboard, THREAD: 3}, {SHIRT: 109, CLOTH: 753, THREAD: 394}, [])
    s.update(orders=reserved_order()["orders"], level=12, train_shares_prison=True,
             capabilities=["deliver", "manufacture", "withdraw"], raw_limit=50, raw_used=raw)
    s["input_warehouses"]["manufacture"] += ["raw", "product"]
    s["stock"]["raw"][str(CLOTH)] = raw
    r = plan(s, budget={"fatigue": 6})
    made, delivered = r["actions"][-2:]
    assert made["input_split"] == {str(CLOTH): expected, str(THREAD): {"train": 3}}
    assert delivered["operation"] == "deliver" and r["metrics"]["estimated_net"] == 99912
    if onboard == 1 and raw == 4:
        assert r["actions"][0]["operation"] == "withdraw" and r["actions"][0]["quantity"] == 4
        s["capabilities"].remove("withdraw")
        assert not plan(s, budget={"fatigue": 6})["actions"]
    else:
        assert len(r["actions"]) == 2
    s["unit_costs"].pop(str(CLOTH))
    assert not plan(s, budget={"fatigue": 6})["actions"]
