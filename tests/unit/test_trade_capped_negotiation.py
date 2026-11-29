from fractions import Fraction

import pytest

from plans.resonance_pc.src.services.resonance_pc_trade_exact_solver import ResonancePcExactTradeSolver


def _market_solver(buy=100, sell=100, quantity=1):
    return ResonancePcExactTradeSolver(
        snapshot={"products": {"p": {"name": "p", "market": {
            "buy": {"A": {"price": buy}}, "sell": {"B": {"price": sell}},
        }}}},
        fatigue_payload={"costs": {"A": {"B": 1}, "B": {}}},
        buy_lot={"A": {"p": quantity}},
        trade_rules={
            "prestige_levels": {"20": {"general_tax_bps": 0, "extra_buy_bps": 0}},
            "negotiation": {
                "max_adjustment_bps": 2000, "attempt_fatigue": 8,
                "defaults": {"bargain_step_bps": 1000, "raise_step_bps": 1000,
                             "bargain_success_rates_bps": [5000], "raise_success_rates_bps": [5000]},
            },
        }, allowed_city_ids=["A", "B"],
    )


@pytest.mark.parametrize("limit,profit,fatigue", [
    (1, 10, 17), (4, Fraction(65, 2), 53), (5, Fraction(285, 8), 58),
])
def test_attempt_limit_changes_both_profit_and_fatigue(limit, profit, fatigue):
    plan = _market_solver().solve(start_city_id="A", fatigue_budget=100, cargo_capacity=1,
                                  negotiation_policy="required", negotiation_max_attempts=limit)
    assert plan["status"] == "ok"
    assert Fraction(plan["expected_profit_exact"]) == profit
    assert Fraction(plan["expected_fatigue_used_exact"]) == fatigue
    assert plan["route"][0]["settlement"]["net_profit"] == profit
    assert plan["request"]["negotiation_max_attempts"] == limit


def test_later_zero_success_rate_keeps_partial_adjustment_and_costs_attempts():
    plan = _market_solver().solve(start_city_id="A", fatigue_budget=49, cargo_capacity=1,
                                  negotiation_policy="required", negotiation_max_attempts=3,
                                  bargain_success_rates_bps=[10000, 0],
                                  raise_success_rates_bps=[10000, 0])
    assert plan["expected_profit_exact"] == "20"
    assert plan["expected_fatigue_used_exact"] == "49"
    assert plan["assumptions"]["bargain_profile"]["outcomes"] == [
        {"adjustment_bps": 1000, "probability_exact": "1"}]


@pytest.mark.parametrize("mode,target", [("free", None), ("free", Fraction(2, 5)),
                                        ("fixed", None)])
def test_subcoin_expectation_can_meet_fractional_target(mode, target):
    plan = _market_solver(5, 5).solve(start_city_id="A", fatigue_budget=17, cargo_capacity=1,
                                      negotiation_policy="required", negotiation_max_attempts=1,
                                      bargain_step_bps=2000, raise_step_bps=2000,
                                      bargain_success_rates_bps=[2000], raise_success_rates_bps=[2000],
                                      trade_mode=mode, fixed_route_city_ids=["A", "B"], target_profit=target)
    assert plan["status"] == "ok"
    assert plan["expected_profit_exact"] == "2/5"


def test_stage_probabilities_advance_on_success_and_clamp_at_cap():
    plan = _market_solver().solve(start_city_id="A", fatigue_budget=65, cargo_capacity=1,
                                  negotiation_policy="required", negotiation_max_attempts=3,
                                  bargain_step_bps=1500, bargain_success_rates_bps=[5000, 10000])
    # S on either of the first two attempts reaches the cap by the third.
    assert plan["assumptions"]["bargain_profile"]["outcomes"] == [
        {"adjustment_bps": 0, "probability_exact": "1/8"},
        {"adjustment_bps": 1500, "probability_exact": "1/8"},
        {"adjustment_bps": 2000, "probability_exact": "3/4"},
    ]
    assert plan["assumptions"]["bargain_profile"]["expected_fatigue_exact"] == "20"

def test_rounding_can_make_a_small_negative_linear_estimate_profitable():
    # The two equally likely sales settle at -1 or +2 after whole-order taxes.
    plan = _market_solver(29, 29).solve(
        start_city_id="A", fatigue_budget=9, cargo_capacity=1, negotiation_max_attempts=1,
        bargain_success_rates_bps=[0], city_tax_rates_bps={"A": 500, "B": 500},
    )
    assert plan["expected_profit_exact"] == "1/2"
    assert plan["route"][0]["raise_to_cap"]
    assert not plan["route"][0]["bargain_to_cap"]
