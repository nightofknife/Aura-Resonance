"""Freight waste allowance examples and public request boundaries, offline only."""
from __future__ import annotations

import inspect
import random

import pytest

from packages.aura_core.scheduler.validation import InputValidator
from tests.contracts.test_resonance_pc_book_budget_contract import task
from tests.freight_task_templates import render_run_params
from tests.unit.test_resonance_pc_freight_mode_solver import assert_oracle, enumerate_oracle, product, solve, solver
from tests.unit.test_resonance_pc_sparkling_water_trade import harness, routes, run_full, scripted_planner
from tests.unit.test_resonance_pc_freight_planner_service import service, plan


@pytest.mark.parametrize("backend", ["dense"])
@pytest.mark.parametrize("mode", ["free"])
@pytest.mark.parametrize("limit,books,quantity,waste", [(200, 1, 600, 200)])
def test_600_capacity_400_stock_uses_one_book_at_inclusive_waste_boundary(
        backend, mode, limit, books, quantity, waste):
    result = solve(solver(lots={"A": {"p": 400}}), cargo_capacity=600,
                   trade_mode=mode, fixed_route_city_ids=["A", "B"],
                   book_policy="fill", book_budget=None, book_waste_limit=limit,
                   book_profit_threshold=10**12, _backend=backend)
    assert result["status"] == "ok"
    assert result["books_used"] == books
    leg = result["route"][0]
    assert leg["loaded_quantity"] == quantity
    assert leg["book_waste_quantity"] == waste
    assert leg["book_stop_reason"] == ("capacity_reached" if books else "book_waste_limit")
    assert result["book_waste_limit"] == result["request"]["book_waste_limit"] == limit


@pytest.mark.parametrize("mode,target", [("free", 4000)])
def test_single_stop_limit_caps_fill_for_all_route_objectives(mode, target):
    result = solve(solver(lots={"A": {"p": 400}}), cargo_capacity=1000,
                   trade_mode=mode, fixed_route_city_ids=["A", "B"], target_profit=target,
                   book_policy="fill", book_budget=None, book_waste_limit=200,
                   book_limit_per_stop=1)
    assert result["status"] == "ok"
    assert result["book_limit_per_stop"] == result["request"]["book_limit_per_stop"] == 1
    assert result["expected_profit"] == 8000
    leg = result["route"][0]
    assert leg["books_used"] == leg["legal_book_limit"] == 1
    assert leg["loaded_quantity"] == 800
    assert leg["book_stop_reason"] == "per_stop_book_limit"


def test_single_stop_limit_changes_maximum_reachable_profit_for_target():
    result = solve(solver(lots={"A": {"p": 400}}), cargo_capacity=1000,
                   book_policy="fill", book_budget=None, book_waste_limit=200,
                   book_limit_per_stop=1, target_profit=9000)
    assert result["status"] == "target_unreachable"
    assert result["maximum_reachable_profit"] == 8000


@pytest.mark.parametrize("waste_limit,book_budget,stop_limit,books,quantity,reason", [(200, 1, 2, 1, 800, "total_book_budget")])
def test_single_stop_limit_keeps_existing_fill_constraints(
        waste_limit, book_budget, stop_limit, books, quantity, reason):
    result = solve(solver(lots={"A": {"p": 400}}), cargo_capacity=1000,
                   book_policy="fill", book_budget=book_budget, book_waste_limit=waste_limit,
                   book_limit_per_stop=stop_limit)
    assert result["book_limit_per_stop"] == (stop_limit if book_budget != 0 else None)
    leg = result["route"][0]
    assert leg["books_used"] == books
    assert leg["loaded_quantity"] == quantity
    if reason is not None:
        assert leg["book_stop_reason"] == reason


@pytest.mark.parametrize("threshold,reason", [(2000, "per_stop_book_limit")])
def test_single_stop_limit_distinguishes_an_inclusive_profit_threshold(threshold, reason):
    result = solve(solver(lots={"A": {"p": 400}}), cargo_capacity=1000,
                   book_policy="profit", book_budget=None, book_limit_per_stop=1,
                   book_profit_threshold=threshold)
    leg = result["route"][0]
    assert leg["books_used"] == 1
    assert leg["book_stop_reason"] == reason


def test_single_stop_limit_resets_when_fixed_route_revisits_a_city():
    model = solver(costs={"A": {"B": 1}, "B": {"A": 1}},
                   products={"p": product("p", {"A": 1, "B": 1}, {"A": 11, "B": 11})},
                   lots={"A": {"p": 1}, "B": {"p": 1}})
    result = solve(model, cargo_capacity=4, fatigue_budget=3,
                   trade_mode="fixed", fixed_route_city_ids=["A", "B", "A"],
                   book_policy="fill", book_budget=None, book_limit_per_stop=1)
    assert result["city_path_ids"] == ["A", "B", "A", "B"]
    assert [leg["books_used"] for leg in result["route"]] == [1, 1, 1]


def test_waste_counts_all_eligible_goods_and_ignores_unprofitable_goods():
    model = solver(products={"p": product("p", {"A": 1}, {"B": 11}),
                             "q": product("q", {"A": 1}, {"B": 2}),
                             "loss": product("loss", {"A": 10}, {"B": 1})},
                   lots={"A": {"p": 200, "q": 200, "loss": 9999}})
    result = solve(model, cargo_capacity=600, book_policy="fill", book_budget=None,
                   book_waste_limit=200, book_profit_threshold=10**12)
    assert result["books_used"] == 1
    assert result["route"][0]["book_waste_quantity"] == 200
    assert result["route"][0]["buy_product_ids"] == ["p", "q"]


def test_whole_route_book_budget_is_shared_between_cities():
    model = solver(cities=("A", "B", "C"), costs={"A": {"B": 1}, "B": {"C": 1}, "C": {}},
                   products={"p": product("p", {"A": 1}, {"B": 11}),
                             "q": product("q", {"B": 1}, {"C": 101})},
                   lots={"A": {"p": 400}, "B": {"q": 400}})
    result = solve(model, cargo_capacity=600, fatigue_budget=2, required_end_city_ids=["C"],
                   book_policy="fill", book_budget=1, book_waste_limit=200,
                   book_profit_threshold=10**12)
    assert result["books_used"] == 1
    assert [leg["books_used"] for leg in result["route"]] == [0, 1]
    assert [leg["loaded_quantity"] for leg in result["route"]] == [400, 600]


def test_task_schema_forwards_waste_limit_to_action():
    name = "auto_cycle_trade_pc"
    from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as trade
    spec = task(name)
    supplied = dict(book_policy="fill", book_budget=1, book_waste_limit=200)
    if name == "preview_trade_plan_pc":
        supplied["start_city_id"] = "1"
    ok, inputs = InputValidator(None).validate_inputs_against_meta(spec["meta"]["inputs"], supplied)
    assert ok, inputs
    rendered = render_run_params(spec, inputs)
    action = trade.resonance_pc_auto_cycle_trade_flow if name == "auto_cycle_trade_pc" else trade.resonance_pc_preview_trade_plan_flow
    inspect.signature(action).bind(**rendered)
    assert rendered["book_waste_limit"] == 200


def test_single_stop_cap_is_cached_only_when_books_are_enabled(service):
    api, calls = service
    for cap in (None, 0, 1, 2, 1):
        result = plan(api, book_budget=None, book_limit_per_stop=cap)
        assert result["book_limit_per_stop"] == (cap or None)
    assert [call["book_limit_per_stop"] for call in calls] == [None, 1, 2]
    assert plan(api, book_budget=0, book_limit_per_stop=1) == plan(api, book_budget=0)
    assert len(calls) == 4


def test_single_stop_cap_requires_nonnegative_integer_when_books_are_enabled():
    cap = True
    with pytest.raises(ValueError, match="book_limit_per_stop"):
        solve(solver(), book_budget=None, book_limit_per_stop=cap)


def test_execution_request_preserves_fill_waste_limit(harness, monkeypatch):
    from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as trade
    calls = []
    plan = scripted_planner(routes())
    def planner(**kwargs):
        calls.append(kwargs)
        return plan(**kwargs)
    monkeypatch.setattr(trade, "resonance_pc_trade_plan_optimal_route", planner)
    result = run_full(book_budget=1, book_policy="fill", book_waste_limit=200,
                      auto_sparkling_water=False)
    assert result["success"] is True
    assert len(calls) >= 2 and all(call["book_waste_limit"] == 200 for call in calls)
    assert result["book_waste_limit"] == result["input_snapshot"]["book_waste_limit"] == 200


def test_random_fill_target_matches_independent_exhaustive_routes():
    rng = random.Random(20261015)
    for case in range(100):
        cities = ("A", "B", "C")
        costs = {city: {dest: rng.randint(1, 3) for dest in cities if dest != city} for city in cities}
        products, lots = {}, {city: {} for city in cities}
        for index in range(2):
            pid = f"p{index}"
            products[pid] = product(pid, {city: rng.randint(1, 5) for city in cities},
                                   {city: rng.randint(2, 10) for city in cities})
            for city in cities:
                lots[city][pid] = rng.randint(1, 3)
        model = solver(cities=cities, costs=costs, products=products, lots=lots)
        capacity, budget = rng.randint(2, 7), rng.randint(1, 4)
        books, waste, target = rng.choice([0, 1, 2, None]), rng.randint(0, capacity), rng.randint(1, 50)
        ends = rng.choice([None, ["B"], ["B", "C"]])
        expected, maximum = enumerate_oracle(model, mode="target", policy="profit" if books == 0 else "fill", capacity=capacity,
            books=books, threshold=10**12, negotiation="disabled", budget=budget, target=target,
            endpoints=ends, waste_limit=waste)
        actual = solve(model, book_policy="fill", cargo_capacity=capacity, fatigue_budget=budget,
            book_budget=books, book_waste_limit=waste, book_profit_threshold=10**12,
            target_profit=target, required_end_city_ids=ends)
        try:
            assert_oracle(actual, expected)
            assert actual["maximum_reachable_profit"] == maximum
        except AssertionError as exc:
            raise AssertionError(f"case={case}, expected={expected}, actual={actual}") from exc
