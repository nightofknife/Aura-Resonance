"""Area, contract and fleet receipts against exact expansion deltas."""
from copy import deepcopy

import pytest

from plans.resonance_pc.src.services.prison.areas import changed
from plans.resonance_pc.src.services.prison.catalog import load_catalog
from plans.resonance_pc.src.services.prison.planner import plan
from plans.resonance_pc.src.services.prison.recovery import recover_receipt
from plans.resonance_pc.src.services.prison.simulation import Scenario, simulate

NOW = 1798551805


def building():
    return {
        "now": NOW, "account_key": "test-1", "version": load_catalog()["version"],
        "level": 12, "xp": 17, "coins": 9000000, "balance": 1767100, "tickets": 8000,
        "population": 3, "beds": 24, "free_beds": 21, "daily_cost": 900, "power_used": 8200, "power_limit": 18000,
        "workshops": [{"index": w, "slots": [
            {"column": col, "row": row, "level": 1, "uid": "", "state": "running" if w == col == 1 else "empty"}
            for row in range(1, 4) for col in (1, 2)]} for w in (1, 2)],
        "dormitories": [{"index": w, "areas": [1, 2], "unlocked": 2} for w in (1, 2)],
        "quests": [{"id": i, "progress": 0, "state": "active"} for i in (81001647, 81001656)],
        "capabilities": ["claim_task", "work_area", "living_area", "new_workshop", "new_dormitory", "fleet"],
        "stock": {"train": {}, "raw": {}, "product": {}},
    }


def test_verified_expansions_then_claim_increment_once():
    s = building()
    r = plan(s, budget={"coins": 600000})
    assert [(a["operation"], a["room"], a["area"]) for a in r["actions"]] == [
        ("work_area", 2, 3), ("living_area", 1, 3)]
    assert r["metrics"]["estimated_xp"] == 40
    result = simulate(s, visits=[NOW], budget={"coins": 600000})
    assert result["net"] == -600000 and result["xp_gain"] == 40
    assert [a["operation"] for a in result["actions"]] == ["work_area", "claim_task", "living_area", "claim_task"]
    assert result["level"] == 12 and result["xp"] == 57
    assert len(plan(s, budget={"coins": 300000})["actions"]) == 1
    assert not plan(s, budget={"coins": 299999})["actions"]
    assert not plan(dict(s, power_limit=8399), budget={"coins": 3000000})["actions"]
    assert not plan(dict(s, level=60, xp=0), budget={"coins": 9000000})["actions"]


@pytest.mark.parametrize("quest,op,quantity,power", [
    (81001656, "work_area", 1, 300), (81001647, "living_area", 1, 200),
    (81001661, "new_workshop", 2, 600), (81001652, "new_dormitory", 2, 400)])
def test_expansion_payment_needs_independent_room_capacity_and_xp_delta(quest, op, quantity, power):
    s = building()
    s.update(quests=[{"id": quest, "progress": 0, "state": "active"}])
    amount = 300000 * quantity
    action, = plan(s, budget={"coins": amount})["actions"]
    assert action["operation"] == op and action["power"] == power and action["cost"]["coins"] == amount
    sim = Scenario(s, seed=1, fault_rate=0, bonus=False)
    sim.apply(action)
    after = dict(sim.s, now=NOW + 1)
    pending = {"before": s, "action": action, "state": "possibly_sent"}
    assert changed(action, s, after)
    assert recover_receipt(pending, after)["coins_spent"] == amount
    for field in ("power_used", "coins", "xp", "workshops" if op in ("work_area", "new_workshop") else "dormitories"):
        assert not recover_receipt(pending, dict(after, **{field: s[field]})), field
    assert not plan(dict(s, level=1), budget={"coins": amount})["actions"]


def test_no_invention_of_unloaded_or_duplicate_grid_and_fleet():
    s = building()
    s["quests"] = [s["quests"][1]]
    bad = deepcopy(s)
    bad["workshops"][1]["slots"].pop()
    assert not plan(bad, budget={"coins": 9000000})["actions"]
    bad = deepcopy(s)
    bad["workshops"][1]["slots"][1] = bad["workshops"][1]["slots"][0]
    assert not plan(bad, budget={"coins": 9000000})["actions"]
    s.update(quests=[{"id": 81001816, "state": "active"}], rooms={"87500021": {"level": 1}})
    assert not plan(s, budget={"coins": 9000000})["actions"]
    s["fleet_count"] = 0
    assert not plan(s, budget={"coins": 1999999})["actions"]
    move, = plan(s, budget={"coins": 2000000})["actions"]
    assert move["operation"] == "fleet" and move["cost"]["coins"] == 2000000
    pending = {"before": s, "action": move, "state": "possibly_sent"}
    after = dict(s, now=NOW + 5, coins=s["coins"] - 2000000)
    assert recover_receipt(pending, after) is None
    assert recover_receipt(pending, dict(after, fleet_count=1))
    assert not plan(dict(s, fleet_count=1), budget={"coins": 9000000})["actions"]


def test_first_power_room_needs_an_explicit_unbuilt_site():
    s = building()
    s.update(level=1, xp=0, power_used=0, power_limit=0, rooms={},
             capabilities=["claim_task", "upgrade"], quests=[{"id": 81001665, "state": "active", "progress": 0}])
    assert not plan(s, budget={"coins": 10000})["actions"]
    s["rooms"]["87500012"] = {"level": 0, "construction": True, "can_upgrade": True}
    move, = plan(s, budget={"coins": 10000})["actions"]
    assert move["target_level"] == 1 and move["config_id"] == 87400054
    assert move["cost"]["coins"] == 10000 and move["capacity_delta"] == 12000


def test_equipment_bill_does_not_value_an_unknown_stack_or_unverified_source():
    from plans.resonance_pc.src.services.prison.equipment import qualification, track

    tier = load_catalog()["machines"]["train"]["2"]
    stock = dict.fromkeys(tier["materials"], 4)
    s = dict(level=60, level_cap=60, train_recipes=[85400146, 85400147], train_level=1, materials=stock,
             sewing_id=81300331, next_sewing_id=tier["id"],
             sewing_prices=[{"id": int(k), "num": n} for k, n in {**tier["materials"], "11400001": 500000}.items()])
    base = dict(observed={"materials": dict.fromkeys(stock, 0)})
    sweep = dict(status="confirmed", action={"operation": "capture"}, receipt={}, paid=0)
    for bad in (None, dict(sweep, paid=1), dict(sweep, status="pending"), dict(sweep, receipt={"recovered": True})):
        data = deepcopy(base)
        track(data, s, bad)
        assert not qualification(s, data)
    old = dict(observed={"materials": dict.fromkeys(stock, 2)})
    track(old, s, sweep)
    assert not qualification(s, old)
    track(base, s, sweep)
    assert qualification(s, base)["material_costs"] == dict.fromkeys(stock, 0)
    assert not qualification(dict(s, level=30), base)
    assert not qualification(dict(s, sewing_prices=s["sewing_prices"][1:]), base)
    assert not qualification(dict(s, sewing_prices=s["sewing_prices"] + [{"id": 11400005, "num": 1}]), base)
    assert not qualification(dict(s, materials=dict.fromkeys(stock, 1)), base)


def test_train_upgrade_requires_new_machine_plus_all_four_part_debits():
    tier = load_catalog()["machines"]["train"]["2"]
    old = building()
    old.update(train_level=1, sewing_id=81300331, materials=dict.fromkeys(tier["materials"], 4),
               material_costs=dict.fromkeys(tier["materials"], 0))
    action = {"operation": "upgrade_train", "machine_id": 81300381, "target_level": 2,
              "materials": tier["materials"], "material_cost": 0, "cost": {"coins": 500000}}
    pending = {"before": old, "state": "possibly_sent", "action": action}
    new = dict(old, now=NOW+5, train_level=2, sewing_id=81300381, coins=old["coins"]-500000,
               materials={k: 4 - n for k, n in tier["materials"].items()})
    assert recover_receipt(pending, new)
    for key in ("sewing_id", "train_level", "coins", "materials"):
        assert not recover_receipt(pending, dict(new, **{key: old[key]}))
