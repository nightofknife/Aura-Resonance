"""Single-batch trade settlement and exact bounded cargo selection.

Prices are already negotiated integer unit prices. Buy tax is charged on the
whole purchase; sell tax is charged only on the positive whole-batch spread.
The purchase tax is NOT part of the inventory cost used for the sell tax.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import asdict, dataclass
from fractions import Fraction
from functools import cached_property
from itertools import accumulate
from math import gcd, lcm
from typing import NamedTuple, Sequence

from .resonance_pc_trade_solver_common import check_solver_cancelled

PRICING_MODEL = "single_batch_profit_tax_v1"


def _game_round_ratio(numerator: int, denominator: int) -> int:
    """Round a signed ratio with a positive denominator."""
    # The magnitude is the largest integer strictly below abs(value) + 0.5001.
    magnitude = (abs(numerator) * 10_000 + 5_001 * denominator - 1) // (10_000 * denominator)
    return -magnitude if numerator < 0 else magnitude


def game_round(value: int | Fraction) -> int:
    """Client NumRound/NumFloorPrecision, including its strict 1e-4 tolerance."""
    if type(value) is int:
        return value
    if type(value) is not Fraction:
        value = Fraction(value)
    return _game_round_ratio(value.numerator, value.denominator)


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


def _round_tax(numerator: int | Fraction) -> int:
    """Round an amount scaled by 10,000 basis points."""
    if not isinstance(numerator, int):
        return game_round(Fraction(numerator, 10_000))
    # The strict tolerance cannot cross a rounding boundary on the bps grid.
    magnitude = (abs(numerator) + 5_000) // 10_000
    return -magnitude if numerator < 0 else magnitude


def settle_amounts(
    buy: int | Fraction, sell: int | Fraction, buy_tax_bps: int, sell_tax_bps: int,
) -> Settlement:
    buy_tax = _round_tax(buy * buy_tax_bps)
    taxable = max(sell - buy, 0)
    sell_tax = _round_tax(taxable * sell_tax_bps)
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
    if isinstance(candidates, _LoadCandidates) and capacity >= 0 and books >= -1:
        stock = candidates.linear_stock
        if stock is not None:
            denominator, ranked = stock
            return Fraction(ranked.upper_score(0, capacity, 0, books + 1), denominator)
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


class _PricedGood(NamedTuple):
    buy: tuple[int, ...]
    spread: tuple[int, ...]
    lot: int
    members: tuple[TradeCandidate, ...]


class _ExpectedIncumbent(NamedTuple):
    capacity: int
    limits: tuple[int, ...]
    quantities: tuple[int, ...]
    spread: tuple[int, ...]
    totals: tuple[int, ...]
    root_bound: int
    certified: bool


class _ExpectedFullStock:
    __slots__ = ('totals', 'settlement')

    def __init__(self, totals: tuple[int, ...]):
        self.totals = totals
        self.settlement: Settlement | None = None


class _RankedStock:
    def __init__(self, order, scores, lots):
        self.order = tuple(order)
        self.scores = scores
        self.positive_end = next((depth for depth, j in enumerate(self.order) if scores[j] <= 0),
                                 len(self.order))
        self.stock = tuple(accumulate((lots[j] for j in self.order), initial=0))
        self.value = tuple(accumulate((lots[j] * scores[j] for j in self.order), initial=0))

    def greedy(self, limits, capacity, *, fill):
        quantities = [0] * len(self.order)
        free = capacity
        for j in self.order:
            if not free or (not fill and self.scores[j] <= 0):
                break
            quantities[j] = min(free, limits[j])
            free -= quantities[j]
        return quantities

    def upper_score(self, depth, free, score, copies):
        end = self.positive_end
        if depth >= end or not free:
            return score
        start = self.stock[depth]
        # The remaining capacity already caps each individual lot. Uncapped
        # stock prefixes therefore give the same relaxation at every capacity.
        if (self.stock[end] - start) * copies <= free:
            return score + (self.value[end] - self.value[depth]) * copies
        last = bisect_right(self.stock, start + free // copies, depth + 1, end + 1) - 1
        partial = free - (self.stock[last] - start) * copies
        return score + (self.value[last] - self.value[depth]) * copies + partial * self.scores[self.order[last]]

    def fill_minimum(self, depth, free, copies):
        return max(0, free - (self.stock[-1] - self.stock[depth + 1]) * copies)


def _buys_for(candidates, goods, quantities, copies):
    allocated = {}
    for quantity, good in zip(quantities, goods):
        for row in good.members:
            count = min(quantity, row.lot * copies)
            if count:
                allocated[row.product_id] = count
            quantity -= count
    return tuple((row.product_id, row.product_name, allocated[row.product_id], row.unit_profit)
                 for row in candidates if row.product_id in allocated)


class _LoadPricing:
    def __init__(self, candidates):
        first = candidates[0]
        self.expected = bool(first.outcomes)
        self.buy_rate, self.sell_rate = first.buy_tax_bps, first.sell_tax_bps
        if self.expected:
            probabilities = tuple(outcome[0] for outcome in first.outcomes)
            self.denominator = lcm(*(p.denominator for p in probabilities))
            self.mass = tuple(p.numerator * (self.denominator // p.denominator) for p in probabilities)
        else:
            self.denominator, self.mass = 1, (1,)
        grouped = {}
        for row in candidates:
            prices = (tuple((buy, sell - buy) for _, buy, sell in row.outcomes) if self.expected
                      else ((row.buy_price, row.sell_price - row.buy_price),))
            grouped.setdefault(prices, []).append(row)
        goods = [
            _PricedGood(tuple(buy for buy, _ in prices), tuple(spread for _, spread in prices),
                        sum(row.lot for row in rows), tuple(rows))
            for prices, rows in grouped.items()
        ]
        if not self.expected:
            goods.sort(key=lambda good: -good.members[0].unit_profit)
        self.goods = tuple(goods)
        self.lots = tuple(good.lot for good in goods)
        self._alternate_rank = None

    @cached_property
    def signs(self):
        result = []
        for i in range(len(self.mass)):
            spreads = tuple(good.spread[i] for good in self.goods)
            result.append((min(spreads) >= 0, max(spreads) <= 0))
        return tuple(result)

    @cached_property
    def tax_bounds(self):
        # The largest downward rounding error on each reachable tax grid.
        gain = 0
        price_grid = 10000
        for i, weight in enumerate(self.mass):
            buy_grid = gcd(10000, *(good.buy[i] * self.buy_rate for good in self.goods))
            sell_grid = gcd(10000, *(good.spread[i] * self.sell_rate for good in self.goods))
            price_grid = gcd(price_grid, buy_grid, sell_grid)
            gain += weight * ((4999 // buy_grid) * buy_grid + (4999 // sell_grid) * sell_grid)
        return gain, 10000 // price_grid

    def scenario_scores(self, taxable):
        sell_factors = tuple(weight * (10000 - self.sell_rate * applies)
                             for weight, applies in zip(self.mass, taxable))
        buy_factors = tuple(weight * self.buy_rate for weight in self.mass)
        return tuple(sum(good.spread[i] * sell_factors[i] - good.buy[i] * buy_factors[i]
                         for i in range(len(self.mass))) for good in self.goods)

    @cached_property
    def scores(self):
        if self.expected:
            return self.scenario_scores(tuple(not nonpositive for _, nonpositive in self.signs))
        return tuple(int(good.members[0].unit_profit * 10000) for good in self.goods)

    @cached_property
    def ranked(self):
        order = range(len(self.goods))
        if self.expected:
            order = sorted(order, key=lambda j: -self.scores[j])
        return _RankedStock(order, self.scores, self.lots)

    def alternate_rank(self, spread):
        taxable = tuple(value > 0 for value in spread)
        cached = self._alternate_rank
        if cached is None or cached[0] != taxable:
            scores = self.scenario_scores(taxable)
            order = sorted(range(len(self.goods)), key=lambda j: -scores[j])
            cached = (taxable, _RankedStock(order, scores, self.lots))
            self._alternate_rank = cached
        return cached[1]

    @cached_property
    def can_bound_marginals(self):
        return (self.buy_rate >= 0 and self.sell_rate >= 0 and all(w >= 0 for w in self.mass)
                and all(buy >= 0 for good in self.goods for buy in good.buy))

    def marginal_floor(self, added, removed):
        """Lower bound the settled gain of adding, removing, or swapping one unit."""
        total = 0
        for i, (nonnegative, nonpositive) in enumerate(self.signs):
            buy_change = (added.buy[i] if added is not None else 0) - (removed.buy[i] if removed is not None else 0)
            spread_change = ((added.spread[i] if added is not None else 0)
                             - (removed.spread[i] if removed is not None else 0))
            # A nonnegative whole-batch tax can increase by at most the
            # ceiling of its unrounded increment, even for a signed increment.
            # The taxable spread clips at zero, so use its largest possible
            # increment when the batch sign can change.
            taxable_change = 0 if nonpositive else spread_change if nonnegative else max(spread_change, 0)
            buy_tax_change = (buy_change * self.buy_rate + 9999) // 10000
            sell_tax_change = (taxable_change * self.sell_rate + 9999) // 10000
            total += self.mass[i] * (spread_change - buy_tax_change - sell_tax_change)
        return total

    @cached_property
    def all_scores_positive(self):
        return all(score > 0 for score in self.scores)

    @cached_property
    def full_profit_is_optimal(self):
        return (self.all_scores_positive and self.can_bound_marginals
                and all(self.marginal_floor(good, None) >= 0 for good in self.goods))

    @cached_property
    def exchanges_are_safe(self):
        order = self.ranked.order
        # Compare adjacent goods against the same arbitrary background load.
        # Transitivity then covers replacements across the entire ranking.
        return self.can_bound_marginals and all(
            self.marginal_floor(self.goods[first], self.goods[second]) >= 0
            for first, second in zip(order, order[1:])
        )

    @cached_property
    def greedy_profit_is_optimal(self):
        if not self.exchanges_are_safe:
            return False
        order, end = self.ranked.order, self.ranked.positive_end
        return ((end == 0 or self.marginal_floor(self.goods[order[end - 1]], None) >= 0)
                and (end == len(order) or self.marginal_floor(None, self.goods[order[end]]) >= 0))

    def amounts(self, quantities):
        buy = [0] * len(self.mass)
        spread = [0] * len(self.mass)
        for quantity, good in zip(quantities, self.goods):
            if quantity:
                for i in range(len(self.mass)):
                    buy[i] += quantity * good.buy[i]
                    spread[i] += quantity * good.spread[i]
        return buy, spread

    @cached_property
    def base_amounts(self):
        return self.amounts(self.lots)

    def scenario_totals(self, buy, spread):
        buy_goods = buy_tax = margin = taxable = sell_tax = 0
        for i, weight in enumerate(self.mass):
            buy_goods += weight * buy[i]
            buy_tax += weight * ((buy[i] * self.buy_rate + 5000) // 10000)
            margin += weight * spread[i]
            profit_base = max(spread[i], 0)
            taxable += weight * profit_base
            sell_tax += weight * ((profit_base * self.sell_rate + 5000) // 10000)
        sales = buy_goods + margin
        return (buy_goods, buy_tax, buy_goods + buy_tax, sales, taxable, sell_tax,
                sales - sell_tax, margin - buy_tax - sell_tax)

    def expected_settlement(self, totals):
        return Settlement(*(Fraction(value, self.denominator) for value in totals))

    @cached_property
    def _incumbent_cache(self):
        return [None] * 4

    def expected_incumbent(self, capacity, copies, *, fill):
        # Keep adjacent book counts available for profit probes and full loads.
        cache = self._incumbent_cache
        slot = copies % len(cache)
        key = (capacity, copies, fill)
        cached = cache[slot]
        if cached is not None and cached[0] == key:
            return cached[1]

        limits = tuple(min(capacity, lot * copies) for lot in self.lots)
        if fill:
            capacity = min(capacity, sum(limits))
        gain, _ = self.tax_bounds
        ranked = self.ranked
        quantities = tuple(ranked.greedy(limits, capacity, fill=fill))
        buy, spread = self.amounts(quantities)
        totals = self.scenario_totals(buy, spread)
        root_bound = (ranked.upper_score(0, capacity, 0, copies) + gain) // 10000
        net = totals[-1]
        certified = (fill or net >= 0) and (
            net >= root_bound or (self.exchanges_are_safe if fill else self.greedy_profit_is_optimal)
        )
        incumbent = _ExpectedIncumbent(capacity, limits, quantities, tuple(spread),
                                       totals, root_bound, certified)
        cache[slot] = key, incumbent
        return incumbent

    @cached_property
    def _full_stock_cache(self):
        return [None] * 8

    def expected_full_stock(self, copies):
        # Once all stock fits, the settlement depends only on the copy count.
        cache = self._full_stock_cache
        slot = copies % len(cache)
        cached = cache[slot]
        if cached is not None and cached[0] == copies:
            return cached[1]
        buy, spread = self.base_amounts
        totals = self.scenario_totals([value * copies for value in buy],
                                      [value * copies for value in spread])
        stock = _ExpectedFullStock(totals)
        cache[slot] = copies, stock
        return stock

    def full_load(self, candidates, copies):
        if self.expected:
            stock = self.expected_full_stock(copies)
            settlement = stock.settlement
            if settlement is None:
                settlement = self.expected_settlement(stock.totals)
                stock.settlement = settlement
        else:
            buy, spread = self.base_amounts
            settlement = settle_amounts(buy[0] * copies, (buy[0] + spread[0]) * copies,
                                        self.buy_rate, self.sell_rate)
        quantities = (lot * copies for lot in self.lots)
        return _buys_for(candidates, self.goods, quantities, copies), settlement


class _LoadCandidates(tuple):
    """Candidate values keep tuple equality. Preparation follows their lifetime."""

    def __reduce__(self):
        return type(self), (tuple(self),)

    @cached_property
    def _positive_subset(self):
        rows = tuple(row for row in self if row.unit_profit > 0)
        return None if len(rows) == len(self) else _LoadCandidates(rows)

    def positive(self):
        subset = self._positive_subset
        return self if subset is None else subset

    @cached_property
    def total_lot(self):
        return sum(row.lot for row in self)

    @cached_property
    def linear_stock(self):
        """Prepare the original positive prefix in its supplied order."""
        rows = []
        for row in self:
            if row.unit_profit <= 0:
                break
            if row.lot < 0:
                return None
            rows.append(row)
        denominator = lcm(*(row.unit_profit.denominator for row in rows))
        scores = tuple(row.unit_profit.numerator * (denominator // row.unit_profit.denominator)
                       for row in rows)
        return denominator, _RankedStock(range(len(rows)), scores, tuple(row.lot for row in rows))

    @cached_property
    def book_tax_flags(self):
        tax_free = all(not row.buy_tax_bps and not row.sell_tax_bps for row in self)
        has_loss_scenario = not tax_free and any(
            row.sell_tax_bps and any(sell < buy for _, buy, sell in row.outcomes)
            for row in self
        )
        return tax_free, has_loss_scenario

    @cached_property
    def pricing(self):
        return _LoadPricing(self)

    @cached_property
    def linear_bounds_settlement(self):
        """Check that settled profit is strictly below the linear optimum plus one."""
        if not self or any(row.lot < 0 for row in self):
            return False
        if any(first.unit_profit < second.unit_profit for first, second in zip(self, self[1:])):
            return False
        pricing = self.pricing
        if not pricing.can_bound_marginals or sum(pricing.mass) != pricing.denominator:
            return False
        if pricing.sell_rate and any(not (nonnegative or nonpositive)
                                     for nonnegative, nonpositive in pricing.signs):
            return False
        # Fixed taxable signs make unrounded settlement additive. On the bps
        # grid each nonnegative tax can round down by at most 4999/10000.
        scores = pricing.scenario_scores(tuple(not nonpositive for _, nonpositive in pricing.signs))
        denominator = pricing.denominator * 10000
        return all(row.unit_profit.numerator * denominator == score * row.unit_profit.denominator
                   for good, score in zip(pricing.goods, scores) for row in good.members)

    def uses_full_stock(self, capacity, copies, *, fill):
        if copies <= 0 or self.total_lot * copies > capacity:
            return False
        pricing = self.pricing
        # In profit mode the proof also requires the full stock to be the original incumbent.
        if fill:
            return pricing.expected or pricing.all_scores_positive
        return pricing.full_profit_is_optimal

    @cached_property
    def full_baseline(self):
        return self.pricing.full_load(self, 1)


def prepare_load_candidates(candidates: Sequence[TradeCandidate]) -> _LoadCandidates:
    return candidates if isinstance(candidates, _LoadCandidates) else _LoadCandidates(candidates)


def certified_expected_profit(
    candidates: Sequence[TradeCandidate], capacity: int, books: int, *, fill: bool,
) -> Fraction | None:
    """Return exact net profit when the expected load has a fast optimality proof."""
    check_solver_cancelled()
    candidates = prepare_load_candidates(candidates)
    if fill:
        candidates = candidates.positive()
    if not candidates or not candidates[0].outcomes:
        return None

    pricing = candidates.pricing
    copies = books + 1
    if candidates.uses_full_stock(capacity, copies, fill=fill):
        stock = pricing.expected_full_stock(copies)
        settlement = stock.settlement
        if settlement is not None:
            return settlement.net_profit
        return Fraction(stock.totals[-1], pricing.denominator)

    incumbent = pricing.expected_incumbent(capacity, copies, fill=fill)
    if incumbent.certified:
        return Fraction(incumbent.totals[-1], pricing.denominator)
    return None


def _expected_load(candidates: Sequence[TradeCandidate], capacity: int, books: int, *, fill: bool):
    """Choose one manifest shared by all joint price outcomes.

    Work in integer multiples of 1/denominator coins. In each outcome,
    replacing max(batch_spread, 0) with either zero or batch_spread gives an
    upper bound on net proceeds. Both choices are valid even when adding a
    product can flip a batch from profitable to loss-making.
    """
    pricing = prepare_load_candidates(candidates).pricing
    goods = pricing.goods
    copies = books + 1
    incumbent = pricing.expected_incumbent(capacity, copies, fill=fill)
    best_q, best = incumbent.quantities, incumbent.totals
    if incumbent.certified:
        return _buys_for(candidates, goods, best_q, copies), pricing.expected_settlement(best)

    capacity, limits = incumbent.capacity, incumbent.limits
    root_bound = incumbent.root_bound
    chosen = list(best_q)
    n = len(goods)
    gain, period = pricing.tax_bounds
    signs_fixed = all(nonnegative or nonpositive for nonnegative, nonpositive in pricing.signs)
    ranked = pricing.ranked
    if not signs_fixed:
        # At the incumbent the supporting linear bound uses its actual tax
        # signs. Keep the tighter of the two admissible knapsack bounds.
        alternative = pricing.alternate_rank(incumbent.spread)
        quantities = alternative.greedy(limits, capacity, fill=fill)
        alternative_best = pricing.scenario_totals(*pricing.amounts(quantities))
        if alternative_best[-1] > best[-1]:
            best, best_q = alternative_best, quantities
        alternative_bound = (alternative.upper_score(0, capacity, 0, copies) + gain) // 10000
        if alternative_bound < root_bound:
            ranked, root_bound = alternative, alternative_bound
    order, scores = ranked.order, ranked.scores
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
            totals = pricing.scenario_totals(*pricing.amounts(chosen))
            if totals[-1] > best[-1]:
                best, best_q = totals, chosen[:]
            return
        j = order[depth]
        maximum = min(free, limits[j])
        minimum = ranked.fill_minimum(depth, free, copies) if fill else 0
        if signs_fixed and scores[j] > 0 and scores[j] == scores[order[-1]]:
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
            bound = (ranked.upper_score(depth + 1, free - count, next_score, copies) + gain) // 10000
            if bound <= best[-1]:
                break
            chosen[j] = count
            visit(depth + 1, free - count, next_score)
            if best[-1] >= root_bound:
                return

    if best[-1] < root_bound:
        visit(0, capacity, 0)
    return _buys_for(candidates, goods, best_q, copies), pricing.expected_settlement(best)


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
    candidates = prepare_load_candidates(candidates)
    if fill:
        candidates = candidates.positive()
    if not candidates:
        return (), Settlement()
    pricing = candidates.pricing
    copies = books + 1
    if candidates.uses_full_stock(capacity, copies, fill=fill):
        return candidates.full_baseline if copies == 1 else pricing.full_load(candidates, copies)
    if pricing.expected:
        return _expected_load(candidates, capacity, books, fill=fill)

    buy_rate, sell_rate = pricing.buy_rate, pricing.sell_rate
    goods = pricing.goods
    n = len(goods)
    ranked = pricing.ranked
    weights = ranked.scores
    limits = tuple(min(lot * copies, capacity) for lot in pricing.lots)
    if fill:
        capacity = min(capacity, sum(limits))
    rounding_gain, _ = pricing.tax_bounds

    def upper(index, free, score):
        return (ranked.upper_score(index, free, score, copies) + rounding_gain) // 10000

    chosen = ranked.greedy(limits, capacity, fill=False)
    best_q = chosen[:]
    buy, spread = pricing.amounts(best_q)
    best = settle_amounts(buy[0], buy[0] + spread[0], buy_rate, sell_rate)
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
        row = goods[index].members[0]
        maximum = min(free, limits[index])
        minimum = ranked.fill_minimum(index, free, copies) if fill else 0
        # Equal positive slopes: a canonical optimum fills the available slots
        # (dropping cargo may improve rounding; keep the final 10000-unit tail).
        # Transfer-period restriction is safe regardless of whether it is full.
        if weights[index] > 0 and weights[index] == weights[-1]:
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
        greedy_is_optimal = ((pricing.all_scores_positive and pricing.exchanges_are_safe) if fill
                             else pricing.greedy_profit_is_optimal)
        if not greedy_is_optimal:
            visit(0, capacity, 0, 0, 0)
    return _buys_for(candidates, goods, best_q, copies), best
