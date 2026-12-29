"""Event-driven offline runs using the public planner at each simulated visit."""
from copy import deepcopy

import pytest

from plans.resonance_pc.src.services.prison.catalog import load_catalog
from plans.resonance_pc.src.services.prison.simulation import DAY, Scenario, compare_strategies, simulate
from plans.resonance_pc.src.services.prison.planner import plan

D = load_catalog()
NOW = 1798551805
BUDGET = {"coins": 655000, "fatigue": 84, "tickets": 7200}


def test_repeated_visits_claim_only_observed_completions_and_no_duplicate_xp():
    s = {
        "now": NOW, "level": 11, "xp": 67, "coins": 1000000, "tickets": 7200,
        "power_used": 7950, "power_limit": 17400, "daily_cost": 0,
        "rooms": {str(rid): {"level": level, "finish_at": 0}
                  for rid, level in [(87500012, 9), (87500018, 1), (87500004, 1), (87500010, 11)]},
        "quests": [{"id": qid, "state": "claimable" if qid == 81001601 else "active"}
                   for qid in (81001601, 81001668, 81001727, 81001777)],
        "capabilities": ["upgrade", "claim_task"],
    }
    before = deepcopy(s)
    result = simulate(s, visits=[NOW, NOW + 899, NOW + 900, NOW + 1800, NOW + 3 * DAY], budget=BUDGET)
    assert s == before
    assert result["evidence"] == "offline_simulation"
    assert result["seconds_to_level"][12] == 1800
    assert [(r["xp"], r["pending"]) for r in result["visits"]] == [(127, 1), (127, 1), (127, 1), (7, 0), (7, 0)]
    assert result["net"] == -655000 and result["cash_min"] == 345000
    assert [a["quest_id"] for a in result["actions"] if "quest_id" in a] == [81001601, 81001668, 81001727, 81001777]
    assert result["xp_gain"] == 80 and result["pending"] == 0


def _order(oid, index=1):
    row = D["orders"][str(oid)]
    return {"id": oid, "index": index, "goods_id": row["goods_id"], "required": row["required"]}


def workshop():
    return {
        "now": NOW, "level": 60, "xp": 0, "coins": 1000000, "daily_cost": 0,
        "power_limit": 150, "power_used": 50, "product_used": 54, "product_limit": 100,
        "raw_used": 4, "raw_limit": 50, "unit_costs": {"82900248": 25, "82900244": 10, "82900245": 30},
        "stock": {"product": {"82900248": 54}, "raw": {"82900244": 2, "82900245": 2}},
        "people": [{"uid": "u1", "id": 86700042, "state": "assigned", "leave_at": NOW + 30 * DAY}],
        "workshops": [{"index": 1, "slots": [{"row": 1, "column": 1, "state": "idle", "level": 1, "uid": "u1"}]}],
        "capabilities": ["collect_products", "schedule", "deliver"],
        "orders": [_order(86900022)], "unlocked_recipes": [84900042],
    }


def test_two_cycles_wait_collect_transfer_cost_then_deliver_no_offline_clicks():
    s = workshop()
    second = {k: deepcopy(s[k]) for k in ("stock", "orders", "raw_used", "product_used")}
    second["warehouse_costs"] = {}
    result = simulate(s, visits=[NOW, NOW + 7100, NOW + 7300, NOW + DAY, NOW + 3 * DAY, NOW + 22 * DAY],
                      budget=BUDGET, observations={NOW + DAY: second})
    assert [m["operation"] for m in result["actions"]] == ["schedule", "collect_products", "deliver"] * 2
    assert [m["time"] for m in result["actions"]] == [
        NOW, NOW + 7300, NOW + 7300, NOW + DAY, NOW + 3 * DAY, NOW + 3 * DAY]
    assert result["flows"]["weekly_resets"] >= 2
    assert result["net"] == 2 * (D["orders"]["86900022"]["coins"] - 54 * 25 - 80)
    assert result["pending"] == 0 and not result["unverified"] and not result["stops"]
    assert result["stock"]["product"]["82900248"] == 0


def test_fatigue_does_not_refresh_without_new_observation_and_bonus_is_not_income():
    s = {
        "now": NOW, "level": 60, "coins": 100000, "fatigue": 0, "fatigue_max": 20, "tickets": 0,
        "train_used": 60, "train_limit": 500, "daily_cost": 300, "balance": 900000,
        "train_recipes": [85400149], "train_level": 1, "train_output": "train",
        "stock": {"train": {"82900204": 20, "82900244": 20, "82900228": 20}},
        "unit_costs": {"82900204": 25, "82900244": 10, "82900228": 30},
        "input_warehouses": {"manufacture": ["train"]}, "orders": [_order(86900026)],
        "capabilities": ["manufacture", "deliver"],
    }
    visits = [NOW, NOW + DAY, NOW + 15 * DAY]
    result = simulate(s, visits=visits, observations={NOW + DAY: {"orders": s["orders"]}}, budget=BUDGET)
    assert result["flows"]["fatigue"] == 20
    assert result["net"] == 72900 - 650 - 4500
    assert result["flows"]["weekly_resets"] >= 2
    both = simulate(s, visits=visits, observations={NOW + DAY: {"orders": s["orders"], "fatigue": 0}},
                    budget=BUDGET, bonus=True, seed=42)
    assert both["flows"]["income"] == 145800
    assert both["flows"]["fatigue"] <= 40
    assert both["stock"]["train"]["82900253"] >= 0


def test_weekly_accept_batch_tail_and_unfinished_expiry():
    week = {"id": 86900006, "index": 1, "state": "unaccepted", "batch": 60, "total": 1200, "progress": 0}
    s = {
        "now": NOW, "level": 60, "coins": 1000, "weekly": [week], "weekly_deadline": NOW + 86400,
        "weekly_completed": 0, "stock": {"product": {"82900232": 1200}}, "unit_costs": {"82900232": 100},
        "product_used": 1200, "product_limit": 1500,
        "capabilities": ["weekly_deliver", "weekly_claim", "weekly_accept"],
    }
    result = simulate(s, visits=[NOW, NOW + 21 * DAY], budget=BUDGET)
    assert len(result["actions"]) == 22
    assert result["flows"]["fulfilled"] == 1 and result["flows"]["expired"] == 0
    assert result["net"] == 1616760 - 120000
    s["stock"]["product"]["82900232"] = 0
    week["state"] = "accepted"
    result = simulate(s, visits=[NOW, NOW + 21 * DAY], budget=BUDGET)
    assert not result["actions"] and result["flows"]["expired"] == 1


def test_paired_long_horizon_is_reproducible_and_checks_realized_not_forecast():
    s = workshop()
    s["people"][0].update(state="idle")
    s["workshops"][0]["slots"][0].update(state="empty", uid="")
    s["capabilities"].append("staff")
    kwargs = dict(visits=[NOW + n * DAY for n in (1, 2, 3, 8, 17, 25)], seeds=range(5), fixed_goods_id=82900248,
                  budget=BUDGET, fault_rate=0.5)
    a = compare_strategies(s, **kwargs)
    assert a == compare_strategies(s, **kwargs)
    assert a["daily"]["median_net"] == 0 < a["planner"]["median_net"]
    assert all(r["flows"]["weekly_resets"] >= 2 for r in a["planner"]["runs"])
    assert a["planner"]["worst_net"] <= a["planner"]["p10_net"] <= a["planner"]["median_net"]
    with pytest.raises(ValueError, match="回访"):
        simulate(s, visits=[NOW, NOW], budget=BUDGET)


def test_zero_product_stock_one_worker_revisited_three_times_8_8_4_hours():
    s = workshop()
    s.update(stock={"raw": {"82900244": 20, "82900245": 20}, "product": {}},
             product_used=0, raw_used=40, product_limit=150, power_limit=100)
    result = simulate(s, visits=[NOW + n * 28800 for n in range(4)], budget=BUDGET)
    assert [a["duration_hours"] for a in result["actions"] if a["operation"] == "schedule"] == [8, 8, 4]
    assert result["net"] == D["orders"]["86900022"]["coins"] - 20 * (10 + 30)
    assert not result["pending"]


def test_transfer_arrival_and_return_are_separate_and_cost_is_attached_once():
    s = {
        "now": NOW, "level": 60, "xp": 0, "coins": 100000,
        "city_id": 83000001, "city": "修格里城", "arrived": 2, "station_status": -1,
        "rooms": {"87500021": {"level": 1}}, "free_fleets": ["1"], "transfers": [],
        "destinations": [{"station_id": 83000001, "warehouse": "station_83000001",
                          "used": 0, "limit": 60, "distance": 100}],
        "stock": {"product": {"82900248": 60}, "train": {}, "station_83000001": {}},
        "unit_costs": {"82900248": 100}, "product_used": 60, "product_limit": 100,
        "orders": [_order(86900022)], "train_used": 0, "train_limit": 100,
        "input_warehouses": {"deliver": ["train"]}, "capabilities": ["deliver", "transfer", "station_load"],
    }
    result = simulate(s, visits=[NOW, NOW + 299, NOW + 300, NOW + 599, NOW + 600], budget=BUDGET)
    assert [m["operation"] for m in result["actions"]] == ["transfer", "station_load", "deliver"]
    assert [(v["pending"], v["actions"]) for v in result["visits"]] == [(1, 1), (1, 1), (1, 3), (1, 3), (0, 3)]
    assert result["flows"]["station_arrivals"] == result["flows"]["fleet_returns"] == 1
    assert result["net"] == 40581 - 6000 - 3600 and result["reconciliation_difference"] == 0


def test_unconfirmed_projected_bid_never_pays_and_actual_quote_reprices_with_sales_tax():
    quote = {"side": "sell", "goods_id": 82900165, "city": "云岫桥基地", "unit_price": 500,
             "quantity": 8, "sell_tax_bps": 700, "projection": True, "tax_basis": 0, "expires_at": NOW + 300}
    s = {"now": NOW, "city": "云岫桥基地", "level": 60, "xp": 0, "coins": 100000,
         "train_level": 1, "train_used": 2, "train_limit": 200, "train_output": "train",
         "fatigue": 0, "fatigue_max": 2, "train_recipes": [85400146], "quotes": [quote],
         "stock": {"train": {"82900244": 1, "82900228": 1}}, "unit_costs": {"82900244": 401, "82900228": 825},
         "input_warehouses": {"manufacture": ["train"]}, "capabilities": ["manufacture", "sell"]}
    held = simulate(s, visits=[NOW], budget=BUDGET)
    assert held["net"] == 0 and held["ending_stock_cost"] == 1226
    assert held["reconciliation_difference"] == 0
    quote["on_stock"] = {"unit_price": 460, "tax_basis": 60}
    cleared = simulate(s, visits=[NOW], budget=BUDGET)
    assert cleared["flows"]["sell_tax"] == 224 and cleared["net"] == 8 * 460 - 224 - 1226
    assert cleared["ending_stock_cost"] == cleared["reconciliation_difference"] == 0


def test_dynamic_quote_restock_once_and_fifo_integer_remainder_conserved():
    s = {
        "now": NOW, "level": 60, "xp": 0, "city": "修格里城", "coins": 1000000,
        "train_limit": 180, "train_used": 0, "stock": {"train": {}}, "orders": [_order(86900097)],
        "quotes": [{"side": "buy", "city": "修格里城", "goods_id": 82900165, "quantity": 90,
                    "unit_price": 499, "buy_tax_bps": 500, "expires_at": NOW + 1800,
                    "restocks": [{"verified": True, "available_at": NOW + 3600, "quantity": 90,
                                  "unit_price": 475, "buy_tax_bps": 500, "expires_at": NOW + 5400}]}],
        "capabilities": ["buy", "deliver"],
    }
    result = simulate(s, visits=[NOW, NOW + 1800, NOW + 3600, NOW + 3700], budget=BUDGET)
    assert [(m["time"], m["operation"]) for m in result["actions"]] == [
        (NOW, "buy"), (NOW + 3600, "buy"), (NOW + 3600, "deliver")]
    assert result["flows"]["buy_tax"] == 2246 + 2138
    assert result["net"] == 121257 - 90 * (499 + 475) - 2246 - 2138
    assert result["reconciliation_difference"] == 0
    s.update(stock={"train": {"82900165": 3}}, train_used=3, unit_costs={"82900165": "2/3"},
             orders=[], capabilities=["sell"], quotes=[
                 {"side": "sell", "city": "修格里城", "goods_id": 82900165, "quantity": 1,
                  "unit_price": 499, "sell_tax_bps": 0, "expires_at": NOW + 1800}])
    sim = Scenario(s, seed=0, fault_rate=0, bonus=False)
    for _ in range(3):
        sim.observe({"quotes": s["quotes"]})
        sim.apply(plan(sim.s, budget={}, history={"lots": sim.lots})["actions"][0])
    assert sim.report()["flows"]["sold_cost"] == 2
    assert sim.report()["reconciliation_difference"] == 0
