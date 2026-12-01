"""Exact whole-settlement book curves (rounded marginals need not be concave)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from fractions import Fraction
from math import gcd, lcm
from typing import Any, Optional, Tuple

from .resonance_pc_trade_solver_common import check_solver_cancelled
from .resonance_pc_trade_settlement import (
    Settlement,
    TradeCandidate,
    certified_expected_profit,
    linear_profit,
    optimal_load,
    prepare_load_candidates,
)


@dataclass(frozen=True)
class TradeEdgeOption:
    from_city_id: str
    to_city_id: str
    books_used: int
    bargain_to_cap: bool
    raise_to_cap: bool
    travel_fatigue: int
    expected_bargain_fatigue: Fraction
    expected_raise_fatigue: Fraction
    expected_profit: Fraction
    buy_product_ids: Tuple[str, ...]
    buy_product_names: Tuple[str, ...]
    buys: Tuple[Tuple[str, str, int, Fraction], ...]
    book_incremental_profit: Fraction = Fraction(0)
    cargo_capacity: int = 0
    loaded_quantity: int = 0
    book_stop_reason: str = "no_suitable_products"
    legal_book_limit: int = 0
    book_waste_quantity: int = 0
    next_book_marginal_profit: Fraction = Fraction(0)
    settlement: Settlement = Settlement()

    @property
    def full_negotiation_used(self) -> int:
        return int(self.bargain_to_cap) + int(self.raise_to_cap)

    @property
    def expected_negotiation_fatigue(self) -> Fraction:
        return self.expected_bargain_fatigue + self.expected_raise_fatigue

    @property
    def expected_fatigue_cost(self) -> Fraction:
        travel = self.travel_fatigue
        if type(travel) is not int:
            return Fraction(travel) + self.expected_negotiation_fatigue
        negotiation = self.expected_negotiation_fatigue
        if type(negotiation) is Fraction:
            return travel + negotiation if negotiation else Fraction(travel)
        return Fraction(travel) + negotiation

    @property
    def stable_signature(self) -> Tuple[Any, ...]:
        return (self.from_city_id, self.to_city_id, self.books_used,
                int(self.bargain_to_cap), int(self.raise_to_cap), self.buy_product_ids)


@dataclass(frozen=True)
class EdgeBookCurve:
    baseline: TradeEdgeOption
    candidates: Tuple[TradeCandidate, ...]
    capacity: int
    policy: str
    threshold: Fraction
    legal_limit: int
    saturation_limit: int
    limit_reason: str
    _loads: dict = field(default_factory=dict, compare=False, repr=False)

    @classmethod
    def create(cls, *, baseline: TradeEdgeOption, candidates: tuple,
               capacity: int, policy: str, threshold: Fraction, waste_limit: int = 0,
               book_limit_per_stop: Optional[int] = None) -> "EdgeBookCurve":
        candidates = prepare_load_candidates(candidates)
        positive = candidates.positive()
        if not positive:
            # Fractional expected profit can be positive solely from batch-tax
            # rounding. Retain uncertain profit-mode goods within the two taxes'
            # combined rounding gain of strictly less than one.
            if policy != "profit" or not any(row.outcomes and row.unit_profit > -1 for row in candidates):
                return cls(baseline, (), capacity, policy, threshold, 0, 0,
                           "no_suitable_products")
        if policy == "fill":
            candidates = positive
            buys, settlement = optimal_load(candidates, capacity, 0, fill=True)
            baseline = replace(baseline, buys=buys, settlement=settlement,
                               expected_profit=Fraction(settlement.net_profit),
                               loaded_quantity=sum(row[2] for row in buys),
                               buy_product_ids=tuple(row[0] for row in buys),
                               buy_product_names=tuple(row[1] for row in buys))
            limiting_lot = positive.total_lot
        else:
            # A lower-slope item can win a rounding tie even after the top item
            # fills cargo. Saturate when EVERY economically distinct supply is
            # unconstrained, not merely the highest linear-profit group.
            limiting_lot = min(row.lot for row in candidates)
        saturation = max((capacity + limiting_lot - 1) // limiting_lot - 1, 0)
        curve = cls(baseline, candidates, capacity, policy, threshold, saturation,
                    saturation, "capacity_reached" if policy == "fill" else "profit_saturated")
        curve._loads[0] = (baseline.buys, baseline.settlement)
        limit, reason = saturation, curve.limit_reason
        if policy == "fill":
            # Fill only up to the first full load, independent of book profit.
            # Earlier partial loads remain available for the route-wide budget.
            if saturation == 0:
                reason = "already_full_without_books"
            elif limiting_lot * (saturation + 1) - capacity > waste_limit:
                limit, reason = saturation - 1, "book_waste_limit"
        else:
            # One extra marginal distinguishes a binding single-stop cap from
            # a profit threshold that already stops at the same book count.
            if book_limit_per_stop is not None:
                limit = min(limit, book_limit_per_stop + 1)
            legal_prefix = curve._threshold_prefix(limit)
            if legal_prefix < limit:
                reason = "profit_threshold"
            elif saturation == 0 and baseline.loaded_quantity == capacity:
                reason = "already_full_without_books"
            limit = legal_prefix
        if book_limit_per_stop is not None and book_limit_per_stop < limit:
            limit, reason = book_limit_per_stop, "per_stop_book_limit"
        return replace(curve, legal_limit=limit, limit_reason=reason)

    def profit_at(self, books: int) -> Fraction:
        load = self._loads.get(books)
        if load is not None:
            return load[1].net_profit
        if self.candidates and self.candidates[0].outcomes:
            profit = certified_expected_profit(self.candidates, self.capacity, books,
                                               fill=self.policy == "fill")
            if profit is not None:
                return profit
        return self._load(books)[1].net_profit

    def _load(self, books):
        if books not in self._loads:
            self._loads[books] = optimal_load(self.candidates, self.capacity, books, fill=self.policy == "fill")
        return self._loads[books]

    def _threshold_prefix(self, saturation):
        """Find the FIRST illegal marginal, without assuming rounded concavity.

        The linear relaxation U(k) is concave and actual P(k) is within one
        unit below/above U(k). Therefore U(k)-U(k-1)-2 is a safe lower bound
        for a marginal. Binary search may skip this provably safe prefix only;
        the potentially ambiguous suffix is checked in chronological order.
        Tax-free curves are exactly linear-relaxation curves, permitting the
        original logarithmic search without a rounding assumption.
        """
        if not saturation:
            return 0
        check_solver_cancelled()
        candidates = prepare_load_candidates(self.candidates)
        tax_free, has_loss_scenario = candidates.book_tax_flags
        # A taxed loss scenario can invalidate the linear marginal bounds.
        stock = candidates.linear_stock if not has_loss_scenario and self.capacity >= 0 else None
        denominator, ranked = stock if stock is not None else (1, None)
        threshold_numerator = self.threshold.numerator * denominator
        threshold_denominator = self.threshold.denominator
        slack = 0 if tax_free else 2 * denominator
        first_delta = None
        if ranked is not None and not tax_free and saturation > 0:
            baseline_score = ranked.upper_score(0, self.capacity, 0, 1)
            first_delta = ranked.upper_score(0, self.capacity, 0, 2) - baseline_score
            upper = first_delta + slack
            if upper <= 0 or upper * threshold_denominator <= threshold_numerator:
                baseline_load = self._loads.get(0)
                if baseline_load is not None and 1 not in self._loads:
                    profit = baseline_load[1].net_profit
                    # If P(0) >= U(0) - 1 and P(1) < U(1) + 1, the
                    # actual marginal is strictly below this upper bound.
                    if (profit.numerator * denominator >= (baseline_score - denominator) * profit.denominator
                            and candidates.linear_bounds_settlement):
                        return 0
        low, high, safe = 1, saturation, 0
        while not has_loss_scenario and low <= high:
            check_solver_cancelled()
            middle = (low + high) // 2
            if middle == 1 and first_delta is not None:
                delta = first_delta
            elif ranked is not None:
                delta = (ranked.upper_score(0, self.capacity, 0, middle + 1)
                         - ranked.upper_score(0, self.capacity, 0, middle))
            else:
                delta = linear_profit(candidates, self.capacity, middle) - linear_profit(
                    candidates, self.capacity, middle - 1)
            lower = delta - slack
            if lower > 0 and lower * threshold_denominator >= threshold_numerator:
                safe, low = middle, middle + 1
            else:
                high = middle - 1
        if tax_free:
            return safe
        previous = self.profit_at(safe)
        books = safe + 1
        homogeneous = len({(row.buy_price, row.sell_price, row.buy_tax_bps, row.sell_tax_bps)
                           for row in self.candidates}) == 1
        period = full = None
        if homogeneous and not any(row.outcomes for row in self.candidates):
            row = self.candidates[0]
            lot = sum(item.lot for item in self.candidates)
            quantity_period = lcm(10000 // gcd(row.buy_price * row.buy_tax_bps, 10000),
                                  10000 // gcd((row.sell_price - row.buy_price) * row.sell_tax_bps, 10000))
            period = quantity_period // gcd(quantity_period, lot)
            full = max((self.capacity + lot - 1) // lot - 1, 0)
        checked = 0
        while books <= saturation:
            check_solver_cancelled()
            profit = self.profit_at(books)
            marginal = profit - previous
            if marginal <= 0 or marginal < self.threshold:
                return books - 1
            previous = profit
            books += 1
            checked += 1
            if period is not None and checked == period and books < full:
                # Identical economic goods: adding quantity_period items adds
                # integer taxes and a positive integer net amount. Optimal
                # quantity choices repeat by this period, including the option
                # to leave slots empty. Before saturation the book marginals
                # therefore repeat exactly; inspect one cycle, then its final
                # partial-capacity boundary. No concavity assumption is used.
                books = full
                previous = self.profit_at(full - 1)
        return saturation

    def best_book_count(self, limit: int) -> int:
        """Maximize profit at this budget and break ties by using fewer books."""
        if self.policy != "fill" or not limit:
            # Profit-policy legal counts form a strictly profitable prefix.
            return limit
        if all(not row.buy_tax_bps and not row.sell_tax_bps for row in self.candidates):
            # Every book through the first full load adds positive-profit
            # cargo, and the tax-free settlement is exactly additive.
            return limit
        best_books = limit
        best_profit = self.profit_at(limit)
        first, last = 0, limit - 1
        if last >= 10000:
            # Before the first full load we buy all available stock. Adding
            # 10000 lots shifts both basis-point taxes by integer amounts in
            # every outcome. All such periods therefore have the same gain.
            if self.profit_at(10000) > self.profit_at(0):
                first = last - 9999
            else:
                last = 9999
        for books in range(last, first - 1, -1):
            check_solver_cancelled()
            # The linear optimum is nondecreasing with stock. Rounding the
            # two batch taxes can improve that bound by at most one, so once
            # a smaller count cannot tie, neither can any earlier count.
            if linear_profit(self.candidates, self.capacity, books) + 1 < best_profit:
                break
            profit = self.profit_at(books)
            if profit >= best_profit:
                best_books, best_profit = books, profit
        return best_books

    def minimum_books_for_profit(self, profit: Fraction, limit: int) -> Optional[int]:
        if self.profit_at(limit) < profit:
            return None
        low, high = 0, limit
        while low < high:
            middle = (low + high) // 2
            if self.profit_at(middle) >= profit:
                high = middle
            else:
                low = middle + 1
        return low

    def option(self, books: int, *, budget: Optional[int], target: bool = False) -> TradeEdgeOption:
        if not 0 <= books <= self.legal_limit:
            raise ValueError("book count is outside the legal curve prefix")
        buys, settlement = self._load(books)
        buys = tuple(buys)
        product_ids, product_names, loaded_quantity = (), (), 0
        if buys:
            product_ids, product_names, quantities, _ = zip(*buys)
            loaded_quantity = sum(quantities)
        reason = self.limit_reason
        if books < self.legal_limit:
            reason = "target_objective" if target else "global_book_allocation"
            if budget is not None and books == budget:
                reason = "total_book_budget"
        waste = 0
        if books:
            positive_lot = sum(row.lot for row in self.candidates if row.unit_profit > 0)
            waste = max(positive_lot * (books + 1) - self.capacity, 0)
        baseline = self.baseline
        profit = Fraction(settlement.net_profit)
        changes = dict(
            books_used=books,
            expected_profit=profit,
            buy_product_ids=product_ids,
            buy_product_names=product_names,
            buys=buys,
            book_incremental_profit=profit - baseline.expected_profit,
            cargo_capacity=self.capacity,
            loaded_quantity=loaded_quantity,
            book_waste_quantity=waste,
            book_stop_reason=reason,
            legal_book_limit=self.legal_limit,
            next_book_marginal_profit=Fraction(self.profit_at(books + 1) - profit),
            settlement=settlement,
        )
        if type(baseline) is not TradeEdgeOption:
            return replace(baseline, **changes)
        return TradeEdgeOption(
            from_city_id=baseline.from_city_id,
            to_city_id=baseline.to_city_id,
            bargain_to_cap=baseline.bargain_to_cap,
            raise_to_cap=baseline.raise_to_cap,
            travel_fatigue=baseline.travel_fatigue,
            expected_bargain_fatigue=baseline.expected_bargain_fatigue,
            expected_raise_fatigue=baseline.expected_raise_fatigue,
            **changes,
        )


__all__ = ["TradeEdgeOption", "EdgeBookCurve"]
