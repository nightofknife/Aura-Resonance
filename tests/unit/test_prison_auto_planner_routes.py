"""Mixed fulfilment, conditional stock refresh, and startup from empty slots."""
from copy import deepcopy

import pytest

from plans.resonance_pc.src.services.prison.planner import plan
from plans.resonance_pc.src.services.prison.outlook import supply_routes
from plans.resonance_pc.src.services.prison.simulation import simulate
from plans.resonance_pc.src.services.prison.supply import restock_bound

START, PORT, VIA, BASE = "阿妮塔发射中心", "七号自由港", "阿妮塔能源研究所", "云岫桥基地"
NOW = 1798551805
BUDGET = dict(coins=600000, fatigue=100, tickets=7200, clarity=294, warrants=109)


def quote(gid, city, price, n):
    return dict(side="buy", goods_id=gid, city=city, quantity=n, unit_price=price,
                buy_tax_bps=500, expires_at=NOW + 6000)


def start(quantity=90):
    return dict(
        now=NOW, level=11, xp=127, coins=1000000, tickets=7200, balance=1768000, population=0, beds=24,
        clarity=294, warrants=109, waiting_count=0, fatigue=0, fatigue_max=896,
        city=START, at_base=False, raw_used=0, raw_limit=50, product_used=32, product_limit=50,
        train_used=0, train_limit=858, train_level=1, train_output="train", power_used=8050, power_limit=18000,
        capabilities=["claim_task", "travel", "buy", "deliver", "manufacture"],
        stock={"product": {"82900247": 20, "82900248": 12}, "train": {}, "raw": {}},
        orders=[{"id": 86900097, "index": 4, "goods_id": 82900165, "required": 180, "state": "insufficient"}],
        quests=[dict(id=81001602, progress=4, state="active")],
        input_warehouses={"deliver": ["product", "raw", "train"], "manufacture": ["train"],
                          "schedule": ["raw", "product"]},
        travel_routes=[dict(origin=a, city=b, coins=0, duration_seconds=120, base_verified=True)
                       for a, b in [(START, PORT), (PORT, VIA), (VIA, PORT), (START, BASE), (PORT, BASE)]],
        quotes=[quote(82900165, "7号自由港", 499, quantity)],
    )


@pytest.mark.parametrize("n,required", [(90, 76), (60, 124), (35, 268)])
def test_stock_reset_requires_explicit_evidence_and_full_route_fatigue(n, required):
    s = start(n)
    result = plan(s, budget=BUDGET)
    assert not result["actions"]
    forecast = result["supply_options"][0]["market"][0]
    assert not forecast["if_restocked"]["verified"]
    assert forecast["if_restocked"]["movement_minimum"] == required
    s["quotes"][0].update(restock_on_return=True, restock_quantity=n)
    assert not plan(s, budget=dict(BUDGET, fatigue=required - 1))["actions"]
    result = plan(s, budget=dict(BUDGET, fatigue=required))
    assert result["metrics"]["spend"]["fatigue"] == required
    assert result["metrics"]["estimated_xp"] == 28
    assert sum(a["quantity"] for a in result["actions"] if a["operation"] == "buy") == 180
    assert result["actions"][-1]["expected_quest_id"] == 81001602
    if n == 90:
        assert result["metrics"]["estimated_net"] == 26945
        assert restock_bound(START, PORT, 180, 90, BASE)["movement_minimum"] == 117
        assert not plan(dict(s, return_city=BASE), budget=BUDGET)["actions"]


def test_stock_loop_reobserves_each_leg_and_charges_both_taxes():
    s = start()
    s["quotes"][0].update(restock_on_return=True, restock_quantity=90)
    result = simulate(s, visits=[NOW], budget=BUDGET)
    assert [m["operation"] for m in result["actions"]] == [
        "travel", "buy", "travel", "travel", "buy", "deliver", "claim_task"]
    assert result["net"] == 26945 and result["xp_gain"] == 28
    assert result["flows"]["fatigue"] == 76
    assert not result["stops"]


def test_timed_replenishment_requires_current_verified_quote_and_waits_when_empty():
    s = start(90)
    future = dict(available_at=NOW + 3600, quantity=90, unit_price=475, buy_tax_bps=500,
                  expires_at=NOW + 7200, verified=True)
    s["quotes"][0].update(restocks=[future])
    result = plan(s, budget=BUDGET)
    assert [a["operation"] for a in result["actions"]] == ["travel", "buy", "buy", "deliver"]
    assert result["actions"][2]["not_before"] == NOW + 3600
    assert result["metrics"]["spend"]["fatigue"] == 28
    s.update(city=PORT, train_used=90, unit_costs={"82900165": 524})
    s["stock"]["train"] = {"82900165": 90}
    s["quotes"][0]["quantity"] = 0
    result = plan(s, budget=BUDGET)
    assert not result["actions"] and result["next_check_at"] == NOW + 3600
    future["verified"] = False
    assert plan(s, budget=BUDGET)["next_check_at"] is None


def test_partial_market_purchase_can_combine_with_exact_train_batches_without_overbuying():
    s = start()
    s.update(train_recipes=[85400146], train_used=24, unit_costs={"82900244": 10, "82900228": 10})
    s["stock"]["train"] = {"82900244": 12, "82900228": 12}
    result = plan(s, budget=BUDGET)
    assert [m["operation"] for m in result["actions"]] == ["travel", "buy", "manufacture", "deliver"]
    assert result["actions"][1]["quantity"] == 84
    assert result["actions"][2]["batches"] == 12
    assert result["metrics"]["spend"]["fatigue"] == 52
    assert not plan(s, budget=dict(BUDGET, fatigue=51))["actions"]


def _starter():
    s = start(35)
    s["capabilities"] += ["capture", "admit", "staff", "schedule", "collect_products", "deposit"]
    s["quotes"] += [quote(82900244, BASE, 401, 40), quote(82900245, BASE, 301, 40)]
    s["quests"] += [dict(id=81001582, progress=1, state="active"), dict(id=81001625, progress=43, state="active")]
    s.update(workshops=[{"index": 1, "slots": [{"row": 1, "column": 1, "level": 1, "state": "empty", "uid": ""}]}],
             people=[], candidates=[], formulas=[11400296], train_recipes=[85400143],
             capture_routes=[dict(route_id="S", coins=0, clarity=10, warrants=1, humanoid=True, sweepable=True)])
    return s


def test_empty_start_proves_market_inputs_and_staff_gap_before_capture():
    s = _starter()
    result = plan(s, budget=BUDGET)
    assert [(m["operation"], m.get("city")) for m in result["actions"]] == [("travel", BASE), ("capture", None)]
    assert result["workforce"]["needed"] == 1
    assert result["workforce"]["capture_goals"][0]["remaining"] == 7
    assert result["supply_options"][-1]["train"][0]["formula_id"] == 85400143
    assert not plan(dict(s, quotes=s["quotes"][:-1]), budget=BUDGET)["actions"]
    assert not plan(s, budget=dict(BUDGET, fatigue=50))["actions"]
    s["quotes"][0]["quantity"] = 180
    result = plan(s, budget=BUDGET)
    assert result["actions"][0]["city"] == PORT
    assert any(alt["first"].get("city") == BASE for alt in result["alternatives"])


def test_empty_start_chain_only_uses_real_sweep_outcome():
    s = _starter()
    outcome = simulate(s, visits=[NOW], budget=BUDGET)
    assert [a["operation"] for a in outcome["actions"]] == ["travel", "capture"]
    s["capture_outcomes"] = [[dict(uid="w1", id=86700042, state="waiting", leave_at=NOW + 86400)]]
    before = deepcopy(s)
    outcome = simulate(s, visits=[NOW], budget=BUDGET)
    assert before == s
    assert [a["operation"] for a in outcome["actions"]] == [
        "travel", "capture", "admit", "buy", "deposit", "buy", "deposit", "staff", "schedule"]
    assert outcome["ending_work_cost"] == 1474 and outcome["pending"] == 1
    assert not outcome["stops"]


def test_weekly_combined_last_batch_and_once_per_week_bonus_are_distinct():
    s = start()
    s.update(level=60, xp=0, weekly_completed=2, weekly_tail_combined=True, orders=[],
             capabilities=["weekly_deliver", "weekly_accept", "weekly_bonus", "weekly_claim"],
             weekly_deadline=NOW + 3600, product_used=60, product_limit=300,
             unit_costs={"82900232": 1},
             weekly=[dict(id=86900006, index=1, progress=1140, batch=60, total=1200, state="accepted")])
    s["stock"]["product"] = {"82900232": 60}
    result = plan(s, budget=BUDGET)
    assert [m["operation"] for m in result["actions"]] == ["weekly_deliver"]
    assert result["actions"][0]["reward"] == {"coins": 77844 + 59880, "tickets": 4500, "xp": 90}
    s.update(weekly_completed=3, weekly_bonus_claimable=True)
    s["weekly"][0].update(progress=1200, state="claimable")
    result = plan(s, budget=BUDGET)
    assert [m["operation"] for m in result["actions"]] == ["weekly_bonus"]
    assert result["actions"][0]["reward"]["items"] == {"11400265": 20, "11400205": 10}
    s["weekly_bonus_claimable"] = False
    assert not plan(s, budget=BUDGET)["actions"]


def test_animal_room_already_at_target_is_not_a_second_quest_at_expiry():
    s = start()
    s.update(capabilities=["upgrade", "claim_task"], rooms={"87500018": {"level": 2, "finish_at": NOW + 900}},
             quests=[{"id": 81001727, "state": "claimable", "progress": 2}])
    result = plan(s, budget=BUDGET)
    assert result["actions"][0]["quest_id"] == 81001727
    assert result["metrics"]["pending_quest_xp"] == 0
    assert result["next_check_at"] == NOW + 900
    s["quests"][0]["state"] = "claimed"
    assert not plan(s, budget=BUDGET)["actions"]


def test_startup_repeats_four_shifts_and_relocates_only_necessary_space():
    s = _starter()
    s["capabilities"].append("withdraw")
    s["capture_outcomes"] = [[dict(uid="w1", id=86700042, state="waiting", leave_at=NOW + 86400)]]
    s["unit_costs"] = {"82900248": 100}
    for item in s["quotes"]:
        item["expires_at"] = NOW + 86400
    result = simulate(s, visits=[NOW + i * 7600 for i in range(5)], budget=BUDGET)
    assert [(m["goods_id"], m["quantity"]) for m in result["actions"] if m["operation"] == "withdraw"] == [
        (82900248, 6), (82900248, 6)]
    assert [m["quest_id"] for m in result["actions"] if m["operation"] == "claim_task"] == [81001582]
    assert result["stock"]["product"] == {"82900247": 20, "82900248": 24}
    assert result["stock"]["train"]["82900248"] == 12
    assert result["flows"]["fatigue"] == 51 and (result["level"], result["xp"]) == (12, 7)
    assert not result["pending"] and not result["stops"]


def test_route_advisory_replans_after_each_arrival_and_does_not_duplicate_live_production():
    s = _starter()
    s["quotes"] = []
    s["research_level"] = 11
    s["workshops"][0]["slots"] = [dict(row=i, column=1, level=1, state="empty", uid="") for i in (1, 2, 3)]
    budget = dict(BUDGET, fatigue=99)
    result = plan(s, budget=budget)
    assert not result["actions"]  # catalog listings have no purchasing authority
    initial = result["supply_routes"][0]
    assert initial["route"] == ["修格里城", BASE]
    assert (initial["travel_fatigue"], initial["production_fatigue"], initial["batches"]) == (65, 34, 17)
    assert initial["workshop_hours"] == [4, 4, 4]
    assert initial["train_inputs"] == {"82900228": 17, "82900244": 17}
    assert initial["workshop_inputs"] == {"82900228": 12, "82900244": 12}
    assert initial["investment"] == 180000 and initial["tickets"] == 1800
    assert initial["guaranteed_total"] == 184 and initial["estimated_net"] is None
    s["quotes"] = [quote(82900165, PORT, 499, 90)]
    direct = next(r for r in supply_routes(s, budget=budget) if r["direct"])
    assert (direct["direct"], direct["batches"], direct["workshop_hours"]) == (84, 8, [4, 4])
    assert direct["route"] == [PORT, "修格里城", BASE] and direct["fatigue"] == 99
    s.update(city="修格里城", train_used=29)
    budget["fatigue"] = 62
    s["stock"]["train"] = {"82900228": 29}
    middle = supply_routes(s, budget=budget)[0]
    assert middle["route"] == [BASE] and [r["goods_id"] for r in middle["purchases"]] == [82900244]
    s.update(city=BASE, at_base=True, train_used=58)
    budget["fatigue"] = 34
    s["stock"]["train"]["82900244"] = 29
    at_base = supply_routes(s, budget=budget)[0]
    assert not at_base["route"] and not at_base["purchases"]
    assert at_base["batches"] == 17
    s["formulas"].append(11400297)
    s["train_recipes"].append(85400146)
    s.update(train_used=160)
    s["stock"]["train"].update({"82900228": 12, "82900244": 12, "82900165": 136})
    budget["fatigue"] = 0
    for j, slot in enumerate(s["workshops"][0]["slots"], 1):
        slot.update(state="running", finish_at=NOW + 14400, count=4, recipe_id=84900040)
        s["stock"]["train"]["82900228"] -= 4
        s["stock"]["train"]["82900244"] -= 4
        s["train_used"] -= 8
        remaining = supply_routes(s, budget=budget)[0]
        assert not remaining["purchases"] and remaining["batches"] == 0
        assert remaining["inputs"].get("82900244", 0) == 12 - j * 4
        assert remaining["pending"] == 16 * j and remaining["finish_at"] == NOW + 14400
    assert remaining["workshop_hours"] == [] and remaining["guaranteed_total"] == 184


def test_mixed_order_end_to_end_from_two_lots_safe_turnover_and_exact_quest_credit():
    s = _starter()
    s["capabilities"] += ["withdraw", "unlock_recipe"]
    s.update(city=BASE, at_base=True, level=12, xp=7, population=3, train_used=58, train_recipes=[85400146],
             people=[dict(id=86700042, state="idle", uid=str(i), leave_at=NOW + 86400) for i in range(1, 4)],
             unlocked_recipes=[84900040], research_level=11, quotes=[], fatigue=65, fatigue_max=99,
             unit_costs={"82900228": 825, "82900244": 401}, quests=[dict(id=81001602, state="active", progress=4)])
    s["workshops"][0]["slots"] = [dict(level=1, uid="", state="empty", row=i, column=1) for i in range(1, 4)]
    s["stock"]["train"] = {"82900228": 29, "82900244": 29}
    result = simulate(s, visits=[NOW + i * 7600 for i in range(8)], budget=BUDGET)
    moves = result["actions"]
    assert (moves[0]["operation"], moves[0]["batches"]) == ("manufacture", 17)
    assert [m["duration_hours"] for m in moves if m["operation"] == "schedule"] == [2] * 6
    assert [m["quantity"] for m in moves if m["operation"] == "deliver"] == [180]
    assert result["flows"]["fatigue"] == 34
    assert result["stock"]["train"]["82900165"] == 4 and result["xp_gain"] == 28
    assert result["stock"]["product"]["82900247"] == 20 and result["stock"]["product"]["82900248"] == 12
    assert not result["pending"] and not result["stops"]
    # A missing material or a missing cost basis cannot green-light a partial manufacture.
    for changes in [dict(unit_costs={}), dict(stock={"train": {"82900228": 28, "82900244": 29}})]:
        assert not plan(dict(s, **changes), budget=BUDGET)["actions"]


def test_replay_arrival_pickups_reduce_bill_and_fuel_uses_a_separate_reservation():
    s = _starter()
    s.update(level=12, xp=7, research_level=11, city="修格里城", fatigue=36, train_used=4,
             unit_costs={"82900228": 0, "82900165": 0}, quotes=[quote(82900228, "修格里城", 718, 77)],
             travel_routes=[dict(origin="修格里城", city=BASE, fatigue=28, coins=12000, duration_seconds=140)])
    s["stock"]["train"] = {"82900228": 1, "82900165": 3}
    s["orders"][0]["owned"] = 3
    r = supply_routes(s, budget=dict(BUDGET, fatigue=63))[0]
    assert r["route"] == [BASE] and r["owned"] == 3 and r["fatigue"] == 62
    assert r["travel_cost"] == 12000 and r["purchases"][0]["purchase_total"] == 21109
    assert [(p["goods_id"], p["quantity"]) for p in r["purchases"]] == [(82900228, 28), (82900244, 29)]
    assert not plan(s, budget=dict(BUDGET, fatigue=63))["actions"]
