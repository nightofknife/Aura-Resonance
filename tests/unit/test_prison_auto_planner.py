"""Offline prison economic invariants and reproducible reference scenarios."""
from copy import deepcopy
from fractions import Fraction
import json
from pathlib import Path

import pytest

from plans.resonance_pc.src.services.prison.catalog import (
    advance_level, cumulative_xp, load_catalog, validate_catalog,
)
from plans.resonance_pc.src.services.prison.model import available_budget
from plans.resonance_pc.src.services.prison.optimizer import best_subset, train_subsets
from plans.resonance_pc.src.services.prison.planner import plan
from tools.build_prison_economy import serialize

FOUR = (86900026, 86900100, 86900062, 86900097)
EIGHT = (86900057, 86900050, 86900049, 86900043, 86900048, 86900027, 86900022, 86900021)


def sample():
    return {
        "now": 1798551805, "version": "1.7.975", "level": 11, "xp": 67, "coins": 3_000_000,
        "tickets": 7200, "warrants": 109, "clarity": 294, "fatigue": 0, "fatigue_max": 896,
        "power_used": 7950, "power_limit": 17400, "balance": 1768000, "daily_cost": 0,
        "stock": {"product": {"82900248": 12, "82900247": 20}, "raw": {}, "train": {}},
        "rooms": {str(i): {"level": n, "finish_at": 0}
                  for i, n in [(87500012, 9), (87500018, 1), (87500004, 1), (87500010, 11)]},
        "quests": [{"id": i, "state": "claimable" if i == 81001601 else "active"}
                   for i in [81001601, 81001668, 81001727, 81001777]],
        "capabilities": ["upgrade", "claim_task"],
    }


def test_catalog_matches_native_sources_and_warehouse_mapping():
    d = load_catalog()
    assert json.loads(serialize(d)) == d
    assert d["source_sha256"]["PrisonFactory.bin"].startswith("57e7dbc5c58d")
    assert len(d["quest_roots"]) == 21
    assert sum(len(q["next"]) for q in d["quests"].values()) == 239
    assert sum(q["tickets"] for q in d["quests"].values()) == 248000
    assert d["quests"]["81001821"]["target"] == 100 and d["quests"]["81001821"]["num"] == 50
    assert len({row["recipe_id"] for row in d["train"].values()}) == 46
    assert sum(row["weight"] is not None for row in d["orders"].values()) == 111
    assert [k for k, r in d["train"].items() if r["conflict"]] == ["85400199"]
    assert d["goods"]["82900247"]["runtime_id"] == "113"
    assert sum(len(r["levels"]) for r in d["rooms"].values()) == 240
    assert sum(r["coins"] for r in d["machines"]["prison"].values()) == 1650000
    assert d["procurement"]["86900001"]["duration_seconds"] == 7200
    assert d["recipes"]["84900042"]["cycles"] == [2, 4, 8]
    assert len({x["goods_id"] for x in d["market"].values()}) < len(d["market"])
    assert d["weekly"]["86900006"]["coins"] * 20 + d["weekly"]["86900006"]["tail"]["coins"] == 1616760
    assert d["weekly"]["86900006"]["xp"] * 20 + d["weekly"]["86900006"]["tail"]["xp"] == 375
    assert d["orders"]["86900057"]["required"] == 30
    assert [r["batch"] for r in d["weekly"].values() if r["goods_id"] == 82900233] == [30]


@pytest.mark.parametrize("section,key,field,value", [
    ("quests", "81001581", "next", [999]), ("quests", "81001581", "next", [81001581]),
    ("recipes", "84900042", "period_seconds", 60), ("recipes", "84900042", "inputs", {"82900248": 1}),
    ("orders", "86900026", "goods_id", 1), ("weekly", "86900006", "total", 1210),
    ("train", "85400199", "conflict", False), ("levels", "60", "threshold", 48710),
    ("procurement", "86900001", "duration_seconds", 120),
])
def test_drift_is_detected_with_a_useful_section(section, key, field, value):
    data = deepcopy(load_catalog())
    data[section][key][field] = value
    with pytest.raises(ValueError, match=section):
        validate_catalog(data)


def test_xp_thresholds_and_rollover():
    assert [cumulative_xp(level, 0) for level in [1, 11, 12, 20, 59, 60]] == [0, 660, 800, 2640, 44440, 46540]
    assert advance_level(11, 55, 10) == (11, 65)
    assert advance_level(11, 65, 2) == (11, 67)
    assert advance_level(11, 67, 80) == (12, 7)
    assert advance_level(11, 67, 1913) == (20, 0)
    assert advance_level(59, 2099, 1000) == (60, 0)


def test_replay_first_claim_then_incremental_builds_at_known_prices():
    snapshot = sample()
    before = deepcopy(snapshot)
    result = plan(snapshot, budget={"coins": 655000})
    assert result == plan(snapshot, budget={"coins": 655000})
    assert before == snapshot
    assert result["phase"] == "leveling"
    actions = result["actions"]
    assert actions[0]["quest_id"] == 81001601
    assert [a["config_id"] for a in actions[1:]] == [87400149, 87400098, 87400033]
    assert actions[3]["not_before"] == snapshot["now"] + 900
    assert sum(a["cost"]["coins"] for a in actions) == 655000
    assert sum(a.get("power_delta", 0) for a in actions) == 200
    assert sum(a.get("capacity_delta", 0) for a in actions) == 600
    m = result["metrics"]
    assert (m["estimated_xp"], m["estimated_tickets"], m["estimated_net"]) == (80, 1600, -655000)
    assert (m["xp_to_12"], m["xp_to_20"], m["xp_to_cap"]) == (73, 1913, 45813)
    assert (m["projected_level"], m["projected_xp"]) == (12, 7)
    snapshot["quests"][0]["state"] = "claimed"
    snapshot["xp"] = 77
    assert plan(snapshot, budget={"coins": 55000})["actions"][0]["room_id"] == 87500012
    assert not plan(snapshot, budget={"coins": 54999})["actions"]
    snapshot["xp"] = 138
    snapshot["quests"][0]["state"] = "claimable"
    assert len(plan(snapshot, budget={"coins": 655000})["actions"]) == 1


def test_mismatched_preview_budget_and_ongoing_construction_cannot_be_spent_twice():
    snapshot = sample()
    snapshot["quests"].pop(0)
    snapshot["rooms"]["87500012"]["preview"] = {"coins": 55001, "tickets": 0, "target_level": 10}
    snapshot["rooms"]["87500018"]["finish_at"] = snapshot["now"] + 550
    result = plan(snapshot, budget={"coins": 655000})
    assert result["next_check_at"] == snapshot["now"] + 550
    assert not result["actions"]
    snapshot.update(level=60, xp=0)
    assert plan(snapshot, budget={"coins": 655000})["phase"] == "profit"
    assert not plan(snapshot, budget={"coins": 655000})["actions"]
    snapshot["level_cap"] = 61
    assert plan(snapshot, budget={"coins": 655000})["phase"] == "leveling"


def test_fatigue_is_used_not_remaining_and_unknown_only_permits_zero():
    s = sample()
    limits = {"coins": s["coins"], "fatigue": 1200}
    assert available_budget(s, limits)["fatigue"] == 896
    s.update(fatigue=873, reserved={"fatigue": 10}, pending_transfers=1900, balance=0, daily_cost=500)
    result = available_budget(s, limits)
    assert result["fatigue"] == 13 and result["coins"] == s["coins"] - 2400
    s["fatigue"] = None
    assert available_budget(s, limits)["fatigue"] == 0


def _cases(order_ids, tier, daily_cost, **kwargs):
    prices = {int(k): Fraction(r["price"] * 105, 100) for k, r in load_catalog()["goods"].items()}
    return train_subsets(order_ids, tier=tier, daily_cost=daily_cost, unit_costs=prices, **kwargs)


def test_documented_subsets_and_shared_inventory_against_every_independent_row():
    # The developer handbook embeds all rows generated in the original investigation.
    html = Path("docs/developer-guide/resonance-pc-prison-data.html").read_text(encoding="utf-8")
    reference, _ = json.JSONDecoder().raw_decode(html[html.index('{"tabs":'):])
    four, eight = _cases(FOUR, 1, 1200), _cases(EIGHT, 3, 6000)
    for output, expected in [(four, reference["options"]), (eight, reference["late"])]:
        assert len(output) == len(expected)
        for row, example in zip(output, expected):
            assert (row["mask"], row["fatigue"], row["net"]) == (example["mask"], example["f"], example["net"])
    assert (four[-1]["fatigue"], four[-1]["net"], four[-1]["xp"]) == (166, 337900, 68)
    assert four[-1]["surplus"][82900165] == 4
    assert best_subset(four, fatigue=40)["net"] == 76920
    assert best_subset(four, fatigue=60)["net"] == 129071
    paid = _cases(FOUR, 1, 1200, buy_books=(82900253, 82900165))
    assert best_subset(paid, fatigue=60)["net"] == 115979
    assert best_subset(paid, fatigue=60, xp_needed=73)["net"] == -350929
    for fatigue, tools, spent, net in [(80, 24, 77, 412958), (84, 24, 84, 489271), (84, 0, 57, 229214)]:
        winner = best_subset(eight, fatigue=fatigue, available={82900273: 36, 82900242: tools})
        assert (winner["fatigue"], winner["net"]) == (spent, net)


def test_native_projection_and_unit_capacity_must_match_the_economic_catalog():
    from tools.build_prison_economy import verify_bridge_projection

    catalog = deepcopy(load_catalog())
    verify_bridge_projection(catalog)
    catalog["goods"]["82900165"]["space"] = 2
    with pytest.raises(ValueError, match="slot accounting"):
        verify_bridge_projection(catalog)
    del catalog["goods"]["82900165"]
    with pytest.raises(ValueError, match="82900165"):
        verify_bridge_projection(catalog)
