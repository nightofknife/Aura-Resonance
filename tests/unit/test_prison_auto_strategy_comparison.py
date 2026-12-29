"""Independent totals for the paired offline campaign. No game or profile."""
from collections import Counter
from copy import deepcopy
import json

import pytest

from plans.resonance_pc.src.services.prison.planner import plan
from plans.resonance_pc.src.services.prison.simulation import POLICIES, Scenario, simulate
from tools.compare_prison_strategies import MONDAY, WEEK, market_case, summarize, weekly_case


@pytest.mark.parametrize("level", [20, 60])
def test_combined_tail_three_full_weeks_match_all_native_receipts(level):
    fixture = weekly_case(level, ordinary=False)
    # Keep JSON round trips in the test so the saved schedule is executable.
    result = simulate(**json.loads(json.dumps(fixture)))
    flows = result["flows"]
    assert flows["accepted"] == flows["fulfilled"] == 9
    assert flows["weekly_batches"] == 180 and flows["weekly_units"] == 10800
    assert flows["weekly_resets"] == 2 and flows["expired"] == 0
    assert flows["weekly_batch_income"] == 3 * 5319600
    assert flows["weekly_tail_income"] == 3 * 204600
    assert flows["income"] == 3 * 5524200
    assert flows["tickets_earned"] == 3 * 53750
    assert flows["weekly_bonuses"] == 3
    assert result["items_earned"] == {"11400265": 60, "11400205": 30}
    assert result["net"] == 3658800
    assert result["reconciliation_difference"] == 0
    assert result["peak_storage"] == {"product": 1000, "raw": 1000, "train": 1600}
    assert result["ending_stock_cost"] == result["ending_work_cost"] == 0
    assert (result["level"], result["xp"], result["xp_gain"]) == (
        (27, 285, 3225) if level == 20 else (60, 0, 0))
    moves = result["actions"]
    assert not any(m["operation"] == "weekly_claim" for m in moves)
    for w in range(3):
        week = [m for m in moves if MONDAY + w * WEEK <= m["time"] < MONDAY + (w + 1) * WEEK]
        assert len(week) == 64 and week[-1]["operation"] == "weekly_bonus"
        assert week[-1]["time"] - week[0]["time"] == 1800
        for oid, base, tail in [(86900006, 77844, 59880), (86900007, 87750, 67500), (86900008, 100386, 77220)]:
            contract = [m for m in week if m.get("order_id") == oid]
            assert contract[0]["operation"] == "weekly_accept" and not contract[0].get("reward")
            assert [a["progress"] for a in contract[1:]] == list(range(0, 1200, 60))
            assert [a["reward"]["coins"] for a in contract[1:]] == [base] * 19 + [base + tail]


def test_no_stale_bonus_or_duplicate_tail_after_rollover():
    snapshot = weekly_case(60)["snapshot"]
    snapshot.update(weekly_completed=3, weekly_bonus_claimable=True, weekly=[])
    sim = Scenario(snapshot, seed=2, fault_rate=0, bonus=False)
    bonus = plan(snapshot, budget={})["actions"][0]
    sim.apply(bonus)
    with pytest.raises(ValueError, match="重复"):
        sim.apply(bonus)
    sim.advance(MONDAY + WEEK)
    assert not sim.s["weekly_bonus_claimable"] and not sim.s["weekly_completed"]
    assert sim.report()["items_earned"] == {"11400205": 10, "11400265": 20}
    snapshot = weekly_case(20, ordinary=False)["snapshot"]
    snapshot["weekly"] = [dict(snapshot["weekly"][0], progress=1140, state="accepted")]
    last = plan(snapshot, budget={})["actions"][0]
    assert last["reward"]["coins"] == 137724
    sim = Scenario(snapshot, seed=0, fault_rate=0, bonus=False)
    with pytest.raises(ValueError, match="尾奖"):
        sim.apply(dict(last, reward={"xp": 15, "tickets": 750, "coins": 77844}))
    sim.apply(last)
    with pytest.raises(ValueError, match="批数"):
        sim.apply(last)
    assert sim.report()["flows"]["fulfilled"] == 1


@pytest.mark.parametrize("level", [20, 60])
def test_ordinary_order_does_not_preempt_a_fully_funded_weekly_contract(level):
    s = weekly_case(level)["snapshot"]
    r = simulate(s, visits=[s["now"]], budget={})
    assert r["flows"]["fulfilled"] == 3 and r["flows"]["weekly_bonuses"] == 1
    assert not any(m["operation"] == "deliver" for m in r["actions"])
    assert r["xp_gain"] == (1075 if level == 20 else 0)


@pytest.mark.parametrize("policy", POLICIES)
def test_market_pair_identical_inputs_fresh_stack_and_integer_conservation(policy):
    fixture = market_case(17)
    untouched = deepcopy(fixture)
    first = simulate(**fixture, policy=policy)
    assert fixture == untouched
    assert first == simulate(**fixture, policy=policy)
    assert first["reconciliation_difference"] == 0
    assert first["flows"]["weekly_resets"] == 2 and not first["stops"]
    assert first["peak_storage"]["train"] <= fixture["snapshot"]["train_limit"]
    assert not any(m.get("projection") for m in first["actions"])
    if policy != "daily":
        assert first["flows"]["sell_tax"] > 0
        assert first["flows"]["fatigue"] <= 18 * 16
        assert first["net_per_100_fatigue"] == round(first["net"] * 100 / first["flows"]["fatigue"], 2)
        for move in first["actions"]:
            if move["operation"] != "sell":
                continue
            current = fixture["observations"][str(move["time"])]
            quote, = (r for r in current["quotes"] if r["goods_id"] == move["goods_id"])
            assert move["unit_price"] == quote["on_stock"]["unit_price"]
    assert summarize("sales", policy, [first])["median_net"] == first["net"]


def test_single_contract_and_joint_planner_both_charge_daily_fees_and_differentiate_shared_inputs():
    fixture = market_case(0)
    rows = {policy: simulate(policy=policy, **fixture) for policy in POLICIES}
    assert {r["flows"]["daily_fees"] for r in rows.values()} == {17 * 1200}
    assert {r["opening_stock_cost"] for r in rows.values()} == {rows["planner"]["opening_stock_cost"]}
    for result in rows.values():
        used = Counter()
        for move in result["actions"]:
            if move["operation"] == "manufacture":
                used.update(move["inputs"])
        assert used["82900244"] <= 62
        assert used["82900228"] <= 38
        assert used["82900245"] <= 35
        assert result["funds_delta"] + result["ending_stock_cost"] - result["opening_stock_cost"] == result["net"]
    assert len({r["net"] for r in rows.values()}) > 1


def test_same_state_decision_audit_does_not_change_the_execution_path():
    fixture = market_case(5)
    control = simulate(policy="planner", **fixture)
    result = simulate(policy="planner", audit_single=True, **fixture)
    checks = result.pop("decision_checks")
    assert result == control
    assert len(checks) == len(result["actions"]) + len(fixture["visits"])
    assert all(x["joint"] >= x["single"] and not x["truncated"] for x in checks)
    assert any(x["joint"] > x["single"] for x in checks)
    assert checks[-1]["actions_before"] == len(result["actions"])
