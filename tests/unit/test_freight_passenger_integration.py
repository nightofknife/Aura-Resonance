"""Passenger startup and recruitment through the existing offline freight harness."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from jinja2.nativetypes import NativeEnvironment

from packages.resonance_shared.passenger_parameters import (
    SCORE_NAMES, normalize_passenger_settings, resolve_flyer_target,
)
from plans.resonance_pc.src.actions import _freight_passenger_session as passenger
from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as trade
from plans.resonance_pc.src.actions._train_carriage_catalog import CARRIAGE_NAMES
from plans.resonance_pc.src.actions.passenger_pc_actions import PassengerPcError
from tests.unit.test_resonance_pc_sparkling_water_trade import Market, harness, routes, run_full, segmented_plan


def _carriage_snapshot():
    """The preflight found one passenger carriage and no spare cars."""
    empty = dict.fromkeys(CARRIAGE_NAMES, 0)
    mounted = {**empty, "车长室": 1, "基础客厢": 1, "重型货厢": 2}
    return {
        "success": True, "page_state": "city_main", "total_carriages": 4, "train_capacity": 4,
        "carriage_counts": mounted, "protected_carriage_counts": dict(mounted),
        "garage_counts": empty, "garage_used": 0, "garage_capacity": 8,
    }


@pytest.fixture
def attached(harness, monkeypatch):
    operations, state = harness
    state.update(passenger_stock=70, passenger_used=70, passenger_settlement=None,
                 seat_capacity=64, occupied_seats=0, passenger_quotes=[])

    def startup(app, ocr, vision, interaction=None, *, defer_unreadable=False):
        operations.append("passenger_startup")
        assert defer_unreadable
        if state.get("startup_error"):
            raise state["startup_error"]
        return {
            "page_state": state.get("startup_page_state", "city_main"),
            "seat_capacity": state["seat_capacity"],
            "occupied_seats": state["occupied_seats"],
            "available_seats": state["seat_capacity"] - state["occupied_seats"],
            "transport_level": 29,
            "scores": {key: 1234 for key in SCORE_NAMES},
            "cleanliness_bps": 8750,
            "flyers_remaining": state["passenger_stock"],
            "flyer_capacity": 475,
            "advertising_tickets": 728,
            "unreadable_fields": [],
        }

    async def main(page_state, app, vision):
        operations.append("passenger_main")
        return "city_main"

    def market(**kwargs):
        operations.append("market")
        return {"snapshot_id": "market"}

    def planner(**request):
        remaining = state.get("freight_route", routes())[state["completed"]:]

        def segment(**metadata):
            result = segmented_plan(remaining, **metadata)
            if remaining and "current_formation_id" in request:
                mounted, = request["formation_candidates"]
                assert mounted["id"] == request["current_formation_id"]
                if "seat_capacity" in metadata:
                    assert metadata["seat_capacity"] == mounted["seat_capacity"]
                result["committed_segment"].update(
                    formation_id=mounted["id"], seat_capacity=mounted["seat_capacity"],
                )
            return result

        if not remaining or "passenger_options" not in request:
            return segment()
        options = request["passenger_options"]
        plan = passenger.build_passenger_plan(
            remaining, options, inventory=request["passenger_inventory"],
            target_remaining=request["passenger_target"], max_flyers=request["passenger_max_flyers"],
            min_trip_revenue=request["passenger_min_trip_revenue"], revenue_first=True,
        )
        first = next((trip for trip in plan["trips"] if trip["from_index"] == 0), None)
        return segment(passenger_trip=first, seat_capacity=options["seat_capacity"],
                       passenger=plan, expected_passenger_revenue=plan["expected_revenue"],
                       expected_combined_profit=plan["expected_revenue"])

    def recruit(destination, *, known_flyers_before, quote_guard, submission_observer, **kwargs):
        assert kwargs["read_passenger_count"] is False
        assert known_flyers_before == state["passenger_stock"]
        maximum = known_flyers_before - known_flyers_before % 10
        assert maximum > 0
        quote_guard(maximum)
        state["passenger_quotes"].append(maximum)
        operations.append("recruit:" + destination)
        submission_observer()
        if state.get("recruit_failure"):
            raise PassengerPcError("flyer_balance_unreadable", "submitted but unknown")
        used = min(state["passenger_used"], maximum)
        state["passenger_stock"] -= used
        return {"success": True, "page_state": "city_main", "success_marker_confirmed": True,
                "flyers_before": known_flyers_before, "flyers_remaining": state["passenger_stock"],
                "flyers_used": used, "quoted_max_flyers": maximum}

    def settle(**kwargs):
        operations.append("passenger_settle")
        if state.get("settlement_failure"):
            raise PassengerPcError("settlement_dismiss_failed", "arrived but settlement unknown")
        return {"success": True, "status": "completed", "ticket_revenue": 100,
                "extra_revenue": state["passenger_settlement"], "total_revenue": None}

    monkeypatch.setattr(trade, "read_passenger_startup", startup)
    monkeypatch.setattr(trade, "_passenger_ensure_main", main)
    monkeypatch.setattr(trade, "resonance_pc_market_refresh", market)
    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", planner)
    monkeypatch.setattr(passenger, "_read_flyer_inventory",
                        lambda *args, **kwargs: pytest.fail("Use the balance read at freight startup"))
    monkeypatch.setattr(passenger, "_recruit_passengers_by_flyer", recruit)
    monkeypatch.setattr(passenger, "resonance_pc_enter_city_and_settle_passengers", settle)
    return operations, state


def run_attached(*, passenger_options=None, **overrides):
    args = dict(auto_sparkling_water=False, auto_cape_island_investment=False,
                auto_rubbish_recycling=False, auto_passenger=True,
                passenger_options={"max_flyers": 70} if passenger_options is None else passenger_options)
    args.update(overrides)
    if ((args.get("trade_mode", "free") == "free" and args["auto_passenger"])
            or "carriages" in (args.get("startup_refresh") or [])):
        args.setdefault("preflight_carriage_snapshot", _carriage_snapshot())
    return run_full(**args)


def assert_route_preserved(actual, planned):
    """Executed legs also include their visit index and confirmed segment metadata."""
    assert len(actual) == len(planned)
    for executed, expected in zip(actual, planned):
        assert {key: executed[key] for key in expected} == expected


def test_passenger_starts_after_two_freight_legs_and_replans_the_remaining_budget(attached, monkeypatch):
    operations, state = attached
    first, *_ = routes()
    prefix = [
        {**first, "from_city_id": "17", "from_city_key": "tatu_station", "from_city": "塔图站",
         "to_city_id": "21", "to_city_key": "wulinyuan", "to_city": "武林源",
         "buy_products": ["货物"], "buy_product_ids": ["1"], "books_used": 1,
         "expected_profit_exact": "50"},
        {**first, "from_city_id": "21", "from_city_key": "wulinyuan", "from_city": "武林源",
         "to_city_id": "15", "to_city_key": "lanxin_city", "to_city": "岚心城"},
    ]
    state["city"] = {"city_name": "塔图站", "city_key": "tatu_station"}
    state["freight_route"] = [*prefix, first]
    startup = trade.read_passenger_startup
    plan = trade.resonance_pc_trade_plan_optimal_route
    requests = []

    def read_at_visit(*args, **kwargs):
        visit = state["travel_index"]
        if visit == 2:
            return startup(*args, **kwargs)
        operations.append(f"unavailable:{visit}")
        return {"page_state": "city_main", "deferred_reason": "passenger_entry_unavailable"}

    def capture_request(**kwargs):
        requests.append(kwargs)
        if state["completed"] == 2:
            operations.append("joint_replan")
        return plan(**kwargs)

    monkeypatch.setattr(trade, "read_passenger_startup", read_at_visit)
    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", capture_request)
    result = run_attached(fatigue_budget=300, book_budget=3)

    assert result["success"] is True, result.get("execution")
    assert [request["fatigue_budget"] for request in requests] == [300, 200, 100]
    assert [request["book_budget"] for request in requests] == [3, 2, 2]
    assert {request["snapshot_id"] for request in requests} == {"market"}
    assert all("passenger_options" not in request for request in requests[:2])
    assert requests[-1]["current_city_id"] == "15" and requests[-1]["passenger_inventory"] == 70
    assert [segment["kind"] for segment in result["execution"]["segments"]] == ["freight", "freight", "passenger"]
    assert result["passenger"]["activation_city_id"] == "15"
    assert result["passenger"]["activation_visit_index"] == 2
    assert result["passenger"]["flyers_used"] == 70
    batch, = result["passenger"]["batches"]
    assert batch["trip"]["from_index"] == 2
    assert result["expected_passenger_revenue"] == batch["trip"]["expected_revenue"]
    assert operations.count("trade:1") == operations.count("trade:2") == 1
    assert operations.index("travel:0") < operations.index("unavailable:1") < operations.index("trade:1")
    assert operations.index("travel:1") < operations.index("passenger_startup") < operations.index("trade:2")
    assert operations.index("trade:2") < operations.index("joint_replan")
    assert operations.index("joint_replan") < operations.index("recruit:海角城") < operations.index("travel:2")
    for visit in result["city_visits"][:2]:
        assert not any(phase["key"].startswith("passenger_") for phase in visit["phases"])
    assert "passenger_settlement" not in {phase["key"] for phase in result["city_visits"][2]["phases"]}


@pytest.mark.parametrize("later_result,expected_reason,expected_reads", [
    ("unreadable", "passenger_startup_not_read", 2),
    ("occupied", "cabin_occupied", 2),
    ("terminal", "route_exhausted", 2),
    ("fatigue_exhausted", "passenger_startup_not_read", 1),
    ("failed", "passenger_startup_main_not_restored", 2),
])
def test_pending_passenger_terminal_and_recovery_rules(attached, monkeypatch, later_result, expected_reason, expected_reads):
    operations, state = attached
    startup = trade.read_passenger_startup
    checked = []

    def read_at_visit(*args, **kwargs):
        checked.append(state["travel_index"])
        if not state["travel_index"] or later_result == "unreadable":
            return {"page_state": "city_main", "deferred_reason": "passenger_startup_unreadable"}
        if later_result == "failed":
            raise PassengerPcError(expected_reason, "cannot restore station main")
        if later_result == "occupied":
            state["occupied_seats"] = 2
        return startup(*args, **kwargs)

    monkeypatch.setattr(trade, "read_passenger_startup", read_at_visit)
    target = None
    if later_result == "terminal":
        first, *_ = routes()
        state["freight_route"] = [{**first, "buy_products": ["货物"], "buy_product_ids": ["1"],
                                   "expected_profit_exact": "50"}]
        target = 50
    if later_result == "fatigue_exhausted":
        state["freight_route"] = routes()[:1]
    result = run_attached(fatigue_budget=100 if later_result == "fatigue_exhausted" else 200, target_profit=target)
    assert checked == list(range(expected_reads))
    assert not any(op.startswith("recruit:") for op in operations)
    if later_result == "failed":
        assert result["reason"] == expected_reason
        assert result["execution"]["completed_leg_count"] == 1
        assert "trade:1" not in operations and "travel:1" not in operations
    else:
        assert result["success"] is True
        assert result["passenger"]["stop_reason"] == expected_reason
        if later_result == "terminal":
            assert result["passenger"]["activation_visit_index"] == 1
            assert result["expected_passenger_revenue"] == result["passenger"]["flyers_used"] == 0


def test_cancel_during_arrival_passenger_read_never_starts_the_next_leg(attached, monkeypatch):
    operations, state = attached

    def read_at_visit(*args, **kwargs):
        if state["travel_index"]:
            raise asyncio.CancelledError()
        return {"page_state": "city_main", "deferred_reason": "passenger_entry_unavailable"}

    monkeypatch.setattr(trade, "read_passenger_startup", read_at_visit)
    with pytest.raises(asyncio.CancelledError):
        run_attached(fatigue_budget=200)
    assert "travel:0" in operations
    assert "trade:1" not in operations and "travel:1" not in operations


def test_joint_plan_uses_live_settings_and_can_choose_a_passenger_only_leg(attached, monkeypatch):
    operations, state = attached
    requests = []
    price_route = trade.resonance_pc_trade_plan_optimal_route

    def planner(**kwargs):
        operations.append("freight_plan")
        requests.append(deepcopy({k: v for k, v in kwargs.items() if k != "resonance_pc_trade_planner"}))
        if "passenger_options" in kwargs:
            state["freight_route"] = [dict(routes()[0], buy_products=[], buys=[], buy_product_ids=[],
                                           expected_profit=0, expected_profit_exact="0")]
        return price_route(**kwargs)

    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", planner)
    plain = run_attached(auto_passenger=False, auto_trailer=True)
    assert "passenger_startup" not in operations
    assert all("passenger_options" not in request for request in requests)
    operations.clear()
    requests.clear()

    loaded = run_attached(auto_trailer=True, passenger_options={"max_flyers": 70, "min_trip_revenue": 100})

    observed = requests[0]["passenger_options"]
    assert observed["seat_capacity"] == 64 and observed["transport_level"] == 29
    assert observed["scores"] == {key: 1234 for key in SCORE_NAMES}
    assert requests[0]["passenger_inventory"] == 70
    assert requests[0]["passenger_target"] == requests[0]["passenger_max_flyers"] == 70
    assert requests[0]["passenger_min_trip_revenue"] == 100
    assert_route_preserved(plain["route"], routes())
    assert_route_preserved(loaded["route"], state["freight_route"])
    assert loaded["route"][0]["buy_products"] == []
    assert loaded["expected_profit"] == 0 < loaded["expected_passenger_revenue"] == loaded["expected_combined_profit"]
    assert loaded["success"] is True
    assert loaded["passenger"]["flyers_used"] == 70
    assert loaded["passenger"]["initial_inventory"] == 70
    assert loaded["passenger"]["stop_reason"] == "max_flyers_reached"
    assert loaded["passenger"]["extra_revenue"] is None
    assert loaded["passenger"]["seat_level"] == 5
    assert loaded["passenger"]["furniture_bonus_bps"] == 0
    assert operations.count("passenger_startup") == 1
    assert operations.index("passenger_startup") < operations.index("open_panel") < operations.index("market")
    assert operations.index("market") < operations.index("freight_plan") < operations.index("trade:0")
    assert operations.index("trade:0") < operations.index("recruit:海角城") < operations.index("travel:0")
    assert operations.index("travel:0") < operations.index("passenger_settle") < operations.index("final_sale")


@pytest.mark.parametrize("task,node", [("preview_trade_plan_pc", "run"), ("auto_cycle_trade_pc", "finish")])
def test_task_returns_all_joint_income_fields(task, node):
    path = Path(__file__).resolve().parents[2] / "plans/resonance_pc/tasks" / f"{task}.yaml"
    returns = yaml.safe_load(path.read_text(encoding="utf-8"))[task]["returns"]
    fields = {"expected_profit": 3.5, "expected_passenger_revenue": 4,
              "expected_combined_profit": 7.5, "expected_combined_profit_exact": "15/2"}
    env = NativeEnvironment()
    for key, value in fields.items():
        assert env.from_string(returns[key]).render(nodes={node: {"output": fields}}) == value


@pytest.mark.parametrize("stock,settings,reads,planned", [
    (70, {"max_flyers": 70}, 1, True), (9, {"max_flyers": 70}, 1, False),
    (70, {"max_flyers": 5}, 1, False), (70, {"max_flyers": 70, "min_trip_revenue": 10**9}, 1, False),
    (70, {"max_flyers": 70, "recruitment_city_ids": []}, 0, False),
])
def test_real_joint_solver_and_runner_respect_live_allowance(attached, monkeypatch, stock, settings, reads, planned):
    from plans.resonance_pc.src.actions.trade_planner_pc_actions import resonance_pc_trade_plan_optimal_route

    operations, state = attached
    state["passenger_stock"] = stock
    market = Market()
    monkeypatch.setattr(market, "get_snapshot", lambda **kw: {"snapshot_id": "market", "products": {}}, raising=False)
    planner = trade.ResonancePcTradePlannerService(market)
    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", resonance_pc_trade_plan_optimal_route)
    result = run_attached(resonance_pc_trade_planner=planner, resonance_pc_market_data=market,
                          passenger_options=settings, available_city_ids=["11", "15"], fatigue_budget=100,
                          target_profit=1)
    assert operations.count("passenger_startup") == reads
    assert result["expected_profit"] == 0
    if planned:
        assert result["planning_status"] == "ok" and result["status"] == "completed"
        assert result["expected_combined_profit"] == result["expected_passenger_revenue"] > 0
        assert result["city_path_ids"] == ["15", "11"] and result["route"][0]["buy_products"] == []
        assert operations.index("travel:0") < operations.index("passenger_settle") < operations.index("final_sale")
    else:
        assert result["planning_status"] == "target_unreachable" and not result["route"]
        assert "travel:0" not in operations


def test_live_settings_feed_the_passenger_model(attached, monkeypatch):
    _, state = attached
    state["seat_capacity"] = 42
    planner_calls = []
    plan_passengers = passenger.build_passenger_plan

    def plan(route, options, **kwargs):
        planner_calls.append(deepcopy((route, options, kwargs)))
        return plan_passengers(route, options, **kwargs)

    monkeypatch.setattr(passenger, "build_passenger_plan", plan)
    settings = {"max_flyers": 70, "min_trip_revenue": 100, "seat_level": 3, "furniture_bonus_bps": 1250,
                "recruitment_city_ids": ["15"]}
    result = run_attached(passenger_options=settings)

    assert result["success"] is True
    assert result["passenger_options"] == settings
    assert {key: result["passenger"][key] for key in settings} == settings
    route, options, kwargs = planner_calls[0]
    assert_route_preserved(result["route"], route)
    assert {key: options[key] for key in ("seat_level", "furniture_bonus_bps", "seat_capacity",
                                          "cleanliness_bps", "transport_level", "recruitment_city_ids")} == {
        "seat_level": 3, "furniture_bonus_bps": 1250, "seat_capacity": 42, "cleanliness_bps": 8750,
        "transport_level": 29, "recruitment_city_ids": ["15"],
    }
    assert options["scores"] == {key: 1234 for key in SCORE_NAMES}
    assert kwargs["inventory"] == 70
    assert kwargs["max_flyers"] == 70
    assert kwargs["min_trip_revenue"] == 100


@pytest.mark.parametrize("server_day,stock,expected_cap,quoted_maximum", [
    (datetime(2026, 11, 23, 12), 70, 79, 70),
    (datetime(2026, 11, 23, 12), 85, 79, 80),
    (datetime(2026, 11, 28, 12), 455, 129, 450),
])
def test_migrated_automatic_flyer_target_reaches_planner_as_net_allowance(
    attached, monkeypatch, server_day, stock, expected_cap, quoted_maximum,
):
    operations, state = attached
    state["passenger_stock"] = stock
    resolver_calls = []
    planner_calls = []
    plan_passengers = passenger.build_passenger_plan

    def resolve(options):
        resolver_calls.append((list(operations), options["transport_level"]))
        return resolve_flyer_target(options, now=server_day)

    def plan(route, options, **kwargs):
        planner_calls.append((kwargs["inventory"], kwargs["max_flyers"], kwargs["min_trip_revenue"]))
        return plan_passengers(route, options, **kwargs)

    monkeypatch.setattr(trade, "resolve_flyer_target", resolve)
    monkeypatch.setattr(passenger, "build_passenger_plan", plan)
    settings = normalize_passenger_settings({"flyer_target": 0, "min_trip_revenue": 100}, migrate_legacy=True)
    assert settings["max_flyers"] is None

    result = run_attached(passenger_options=settings)

    assert result["success"] is True
    assert len(resolver_calls) == 1
    operations_at_resolution, level = resolver_calls[0]
    assert "passenger_startup" in operations_at_resolution and level == 29
    assert result["passenger_options"]["max_flyers"] is None
    assert result["passenger"]["max_flyers"] == expected_cap
    assert planner_calls[0] == (stock, expected_cap, 100)
    assert state["passenger_quotes"] == [quoted_maximum]
    assert result["passenger"]["flyers_used"] == 70
    assert result["passenger"]["remaining_max_flyers"] == expected_cap - 70
    assert result["passenger"]["inventory"] == stock - 70
    batch, = result["passenger"]["batches"]
    assert batch["trip"]["expected_flyers_used"] == 70
    assert batch["trip"]["maximum_flyers"] == quoted_maximum


def test_actual_debit_above_estimate_finishes_loaded_batch_and_freight(attached):
    operations, state = attached
    state.update(passenger_stock=455, passenger_used=140)

    result = run_attached(passenger_options={"max_flyers": 129})

    assert result["success"] is True
    assert state["passenger_quotes"] == [450]
    assert operations.count("passenger_settle") == 1
    assert "final_sale" in operations
    assert result["passenger"]["stop_reason"] == "passenger_actual_flyers_exceeded"
    assert result["passenger"]["flyers_used"] == 140
    assert result["passenger"]["remaining_max_flyers"] == 0
    assert result["passenger"]["loaded_destination"] is None
    assert result["requires_manual_completion"] is False


def test_occupied_cabin_skips_all_passenger_work_and_continues_freight(attached, monkeypatch):
    operations, state = attached
    state["occupied_seats"] = 14
    monkeypatch.setattr(trade, "FreightPassengerSession",
                        lambda *args, **kwargs: pytest.fail("An occupied cabin cannot start a passenger session"))

    result = run_attached()

    assert result["success"] is True
    assert result["passenger"]["status"] == "skipped"
    assert result["passenger"]["stop_reason"] == "cabin_occupied"
    assert result["passenger"]["startup"]["available_seats"] == 50
    assert result["passenger"]["startup"]["occupied_seats"] == 14
    assert state["context"].data["freight_passenger"]["stop_reason"] == "cabin_occupied"
    assert not any(phase["key"].startswith("passenger_") for visit in result["city_visits"] for phase in visit["phases"])
    assert operations == ["passenger_startup", "open_panel", "market",
                          "trade:0", "travel:0", "open_panel", "trade:1", "travel:1", "open_panel", "final_sale"]


@pytest.mark.parametrize("startup_error,page_state,code", [
    (PassengerPcError("passenger_startup_capacity_unreadable", "seat count unconfirmed"),
     "city_main", "passenger_startup_capacity_unreadable"),
    (None, "unknown", "passenger_startup_main_not_restored"),
])
def test_unconfirmed_passenger_startup_blocks_market_and_freight(attached, startup_error, page_state, code):
    operations, state = attached
    state.update(startup_error=startup_error, startup_page_state=page_state)

    with pytest.raises((PassengerPcError, trade.CityTradeFlowError)) as error:
        run_attached()

    assert error.value.code == code
    assert operations == ["passenger_startup"]


@pytest.mark.parametrize("max_flyers,cities,reason", [
    (150, ["11"], "live_data_required"),
    (None, ["11"], "live_data_required"),
    (0, ["11"], "max_flyers_zero"),
    (None, [], "no_recruitment_cities"),
])
def test_offline_preview_reports_passenger_startup_status(attached, monkeypatch, max_flyers, cities, reason):
    operations, _ = attached
    monkeypatch.setattr(trade, "read_passenger_startup",
                        lambda *args, **kwargs: pytest.fail("Offline preview cannot use live game input"))
    settings = {"max_flyers": max_flyers, "min_trip_revenue": 5000, "seat_level": 4, "furniture_bonus_bps": 1000,
                "recruitment_city_ids": cities}

    result = asyncio.run(trade.resonance_pc_preview_trade_plan_flow(
        start_city_id="15", auto_passenger=True, passenger_options=settings,
        resonance_pc_market_data=Market(), resonance_pc_trade_planner=object(),
    ))

    assert result["success"] is True
    assert_route_preserved(result["route"], routes())
    assert result["passenger"] == {
        "enabled": True, "status": "skipped", "stop_reason": reason, **settings,
    }
    assert result["passenger_options"] == settings
    assert not any(phase["key"].startswith("passenger_") for visit in result["city_visits"] for phase in visit["phases"])
    assert operations == ["market"]


def test_cross_stop_batch_does_not_recruit_or_settle_at_intermediate_stop(attached, monkeypatch):
    operations, state = attached
    route = [dict(routes()[0]),
             {"from_city_id": "11", "from_city": "海角城", "to_city_id": "13", "to_city": "汇流塔",
              "buy_products": [], "raise_to_cap": False, "travel_fatigue": 100}]
    state["freight_route"] = route

    trip = {"from_index": 0, "to_index": 2, "from_city_id": "15", "to_city_id": "13",
            "from_city": "岚心城", "to_city": "汇流塔", "expected_flyers_used": 70,
            "expected_revenue": 200}

    def plan(route, options, **kwargs):
        return {"trips": [trip] if kwargs.get("start_index", 0) == 0 else [], "expected_revenue": 200}

    monkeypatch.setattr(passenger, "build_passenger_plan", plan)
    monkeypatch.setattr(passenger, "price_passenger_quote",
                        lambda trip, options, maximum: {**trip, "maximum_flyers": maximum})
    result = run_attached()

    assert result["success"] is True
    assert [op for op in operations if op.startswith("recruit:")] == ["recruit:汇流塔"]
    assert operations.count("passenger_settle") == 1
    assert operations.index("trade:1") < operations.index("travel:1") < operations.index("passenger_settle")
    assert operations.index("passenger_settle") < operations.index("final_sale")


def test_initial_inventory_is_read_even_if_start_city_cannot_recruit(attached):
    operations, state = attached
    route = routes()
    route[0].update(from_city_id="17", from_city="塔图站", from_city_key="tatu_station")
    state["city"].update(city_name="塔图站", city_key="tatu_station")
    state["freight_route"] = route

    result = run_attached()

    assert result["success"] is True
    assert_route_preserved(result["route"], route)
    assert operations.count("passenger_startup") == 1
    assert operations.index("passenger_startup") < operations.index("travel:0") < operations.index("recruit:岚心城")
    assert operations.index("travel:1") < operations.index("passenger_settle") < operations.index("final_sale")


@pytest.mark.parametrize("cities,recruitment", [
    (None, ["recruit:海角城"]),
    (["11"], ["recruit:岚心城"]),
])
def test_saved_recruitment_cities_filter_origins_without_changing_freight(attached, cities, recruitment):
    operations, _ = attached

    result = run_attached(passenger_options={"max_flyers": 70, "recruitment_city_ids": cities})

    assert result["success"] is True
    assert_route_preserved(result["route"], routes())
    assert result["passenger_options"]["recruitment_city_ids"] == cities
    assert [operation for operation in operations if operation.startswith("recruit:")] == recruitment
    if cities == ["11"]:
        assert operations.index("travel:0") < operations.index("recruit:岚心城") < operations.index("travel:1")
    assert "final_sale" in operations


@pytest.mark.parametrize("cape_island_action", ["invest", "collect_income"])
def test_settlement_precedes_selected_island_action(attached, monkeypatch, cape_island_action):
    operations, _ = attached

    async def investment(**kwargs):
        assert kwargs["cape_island_actions"] == [cape_island_action]
        operations.append(cape_island_action)
        if cape_island_action == "collect_income":
            return {"success": True, "triggered": True, "status": "collected", "page_state": "city_main",
                    "income": {"collected_amount": 2817976}}
        return {"success": True, "triggered": True, "status": "invested", "page_state": "city_main"}

    monkeypatch.setattr(trade, "_execute_cape_island_investment_after_arrival", investment)
    result = run_attached(auto_cape_island_investment=True, cape_island_action=cape_island_action)

    assert result["success"] is True
    assert operations.index("passenger_settle") < operations.index(cape_island_action)
    income_mode = cape_island_action == "collect_income"
    assert result["execution"]["cape_island_collected_amount"] == (2817976 if income_mode else 0)
    assert result["execution"]["cape_island_invested_count"] == (0 if income_mode else 1)


@pytest.mark.parametrize("selected,enabled,expected_visits", [
    ([], True, 0), (["invest", "collect_income", "collect_garbage"], False, 0),
    (["invest", "collect_income", "collect_garbage"], True, 1),
])
def test_arrival_multiselect_visits_once_and_counts_each_receipt(attached, monkeypatch, selected, enabled,
                                                                 expected_visits):
    calls = []

    async def visit(**kwargs):
        calls.append(kwargs["cape_island_actions"])
        return {"triggered": True, "status": "completed", "page_state": "city_main",
                "income": {"status": "collected", "collected_amount": 230},
                "garbage": {"status": "collected", "collected_count": 1120},
                "investment": {"status": "skipped", "reason": "all_metrics_capped"}}

    monkeypatch.setattr(trade, "_execute_cape_island_investment_after_arrival", visit)
    result = run_attached(auto_cape_island_investment=enabled, cape_island_actions=selected)
    assert result["success"] is True
    assert calls == [["collect_garbage", "collect_income", "invest"]] * expected_visits
    assert result["execution"]["cape_island_garbage_collected_count"] == 1120 * expected_visits
    assert result["execution"]["cape_island_collected_amount"] == 230 * expected_visits
    assert result["execution"]["cape_island_invested_count"] == 0


def test_failed_second_island_operation_keeps_first_receipt_in_route_summary(attached, monkeypatch):
    async def partial_visit(**kwargs):
        raise trade.CityTradeFlowError("income_page_timeout", "timeout", {
            "cape_island_visit": {"triggered": True, "status": "failed",
                                  "garbage": {"status": "collected", "collected_count": 1120}},
        })
    monkeypatch.setattr(trade, "_execute_cape_island_investment_after_arrival", partial_visit)
    result = run_attached(auto_cape_island_investment=True, cape_island_actions=["collect_garbage", "collect_income"])
    assert result["success"] is False
    assert result["execution"]["cape_island_garbage_collected_count"] == 1120
    assert result["execution"]["cape_island_collected_amount"] == 0


@pytest.mark.parametrize("failure", ["recruit_failure", "settlement_failure"])
def test_submitted_or_settlement_failure_keeps_destination_and_stops_freight(attached, failure):
    operations, state = attached
    state[failure] = True
    result = run_attached()

    assert result["success"] is False
    assert result["requires_manual_completion"] is True
    assert result["loaded_destination"]["city_name"] == "海角城"
    assert "trade:1" not in operations and "final_sale" not in operations
    if failure == "recruit_failure":
        assert "travel:0" not in operations
    else:
        assert result["execution"]["leg_results"][0]["travel"]["success"] is True


def test_refund_reaches_next_segment_and_insufficient_route_keeps_unused_allowance(attached, monkeypatch):
    _, state = attached
    state["passenger_used"] = 10
    plan_route = trade.resonance_pc_trade_plan_optimal_route
    balances = []

    def observe(**request):
        balances.append((request["passenger_inventory"], request["passenger_max_flyers"]))
        return plan_route(**request)

    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", observe)

    result = run_attached(passenger_options={"max_flyers": 1000})

    assert result["success"] is True
    assert balances[:2] == [(70, 1000), (60, 990)]
    assert result["passenger"]["batches"][0]["trip"]["expected_flyers_used"] == 70
    assert result["passenger"]["stop_reason"] in {"route_exhausted", "no_eligible_trips"}
    assert 0 < result["passenger"]["flyers_used"] < result["passenger"]["max_flyers"]
    assert result["passenger"]["remaining_max_flyers"] > 0
    assert result["passenger"]["loaded_destination"] is None


@pytest.mark.parametrize("settings,reason", [
    ({"max_flyers": 0}, "max_flyers_zero"),
    ({"max_flyers": 70, "recruitment_city_ids": []}, "no_recruitment_cities"),
    ({"max_flyers": None, "recruitment_city_ids": []}, "no_recruitment_cities"),
])
def test_deterministically_skipped_passenger_does_not_open_game_pages(attached, settings, reason):
    operations, state = attached
    state["startup_error"] = PassengerPcError("unexpected_startup", "Passenger UI must remain closed")

    result = run_attached(passenger_options=settings)

    assert result["success"] is True
    assert_route_preserved(result["route"], routes())
    assert result["passenger"]["status"] == "skipped"
    assert result["passenger"]["stop_reason"] == reason
    assert result["passenger"]["flyers_used"] == 0 and "startup" not in result["passenger"]
    assert state["context"].data["freight_passenger"] == result["passenger"]
    assert state["passenger_stock"] == 70
    assert operations[0] == "open_panel" and "final_sale" in operations
    assert all(not op.startswith(("passenger_", "recruit:")) for op in operations)
    assert not any(phase["key"].startswith("passenger_") for visit in result["city_visits"] for phase in visit["phases"])


@pytest.mark.parametrize("settings,reason", [
    ({"max_flyers": 69}, "passenger_max_flyers_exceeded"),
    ({"max_flyers": 70, "min_trip_revenue": 1_000_000_000}, "passenger_revenue_below_minimum"),
])
def test_ineligible_passenger_batches_are_not_recruited(attached, settings, reason, monkeypatch):
    operations, state = attached
    original_plan = passenger.build_passenger_plan
    rejection_reasons = []

    def plan(route, options, **kwargs):
        result = original_plan(route, options, **kwargs)
        rejection_reasons.append(result["stop_reason"])
        return result

    monkeypatch.setattr(passenger, "build_passenger_plan", plan)

    result = run_attached(passenger_options=settings)

    assert result["success"] is True
    assert result["passenger"]["flyers_used"] == 0
    assert state["passenger_stock"] == 70
    assert not any(op.startswith("recruit:") for op in operations)
    assert "final_sale" in operations
    assert reason in rejection_reasons


@pytest.mark.parametrize("options", [
    {"seat_capacity": 64}, {"max_flyers": True}, {"min_trip_revenue": -1},
    {"seat_level": 6}, {"furniture_bonus_bps": 1.5},
    {"recruitment_city_ids": "11"}, {"recruitment_city_ids": [11]},
])
def test_invalid_options_rejected_before_game(harness, options):
    operations, _ = harness
    with pytest.raises(ValueError):
        run_attached(passenger_options=options)
    assert operations == []


def test_fixed_attachment_rejected_before_game(harness):
    operations, _ = harness
    with pytest.raises(ValueError, match="free"):
        run_attached(trade_mode="fixed", fixed_route_city_ids=["15", "11"])
    assert operations == []


def test_submitted_cancellation_reaches_framework_cleanup_evidence(attached, monkeypatch):
    operations, state = attached

    def cancel(destination, **kwargs):
        kwargs["submission_observer"]()
        raise asyncio.CancelledError()

    monkeypatch.setattr(passenger, "_recruit_passengers_by_flyer", cancel)
    with pytest.raises(asyncio.CancelledError):
        run_attached()
    evidence = state["context"].data["freight_passenger"]
    assert evidence["requires_manual_completion"] is True
    assert evidence["loaded_destination"]["state"] == "submitted_unknown"
    assert "travel:0" not in operations


def test_terminal_guard_never_sells_with_unsettled_passengers(attached, monkeypatch):
    operations, _ = attached

    async def no_settlement(self, index, **kwargs):
        return {"page_state": kwargs["page_state"]}

    monkeypatch.setattr(passenger.FreightPassengerSession, "after_arrival", no_settlement)
    result = run_attached()

    assert result["success"] is False and result["reason"] == "passenger_batch_unsettled"
    assert result["requires_manual_completion"] is True
    assert "final_sale" not in operations


def test_passenger_replanning_events_never_advance_freight_revision(attached):
    _, state = attached

    class Bus:
        def __init__(self):
            self.events = []

        async def publish(self, event):
            self.events.append(event.payload)

    async def run():
        bus = Bus()
        reporter = trade._TradeProgressReporter(bus, "attached", asyncio.get_running_loop())
        token = trade._ACTIVE_PROGRESS_REPORTER.set(reporter)
        try:
            result = await trade.resonance_pc_auto_cycle_trade_flow.__wrapped__(
                auto_passenger=True, passenger_options={"max_flyers": 70},
                preflight_carriage_snapshot=_carriage_snapshot(),
                app=object(), ocr=object(), vision=object(), state_store=object(),
                resonance_pc_city_shop_data=object(), resonance_pc_market_data=Market(),
                resonance_pc_trade_planner=object(), context=state["context"], engine=state["engine"],
                auto_cape_island_investment=False, auto_rubbish_recycling=False)
        finally:
            trade._ACTIVE_PROGRESS_REPORTER.reset(token)
        return result, bus.events

    result, events = asyncio.run(run())

    assert result["success"] is True
    assert [event["state"] for event in events if event["stage"] == "passenger_startup"] == ["started", "completed"]
    revision = 0
    for event in events:
        if event["stage"] == "planning" and event["state"] == "completed":
            revision += 1
        assert event["data"]["route_revision"] == revision
    assert revision == 2
    assert [event for event in events if event["stage"] == "passenger_planning"][-1]["data"]["passenger"]["loaded_destination"] is None
