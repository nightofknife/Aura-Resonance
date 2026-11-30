import pytest

from tests.unit.test_resonance_pc_freight_mode_solver import product, solve, solver


@pytest.mark.parametrize("policy", ["required", "auto"])
@pytest.mark.parametrize("fatigue_budget", [4, 6])
def test_unprofitable_quotes_do_not_add_negotiations_to_fixed_navigation(policy, fatigue_budget):
    model = solver(
        cities=("A", "B", "C"),
        costs={"A": {"B": 1}, "B": {"C": 1}, "C": {}},
        products={
            "loss": product("loss", {"A": 100}, {"B": 10}),
            "gain": product("gain", {"B": 10}, {"C": 100}),
        },
        lots={"A": {"loss": 1}, "B": {"gain": 1}},
    )
    result = solve(
        model, trade_mode="fixed", fixed_route_city_ids=["A", "B", "C"],
        negotiation_policy=policy, fatigue_budget=fatigue_budget,
    )
    assert result["status"] == "ok"
    navigation, trade = result["route"]
    assert navigation["leg_type"] == "navigation"
    assert navigation["buys"] == []
    assert navigation["full_negotiation_used"] == 0
    assert navigation["expected_fatigue_cost_exact"] == "1"
    assert trade["full_negotiation_used"] == 2
    assert result["expected_fatigue_used_exact"] == "4"
    assert result["expected_profit_exact"] == "112"


def test_fixed_navigation_when_rounded_tax_erases_positive_unit_estimate():
    model = solver(
        cities=("A", "B", "C"),
        costs={"A": {"B": 1}, "B": {"C": 1}, "C": {}},
        products={
            "zero": product("zero", {"A": 14}, {"B": 10}),
            "gain": product("gain", {"B": 10}, {"C": 100}),
        },
        lots={"A": {"zero": 1}, "B": {"gain": 1}},
    )
    # With both negotiations, the first unit costs 11 and sells for 12.
    # Its linear net estimate is 0.40, but the rounded purchase tax costs 1.
    result = solve(
        model, trade_mode="fixed", fixed_route_city_ids=["A", "B", "C"],
        negotiation_policy="required", fatigue_budget=4, book_budget=0,
        city_tax_rates_bps={"A": 500, "B": 500, "C": 500},
    )
    assert result["status"] == "ok"
    assert [leg["leg_type"] for leg in result["route"]] == ["navigation", "trade"]
    assert result["route"][0]["full_negotiation_used"] == 0
    assert result["expected_profit_exact"] == "106"
