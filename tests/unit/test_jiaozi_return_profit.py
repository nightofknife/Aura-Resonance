"""Exercise the two wallets and actual whole-row pricing with a frozen market."""
from fractions import Fraction

import pytest

from plans.resonance_pc.src.services.resonance_pc_jiaozi_planner import JiaoziPlanner
from tests.unit.test_resonance_pc_freight_mode_solver import product, solver


def plan(*, returns=None, rate="1/20", **overrides):
    # Return quotes are in local jiaozi. One delivery earns 100 jiaozi.
    returns = returns or {"229": ("笋干", 2, 60), "222": ("武林丝绸", 30, 1100)}
    products = {"1": product("岚心锦服", {"15": 1000}, {"21": 100})}
    for pid, (name, cost, sale) in returns.items():
        products[pid] = product(name, {"21": cost}, {"15": sale})
    model = solver(cities=("15", "21"), costs={"15": {"21": 1}, "21": {"15": 1}},
                   products=products, lots={"15": {"1": 1}, "21": dict.fromkeys(returns, 1)})
    model.snapshot["fetched_at"] = 1000
    reference = {}
    for pid, item in products.items():
        for side in item["market"].values():
            for city, quote in side.items():
                quote.update(time_epoch=1000, variation=100)
                if city == "21":
                    reference[pid] = int(quote["price"] / Fraction(rate))
    model.rules["jiaozi"] = dict(opens_at=900, closes_at=1100, jiaozi_per_iron=rate,
                                 reference_prices=reference)
    inputs = dict(profit_objective="jiaozi", start_city_id="15", allow_empty_return=False,
                  required_end_city_ids=["21"], opening_jiaozi_allowance=0, target_jiaozi=None,
                  iron_purchase_limit=None, jiaozi_progress={}, book_min_jiaozi_gain=0,
                  cargo_capacity=950, current_formation_id=None, fatigue_budget=3,
                  negotiation_policy="disabled", negotiation_budget=None, book_policy="profit",
                  book_budget=0, book_limit_per_stop=1, book_waste_limit=0,
                  city_tax_rates_bps={"15": 0, "21": 0})
    inputs.update(overrides)
    return JiaoziPlanner(model, lambda capacity, build: build()).solve(**inputs)


def test_loaded_return_buys_profitable_rows_and_debits_each_order():
    result = plan(fatigue_budget=5)
    assert [leg["buy_products"] for leg in result["route"]] == [
        ["岚心锦服"], ["笋干", "武林丝绸"], ["岚心锦服"], ["笋干", "武林丝绸"], ["岚心锦服"]]
    assert result["expected_jiaozi_spent"] == 64
    assert result["expected_jiaozi_net"] == 236
    assert result["expected_iron_net"] == -680


def test_optional_return_still_preserves_jiaozi():
    result = plan(allow_empty_return=True)
    assert result["route"][1]["buy_products"] == []
    assert result["expected_jiaozi_net"] == 200


def test_required_negotiation_prices_the_whole_return_order():
    result = plan(negotiation_policy="required", fatigue_budget=9)
    leg = result["route"][1]
    assert leg["bargain_to_cap"] and leg["raise_to_cap"]
    assert leg["buy_products"] == ["笋干", "武林丝绸"]
    assert leg["expected_jiaozi_spent"] == 26
    assert leg["expected_iron_net"] == 1392


@pytest.mark.parametrize(("wallet", "expected"), [
    (1, None), (2, ["笋干"]), (30, ["武林丝绸"]), (32, ["笋干", "武林丝绸"]),
])
def test_replan_picks_best_affordable_cart(wallet, expected):
    result = plan(start_city_id="21", fatigue_budget=1, required_end_city_ids=["15"],
                  jiaozi_progress={"net_exact": str(wallet), "delivered": True, "started": True})
    if expected is None:
        assert result["status"] == "no_plan"
    else:
        assert result["route"][0]["buy_products"] == expected


def test_profit_uses_taxed_cost_and_configured_conversion_not_gross_sales():
    # With one slot, tax and 1:10 conversion give 67 - 20 = 47 vs 250 - 210 = 40.
    result = plan(returns={"229": ("笋干", 2, 67), "222": ("武林丝绸", 20, 250)},
                  cargo_capacity=1, rate="1/10", city_tax_rates_bps={"21": 500, "15": 0})
    assert result["route"][1]["buy_products"] == ["笋干"]


def test_intermediate_budget_with_more_than_56_profitable_combinations():
    # Every subset has a different cost, with increasing profit. A sample of
    # just the cheapest and richest tiers loses some optimal orders.
    rows = {str(i): (f"货物{i}", 2**i, 30 * 2**i) for i in range(8)}
    result = plan(returns=rows, start_city_id="21", fatigue_budget=1, required_end_city_ids=["15"],
                  jiaozi_progress={"net_exact": "73", "delivered": True, "started": True})
    assert result["route"][0]["buy_products"] == ["货物0", "货物3", "货物6"]
    assert result["expected_jiaozi_spent"] == 73


def test_explicit_target_selects_most_profitable_cart_that_still_meets_it():
    result = plan(target_jiaozi=170)
    assert result["jiaozi_target_reached"]
    assert result["route"][1]["buy_products"] == ["武林丝绸"]
    assert result["expected_jiaozi_net"] == 170


def test_opening_allowance_can_cover_a_profitable_return_without_net_jiaozi_growth():
    result = plan(returns={"229": ("笋干", 2, 60), "222": ("武林丝绸", 110, 2700)},
                  opening_jiaozi_allowance=12, required_end_city_ids=["15"], fatigue_budget=2)
    assert result["route"][1]["buy_products"] == ["笋干", "武林丝绸"]
    assert result["expected_jiaozi_net"] == -12


def test_required_visits_can_reserve_money_for_later_returns():
    result = plan(returns={"229": ("笋干", 110, 2300), "222": ("武林丝绸", 120, 2700)},
                  start_city_id="21", required_arrivals={"15": 2}, required_end_city_ids=["15"],
                  jiaozi_progress={"net_exact": "120", "delivered": True, "started": True})
    assert result["arrival_requirements"]["status"] == "met"
    assert result["expected_jiaozi_spent"] == 220
    assert result["route"][0]["buy_products"] == result["route"][2]["buy_products"] == ["笋干"]
