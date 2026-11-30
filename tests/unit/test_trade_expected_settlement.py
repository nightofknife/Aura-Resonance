from fractions import Fraction
from itertools import product
import json
import random

from plans.resonance_pc.src.services.resonance_pc_trade_settlement import (
    TradeCandidate, optimal_load, settle_amounts,
)


def candidate(pid, lot, prices, probabilities, buy_tax, sell_tax):
    outcomes = tuple((p, buy, sell) for p, (buy, sell) in zip(probabilities, prices))
    slope = sum(p * Fraction((sell-buy) * (10000-sell_tax) - buy*buy_tax, 10000)
                for p, buy, sell in outcomes)
    return TradeCandidate(slope, str(pid), str(pid), lot, *prices[-1], buy_tax, sell_tax, outcomes)


def test_price_outcomes_share_a_manifest_and_apply_tax_after_whole_batch_spread():
    probabilities = [Fraction(1, 4), Fraction(3, 4)]
    rows = [candidate("a", 1, [(80, 200), (80, 50)], probabilities, 500, 1000),
            candidate("b", 1, [(80, 50), (80, 110)], probabilities, 500, 1000)]
    buys, settlement = optimal_load(rows, 2, 0)
    # Buy both. The first outcome taxes a spread of 90, the second a spread of 0.
    assert [row[0] for row in buys] == ["a", "b"]
    assert settlement.taxable_profit == Fraction(45, 2)
    assert settlement.sell_tax == Fraction(9, 4)
    assert settlement.net_profit == Fraction(49, 4)
    assert json.loads(json.dumps(settlement.to_dict()))["net_profit"] == 12.25


def test_distinct_price_distributions_with_equal_cap_prices_remain_distinct_goods():
    probabilities = [Fraction(1, 2)] * 2
    a = candidate("a", 3, [(100, 2), (100, 300)], probabilities, 0, 0)
    b = candidate("b", 3, [(100, 80), (100, 300)], probabilities, 0, 0)
    buys, settlement = optimal_load([a, b], 3, 0)
    assert [(r[0], r[2]) for r in buys] == [("b", 3)]
    assert settlement.net_profit == 270


def test_rounding_can_make_negative_expected_linear_slope_profitable():
    probabilities = [Fraction(1, 2)] * 2
    row = candidate("p", 10**9, [(29, 29), (29, 32)], probabilities, 500, 500)
    assert row.unit_profit == Fraction(-1, 40)
    buys, settlement = optimal_load([row], 1, 0)
    assert buys[0][2] == 1
    assert settlement.net_profit == Fraction(1, 2)
    # All taxes repeat after 20 units; adding a period loses half a coin.
    _, large = optimal_load([row], 10**9, 0)
    _, first_period = optimal_load([row], 19, 0)
    assert large.net_profit == first_period.net_profit


def test_fractional_settlements_match_exhaustive_fixed_manifests():
    rng = random.Random(834095)
    probabilities = [Fraction(2, 7), Fraction(5, 7)]
    for _ in range(350):
        tb, ts = rng.randrange(10001), rng.randrange(10001)
        rows = [candidate(i, rng.randrange(1, 4),
                          [(rng.randrange(1, 25), rng.randrange(1, 48)) for p in probabilities],
                          probabilities, tb, ts) for i in range(rng.randrange(1, 5))]
        fill = bool(rng.randrange(2))
        eligible = [row for row in rows if not fill or row.unit_profit > 0]
        books, capacity = rng.randrange(2), rng.randrange(1, 7)
        limits = [row.lot * (books + 1) for row in eligible]
        required = min(capacity, sum(limits))
        best = None
        for quantities in product(*(range(min(capacity, limit) + 1) for limit in limits)):
            count = sum(quantities)
            if count > capacity or (fill and count != required):
                continue
            value = Fraction(0)
            for i, probability in enumerate(probabilities):
                buy = sum(q * row.outcomes[i][1] for q, row in zip(quantities, eligible))
                sell = sum(q * row.outcomes[i][2] for q, row in zip(quantities, eligible))
                value += probability * settle_amounts(buy, sell, tb, ts).net_profit
            best = value if best is None else max(best, value)
        buys, actual = optimal_load(rows, capacity, books, fill=fill)
        assert actual.net_profit == best
        if fill:
            assert sum(row[2] for row in buys) == required
