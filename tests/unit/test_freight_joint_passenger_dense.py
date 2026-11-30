"""Compare the reverse-time joint search with a direct forward enumeration."""
import asyncio
from dataclasses import replace
from fractions import Fraction
import random

import pytest

from plans.resonance_pc.src.services import resonance_pc_trade_passenger_dense as dense
from plans.resonance_pc.src.services.resonance_pc_trade_candidate_model import TradeEdgeOption
from plans.resonance_pc.src.services.resonance_pc_trade_solver_common import prepare_search


class Market:
    def __init__(self, prices, target=20, inventory=30):
        self.prices = prices
        self.target = target
        self.inventory = inventory

    def offers(self, city, remaining):
        if remaining < 10 or self.inventory - remaining >= self.target:
            return ()
        return tuple((dest, min(remaining // 10 * 10, used), fare * min(remaining // 10 * 10, used) // used)
                     for dest, used, fare in self.prices.get(city, ()))


def edge(a, b, fatigue, profit, negotiation=False, name="cargo"):
    return TradeEdgeOption(a, b, 0, negotiation, False, fatigue, Fraction(), Fraction(),
                           Fraction(profit), (name,), (name,), ())


def prepare(options, *, ends=None, budget=4):
    pairs = {}
    for o in options:
        pairs.setdefault((o.from_city_id, o.to_city_id), []).append(o)
    return prepare_search(city_ids=("A", "B", "C"), start_city_id="A", edge_options=pairs,
                          fatigue_budget=budget, all_plan=1, book_budget=0, negotiation_budget=0,
                          required_end_city_ids=ends)


def brute(prepared, market):
    answers = []
    ends = prepared.required_end_indices

    def walk(city, dest, spent, fatigue, income, route):
        city_id = prepared.city_ids[city]
        if dest == city_id:
            dest = None
        if dest is None and income > 0 and (ends is None or city in ends):
            answers.append(((-income, fatigue, sum(o.full_negotiation_used for o in route), len(route),
                             tuple(o.to_city_id for o in route), tuple(o.stable_signature for o in route)),
                            route))
        choices = [(dest, 0, 0)]
        if dest is None:
            choices.extend(market.offers(city_id, market.inventory - spent))
        for reach, used, fare in choices:
            for e in prepared.edges:
                next_fatigue = fatigue + e.fatigue_ticks
                if e.from_index == city and next_fatigue <= prepared.scale.budget_ticks:
                    walk(e.to_index, reach, spent + used, next_fatigue,
                         income + e.option.expected_profit + Fraction(fare, 1_000_000), route + (e.option,))
    walk(prepared.start_index, None, 0, 0, Fraction(), ())
    return min(answers, key=lambda item: item[0]) if answers else None


def compare(prepared, market):
    expected = brute(prepared, market)
    actual = dense.try_joint_dense(prepared, market)
    if expected is None:
        assert actual is None
        return
    key, route = expected
    result, income, maximum = actual
    assert income == maximum == -key[0]
    assert result.expected_fatigue_used == prepared.scale.to_fraction(key[1])
    assert result.route == route
    assert result.expected_profit == sum(o.expected_profit for o in route)
    assert result.backend == "joint_passenger_dense"


def test_dense_against_exhaustive_fractional_trades_and_passenger_intervals():
    rng = random.Random(265346)
    for _ in range(70):
        options, prices = [], {}
        for a in "ABC":
            for b in "ABC":
                if a == b:
                    continue
                cost = rng.choice([1, 2, 3, Fraction(3, 2)])
                options.append(edge(a, b, cost, Fraction(rng.randrange(-2, 7), 3), bool(rng.randrange(2))))
                if rng.randrange(2):
                    prices.setdefault(a, []).append((b, rng.choice([10, 20]),
                                                     rng.choice([1, 2_000_000, 5_000_000])))
        market = Market(prices, target=rng.choice([5, 15, 20, 40]), inventory=rng.choice([15, 25, 30]))
        compare(prepare(options, ends=rng.choice([None, ["A"], ["B", "C"]])), market)


def test_dense_stable_ties_compare_entire_city_path_before_the_first_edge_signature():
    options = [edge("A", "B", 1, 0, name="z"), edge("A", "B", 1, 0, name="a"),
               edge("B", "C", 1, 2), edge("B", "A", 1, 2)]
    compare(prepare(options, budget=2), Market({}))


def test_dense_unsettled_passenger_income_cannot_beat_a_completed_trip():
    options = [edge("A", "B", 1, 0), edge("B", "C", 1, 0)]
    market = Market({"A": [("B", 10, 50_000_000), ("C", 10, 100_000_000)]})
    compare(prepare(options, ends=["B"]), market)
    compare(prepare(options, ends=["C"]), market)
    compare(prepare(options, ends=["A"]), market)


def test_dense_falls_back_for_unsafe_or_constrained_grids_and_checks_cancellation(monkeypatch):
    market = Market({"A": [("B", 10, 1_000_000)]})
    base = prepare([edge("A", "B", 1, 1)])
    for unsafe in (replace(base, all_plan=0), replace(base, arrivals=object()),
                   replace(base, scale=replace(base.scale, budget_ticks=10**20)),
                   replace(base, edges=(replace(base.edges[0], books_used=1),)),
                   prepare([edge("A", "B", 1, 10**40)])):
        assert dense.try_joint_dense(unsafe, market) is None
    def cancel():
        raise asyncio.CancelledError()
    monkeypatch.setattr(dense, "check_solver_cancelled", cancel)
    with pytest.raises(asyncio.CancelledError):
        dense.try_joint_dense(base, market)
