"""Exact fixed-sequence freight search."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Mapping, Optional, Sequence, Tuple

from .resonance_pc_trade_candidate_model import TradeEdgeOption
from .resonance_pc_trade_solver_common import (
    ExactSearchResult, PreparedSearch, SolverProgress, check_solver_cancelled,
)


@dataclass(frozen=True)
class _Label:
    city: str
    ticks: int
    books: int
    negotiations: int
    profit: Fraction
    route: Tuple[TradeEdgeOption, ...]
    cities: Tuple[str, ...]
    signatures: Tuple[Any, ...]

    @property
    def tie(self) -> tuple:
        return self.books, self.negotiations, len(self.route), self.cities, self.signatures

    def extend(self, option: TradeEdgeOption, cost: int) -> "_Label":
        return _Label(option.to_city_id, self.ticks + cost, self.books + option.books_used,
                      self.negotiations + option.full_negotiation_used,
                      self.profit + option.expected_profit, self.route + (option,),
                      self.cities + (option.to_city_id,), self.signatures + (option.stable_signature,))


def _ticks(prepared: PreparedSearch, option: TradeEdgeOption) -> int:
    value = option.expected_fatigue_cost * prepared.scale.denominator / prepared.scale.divisor
    if value.denominator != 1:
        raise AssertionError("option is outside the prepared fatigue lattice")
    return int(value)


def _result(prepared: PreparedSearch, label: _Label, backend: str, stats: dict) -> ExactSearchResult:
    return ExactSearchResult(Fraction(label.profit), prepared.scale.to_fraction(label.ticks),
                             label.books, label.negotiations, label.cities, label.route, backend, stats)


def _resources_fit(prepared: PreparedSearch, books: int, negotiations: int) -> bool:
    return ((prepared.unbounded_books or books <= prepared.book_budget)
            and (prepared.all_plan == 1 or negotiations <= prepared.negotiation_budget))


def _dominates_fixed(a: _Label, b: _Label, prepared: PreparedSearch) -> bool:
    # Fatigue is the primary maximization objective. Different fatigue values
    # at the same route position must survive: neither can dominate the other.
    if a.ticks != b.ticks or a.profit < b.profit:
        return False
    if not prepared.unbounded_books and a.books > b.books:
        return False
    if prepared.all_plan == 0 and a.negotiations > b.negotiations:
        return False
    return a.profit > b.profit or a.tie <= b.tie


def solve_fixed(prepared: PreparedSearch, *, city_path: Sequence[str],
                options: Mapping[Tuple[str, str], Sequence[TradeEdgeOption]]) -> Optional[ExactSearchResult]:
    """Maximize legal-prefix fatigue, then profit and the complete tie order.

    An open route is traversed at most once. A closed route repeats in its
    specified order, bounded by budget/minimum positive travel cost. Empty
    transitions may lead to another trade but cannot finish the selected route.
    """
    start = city_path[0]
    labels = [_Label(start, 0, 0, 0, 0, (), (start,), ())]
    pairs = tuple(zip(city_path, city_path[1:]))
    closed = city_path[0] == city_path[-1]
    options = {pair: tuple(option for option in options.get(pair, ())
               if option.expected_fatigue_cost <= prepared.fatigue_budget
               and _resources_fit(prepared, option.books_used, option.full_negotiation_used))
               for pair in pairs}
    if not options.get(pairs[0]):
        return None
    minimum_cost = min(_ticks(prepared, option) for pair in pairs for option in options[pair])
    if minimum_cost <= 0:
        raise ValueError("fixed routes require strictly positive movement fatigue")
    leg_limit = prepared.scale.budget_ticks // minimum_cost if closed else len(pairs)
    stats = {"generated_labels": 1, "peak_labels": 1, "explored_positions": 0,
             "exact_leg_bound": leg_limit}
    progress = SolverProgress(backend="fixed_sparse", total=max(leg_limit, 1))
    best = None
    for position in range(leg_limit):
        from_city, to_city = pairs[position % len(pairs)]
        check_solver_cancelled()
        next_labels = []
        for node in labels:
            for option in options.get((from_city, to_city), ()):
                candidate = node.extend(option, _ticks(prepared, option))
                if candidate.ticks > prepared.scale.budget_ticks or not _resources_fit(
                        prepared, candidate.books, candidate.negotiations):
                    continue
                if any(_dominates_fixed(old, candidate, prepared) for old in next_labels):
                    continue
                next_labels[:] = [old for old in next_labels if not _dominates_fixed(candidate, old, prepared)]
                next_labels.append(candidate)
                stats["generated_labels"] += 1
        if not next_labels:
            break
        labels = next_labels
        # Do not reward a navigation-only tail for consuming more fatigue.
        # Keep these labels for a possible profitable continuation, however.
        tradable = [label for label in labels if label.profit > 0 and label.route[-1].buys]
        if tradable:
            candidate_best = min(tradable, key=lambda item: (-item.ticks, -item.profit, item.tie))
            if best is None or (-candidate_best.ticks, -candidate_best.profit, candidate_best.tie) < (
                    -best.ticks, -best.profit, best.tie):
                best = candidate_best
        stats["peak_labels"] = max(stats["peak_labels"], len(labels))
        stats["explored_positions"] = position + 1
        progress.emit(position + 1, **stats)
    if best is None:
        return None
    next_position = len(best.route)
    stats["stop_reason"] = "fatigue_budget"
    if not closed and next_position == len(pairs):
        stats["stop_reason"] = "open_route_completed"
    else:
        next_pair = pairs[next_position % len(pairs)]
        if any(not option.buys
               and best.ticks + _ticks(prepared, option) <= prepared.scale.budget_ticks
               and _resources_fit(prepared, best.books + option.books_used,
                                  best.negotiations + option.full_negotiation_used)
               for option in options.get(next_pair, ())):
            stats["stop_reason"] = "no_further_trade_within_budget"
    progress.emit(leg_limit, force=True, **stats)
    return _result(prepared, best, "fixed_sparse", stats)


__all__ = ["solve_fixed"]
