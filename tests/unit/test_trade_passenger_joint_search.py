"""Compare the joint state search to independent enumeration of routes and batches."""
from fractions import Fraction
from itertools import product
import random

import pytest

from plans.resonance_pc.src.services.resonance_pc_trade_arrivals import prepare_arrivals
from plans.resonance_pc.src.services.resonance_pc_trade_candidate_model import TradeEdgeOption
from plans.resonance_pc.src.services.resonance_pc_trade_passenger_solver import solve_joint
from plans.resonance_pc.src.services.resonance_pc_trade_solver_common import prepare_search


class Market:
    model = {"flyer_batch": 10}
    def __init__(self, quotes, target, inventory):
        self.quotes = quotes
        self.target = target
        self.inventory = inventory

    def offers(self, origin, remaining):
        if self.inventory - remaining >= self.target or remaining < 10:
            return ()
        return tuple((dest, min(lot, remaining // 10 * 10), rate * min(lot, remaining // 10 * 10))
                     for (src, dest), (lot, rate) in self.quotes.items() if src == origin)


def option(a, b, fatigue, profit, books, negotiate):
    return TradeEdgeOption(a, b, books, negotiate, False, fatigue, Fraction(0), Fraction(0),
                           profit, (), (), ())


def best_fare(market, path, start=0, spent=0):
    if start >= len(path) - 1 or spent >= market.target:
        return 0
    best = best_fare(market, path, start + 1, spent)
    for dest, used, fare in market.offers(path[start], market.inventory - spent):
        if dest in path[start + 1:]:
            arrival = path.index(dest, start + 1)
            best = max(best, fare + best_fare(market, path, arrival, spent + used))
    return best


@pytest.mark.parametrize("seed", [254, 945])
def test_all_joint_choices_against_enumerated_routes(seed):
    rng = random.Random(seed)
    cities = ("A", "B", "C")
    for case in range(16):
        costs = {a: {b: rng.randint(1, 3) for b in cities if b != a} for a in cities}
        quotes = {(a, b): (rng.choice((10, 20)), rng.randint(1000, 130000))
                  for a, b in product(cities, repeat=2) if a != b and rng.choice((True, False))}
        market = Market(quotes, rng.choice((10, 15, 30)), rng.choice((10, 20, 30)))
        opts = {(a, b): [option(a, b, costs[a][b], Fraction(rng.randint(0, 7), 3), 0, False),
                         option(a, b, costs[a][b]+1, Fraction(rng.randint(3, 15), 2), 1, True)]
                for a, b in product(cities, repeat=2) if a != b}
        end = rng.choice(cities)
        visits = {"B": 1} if case % 3 == 0 else {}
        budget = 5
        arrivals, _ = prepare_arrivals(visits, cities=cities, costs=costs, start="A", ends=[end],
                                       budget=budget) if visits else (None, {})
        prepared = prepare_search(city_ids=cities, start_city_id="A", edge_options=opts,
                                  fatigue_budget=budget, book_budget=1, all_plan=0, negotiation_budget=1,
                                  required_end_city_ids=[end], arrivals=arrivals)
        candidates = []
        def enumerate_routes(path, fatigue, freight, books, negotiations):
            if len(path) > 1 and path[-1] == end and all(path[1:].count(k) >= v for k, v in visits.items()):
                total = freight + Fraction(best_fare(market, path), 10**6)
                if total > 0:
                    candidates.append((total, fatigue, books, negotiations, len(path)))
            for dest in cities:
                for edge in opts.get((path[-1], dest), ()):
                    cost = fatigue + edge.expected_fatigue_cost
                    nbooks = books + edge.books_used
                    nneg = negotiations + edge.full_negotiation_used
                    if cost <= budget and nbooks <= 1 and nneg <= 1:
                        enumerate_routes(path + [dest], cost, freight + edge.expected_profit, nbooks, nneg)
        enumerate_routes(["A"], 0, 0, 0, 0)
        for target in (None, Fraction(5, 2), Fraction(99)):
            result, combined, maximum = solve_joint(prepared, market, None, 0, target=target)
            assert maximum == max((x[0] for x in candidates), default=0)
            allowed = [x for x in candidates if target is None or x[0] >= target]
            if not allowed:
                assert result is None
                continue
            key = (lambda x: (-x[0], *x[1:])) if target is None else (lambda x: (x[1], -x[0], *x[2:]))
            assert (combined, result.expected_fatigue_used, result.books_used,
                    result.full_negotiation_used, len(result.city_path)) == min(allowed, key=key)
            assert combined == result.expected_profit + Fraction(best_fare(market, list(result.city_path)), 10**6)


def test_batch_crosses_intermediate_stop_and_must_reach_destination():
    market = Market({("A", "C"): (20, 3_000_000), ("A", "B"): (10, 1_000_000)}, 10, 20)
    edges = {("A", "B"): [option("A", "B", 1, 0, 0, False)],
             ("B", "C"): [option("B", "C", 1, 0, 0, False)]}
    def solve(budget):
        prepared = prepare_search(city_ids=("A","B","C"), start_city_id="A", edge_options=edges,
                                  fatigue_budget=budget, book_budget=0, all_plan=1, negotiation_budget=0)
        return solve_joint(prepared, market, None, 0)
    one, combined, _ = solve(1)
    assert one.city_path == ("A", "B") and combined == 10
    two, combined, _ = solve(2)
    assert two.city_path == ("A", "B", "C") and combined == 60
    assert two.expected_profit == 0
