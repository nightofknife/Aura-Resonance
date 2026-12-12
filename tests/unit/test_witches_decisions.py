"""Offline route, policy and progress invariants. No client or running bridge is needed."""

import asyncio

import pytest

from packages.resonance_desktop.independent_progress import independent_view
from packages.resonance_shared.witches_strategy import BOSS_TARGETS, normalize_witches_strategy, witches_catalog
from plans.resonance_pc.src.actions._witches_decisions import Parade, boss_decision
from plans.resonance_pc.src.actions._witches_route import plan_move
from plans.resonance_pc.src.actions.witches_pc_actions import _Run, _Stop
from plans.resonance_pc.src.services.input_bridge_service import _witches_preferences


def _fork():
    layout = {
        10: [10, 88800530, 0, 0, 17, 2, [11, 12, 13]],
        11: [11, 88800504, 0, 0, 18, 1, [14]],
        12: [12, 88800453, 0, 0, 18, 2, [14]],
        13: [13, 88800496, 0, 0, 18, 3, [14]],
        14: [14, 88800530, 0, 0, 19, 2, [15]],
        15: [15, 88800531, 0, 0, 20, 1, []],
    }
    rows = [dict(id=i, index=i-10, action="move", floor=18, order=i-10, event_id=layout[i][1])
            for i in (11, 12, 13)]
    return layout, dict(kind="board", joined=True, floor=17, order=2, grid_id=10, coin=100, rows=rows,
                        energy=30, stamina=15, seals=[], book_ids=[], wearing_ids=[], map=list(layout.values()))


def test_route_priorities_respect_budget_and_require_a_real_clickable_row():
    layout, s = _fork()
    assert plan_move(s, layout, False).move is s["rows"][0]
    plan = plan_move(s, layout, False, ["chain", "book"])
    assert plan.move is s["rows"][1] and plan.path == (12, 14, 15)
    assert plan.options[1]["selected"] and plan.options[1]["rank"] == 2
    assert plan.options[2]["energy"] == 60 and not plan.options[2]["reachable"]
    s["extra_moves"] = [s["rows"].pop(1)]
    s["rows"].append(dict(action="open_bag", available=[11401258]))
    plan = plan_move(s, layout, False, ["book"])
    assert plan.arm_lantern and plan.move is None
    assert plan.options[1]["extra"] and plan.options[1]["selected"]
    s["rows"].pop()
    assert plan_move(s, layout, False, ["book"]).move is s["rows"][0]


def test_dead_end_cannot_win_and_gate_energy_is_reserved():
    layout, s = _fork()
    layout[12][6] = []
    layout[14][1] = 88800494
    plan = plan_move(s, layout, False, ["book", "chain"])
    assert plan.path == (11, 14, 15) and plan.energy == 20
    assert plan.options[1]["energy"] is None and not plan.options[1]["reachable"]
    assert plan.options[2]["energy"] == 80 and not plan.options[2]["reachable"]
    s["energy"] = 0
    assert plan_move(s, layout, False, ["chain"]).energy == 20
    layout[14][6] = []
    assert plan_move(s, layout, False).move is None


def test_route_progress_does_not_anticipate_arrival_or_overwrite_old_events():
    layout, s = _fork()
    run = _Run("run", None, None, "local")
    run.configure({"route_priority": ["book"]})
    run.observe(s)
    row = run.decide(s)
    run.submitted(s, row)
    assert run.parade.record(s, row, run.plan, layout, run.metrics, "")
    first = asyncio.run(run.report("巡游"))
    fork = first["parade"]["fork"]
    assert fork["target"] == 12 and not first["parade"]["arrived"]
    assert first["parade"]["visited"][-1]["floor"] == 17
    assert "优先级 #1" in first["decision"]["reason"]
    assert "本步选择" in str(independent_view("witches", first, inputs={}, state="running"))
    run.observe({**s, "grid_id": 12, "floor": 18})
    second = asyncio.run(run.report("到达"))
    assert second["parade"]["arrived"] and len(second["parade"]["visited"]) == 2
    assert not first["parade"]["arrived"] and len(first["parade"]["visited"]) == 1


@pytest.mark.parametrize("target", BOSS_TARGETS)
def test_boss_threshold_uses_high_water_mark_and_never_resets_on_resume(target):
    strategy = normalize_witches_strategy({"boss_target": target, "boss_mode": "target", "boss_attempts": 2})
    s = dict(kind="battle_victory", boss_times=2, damage=target-1)
    assert boss_decision(strategy, s, {}, 0)[0]
    assert not boss_decision(strategy, s, {"damage": target}, 0)[0]
    assert not boss_decision(strategy, {**s, "boss_times": 1, "kind": "enemy"}, {}, 0)[0]
    assert not boss_decision(strategy, {**s, "kind": "battle_retry_confirm"}, {}, 1)[0]
    assert not boss_decision(strategy, {**s, "kind": "battle_defeat", "damage": target}, {}, 0)[0]


def test_single_attempt_exits_normally_and_resuming_cannot_trigger_another_battle():
    run = _Run("run", None, None, "")
    run.configure({"boss_attempts": 1})
    retry = dict(action="battle_retry", id=20103705)
    leave = dict(action="battle_next", id=20103705)
    s = dict(is_boss=True, rows=[retry, leave], kind="battle_victory", boss_times=2)
    run.scene = s["kind"]
    assert run.decide(s) == leave
    run.scene = "battle_retry_confirm"
    with pytest.raises(_Stop, match="boss_limit_reached"):
        run.decide({**s, "kind": run.scene, "rows": [dict(action="confirm_battle_retry", id=20103705)]})


def test_book_and_flame_choices_are_observations_and_preview_is_not_a_commit():
    catalog = witches_catalog()
    strategy = normalize_witches_strategy({"book_priority": [60200106], "blocked_books": [60200106]})
    panel = _witches_preferences(strategy)["strategy"]
    assert "boss_target" not in panel and "route_priority" not in panel
    assert panel["book_priority"] == [60200106] and panel["blocked_books"] == [60200106]
    parade = Parade(strategy, catalog)
    book = dict(action="select_book", id=60200106, blocked=True, priority_rank=1)
    s = dict(seals=[11401249]*3+[11401241], book_ids=[], wearing_ids=[], rows=[book], book_candidates=[book],
             book_layout=[], preview_layout=[{"id": 60200106}], incoming_seal=11401249)
    parade.observe(s)
    assert parade.state["preview"] and not s["book_layout"]
    assert parade.record(s, book, None, {}, {}, "")
    assert "仅入库" in parade.current["choices"][0]["detail"]
    assert parade.record(s, {"action": "select_seal", "id": 4}, None, {}, {}, "")
    assert parade.current["after"] == [11401249]*4 and s["seals"][-1] == 11401241
    assert len(parade.history) == 1
    assert not parade.record(s, {"action": "confirm_seal", "id": 4}, None, {}, {}, "")
