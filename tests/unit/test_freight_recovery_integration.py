"""Offline freight orchestration contracts; no game, GUI or backend execution."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import threading
from types import MethodType, SimpleNamespace

import pytest
import numpy as np

from packages.aura_core.api import ACTION_REGISTRY, ActionDefinition
from packages.aura_core.context.execution import ExecutionContext
from packages.aura_core.engine import ExecutionEngine
from packages.aura_core.scheduler import operation_scope
from packages.aura_core.scheduler.cancellation import (
    clear_task_cancel, has_pending_sync_actions,
)
from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as trade
from packages.resonance_desktop.logic import TradeProgressState, reduce_trade_progress
from tests.unit.test_resonance_pc_sparkling_water_trade import (
    harness as trade_harness, routes, run_full, scripted_planner, segmented_plan, snapshot,
)


CALL_RECOVERY_ACTION = trade._call_recovery_action


class MemoryStore:
    def __init__(self):
        self.reads = []
        self.document = snapshot(remaining=2)

    def read(self, *, file):
        assert file == "user-info.json"
        self.reads.append(file)
        return deepcopy(self.document)


@pytest.fixture
def recovery_runtime(monkeypatch):
    calls = []
    state = {"fatigue": 300}
    context = SimpleNamespace(data={})
    store = MemoryStore()
    package = SimpleNamespace(package=SimpleNamespace(canonical_id="@test/recovery"))
    engine = SimpleNamespace(state_store=object(), services={}, orchestrator=SimpleNamespace(
        loaded_package=package, resolve_service=lambda key: store,
    ))

    engine.bind_execution = MethodType(ExecutionEngine.bind_execution, engine)

    def register(name, function, dependencies=None):
        definition = ActionDefinition(
            func=function, name=name, read_only=False, public=True,
            service_deps=dependencies or {}, plugin=package,
        )
        monkeypatch.setitem(ACTION_REGISTRY._actions_by_fqid, definition.fqid, definition)

    def refresh(stages, profile_sections, context, engine):
        assert context is runtime.context and engine is runtime.engine
        calls.append(("refresh", {"stages": stages, "profile_sections": profile_sections}))
        assert stages == ["profile"] and profile_sections == ["fatigue"]
        return deepcopy(state.get("refresh_result", {
            "status": {"fatigue": {"current": state.get("fatigue_source", {}).get("current_fatigue", state["fatigue"]), "max": 1000}},
            "metadata": {"persisted": True, "executed_profile_sections": ["fatigue"]},
        }))

    def go_main():
        calls.append(("go_main", {}))
        return state.get("main_result", {"success": True, "page_state": "city_main"})

    def open_panel(**params):
        assert params == {}
        calls.append(("open_panel", params))
        return deepcopy(state.get("panel_result", {"success": True, "page_state": "city_panel"}))

    register("resonance_pc.player_data_refresh", refresh)
    register("resonance_pc.go_city_main_direct", go_main)
    register("resonance_pc.open_city_panel_from_main", open_panel)
    runtime = SimpleNamespace(calls=calls, state=state, context=context, engine=engine,
                              store=store, register=register)
    return runtime


@pytest.fixture
def freight(trade_harness, recovery_runtime, monkeypatch):
    operations, state = trade_harness
    runtime = recovery_runtime
    runtime.state["fatigue_source"] = state
    state["local_quota"] = 2
    monkeypatch.setattr(trade, "_call_recovery_action", CALL_RECOVERY_ACTION)
    from plans.resonance_pc.src.actions._player_data_persistence import load_pc_user_info
    from packages.aura_core.engine.execution_facade import ExecutionFacade
    monkeypatch.setattr(trade, "load_pc_user_info", load_pc_user_info)
    planned = {"route": routes()}
    planner_calls = []

    def planner(**kwargs):
        planner_calls.append(kwargs)
        return scripted_planner(planned["route"])(**kwargs)

    async def drink(**kwargs):
        result = await state["drink"](**kwargs)
        runtime.store.document["recovery"]["sparkling_water"]["remaining_free_uses"] = state["local_quota"]
        return result

    async def child_task(facade, task_ref, params, **kwargs):
        assert facade._engine is runtime.engine
        runtime.calls.append(("consume", {"task_ref": task_ref, **deepcopy(params)}))
        return await state["bento"](task_ref, params)

    monkeypatch.setattr(ExecutionFacade, "run_task", child_task)
    monkeypatch.setattr(trade, "resonance_pc_drink_sparkling_water_from_city_panel", drink)
    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", planner)

    def run(**kwargs):
        args = dict(auto_sparkling_water=False, auto_bento=True,
                    bento_priority=["work_meals"],
                    recovery_snapshot=None, context=runtime.context, engine=runtime.engine,
                    persistent_data=runtime.store, fatigue_budget=900)
        args.update(kwargs)
        return run_full(**args)

    return SimpleNamespace(run=run, operations=operations, state=state,
                           runtime=runtime, planned=planned, planner_calls=planner_calls)


@pytest.mark.parametrize("page", ["city_main", "city_panel"])
def test_fatigue_only_registered_action_from_confirmed_pages(recovery_runtime, page):
    runtime = recovery_runtime
    result = asyncio.run(trade._refresh_recovery_fatigue(
        page_state=page, context=runtime.context, engine=runtime.engine,
    ))
    assert result == 300
    expected = [("refresh", {"stages": ["profile"], "profile_sections": ["fatigue"]})]
    assert runtime.calls == ([("go_main", {})] if page == "city_panel" else []) + expected
    assert runtime.store.reads == []


@pytest.mark.parametrize("page", ["unknown", "exchange", ""])
def test_unknown_page_rejected_before_any_recovery_action(recovery_runtime, page):
    runtime = recovery_runtime
    with pytest.raises(Exception) as error:
        asyncio.run(trade._refresh_recovery_fatigue(
            page_state=page, context=runtime.context, engine=runtime.engine,
        ))
    assert error.value.code == "recovery_invalid_start_page"
    assert runtime.calls == []


def test_failed_main_restore_stops_before_refresh(recovery_runtime):
    runtime = recovery_runtime
    runtime.state["main_result"] = {"success": False, "page_state": "unknown"}
    with pytest.raises(Exception) as error:
        asyncio.run(trade._refresh_recovery_fatigue(
            page_state="city_panel", context=runtime.context, engine=runtime.engine,
        ))
    assert error.value.code == "recovery_main_not_restored"
    assert runtime.calls == [("go_main", {})]


@pytest.mark.parametrize("change", [
    {"metadata": {"persisted": False, "executed_profile_sections": ["fatigue"]}},
    {"metadata": {"persisted": True, "executed_profile_sections": ["fatigue", "work_meals"]}},
    {"status": {"fatigue": {"current": True, "max": 856}}},
])
def test_invalid_water_refresh_never_reads_inventory(recovery_runtime, change):
    runtime = recovery_runtime
    runtime.state["refresh_result"] = {
        "status": {"fatigue": {"current": 300, "max": 856}},
        "metadata": {"persisted": True, "executed_profile_sections": ["fatigue"]},
        **change,
    }
    with pytest.raises(Exception) as error:
        asyncio.run(trade._refresh_recovery_fatigue(
            page_state="city_main", context=runtime.context, engine=runtime.engine,
        ))
    assert error.value.code == "recovery_fatigue_invalid"
    assert [name for name, _ in runtime.calls] == ["refresh"]
    assert runtime.store.reads == []


def finish(result):
    return asyncio.run(trade.resonance_pc_finish_auto_cycle_trade(trade_result=result))


def test_bento_bound_task_runs_after_trade_and_before_departure(freight):
    freight.state.update(current_fatigue=701, travel_costs=[0, 0])
    result = freight.run()
    assert result["success"] is True and result["page_state"] == "city_main"
    assert freight.operations.index("trade:0") < freight.operations.index("bentos") < freight.operations.index("travel:0")
    assert freight.operations.count("bentos") == 1 and freight.operations.count("final_sale") == 1
    assert "bento_pending" not in result and "bento_progress_checkpoint" not in result
    child = next(values for name, values in freight.runtime.calls if name == "consume")
    assert child == {"task_ref": "tasks:bento_consumption_pc.yaml:bento_consumption_pc",
                     "eat_work_meals": True, "eat_love_bentos": False,
                     "bento_priority": ["work_meals"], "bento_start_threshold": 700,
                     "bento_stop_threshold": 200}
    assert result["bento_consumption"]["final_fatigue"] == 161
    assert result["bento_consumption"]["consumed_count"] == 9


def test_water_precedes_bento_and_bento_uses_fresh_post_water_fatigue(freight):
    freight.state.update(current_fatigue=801, travel_costs=[0, 0])
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot(),
                         sparkling_water_start_threshold=700, sparkling_water_stop_threshold=500)
    assert result["success"]
    assert freight.operations.index("water:岚心城:2") < freight.operations.index("bentos")
    rows = result["recovery_events"]
    first = next(row for row in rows if row["bento_consumption"]["triggered"])
    assert first["initial_fatigue"] == 801
    assert first["sparkling_water"]["final_fatigue"] == 701
    assert first["bento_consumption"]["initial_fatigue"] == 701


def test_water_that_reaches_below_bento_start_skips_bentos(freight):
    freight.state.update(current_fatigue=701, travel_costs=[0, 0])
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot(),
                         sparkling_water_start_threshold=500, sparkling_water_stop_threshold=450)
    assert result["success"] and "bentos" not in freight.operations
    assert result["sparkling_water"]["completed_count"] == 2
    assert result["final_fatigue"] is None


def test_medicine_follows_bento_and_counts_batch_units_across_stops(freight, monkeypatch):
    freight.state.update(current_fatigue=940, travel_costs=[400, 0])
    calls = []

    def medicate(*, current, stop, limits, **kwargs):
        calls.append((current, stop, limits))
        freight.operations.append("medicine")
        final = current - 200
        freight.state["current_fatigue"] = final
        return {"success": True, "status": "completed", "page_state": "city_main", "final_fatigue": final,
                "items": [{"medicine_id": "gum", "name": "提神口香糖", "count": 2,
                           "confirmed": True, "before": current, "after": final}]}

    monkeypatch.setattr(trade, "consume_fatigue_medicine", medicate)
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot(),
                         sparkling_water_start_threshold=800, sparkling_water_stop_threshold=700,
                         bento_start_threshold=800, bento_stop_threshold=700,
                         use_fatigue_medicine=True, fatigue_medicine_limits={"gum": 2})
    assert result["success"]
    assert calls == [(660, 100, {"lollipop": 0, "gum": 2, "cactus": 0})]
    actions = freight.operations
    assert actions.index("trade:0") < actions.index("water:岚心城:2") < actions.index("bentos")
    assert actions.index("bentos") < actions.index("medicine") < actions.index("travel:0")
    first, second = result["recovery_events"]
    assert first["checked_order"] == ["sparkling_water", "bento", "fatigue_medicine"]
    assert second["fatigue_medicine"]["reason"] == "fatigue_medicine_limit_reached"
    assert result["fatigue_medicine_use_count"] == 2
    assert result["fatigue_medicine_used"] == [{"name": "提神口香糖", "count": 2}]


@pytest.mark.parametrize("unreadable", [False, True])
def test_only_medicine_uses_profile_reading_with_or_without_departure_ocr(freight, monkeypatch, unreadable):
    freight.state.update(current_fatigue=610, travel_costs=[0, 0],
                         departure_observations={0: None} if unreadable else {})
    calls = []

    def medicate(*, current, **kwargs):
        calls.append(current)
        freight.state["current_fatigue"] = 100
        return {"success": True, "status": "completed", "page_state": "city_main", "final_fatigue": 100,
                "items": [{"medicine_id": "gum", "name": "提神口香糖", "count": 1,
                           "confirmed": True, "before": current, "after": 100}]}

    monkeypatch.setattr(trade, "consume_fatigue_medicine", medicate)
    result = freight.run(auto_bento=False, use_fatigue_medicine=True, fatigue_medicine_limits={"gum": 1})
    assert result["success"]
    assert calls == [610]
    assert profile_refresh_count(freight) == (2 if unreadable else 1)
    assert result["fatigue_medicine_use_count"] == 1
    assert all(event["phase"] == "pre_departure" for event in result["recovery_events"])


def test_a_confirmed_batch_only_deducts_its_own_medicine(freight, monkeypatch):
    freight.state.update(current_fatigue=800, travel_costs=[300, 0])
    seen = []

    def medicate(*, current, limits, **kwargs):
        seen.append(limits.copy())
        key, dose = ("lollipop", 60) if len(seen) == 1 else ("gum", 100)
        final = current - 2 * dose
        freight.state["current_fatigue"] = final
        return {"success": True, "status": "completed", "page_state": "city_main", "final_fatigue": final,
                "items": [{"medicine_id": key, "count": 2, "confirmed": True, "before": current, "after": final}]}

    monkeypatch.setattr(trade, "consume_fatigue_medicine", medicate)
    result = freight.run(auto_bento=False, use_fatigue_medicine=True,
                         fatigue_medicine_limits={"lollipop": 2, "gum": 2, "cactus": 1})
    assert result["success"] and result["fatigue_medicine_use_count"] == 4
    assert seen == [{"lollipop": 2, "gum": 2, "cactus": 1}, {"lollipop": 0, "gum": 2, "cactus": 1}]
    assert result["fatigue_medicine_used"] == [{"name": "提神棒棒糖", "count": 2}, {"name": "提神口香糖", "count": 2}]


def test_only_bento_threshold_met_after_trade_does_not_wait_for_water(freight):
    freight.state.update(current_fatigue=550, travel_costs=[300, 0])
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot(),
                         sparkling_water_start_threshold=900, sparkling_water_stop_threshold=100)
    assert result["success"]
    assert not any(op.startswith("water:") for op in freight.operations)
    assert freight.operations.index("travel:0") < freight.operations.index("trade:1") < freight.operations.index("bentos") < freight.operations.index("travel:1")
    arrival = next(row for row in result["recovery_events"] if row["phase"] == "pre_departure" and row["city_index"] == 1)
    assert arrival["initial_fatigue"] == 850
    assert arrival["initial_fatigue_source"] == "profile"
    assert arrival["bento_consumption"]["initial_fatigue"] == 850
    assert arrival["bento_consumption"]["final_fatigue"] == 190
    assert arrival["sparkling_water"]["triggered"] is False
    assert arrival["sparkling_water"]["current_fatigue"] == 850
    assert arrival["checked_order"] == ["sparkling_water", "bento"]
    assert arrival["fatigue_source"] == "bento"
    assert result["final_fatigue"] is None
    assert freight.state["local_quota"] == 2


def test_distinct_thresholds_trigger_bento_then_water_in_a_later_city(freight):
    freight.state.update(current_fatigue=850, travel_costs=[800, 0])
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot(),
                         sparkling_water_start_threshold=900, sparkling_water_stop_threshold=100)
    assert result["success"]
    operations = freight.operations
    assert operations.index("trade:0") < operations.index("bentos") < operations.index("travel:0") < operations.index("trade:1") < operations.index("water:海角城:2")
    assert operations.count("bentos") == 2
    start = next(row for row in result["recovery_events"] if row["phase"] == "pre_departure" and row["city_index"] == 0)
    assert start["sparkling_water"]["triggered"] is False
    assert start["bento_consumption"]["final_fatigue"] == 190
    arrival = next(row for row in result["recovery_events"] if row["phase"] == "pre_departure" and row["city_index"] == 1)
    assert arrival["initial_fatigue"] == 990
    assert arrival["sparkling_water"]["final_fatigue"] == 890
    assert arrival["bento_consumption"]["initial_fatigue"] == 890
    assert arrival["bento_consumption"]["final_fatigue"] == 170
    assert arrival["checked_order"] == ["sparkling_water", "bento"]
    assert result["bento_consumption"]["consumed_count"] == 23
    assert result["sparkling_water"]["completed_count"] == 2
    assert result["final_fatigue"] is None
    assert profile_refresh_count(freight) == 3


def test_water_failure_blocks_bento_and_following_trades(freight):
    freight.state.update(current_fatigue=850, water_failure=True)
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot())
    assert result["success"] is False
    assert "bentos" not in freight.operations
    assert freight.operations.count("water:岚心城:2") == 1
    assert "trade:0" in freight.operations and "travel:0" not in freight.operations
    assert result["bento_consumption"]["consumed_count"] == 0
    assert result["sparkling_water"]["completed_count"] == 0
    assert result["final_fatigue"] is None


@pytest.mark.parametrize("unavailable", ["no_rest", "zero_quota"])
def test_unavailable_water_falls_through_to_bentos_at_current_city(freight, monkeypatch, unavailable):
    freight.state.update(current_fatigue=701, travel_costs=[0, 0])
    if unavailable == "no_rest":
        monkeypatch.setattr(trade, "_has_recovery_rest_point", lambda *args: False)
    else:
        freight.state["local_quota"] = 0
        freight.runtime.store.document["recovery"]["sparkling_water"]["remaining_free_uses"] = 0
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot())
    assert result["success"] and result["final_fatigue"] is None
    assert not any(op.startswith("water:") for op in freight.operations)
    assert freight.operations.index("trade:0") < freight.operations.index("bentos") < freight.operations.index("travel:0")


def test_multiple_city_results_aggregate_confirmed_portions_and_measurements(freight):
    freight.state.update(current_fatigue=450, travel_costs=[200, 200])
    result = freight.run(bento_start_threshold=400, bento_stop_threshold=300)
    assert result["success"] and freight.operations.count("bentos") == 2
    assert result["bento_consumption"]["consumed_count"] == 6
    assert result["bento_consumption"]["recovered_fatigue"] == 360
    assert result["final_fatigue"] is None
    assert len([v for v in result["bento_consumption"]["visits"] if v["triggered"]]) == 2


def profile_refresh_count(freight):
    return sum(name == "refresh" for name, _params in freight.runtime.calls)


def test_estimate_below_threshold_avoids_reopening_profile_after_initial_check(freight):
    freight.state.update(current_fatigue=100, travel_costs=[100, 100])
    result = freight.run()
    assert result["success"] and result["final_fatigue"] is None
    assert profile_refresh_count(freight) == 1
    first, second = result["recovery_events"]
    assert first["initial_fatigue"] == 100 and first["estimated_arrival_fatigue"] is None
    assert second["initial_fatigue"] is None and second["estimated_arrival_fatigue"] == 200
    assert second["reason"] == "estimate_at_or_below_start_threshold"
    assert freight.operations.count("final_sale") == 1


@pytest.mark.parametrize("cost", [None, True, -1, RuntimeError("missing route cost")])
def test_missing_or_invalid_route_cost_falls_back_to_profile_after_trade(freight, cost):
    freight.state.update(current_fatigue=100, travel_costs=[150, 0], known_travel_costs=[cost, 0])
    result = freight.run()
    assert result["success"]
    assert profile_refresh_count(freight) == 2
    arrival = result["recovery_events"][1]
    assert arrival["estimated_arrival_fatigue"] is None
    assert arrival["initial_fatigue"] == 250 and arrival["initial_fatigue_source"] == "profile"


@pytest.mark.parametrize("special,estimate,refreshes", [
    ({"fatigue_medicine_use_count": 1}, None, 2),
    ({"travel_method": "trailer"}, 200, 1),
    ({"encounter_actions": 1}, None, 2),
])
def test_trailer_uses_same_cost_and_unknown_travel_falls_back_to_profile(freight, special, estimate, refreshes):
    freight.state.update(current_fatigue=100, travel_costs=[100, 100], travel_results={0: special})
    result = freight.run()
    assert result["success"]
    assert result["recovery_events"][1]["estimated_arrival_fatigue"] == estimate
    assert profile_refresh_count(freight) == refreshes


def test_map_read_includes_negotiation_without_adding_it_twice(freight):
    freight.state.update(current_fatigue=100, trade_costs=[24, 16, 8], travel_costs=[50, 70])
    result = freight.run()
    assert result["success"]
    assert profile_refresh_count(freight) == 1
    first, second = result["recovery_events"]
    assert first["initial_fatigue"] == 124
    assert second["estimated_arrival_fatigue"] == 174 and second["initial_fatigue"] is None
    readings = [leg["travel"]["departure_fatigue"]["current_fatigue"]
                for leg in result["execution"]["leg_results"]]
    assert readings == [124, 190]


def test_over_threshold_estimate_cannot_authorize_recovery_when_profile_equals_threshold(freight):
    freight.state.update(current_fatigue=600, travel_costs=[90, 50], known_travel_costs=[120, 50],
                         trade_costs=[0, 10, 0])
    result = freight.run()
    assert result["success"]
    assert "bentos" not in freight.operations
    assert profile_refresh_count(freight) == 2
    arrival = result["recovery_events"][1]
    assert arrival["estimated_arrival_fatigue"] == 720
    assert arrival["initial_fatigue"] == 700
    assert arrival["bento_consumption"]["reason"] == "below_start_threshold"
    assert freight.operations.index("trade:1") < freight.operations.index("travel:1")


def test_post_water_actual_reading_becomes_new_route_baseline(freight):
    freight.state.update(current_fatigue=701, travel_costs=[99, 50])
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot(),
                         sparkling_water_start_threshold=700, sparkling_water_stop_threshold=450)
    assert result["success"] and result["final_fatigue"] is None
    # The second arrival equals both thresholds, so the profile is not reopened.
    assert result["recovery_events"][1]["estimated_arrival_fatigue"] == 700
    assert result["sparkling_water"]["completed_count"] == 2
    assert "bentos" not in freight.operations
    assert profile_refresh_count(freight) == 2


def test_post_bento_actual_reading_becomes_new_route_baseline(freight):
    freight.state.update(current_fatigue=701, travel_costs=[50, 50])
    result = freight.run()
    assert result["success"] and result["final_fatigue"] is None
    assert freight.operations.count("bentos") == 1
    assert result["recovery_events"][1]["estimated_arrival_fatigue"] == 211
    assert profile_refresh_count(freight) == 1


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_partial_child_failure_is_retained_without_retry_or_next_trade(freight, status):
    freight.state.update(current_fatigue=701, bento_result={
        "success": False, "status": status, "reason": "bento_cancelled" if status == "cancelled" else "rating_failed",
        "page_state": "unknown", "consumed_count": 1, "completed_count": 0,
        "work_meals_used": 1, "final_fatigue": None, "recovered_fatigue": None,
        "items": [{"consumed": True, "completed": False, "phase": "rating_pending"}],
    })
    result = freight.run()
    assert result["success"] is False
    assert result["bento_consumption"]["consumed_count"] == 1
    assert result["bento_consumption"]["completed_count"] == 0
    assert result["final_fatigue"] is None
    assert freight.operations.count("bentos") == 1
    assert "travel:0" not in freight.operations and "final_sale" not in freight.operations


@pytest.mark.parametrize("change", [
    {"page_state": "city_panel"},
    {"final_fatigue": None},
    {"consumed_count": True},
    {"bento_start_threshold": 999},
])
def test_unconfirmed_or_invalid_bento_result_stops_route(freight, change):
    freight.state.update(current_fatigue=701, bento_result=change)
    result = freight.run()
    assert result["success"] is False
    assert freight.operations.count("bentos") == 1 and "travel:0" not in freight.operations


def test_finish_only_passes_through_already_aggregated_business_results(freight):
    freight.state.update(current_fatigue=701, travel_costs=[0, 0])
    core = freight.run()
    result = finish(core)
    assert result == core
    assert freight.operations.count("bentos") == 1


def test_no_available_bentos_above_stop_is_a_resource_skip_not_a_false_recovery(freight):
    freight.state.update(current_fatigue=701, travel_costs=[0, 0], bento_result={
        "status": "skipped", "reason": "no_available_meals", "consumed_count": 0,
        "completed_count": 0, "work_meals_used": 0, "recovered_fatigue": 0,
        "final_fatigue": 701, "items": [],
    })
    result = freight.run()
    assert result["success"] and result["status"] == "completed"
    assert result["bento_consumption"]["consumed_count"] == 0
    assert result["final_fatigue"] is None
    assert "final_sale" in freight.operations
    visits = [row for row in result["bento_consumption"]["visits"] if row["triggered"]]
    assert visits and all(row["reason"] == "no_available_meals" for row in visits)


def test_fresh_bento_entry_can_skip_after_observing_fatigue_below_start(freight):
    freight.state.update(current_fatigue=701, travel_costs=[0, 0], bento_result={
        "status": "skipped", "reason": "start_threshold_not_exceeded", "consumed_count": 0,
        "completed_count": 0, "work_meals_used": 0, "initial_fatigue": 699,
        "final_fatigue": 699, "recovered_fatigue": 0, "items": [],
    })
    result = freight.run()
    assert result["success"] and result["final_fatigue"] is None
    assert freight.operations.count("bentos") == 1
    assert result["bento_consumption"]["consumed_count"] == 0


def test_final_sale_failure_does_not_run_terminal_recovery(freight):
    freight.state.update(current_fatigue=100, final_sale_failure=True)
    result = freight.run()
    assert result["success"] is False
    assert "bento_pending" not in result and "bentos" not in freight.operations
    assert not any(row["phase"] == "final_sale" for row in result["recovery_events"])


def test_final_sale_does_not_open_profile_or_consume_bento(freight):
    freight.state.update(current_fatigue=100, travel_costs=[0, 0], trade_costs=[0, 0, 650])
    result = freight.run()
    assert result["success"] and result["final_sale"]["success"]
    assert result["final_fatigue"] is None and result["bento_consumption"]["consumed_count"] == 0
    assert profile_refresh_count(freight) == 1
    assert freight.operations.count("final_sale") == 1 and "bentos" not in freight.operations
    assert {event["phase"] for event in result["recovery_events"]} == {"pre_departure"}


def test_planned_water_follows_revised_terminal_without_progress_subscriber(freight, monkeypatch):
    outbound, inbound = routes()
    opening_route = [
        dict(outbound, travel_fatigue=35, expected_fatigue_cost_exact="35"),
        dict(inbound, travel_fatigue=35, expected_fatigue_cost_exact="35"),
        dict(outbound, travel_fatigue=50, expected_fatigue_cost_exact="50"),
    ]
    revised_route = [dict(inbound, travel_fatigue=100, expected_fatigue_cost_exact="100")]
    responses = iter([opening_route, revised_route, []])
    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route",
                        lambda **kwargs: segmented_plan(next(responses)))
    selections = []
    select_stop = trade.select_planned_water_stop

    def select(*args, **kwargs):
        stop = select_stop(*args, **kwargs)
        selections.append((stop["city_index"], stop["city_name"]))
        return stop

    monkeypatch.setattr(trade, "select_planned_water_stop", select)
    freight.state.update(current_fatigue=5, travel_costs=[35, 100])
    result = freight.run(plan_sparkling_water=True, auto_bento=False,
                         recovery_snapshot=snapshot(current=5, remaining=2))

    assert result["success"] is True
    assert selections[0] == (3, "海角城")
    assert (2, "岚心城") in selections[1:]
    assert result["execution"]["completed_leg_count"] == 2
    assert [op for op in freight.operations if op.startswith("water:")] == ["water:岚心城:2"]
    assert freight.operations.index("final_sale") < freight.operations.index("water:岚心城:2")
    assert result["sparkling_water"]["completed_count"] == 2 and freight.state["local_quota"] == 0
    assert [(row["city_index"], row["phase"]) for row in result["recovery_events"]
            if (row.get("sparkling_water") or {}).get("triggered")] == [(2, "after_final_sale")]


def test_predeparture_recovery_failure_keeps_confirmed_leg_and_current_trade(freight):
    freight.state.update(current_fatigue=100, travel_costs=[650, 0], bento_result={
        "success": False, "status": "failed", "reason": "bento_fatigue_unrecognized",
        "page_state": "bento_cabinet", "consumed_count": 1, "completed_count": 1,
        "work_meals_used": 1, "final_fatigue": None, "recovered_fatigue": None,
        "items": [{"consumed": True, "completed": True, "phase": "completed"}],
    })
    result = freight.run()
    assert result["success"] is False and result["reason"] == "bento_fatigue_unrecognized"
    execution = result["execution"]
    assert execution["completed_leg_count"] == 1 and freight.state["completed"] == 1
    assert len(execution["leg_results"]) == 2
    leg = execution["leg_results"][0]
    assert leg["travel"]["success"] is True and leg["travel"]["status"] == "ok"
    assert leg["city_trade"]["success"] is True
    assert result["bento_consumption"]["consumed_count"] == 1
    assert result["final_fatigue"] is None
    assert freight.operations.count("bentos") == 1
    assert "trade:1" in freight.operations and "travel:1" not in freight.operations
    assert "final_sale" not in freight.operations


def test_trade_progress_finishes_once_with_monotonic_sequence(freight):
    class Events:
        def __init__(self):
            self.rows = []

        async def publish(self, event):
            self.rows.append(event.to_dict())

    bus = Events()
    context = ExecutionContext(cid="freight-bento-progress")
    freight.runtime.context = context
    freight.state.update(current_fatigue=701, travel_costs=[0, 0])
    core = freight.run(event_bus=bus)
    assert core["success"]
    payloads = [row["payload"] for row in bus.rows]
    assert any(row["stage"] == "bento" and row["state"] == "started" for row in payloads)
    assert [(row["stage"], row["state"]) for row in payloads].count(("task", "completed")) == 1
    assert payloads[-1]["stage"] == "task" and payloads[-1]["state"] == "completed"
    sequences = [row["sequence"] for row in payloads]
    assert sequences == list(range(1, len(sequences) + 1))
    state = TradeProgressState(cid="freight-bento-progress")
    for row in bus.rows:
        state = reduce_trade_progress(state, row, expected_cid=context.data["cid"])
    assert state.state == "completed"


@pytest.mark.parametrize("water,bento", [(False, False), (False, True), (True, False), (True, True)])
def test_recovery_does_not_refill_planning_budget_or_change_profit(freight, water, bento):
    freight.state["current_fatigue"] = 701
    for leg in freight.planned["route"]:
        leg.update(buy_products=["样品"], buy_product_ids=["sample"],
                   buys=[{"product_id": "sample", "quantity": 1}], expected_profit_exact="600")
    original = deepcopy(freight.planned)
    result = freight.run(auto_sparkling_water=water, auto_bento=bento,
                         recovery_snapshot=snapshot() if water else None)
    assert result["status"] == "completed"
    assert [call["fatigue_budget"] for call in freight.planner_calls] == [900, 800, 700]
    assert [leg["to_city_id"] for leg in result["route"]] == [leg["to_city_id"] for leg in original["route"]]
    assert result["expected_profit"] == 1200
    assert result["expected_fatigue_used"] == 200
    assert result["remaining_expected_fatigue"] == 700
    assert freight.planned == original
    if not water and not bento:
        assert freight.runtime.calls == [] and freight.runtime.store.reads == []


def test_no_route_never_refreshes_or_consumes(freight):
    freight.planned["route"] = []
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot())
    assert result["success"] is False
    assert freight.runtime.calls == [] and freight.runtime.store.reads == []
    assert "final_sale" not in freight.operations and "bentos" not in freight.operations


def test_blocked_arrival_does_not_start_recovery_at_failed_destination(freight):
    freight.state.update(current_fatigue=100, block_index=0)
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot())
    assert result["status"] == "blocked"
    assert not any(row["city_index"] == 1 for row in result["recovery_events"])
    assert "final_sale" not in freight.operations and "bentos" not in freight.operations


def test_failed_arrival_blocks_terminal_work(freight):
    freight.state.update(current_fatigue=100, fail_index=0)
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot())
    assert result["success"] is False and result["status"] == "failed"
    assert result["error"]["code"] == "trade_arrival_not_confirmed"
    assert "final_sale" not in freight.operations and "bentos" not in freight.operations




@pytest.mark.parametrize("opened", [
    {"success": False, "page_state": "city_panel"},
    {"success": True, "page_state": "city_main"},
    {"page_state": "city_panel"},
])
def test_unconfirmed_registered_opener_stops_water_and_terminal_work(freight, opened):
    freight.runtime.state["panel_result"] = opened
    freight.state["current_fatigue"] = 701
    result = freight.run(auto_sparkling_water=True, recovery_snapshot=snapshot())
    assert result["success"] is False
    assert not any(op.startswith("water:") for op in freight.operations)
    assert "final_sale" not in freight.operations and "bentos" not in freight.operations


@pytest.mark.parametrize("action_name,params,page", [
    ("resonance_pc.open_city_panel_from_main", {}, "city_panel"),
])
def test_registered_recovery_adapter_tracks_cancelled_sync_worker(
    recovery_runtime, monkeypatch, action_name, params, page,
):
    runtime = recovery_runtime
    cid = f"freight-integration-cancel-{action_name}"
    started, release, exited = threading.Event(), threading.Event(), threading.Event()
    runtime.context.data["cid"] = cid
    monkeypatch.setattr(operation_scope, "get_config_value", lambda *args: 0)

    def worker(**kwargs):
        assert kwargs == params
        started.set()
        try:
            assert release.wait(5)
            return {"success": True, "page_state": page}
        finally:
            exited.set()

    runtime.register(action_name, worker)

    async def exercise():
        task = asyncio.create_task(trade._call_recovery_action(
            action_name, params,
            context=runtime.context, engine=runtime.engine,
        ))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            assert has_pending_sync_actions(cid)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert has_pending_sync_actions(cid)
        finally:
            release.set()
            assert await asyncio.to_thread(exited.wait, 2)
            if not task.done():
                await task

    try:
        asyncio.run(exercise())
        assert not has_pending_sync_actions(cid)
    finally:
        release.set()
        clear_task_cancel(cid)


@pytest.mark.parametrize("already_cancelled", [False, True],
                         ids=["cancelled-during-template-match", "cancelled-before-template-match"])
def test_real_city_panel_opener_never_clicks_after_cancellation(monkeypatch, already_cancelled):
    from plans.aura_base.src.services.vision_service import VisionService

    cancelled = {"value": already_cancelled}
    operations = []
    frame = np.zeros((720, 1280, 3), np.uint8)
    monkeypatch.setattr(trade, "is_current_task_cancel_requested", lambda: cancelled["value"])

    def capture(*, rect):
        operations.append("capture")
        assert rect == (0, 0, 1280, 720)
        return SimpleNamespace(success=True, image=frame)

    def find_template(**options):
        operations.append("match")
        # Cancellation while vision was busy must prevent accepting its result or clicking.
        cancelled["value"] = True
        return SimpleNamespace(found=True, confidence=.99, center_point=(10, 10), debug_info={})

    def click(**kwargs):
        pytest.fail("A completed template result must not permit a click after cancellation")

    app = SimpleNamespace(capture=capture, click=click, get_window_size=lambda: (1280, 720))
    vision = VisionService()
    monkeypatch.setattr(vision, "find_template", find_template)
    with pytest.raises(trade.CityTradeFlowError) as error:
        trade.resonance_pc_open_city_panel_from_main(
            app=app, vision=vision,
        )
    assert error.value.code == "trade_cancelled"
    assert operations == ([] if already_cancelled else ["capture", "match"])


def test_required_navigation_does_not_click_when_cancelled_during_template_wait(monkeypatch):
    cancelled = {"value": False}
    operations = []
    monkeypatch.setattr(trade, "is_current_task_cancel_requested", lambda: cancelled["value"])
    monkeypatch.setattr(trade, "probe_depart_button", lambda **kwargs: {"found": False})

    def wait_template(*args, **kwargs):
        operations.append("template_wait")
        cancelled["value"] = True
        return {"found": True, "center": [198, 37]}

    monkeypatch.setattr(trade, "_wait_template", wait_template)
    app = SimpleNamespace(click=lambda **kwargs: pytest.fail("Cancelled navigation must not click"))
    with pytest.raises(trade.CityTradeFlowError) as error:
        trade.resonance_pc_go_city_main_direct(app=app, vision=object(), timeout_sec=0)
    assert error.value.code == "trade_cancelled"
    assert operations == ["template_wait"]
