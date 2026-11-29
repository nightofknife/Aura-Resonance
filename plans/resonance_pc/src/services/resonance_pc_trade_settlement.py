"""Single-batch trade settlement and exact bounded cargo selection.

Prices are already negotiated integer unit prices. Buy tax is charged on the
whole purchase; sell tax is charged only on the positive whole-batch spread.
The purchase tax is NOT part of the inventory cost used for the sell tax.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from fractions import Fraction
from math import gcd, lcm
from typing import NamedTuple, Sequence

from .resonance_pc_trade_solver_common import check_solver_cancelled

PRICING_MODEL = "single_batch_profit_tax_v1"


def game_round(value: Fraction) -> int:
    """Client NumRound/NumFloorPrecision, including its strict 1e-4 tolerance."""
    value = Fraction(value)
    sign = -1 if value < 0 else 1
    shifted = abs(value) + Fraction(1, 2)
    integer = shifted.numerator // shifted.denominator
    if shifted - integer + Fraction(1, 10000) > 1:
        integer += 1
    return sign * integer


@dataclass(frozen=True)
class Settlement:
    buy_goods_amount: int | Fraction = 0
    buy_tax: int | Fraction = 0
    buy_total: int | Fraction = 0
    sell_goods_amount: int | Fraction = 0
    taxable_profit: int | Fraction = 0
    sell_tax: int | Fraction = 0
    sell_total: int | Fraction = 0
    net_profit: int | Fraction = 0

    def to_dict(self) -> dict[str, int | float]:
        return {key: int(value) if value.denominator == 1 else float(value)
                for key, value in asdict(self).items()}


def settle_amounts(buy: int, sell: int, buy_tax_bps: int, sell_tax_bps: int) -> Settlement:
    buy_tax = game_round(Fraction(buy * buy_tax_bps, 10000))
    taxable = max(sell - buy, 0)
    sell_tax = game_round(Fraction(taxable * sell_tax_bps, 10000))
    return Settlement(buy, buy_tax, buy + buy_tax, sell, taxable, sell_tax,
                      sell - sell_tax, sell - sell_tax - buy - buy_tax)


class TradeCandidate(NamedTuple):
    # The first four fields deliberately retain the existing curve layout.
    unit_profit: Fraction  # unrounded linear estimate, NOT additive settled profit
    product_id: str
    product_name: str
    lot: int
    buy_price: int
    sell_price: int
    buy_tax_bps: int
    sell_tax_bps: int
    outcomes: tuple[tuple[Fraction, int, int], ...] = ()


def linear_profit(candidates: Sequence[TradeCandidate], capacity: int, books: int) -> Fraction:
    result = Fraction(0)
    for row in candidates:
        if row.unit_profit <= 0:
            break
        quantity = min(capacity, row.lot * (books + 1))
        result += row.unit_profit * quantity
        capacity -= quantity
        if not capacity:
            break
    return result


class _ScenarioGood(NamedTuple):
    buy: tuple[int, ...]
    spread: tuple[int, ...]
    limit: int
    members: list[TradeCandidate]


def _expected_load(candidates: Sequence[TradeCandidate], capacity: int, books: int, *, fill: bool):
    """Choose one manifest shared by all joint price outcomes.

    Work in integer multiples of 1/denominator coins. In each outcome,
    replacing max(batch_spread, 0) with either zero or batch_spread gives an
    upper bound on net proceeds. Both choices are valid even when adding a
    product can flip a batch from profitable to loss-making.
    """
    probabilities = tuple(outcome[0] for outcome in candidates[0].outcomes)
    denominator = lcm(*(p.denominator for p in probabilities))
    mass = tuple(int(p * denominator) for p in probabilities)
    buy_rate, sell_rate = candidates[0].buy_tax_bps, candidates[0].sell_tax_bps
    grouped = {}
    for row in candidates:
        prices = tuple((buy, sell - buy) for _, buy, sell in row.outcomes)
        grouped.setdefault(prices, []).append(row)
    goods = [
        _ScenarioGood(tuple(buy for buy, _ in prices), tuple(spread for _, spread in prices),
                      min(capacity, sum(row.lot for row in rows) * (books + 1)), rows)
        for prices, rows in grouped.items()
    ]
    n = len(goods)
    if fill:
        capacity = min(capacity, sum(good.limit for good in goods))

    # Rounding either integer-bps tax can lower it by at most .4999.
    # Use the actual reachable residues separately for each price outcome.
    gain = 0
    price_grid = 10000
    signs_fixed = True
    positive = []
    for i, probability_mass in enumerate(mass):
        buy_grid = gcd(10000, *(good.buy[i] * buy_rate for good in goods))
        sell_grid = gcd(10000, *(good.spread[i] * sell_rate for good in goods))
        price_grid = gcd(price_grid, buy_grid, sell_grid)
        gain += probability_mass * ((4999 // buy_grid) * buy_grid + (4999 // sell_grid) * sell_grid)
        spreads = [good.spread[i] for good in goods]
        signs_fixed &= min(spreads) >= 0 or max(spreads) <= 0
        positive.append(max(spreads) > 0)
    period = 10000 // price_grid

    def ranks(taxable_scenarios):
        scores = [
            sum(w * (good.spread[i] * (10000 - sell_rate * taxable_scenarios[i]) -
                     good.buy[i] * buy_rate) for i, w in enumerate(mass))
            for good in goods
        ]
        return sorted(range(n), key=lambda index: -scores[index]), scores

    def greedy(order, scores):
        quantities = [0] * n
        free = capacity
        for j in order:
            if not free or (not fill and scores[j] <= 0):
                break
            quantities[j] = min(free, goods[j].limit)
            free -= quantities[j]
        return quantities

    def amounts(quantities):
        buy = [0] * len(mass)
        spread = [0] * len(mass)
        for quantity, good in zip(quantities, goods):
            if quantity:
                for i in range(len(mass)):
                    buy[i] += quantity * good.buy[i]
                    spread[i] += quantity * good.spread[i]
        return buy, spread

    def settlement_totals(quantities):
        buy, spread = amounts(quantities)
        buy_goods = buy_tax = margin = taxable = sell_tax = 0
        for i, w in enumerate(mass):
            buy_goods += w * buy[i]
            buy_tax += w * ((buy[i] * buy_rate + 5000) // 10000)
            margin += w * spread[i]
            profit_base = max(spread[i], 0)
            taxable += w * profit_base
            sell_tax += w * ((profit_base * sell_rate + 5000) // 10000)
        sales = buy_goods + margin
        return (buy_goods, buy_tax, buy_goods + buy_tax, sales, taxable, sell_tax,
                sales - sell_tax, margin - buy_tax - sell_tax)

    def bound(order, scores, depth, free, score):
        for j in order[depth:]:
            if scores[j] <= 0 or not free:
                break
            count = min(free, goods[j].limit)
            score += scores[j] * count
            free -= count
        return (score + gain) // 10000

    order, scores = ranks(positive)
    chosen = greedy(order, scores)
    best_q = chosen[:]
    best = settlement_totals(chosen)
    root_bound = bound(order, scores, 0, capacity, 0)
    if not signs_fixed:
        # At the incumbent the supporting linear bound uses its actual tax
        # signs. Keep the tighter of the two admissible knapsack bounds.
        _, spread = amounts(chosen)
        alternative, slopes = ranks([value > 0 for value in spread])
        quantities = greedy(alternative, slopes)
        alternative_best = settlement_totals(quantities)
        if alternative_best[-1] > best[-1]:
            best, best_q = alternative_best, quantities
        alternative_bound = bound(alternative, slopes, 0, capacity, 0)
        if alternative_bound < root_bound:
            order, scores, root_bound = alternative, slopes, alternative_bound
    if best[-1] < 0 and not fill:
        best, best_q = (0,) * 8, [0] * n

    def visit(depth, free, score):
        nonlocal best, best_q
        check_solver_cancelled()
        if not free or depth == n:
            if fill and free:
                return
            for j in order[depth:]:
                chosen[j] = 0
            totals = settlement_totals(chosen)
            if totals[-1] > best[-1]:
                best, best_q = totals, chosen[:]
            return
        j = order[depth]
        maximum = min(free, goods[j].limit)
        remaining = order[depth+1:]
        minimum = max(0, free - sum(goods[k].limit for k in remaining)) if fill else 0
        if signs_fixed and scores[j] > 0 and all(scores[k] == scores[j] for k in remaining):
            # With a fixed sign in each outcome, moving a full common tax
            # period between equal-slope products preserves *expected* net
            # proceeds. If slots were empty, adding a period improves them.
            minimum = max(minimum, maximum - (n - depth) * period)
        if signs_fixed and scores[j] <= 0 and not fill:
            # Removing one full tax period frees slots and cannot reduce profit.
            maximum = min(maximum, period - 1)
        counts = (range(maximum, minimum - 1, -1) if scores[j] > 0
                  else range(minimum, maximum + 1))
        for count in counts:
            if count % 256 == 0:
                check_solver_cancelled()
            next_score = score + count * scores[j]
            if bound(order, scores, depth + 1, free - count, next_score) <= best[-1]:
                break
            chosen[j] = count
            visit(depth + 1, free - count, next_score)
            if best[-1] >= root_bound:
                return

    if best[-1] < root_bound:
        visit(0, capacity, 0)
    allocated = {}
    for quantity, good in zip(best_q, goods):
        for row in good.members:
            count = min(quantity, row.lot * (books + 1))
            if count:
                allocated[row.product_id] = count
            quantity -= count
    buys = tuple((row.product_id, row.product_name, allocated[row.product_id], row.unit_profit)
                 for row in candidates if row.product_id in allocated)
    return buys, Settlement(*(Fraction(value, denominator) for value in best))


def optimal_load(candidates: Sequence[TradeCandidate], capacity: int, books: int, *, fill: bool = False):
    """Return an exact maximum-profit load, using an admissible linear bound.

    Ignoring whole-order rounding gives a fractional linear knapsack, solved
    greedily because cargo sizes are all one. Each of the two rounded taxes
    can improve profit by strictly less than 0.5, hence integer settled profit
    is at most ceil(linear optimum). This bound also holds for a negative gross
    spread: the linear relaxation overcredits its sell-tax rebate.

    The greedy load is only an incumbent, never the optimality argument.
    Branches whose exact integer upper bound cannot improve it are discarded.
    Identical prices are grouped. Equal linear slopes use the 10000-unit tax
    period: a lexicographically maximal optimum cannot transfer 10000 units
    from a later group to an earlier one, since this preserves both taxes and
    total cargo. This bounds equal-slope tails independently of huge capacity.
    """
    check_solver_cancelled()
    if fill:
        candidates = tuple(row for row in candidates if row.unit_profit > 0)
    if not candidates:
        return (), Settlement()
    if candidates[0].outcomes:
        return _expected_load(candidates, capacity, books, fill=fill)
    buy_rate, sell_rate = candidates[0].buy_tax_bps, candidates[0].sell_tax_bps
    # Merge identical economic goods, then split their quantity in stable order.
    groups = []
    lookup = {}
    for row in candidates:
        key = row.buy_price, row.sell_price
        if key not in lookup:
            lookup[key] = len(groups)
            groups.append([row, 0, []])
        group = groups[lookup[key]]
        group[1] += row.lot * (books + 1)
        group[2].append(row)
    groups.sort(key=lambda group: -group[0].unit_profit)
    n = len(groups)
    weights = [int(group[0].unit_profit * 10000) for group in groups]
    limits = [min(group[1], capacity) for group in groups]
    if fill:
        capacity = min(capacity, sum(limits))
    buy_grid = sell_grid = 10000
    for row, _limit, _members in groups:
        buy_grid = gcd(buy_grid, row.buy_price * buy_rate)
        sell_grid = gcd(sell_grid, (row.sell_price - row.buy_price) * sell_rate)
    # Fractional taxes lie on these exact integer lattices. E.g. 50% taxes
    # only have residues 0/.5, neither of which ever rounds DOWN. The generic
    # <1 bound is then unnecessarily loose and disastrous for equal slopes.
    rounding_gain = (4999 // buy_grid) * buy_grid + (4999 // sell_grid) * sell_grid

    def upper(index, free, score):
        for j in range(index, n):
            if weights[j] <= 0:
                break
            q = min(free, limits[j])
            score += q * weights[j]
            free -= q
            if not free:
                break
        # For bps-tax multiples of 1e-4 the largest downward error of each tax
        # is .4999. This is a tighter version of ceil(linear optimum).
        return (score + rounding_gain) // 10000

    chosen = [0] * n
    free = capacity
    for index in range(n):
        if weights[index] > 0:
            chosen[index] = min(free, limits[index])
            free -= chosen[index]
    def settlement(quantities):
        return settle_amounts(sum(q * groups[i][0].buy_price for i, q in enumerate(quantities)),
                              sum(q * groups[i][0].sell_price for i, q in enumerate(quantities)),
                              buy_rate, sell_rate)
    best_q = chosen[:]
    best = settlement(best_q)
    if best.net_profit < 0 and not fill:
        best_q, best = [0] * n, Settlement()
    root_bound = upper(0, capacity, 0)

    def visit(index, free, score, buy, sell):
        nonlocal best, best_q
        check_solver_cancelled()
        if upper(index, free, score) <= best.net_profit:
            return
        if index == n or free == 0:
            if fill and free:
                return
            value = settle_amounts(buy, sell, buy_rate, sell_rate)
            if value.net_profit > best.net_profit:
                best, best_q = value, chosen[:index] + [0] * (n - index)
            return
        row = groups[index][0]
        maximum = min(free, limits[index])
        minimum = max(0, free - sum(limits[index + 1:])) if fill else 0
        # Equal positive slopes: a canonical optimum fills the available slots
        # (dropping cargo may improve rounding; keep the final 10000-unit tail).
        # Transfer-period restriction is safe regardless of whether it is full.
        if weights[index] > 0 and all(w == weights[index] for w in weights[index:]):
            minimum = max(minimum, maximum - (n - index) * 10000)
        # Positive slopes are best-first descending; nonpositive are ascending.
        quantities = range(maximum, minimum - 1, -1) if weights[index] > 0 else range(minimum, maximum + 1)
        for q in quantities:
            if q % 256 == 0:
                check_solver_cancelled()
            next_score = score + q * weights[index]
            bound = upper(index + 1, free - q, next_score)
            if bound <= best.net_profit:
                # Ordered slopes make the relaxed bound monotone in q.
                break
            chosen[index] = q
            visit(index + 1, free - q, next_score,
                  buy + q * row.buy_price, sell + q * row.sell_price)
            if best.net_profit >= root_bound:
                return
        chosen[index] = 0

    if root_bound > best.net_profit:
        visit(0, capacity, 0, 0, 0)
    allocations = {}
    for quantity, (_row, _limit, members) in zip(best_q, groups):
        for row in members:
            take = min(quantity, row.lot * (books + 1))
            if take:
                allocations[row.product_id] = take
            quantity -= take
    buys = tuple((row.product_id, row.product_name, allocations[row.product_id], row.unit_profit)
                 for row in candidates if row.product_id in allocations)
    return buys, best
