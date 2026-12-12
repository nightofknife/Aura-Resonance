"""Offline per-city threshold recovery through the real freight route orchestration."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import sys
from types import SimpleNamespace

import pytest

from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as trade
from plans.resonance_pc.src.services.city_shop_data_pc_service import ResonancePcCityShopDataService
from plans.resonance_pc.src.services.resonance_pc_trade_planner_service import ResonancePcTradePlannerService


_ACTIVE_HARNESS = None


def snapshot(current=1, remaining=6):
    return {"status": {"fatigue": {"current": current, "max": 1000}},
            "recovery": {"sparkling_water": {"remaining_free_uses": remaining, "daily_free_limit": 6}},
            "metadata": {"persisted": True}}


def routes():
    return [
        {"from_city_id": "15", "from_city_key": "lanxin_city", "from_city": "岚心城",
         "to_city_id": "11", "to_city_key": "cape_city", "to_city": "海角城", "buy_products": [],
         "raise_to_cap": False, "travel_fatigue": 100, "expected_fatigue_cost_exact": "100"},
        {"from_city_id": "11", "from_city_key": "cape_city", "from_city": "海角城",
         "to_city_id": "15", "to_city_key": "lanxin_city", "to_city": "岚心城", "buy_products": [],
         "raise_to_cap": False, "travel_fatigue": 100, "expected_fatigue_cost_exact": "100"},
    ]


def segmented_plan(route, *, passenger_trip=None, seat_capacity=64, **metadata):
    """A planner response with one executable freight leg or a complete passenger batch."""
    if not route:
        return {"status": "no_plan", "route": []}
    legs = deepcopy(route)
    for leg in legs:
        leg.setdefault("travel_fatigue", 100)
        leg.setdefault("expected_fatigue_cost_exact", str(leg["travel_fatigue"]))
    length = passenger_trip["to_index"] if passenger_trip else 1
    committed = {"kind": "passenger" if passenger_trip else "freight", "leg_count": length,
                 "route": legs[:length], "formation_id": "current", "seat_capacity": seat_capacity,
                 "passenger_trip": deepcopy(passenger_trip)}
    return {"status": "ok", "route": legs, "committed_segment": committed,
            "provisional_route": legs[length:], **deepcopy(metadata)}


def scripted_planner(route, **metadata):
    def plan(**kwargs):
        return segmented_plan(route[_ACTIVE_HARNESS["completed"]:], **metadata)
    return plan


class Market:
    def get_all_travel_fatigue(self):
        return {"cities": {"15": "岚心城", "11": "海角城"}, "costs": {"15": {"11": 100}, "11": {"15": 100}}}

    def get_travel_fatigue(self, from_city_id, to_city_id):
        assert (str(from_city_id), str(to_city_id)) in {("15", "11"), ("11", "15")}
        state = _ACTIVE_HARNESS
        if state is None:
            return 100
        index = state["travel_index"]
        costs = state.get("known_travel_costs", state["travel_costs"])
        cost = costs[index] if index < len(costs) else 100
        if isinstance(cost, Exception):
            raise cost
        return cost


@pytest.fixture
def harness(monkeypatch):
    operations = []
    state = {"completed": 0, "blocked": False, "current_fatigue": 250, "local_quota": 6,
             "travel_costs": [100, 100], "trade_costs": [0, 0, 0], "travel_index": 0,
             "city": {"success": True, "city_name": "岚心城", "city_key": "lanxin_city"}}

    async def init(**kwargs):
        state.update(segment_completed=0, blocked=False, segment_legs=kwargs["route"],
                     segment_start=state["completed"])
        return {"run_key": "route"}

    async def update(**kwargs):
        state["blocked"] = kwargs["travel_status"] == "blocked"
        if not state["blocked"]:
            state["completed"] += 1
            state["segment_completed"] += 1
        return {"status": "blocked" if state["blocked"] else "running"}

    async def summary(*args, **kwargs):
        return {"status": "blocked" if state["blocked"] else "ok", "completed_leg_count": state["segment_completed"],
                "completed_route": state["segment_legs"][:state["segment_completed"]]}

    async def noop(*args, **kwargs):
        return None

    def city_trade(**kwargs):
        fields = kwargs["progress_context"]
        index = fields["city_index"]
        if kwargs.get("perform_sale", True):
            terminal = index == fields["city_count"] - 1
            operations.append("final_sale" if terminal else f"trade:{index}")
            if state.get("final_sale_failure") and terminal:
                return {"success": False, "page_state": "unknown"}
            state["current_fatigue"] += state["trade_costs"][index] if index < len(state["trade_costs"]) else 0
            return {"success": True, "current_city": kwargs["current_city"],
                    "page_state": "city_main" if kwargs.get("return_to_main", True) else "shop_page",
                    "sell": {"sold_confirmed": True}}
        leg = state["segment_legs"][index - state["segment_start"]]
        ids = leg.get("buy_product_ids", kwargs["buy_products"])
        return {"success": True, "page_state": "city_main", "current_city": kwargs["current_city"],
                "buy": {"bought_confirmed": True, "selected_product_ids": list(ids),
                        "book_result": {"used": kwargs["books_used"]}}}

    def travel(**kwargs):
        index = state["travel_index"]
        state["travel_index"] += 1
        operations.append(f"travel:{index}")
        blocked = state.get("block_index") == index
        failed = state.get("fail_index") == index
        observation = {"success": True, "current_fatigue": state["current_fatigue"],
                       "max_fatigue": 1000, "source": "departure_map", "reason": "stable"}
        observation = deepcopy(state.get("departure_observations", {}).get(index, observation))
        if not blocked and not failed:
            state["current_fatigue"] += state["travel_costs"][index] if index < len(state["travel_costs"]) else 100
        return {"status": "blocked" if blocked else "failed" if failed else "ok",
                "success": not (blocked or failed), "page_state": "city_main",
                **({"departure_fatigue": observation} if kwargs.get("capture_departure_fatigue") else {}),
                **deepcopy(state.get("travel_results", {}).get(index, {}))}

    async def drink(**kwargs):
        count = kwargs["drink_count"]
        operations.append(f"water:{kwargs['city_name']}:{count}")
        if state.get("water_failure"):
            raise trade.CityTradeFlowError("water_failed", "water failed")
        assert 0 < count <= state["local_quota"]
        state["current_fatigue"] -= count * 50
        state["local_quota"] -= count
        return {"success": True, "page_state": "city_panel", "status": "completed",
                "requested_count": count, "completed_count": count, "recovered_fatigue": count * 50,
                "remaining_free_uses": state["local_quota"], "daily_free_limit": 6}

    def open_panel(**kwargs):
        operations.append("open_panel")
        return {"success": True, "page_state": "city_panel", "city": dict(state["city"])}

    async def recovery_action(action_name, params, **kwargs):
        if action_name == "resonance_pc.open_city_panel_from_main":
            assert params == {}
            return open_panel()
        if action_name == "resonance_pc.go_city_main_direct":
            operations.append("go_main")
            return {"success": True, "page_state": "city_main"}
        assert action_name == "resonance_pc.player_data_refresh"
        assert params == {"stages": ["profile"], "profile_sections": ["fatigue"]}
        operations.append("refresh_fatigue")
        result = snapshot(current=state["current_fatigue"], remaining=state["local_quota"])
        result["metadata"]["executed_profile_sections"] = ["fatigue"]
        return result

    async def bento(task_ref, params):
        assert task_ref == "tasks:bento_consumption_pc.yaml:bento_consumption_pc"
        operations.append("bentos")
        state.setdefault("bento_params", []).append(deepcopy(params))
        before = state["current_fatigue"]
        stop = params["bento_stop_threshold"]
        overrides = deepcopy(state.get("bento_result", {}))
        count = overrides.get("consumed_count", max(0, (before - stop + 59) // 60))
        actual_count = count if type(count) is int and count >= 0 else 1
        final = overrides.get("final_fatigue")
        state["current_fatigue"] = final if type(final) is int else max(0, before - actual_count * 60)
        result = {"success": True, "status": "completed", "reason": "stop_threshold_reached",
                  "page_state": "city_main", "initial_fatigue": before,
                  "final_fatigue": state["current_fatigue"], "consumed_count": count,
                  "completed_count": count, "work_meals_used": count, "love_bentos_used": 0,
                  "recovered_fatigue": before - state["current_fatigue"],
                  "bento_start_threshold": params["bento_start_threshold"],
                  "bento_stop_threshold": stop, "items": [{"consumed": True}] * count}
        result.update(overrides)
        return result

    state["engine"] = SimpleNamespace(bind_execution=lambda context: SimpleNamespace(run_task=bento))
    state["context"] = SimpleNamespace(data={})
    state["drink"] = drink
    state["bento"] = bento
    monkeypatch.setattr(sys.modules[__name__], "_ACTIVE_HARNESS", state)
    monkeypatch.setattr(trade, "resonance_pc_trade_route_execution_init", init)
    monkeypatch.setattr(trade, "resonance_pc_trade_route_execution_update", update)
    monkeypatch.setattr(trade, "resonance_pc_trade_route_execution_summary", summary)
    monkeypatch.setattr(trade, "resonance_pc_trade_route_execution_cleanup", noop)
    monkeypatch.setattr(trade, "_call_recovery_action", recovery_action)
    monkeypatch.setattr(trade, "load_pc_user_info", lambda store: snapshot(remaining=state["local_quota"]))
    monkeypatch.setattr(trade, "resonance_pc_drink_sparkling_water_from_city_panel", drink)
    monkeypatch.setattr(trade, "resonance_pc_open_city_panel_from_main", open_panel)
    monkeypatch.setattr(trade, "_open_city_panel_from_main", open_panel)
    monkeypatch.setattr(trade, "resonance_pc_go_city_main_direct",
                        lambda **kwargs: {"success": True, "page_state": "city_main"})
    monkeypatch.setattr(trade, "resonance_pc_read_city_name_on_city_panel",
                        lambda **kw: pytest.fail("Use the city already confirmed by the opener"))
    monkeypatch.setattr(trade, "resonance_pc_market_refresh", lambda **kw: {"snapshot_id": "market"})
    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", scripted_planner(routes()))
    monkeypatch.setattr(trade, "_execute_city_trade_inside_current_city", city_trade)
    monkeypatch.setattr(trade, "resonance_pc_intercity_depart_and_wait", travel)
    return operations, state


def run_full(**overrides):
    market = Market()
    args = dict(app=object(), ocr=object(), vision=object(), state_store=object(),
                resonance_pc_city_shop_data=ResonancePcCityShopDataService(),
                resonance_pc_market_data=market, resonance_pc_trade_planner=ResonancePcTradePlannerService(market),
                persistent_data=object(), auto_sparkling_water=True, recovery_snapshot=snapshot(),
                sparkling_water_start_threshold=300, sparkling_water_stop_threshold=200,
                bento_start_threshold=700, bento_stop_threshold=200,
                auto_rubbish_recycling=False, auto_cape_island_investment=False)
    if _ACTIVE_HARNESS is not None:
        _ACTIVE_HARNESS.update(completed=0, blocked=False, travel_index=0)
        args.update(context=_ACTIVE_HARNESS["context"], engine=_ACTIVE_HARNESS["engine"])
    args.update(overrides)
    return asyncio.run(trade.resonance_pc_auto_cycle_trade_flow(**args))


def run_harness(harness, **overrides):
    _, state = harness
    return run_full(context=state["context"], engine=state["engine"], **overrides)


def water_operations(operations):
    return [op for op in operations if op.startswith("water:")]


def test_water_runs_after_trade_using_current_fatigue_and_quota(harness):
    operations, state = harness
    result = run_harness(harness, sparkling_water_start_threshold=250)
    assert result["success"] is True
    assert water_operations(operations) == ["water:海角城:3"]
    assert state["local_quota"] == 3 and state["current_fatigue"] == 300
    assert operations.index("travel:0") < operations.index("trade:1") < operations.index("water:海角城:3") < operations.index("travel:1")
    assert result["sparkling_water"]["completed_count"] == 3
    assert result["sparkling_water"]["recovered_fatigue"] == 150
    assert result["sparkling_water_plan"]["mode"] == "thresholds"
    assert len(result["sparkling_water_plan"]["visits"]) == 1


def test_initial_fatigue_above_start_drinks_after_first_trade(harness):
    operations, state = harness
    state.update(current_fatigue=401, travel_costs=[0, 0])
    result = run_harness(harness)
    assert water_operations(operations) == ["water:岚心城:5"]
    assert operations.index("trade:0") < operations.index("water:岚心城:5") < operations.index("travel:0")
    assert state["current_fatigue"] == 151 and result["sparkling_water"]["final_fatigue"] == 151


def test_start_equality_does_not_drink_or_force_terminal_consumption(harness):
    operations, state = harness
    state.update(current_fatigue=300, travel_costs=[0, 0])
    result = run_harness(harness)
    assert water_operations(operations) == []
    assert result["sparkling_water"]["triggered"] is False
    assert "final_sale" in operations
    assert result["final_fatigue"] is None


def test_trade_cost_crossing_start_is_checked_before_departure(harness):
    operations, state = harness
    state.update(current_fatigue=290, trade_costs=[40, 0, 0], travel_costs=[0, 0])
    run_harness(harness)
    assert water_operations(operations) == ["water:岚心城:3"]
    assert operations.index("trade:0") < operations.index("water:岚心城:3") < operations.index("travel:0")


def test_below_start_at_final_city_does_not_force_any_drink(harness):
    operations, state = harness
    state.update(current_fatigue=20, travel_costs=[0, 0])
    result = run_harness(harness)
    assert water_operations(operations) == []
    assert result["sparkling_water"]["status"] == "skipped"


def test_final_sale_crossing_start_does_not_open_profile(harness):
    operations, state = harness
    state.update(current_fatigue=100, travel_costs=[0, 0], trade_costs=[0, 0, 250])
    result = run_harness(harness)
    assert result["success"] and result["final_fatigue"] is None
    assert operations.count("refresh_fatigue") == 1
    assert "final_sale" in operations and water_operations(operations) == []
    assert all(row["phase"] == "pre_departure" for row in result["recovery_events"])


def test_disabled_recovery_ignores_snapshot_and_does_not_refresh(harness):
    operations, _ = harness
    result = run_harness(harness, auto_sparkling_water=False, recovery_snapshot={"invalid": True})
    assert not water_operations(operations) and "refresh_fatigue" not in operations
    assert result["sparkling_water"]["reason"] == "disabled"


@pytest.mark.parametrize("auto_water", [False, True])
def test_startup_profile_reads_manual_or_required_sections_once(harness, auto_water):
    operations, state = harness
    selected = [] if auto_water else ["sparkling_water"]
    sections = ["fatigue", "sparkling_water"] if auto_water else ["sparkling_water"]

    async def refresh(task_ref, params):
        assert task_ref == "tasks:player_data_pc.yaml:player_data_refresh"
        assert params == {"stages": ["profile"], "profile_sections": sections}
        operations.append("startup_profile")
        player = snapshot(remaining=2)
        player["metadata"]["executed_profile_sections"] = sections
        if not auto_water:
            player.pop("status")
        return {"player_data": player}

    state["engine"] = SimpleNamespace(bind_execution=lambda _: SimpleNamespace(run_task=refresh))
    result = run_harness(harness, auto_sparkling_water=auto_water, startup_refresh=selected, recovery_snapshot=None)
    profile = result["startup_information"]["profile"]
    assert profile["recovery"]["sparkling_water"]["remaining_free_uses"] == 2
    assert ("status" in profile) is auto_water
    assert operations.count("startup_profile") == 1 and operations[0] == "startup_profile"
    if not auto_water:
        assert not water_operations(operations) and "refresh_fatigue" not in operations


@pytest.mark.parametrize("cargo,selected,window,skip", [
    (0, True, "123:456", True), (0, True, "123:789", False), (0, False, "123:456", False),
    (1, True, "123:456", False), (0, True, None, False),
])
def test_only_a_confirmed_empty_start_bypasses_the_first_sale(harness, monkeypatch, cargo, selected, window, skip):
    operations, _ = harness
    app = SimpleNamespace(target_runtime=SimpleNamespace(target_summary=lambda: {"pid": 123, "hwnd": 456}))
    profile = {"metadata": {"persisted": True, "cargo_window": window,
                            "cargo_observed_at": datetime.now(timezone.utc).isoformat()},
               "status": {"cargo": {"current": cargo, "max": 928}}, "recovery": {}}
    legs = routes()
    legs[0].update(buy_products=["棉花"], buy_product_ids=["4"])
    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", scripted_planner(legs))
    result = run_harness(harness, app=app, auto_sparkling_water=False, startup_refresh=["cargo"] if selected else [],
                         recovery_snapshot=profile)
    assert result["status"] == "completed"
    assert ("trade:0" not in operations) is skip
    assert "travel:0" in operations and "trade:1" in operations and "final_sale" in operations
    first = result["execution"]["leg_results"][0]["city_trade"]
    assert first["buy"]["bought_confirmed"]
    if skip:
        assert first["sell"]["selection"]["source"] == "startup_profile"
        assert first["sell"]["sold_confirmed"] is False


def test_arrivals_yield_to_cancellation_then_open_the_panel_without_reidentifying(harness, monkeypatch):
    waits, panel_calls = [], []
    real_sleep = asyncio.sleep
    async def pause(delay):
        waits.append(delay)
        await real_sleep(0)
    def panel(**kwargs):
        panel_calls.append(kwargs["identify_city"])
        return {"success": True, "page_state": "city_panel"}
    monkeypatch.setattr(trade.asyncio, "sleep", pause)
    monkeypatch.setattr(trade, "_open_city_panel_from_main", panel)
    result = run_harness(harness, auto_sparkling_water=False)
    assert result["status"] == "completed" and panel_calls == [False, False]
    assert waits.count(0) >= 2 and not any(delay > 0 for delay in waits)


@pytest.mark.parametrize(("manual", "expected"), [([], 750), (["cargo"], 1048)])
def test_cargo_refresh_uses_the_live_maximum_only_when_selected(harness, monkeypatch, manual, expected):
    original = trade.resonance_pc_trade_plan_optimal_route
    observed = []

    def planner(**request):
        observed.append(request["cargo_capacity"])
        return original(**request)

    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", planner)
    result = run_harness(harness, auto_sparkling_water=False, startup_refresh=manual, cargo_capacity=750,
                         recovery_snapshot={"status": {"cargo": {"current": 1, "max": 1048}},
                                            "recovery": {}, "metadata": {"persisted": True}})
    assert observed and set(observed) == {expected}
    assert result["input_snapshot"]["cargo_capacity"] == expected


@pytest.mark.parametrize("refresh", (False, True))
def test_city_reputation_refresh_supplies_levels_to_each_freight_plan(harness, monkeypatch, refresh):
    original = trade.resonance_pc_trade_plan_optimal_route
    observed = []
    manual = {"default": 8, "overrides": {"4": 9, "12": 20, "18": 20}}
    points = {"铁山城": 12223, "雪金城": 1798, "岚心城": 91979, "武林源": 85}

    def planner(**request):
        observed.append(request["city_prestige"])
        return original(**request)

    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", planner)
    run_harness(harness, auto_sparkling_water=False, city_prestige=manual,
                startup_refresh=["city_reputation"] if refresh else [],
                recovery_snapshot={"status": {"city_reputation": points}, "recovery": {},
                                   "metadata": {"persisted": True}})

    expected = {"default": 8, "overrides": {"4": 9, "12": 13, "15": 20, "16": 20, "18": 3, "21": 0}}
    assert observed and all(prestige == (expected if refresh else manual) for prestige in observed)


@pytest.mark.parametrize("start,stop", [(None, 200), (300, None), (True, 0), (200, 200), (199, 200)])
def test_enabled_water_requires_explicit_ordered_thresholds_before_ui(harness, start, stop):
    operations, _ = harness
    with pytest.raises(ValueError, match="threshold"):
        run_harness(harness, sparkling_water_start_threshold=start, sparkling_water_stop_threshold=stop)
    assert operations == []


def test_missing_snapshot_rejected_before_any_game_input(harness):
    operations, _ = harness
    with pytest.raises(ValueError, match="recovery_snapshot"):
        run_harness(harness, recovery_snapshot=None)
    assert operations == []


def test_blocked_travel_does_not_run_arrival_recovery_or_final_sale(harness):
    operations, state = harness
    state.update(block_index=0, current_fatigue=100)
    result = run_harness(harness)
    assert result["status"] == "blocked"
    assert not water_operations(operations)
    assert "trade:1" not in operations and "final_sale" not in operations


def test_water_failure_does_not_retry_or_continue_trade(harness):
    operations, state = harness
    state.update(water_failure=True, current_fatigue=401)
    result = run_harness(harness)
    assert result["success"] is False
    assert water_operations(operations) == ["water:岚心城:5"]
    assert "travel:0" not in operations and "final_sale" not in operations


def test_actual_local_quota_overrides_stale_snapshot(harness):
    operations, state = harness
    state.update(current_fatigue=401, local_quota=1, travel_costs=[0, 0])
    result = run_harness(harness, recovery_snapshot=snapshot(current=1, remaining=6))
    assert water_operations(operations) == ["water:岚心城:1"]
    assert result["sparkling_water"]["completed_count"] == 1 and state["local_quota"] == 0


def test_zero_local_quota_keeps_trade_without_water(harness):
    operations, state = harness
    state.update(current_fatigue=401, local_quota=0)
    result = run_harness(harness, recovery_snapshot=snapshot(remaining=6))
    assert result["success"] is True and not water_operations(operations)
    assert "final_sale" in operations
