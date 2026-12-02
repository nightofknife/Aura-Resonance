"""Exact binary-to-cap route solver for Resonance PC trading.

The optimization model is deliberately explicit:

* market prices stay frozen for the complete route;
* every product consumes one cargo slot;
* goods bought on one edge are sold at that edge's destination;
* buy and sell negotiations stop at the price cap or configured attempt limit;
* price outcomes and fatigue are weighted by their exact probabilities;
* crew, events, cash balance, and future market movement are out of scope.

Every travel edge has positive fatigue, so the resource graph is finite even
when cities may repeat.  The solver uses exact labels and strict dominance;
it does not use beam search, top-k filtering, sampling, or heuristic pruning.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace
from fractions import Fraction
from functools import lru_cache
from itertools import chain, product
import heapq
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from packages.resonance_shared.freight_parameters import (
    RUBBISH_RECYCLING_UNREACHABLE, RUBBISH_RECYCLING_UNREACHABLE_MESSAGE,
    DEFAULT_NEGOTIATION_MAX_ATTEMPTS, MAX_NEGOTIATION_MAX_ATTEMPTS, validate_book_limit_per_stop,
    validate_fixed_end_city,
)

from ..actions._freight_passenger_planner import build_passenger_plan, create_passenger_market
from .resonance_pc_trade_passenger_solver import solve_joint
from .resonance_pc_trade_segment_options import normalize_formations, segment_projection
from .resonance_pc_trade_passenger_dense import try_joint_dense
from .resonance_pc_trade_arrivals import normalize_required_arrivals, prepare_arrivals
from .resonance_pc_trade_candidate_model import EdgeBookCurve, TradeEdgeOption
from .resonance_pc_trade_settlement import (
    PRICING_MODEL,
    TradeCandidate,
    _game_round_ratio,
    _round_tax,
    game_round as game_round,
    optimal_load,
)
from .resonance_pc_trade_objective_solver import solve_fixed, solve_target
from .resonance_pc_trade_solver_common import (
    check_solver_cancelled,
    prepare_search,
    solve_prepared_search,
    trade_solver_progress,
)


def _fraction(value: Any) -> Fraction:
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool):
        return Fraction(int(value), 1)
    if isinstance(value, int):
        return Fraction(value, 1)
    if isinstance(value, float):
        return Fraction(str(value))
    return Fraction(str(value).strip())


def js_round(value: Fraction) -> int:
    """Match JavaScript ``Math.round`` for exact rational values."""

    value = _fraction(value)
    return (2 * value.numerator + value.denominator) // (2 * value.denominator)


def _as_integral(name: str, value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    try:
        normalized = _fraction(value)
    except (TypeError, ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if normalized.denominator != 1:
        raise ValueError(f"{name} must be an integer")
    return int(normalized)


def _as_bounded_int(name: str, value: Any, *, minimum: int, maximum: Optional[int] = None) -> int:
    normalized = _as_integral(name, value)
    if normalized < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    if maximum is not None and normalized > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return normalized


def _as_non_negative_int(name: str, value: Any) -> int:
    return _as_bounded_int(name, value, minimum=0)


def _normalize_success_rates(name: str, values: Sequence[Any]) -> Tuple[int, ...]:
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise ValueError(f"{name} must be a non-empty sequence")
    if not values:
        raise ValueError(f"{name} must be a non-empty sequence")
    return tuple(
        _as_bounded_int(f"{name}[{index}]", value, minimum=0, maximum=10_000)
        for index, value in enumerate(values)
    )


def expected_fatigue_to_cap(
    *,
    success_rates_bps: Sequence[Any],
    step_bps: Any,
    max_adjustment_bps: Any = 2000,
    attempt_fatigue: Any = 8,
) -> Optional[Fraction]:
    """Return exact expected fatigue to reach the adjustment cap.

    The probability sequence is indexed by the number of successes already
    achieved.  Failures keep the same stage, and the final sequence value is
    reused when more success stages are required.  ``None`` means a required
    stage has a zero success rate, so reaching the cap is not feasible in this
    idealized model.
    """

    rates = _normalize_success_rates("success_rates_bps", success_rates_bps)
    step = _as_bounded_int("step_bps", step_bps, minimum=1, maximum=2000)
    cap = _as_bounded_int("max_adjustment_bps", max_adjustment_bps, minimum=1, maximum=10_000)
    fatigue = _as_bounded_int("attempt_fatigue", attempt_fatigue, minimum=1)
    required_successes = (cap + step - 1) // step
    expected_attempts = Fraction(0, 1)
    for success_index in range(required_successes):
        success_bps = rates[min(success_index, len(rates) - 1)]
        if success_bps == 0:
            return None
        expected_attempts += Fraction(10_000, success_bps)
    return fatigue * expected_attempts


@dataclass(frozen=True)
class _NegotiationProfile:
    success_rates_bps: Tuple[int, ...]
    step_bps: int
    required_successes: int
    expected_fatigue: Fraction
    max_attempts: int
    outcomes: Tuple[Tuple[int, Fraction], ...]  # (final adjustment in bps, probability)


def _bounded_negotiation(rates, step, cap, fatigue, max_attempts) -> _NegotiationProfile:
    required = (cap + step - 1) // step
    probabilities = {0: Fraction(1)}
    expected_attempts = Fraction(0)
    for _ in range(max_attempts):
        next_states = {}
        for successes, mass in probabilities.items():
            if successes == required:
                next_states[successes] = next_states.get(successes, 0) + mass
                continue
            expected_attempts += mass
            rate = Fraction(rates[min(successes, len(rates) - 1)], 10000)
            for state, probability in ((successes, 1 - rate), (successes + 1, rate)):
                if probability:
                    next_states[state] = next_states.get(state, 0) + mass * probability
        probabilities = next_states
    outcomes = tuple((min(successes * step, cap), mass) for successes, mass in sorted(probabilities.items()))
    return _NegotiationProfile(rates, step, required, fatigue * expected_attempts, max_attempts, outcomes)


_NO_ADJUSTMENT_OUTCOMES = ((0, Fraction(1)),)


def _positive_market_price(value: Any) -> Optional[Fraction]:
    try:
        price = _fraction(value)
    except (ValueError, ZeroDivisionError):
        return None
    return price if price > 0 else None


_cached_market_price = lru_cache(maxsize=8192, typed=True)(_positive_market_price)


@lru_cache(maxsize=8)
def _side_price_quotes(
    outcomes: Tuple[Tuple[int, Fraction], ...], direction: int,
) -> Callable[[int, int], Tuple[Tuple[int, ...], Fraction]]:
    """Reuse rounded prices and their exact mean for one side's outcomes."""
    terms = tuple((10_000 + direction * bps, probability) for bps, probability in outcomes)
    zero = Fraction(0)

    @lru_cache(maxsize=2048)
    def quote(numerator: int, denominator: int) -> Tuple[Tuple[int, ...], Fraction]:
        denominator *= 10_000
        prices = tuple(_game_round_ratio(numerator * factor, denominator) for factor, _ in terms)
        mean = sum((price * probability for price, (_, probability) in zip(prices, terms)), zero)
        return prices, mean

    return quote


@lru_cache(maxsize=8)
def _joint_price_probabilities(
    buys: Tuple[Tuple[int, Fraction], ...], sells: Tuple[Tuple[int, Fraction], ...],
) -> Tuple[Fraction, ...]:
    if len(buys) * len(sells) <= 1:
        return ()
    return tuple(buy_probability * sell_probability
                 for _, buy_probability in buys for _, sell_probability in sells)


class ResonancePcExactTradeSolver:
    """Exact route solver for one frozen market snapshot."""

    def __init__(
        self,
        *,
        snapshot: Mapping[str, Any],
        fatigue_payload: Mapping[str, Any],
        buy_lot: Mapping[str, Mapping[str, Any]],
        trade_rules: Mapping[str, Any],
        allowed_city_ids: Sequence[str],
        unlockable_product_ids: Optional[Sequence[str]] = None,
        curve_cache=None,
    ) -> None:
        self._curve_cache = curve_cache
        self.snapshot = dict(snapshot)
        self.products: Dict[str, Any] = dict(snapshot.get("products") or {})
        self.city_names: Dict[str, str] = {
            str(city_id): str(name)
            for city_id, name in dict(fatigue_payload.get("cities") or {}).items()
        }
        self.fatigue_costs: Dict[str, Dict[str, int]] = {
            str(from_city): {
                str(to_city): int(cost)
                for to_city, cost in dict(row or {}).items()
            }
            for from_city, row in dict(fatigue_payload.get("costs") or {}).items()
        }
        self.buy_lot: Dict[str, Dict[str, int]] = {
            str(city_id): {
                str(product_id): int(value)
                for product_id, value in dict(products or {}).items()
            }
            for city_id, products in dict(buy_lot or {}).items()
        }
        self.rules = dict(trade_rules)
        self.city_tax_rates_bps: Dict[str, int] = {}
        self.allowed_city_ids = tuple(dict.fromkeys(str(item) for item in allowed_city_ids))
        self.unlockable_product_ids = (
            None
            if unlockable_product_ids is None
            else {str(item) for item in unlockable_product_ids}
        )

    def solve(
        self, *,
        start_city_id: str,
        fatigue_budget: int,
        cargo_capacity: int,
        book_budget: Optional[int] = 0,
        book_limit_per_stop: Optional[int] = None,
        book_profit_threshold: Any = 500000,
        trade_mode: str = "free",
        book_policy: str = "profit",
        book_waste_limit: int = 0,
        negotiation_policy: str = "auto",
        negotiation_max_attempts: int = DEFAULT_NEGOTIATION_MAX_ATTEMPTS,
        negotiation_budget: Optional[int] = None,
        required_end_city_ids: Optional[Sequence[str]] = None,
        required_arrivals: Optional[Mapping[str, int]] = None,
        rubbish_recycling_city_ids: Optional[Sequence[str]] = None,
        fixed_route_city_ids: Optional[Sequence[str]] = None,
        reposition_to_route: bool = False,
        target_profit: Any = None,
        bargain_success_rates_bps: Optional[Sequence[Any]] = None,
        bargain_step_bps: Optional[Any] = None,
        raise_success_rates_bps: Optional[Sequence[Any]] = None,
        raise_step_bps: Optional[Any] = None,
        city_prestige: Optional[Mapping[str, Any]] = None,
        city_tax_rates_bps: Optional[Mapping[str, Any]] = None,
        product_unlocks: Optional[Mapping[str, Any]] = None,
        passenger_options: Optional[Mapping[str, Any]] = None,
        passenger_inventory: Optional[int] = None,
        passenger_target: Optional[int] = None,
        passenger_max_flyers: Optional[int] = None,
        passenger_min_trip_revenue: int = 0,
        segmented: bool = False,
        formation_candidates: Optional[Sequence[Mapping[str, Any]]] = None,
        current_formation_id: Optional[str] = None,
        fixed_route_offset: int = 0,
        remaining_target_profit_exact: Optional[str] = None,
        continuation_fill: bool = False,
        _backend: Optional[str] = None,
        fixed_end_city_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Plan one complete freight request without compatibility aliases."""
        if city_tax_rates_bps is not None and not isinstance(city_tax_rates_bps, Mapping):
            raise ValueError("city_tax_rates_bps must be a city-to-integer-bps mapping")
        self.city_tax_rates_bps = {
            str(city): _as_bounded_int(f"city_tax_rates_bps[{city}]", rate, minimum=0, maximum=10000)
            for city, rate in (city_tax_rates_bps or {}).items()
        }
        unknown_tax_cities = set(self.city_tax_rates_bps) - set(self.fatigue_costs)
        if unknown_tax_cities:
            raise ValueError(f"city_tax_rates_bps contains unknown city ids: {sorted(unknown_tax_cities)}")
        city_rules = (self.rules.get("tax") or {}).get("city_rules") or {}
        mode = str(trade_mode).strip().lower()
        if mode not in {"free", "fixed"}:
            raise ValueError("trade_mode must be free or fixed")
        policy = str(book_policy).strip().lower()
        negotiation = str(negotiation_policy).strip().lower()
        if type(continuation_fill) is not bool or (continuation_fill and (not segmented or policy != "fill")):
            raise ValueError("continuation_fill requires segmented fill planning")
        if type(book_budget) is int and book_budget == 0 and not continuation_fill:
            policy, book_profit_threshold = "profit", 500000
        if policy not in {"profit", "fill"}:
            raise ValueError("book_policy must be profit or fill")
        if policy == "fill":
            # An inactive threshold must not affect validation, cache inputs or
            # the legal book count. The complete-route book budget still applies.
            book_profit_threshold = 0
        if policy == "fill":
            if type(book_waste_limit) is not int or book_waste_limit < 0:
                raise ValueError("book_waste_limit must be a nonnegative integer")
            waste_limit = book_waste_limit
        else:
            waste_limit = 0
        if negotiation not in {"auto", "required", "disabled"}:
            raise ValueError("negotiation_policy must be auto, required, or disabled")
        fatigue_limit = _as_non_negative_int("fatigue_budget", fatigue_budget)
        capacity = _as_bounded_int("cargo_capacity", cargo_capacity, minimum=1)
        books_limit = None if book_budget is None else _as_non_negative_int("book_budget", book_budget)
        per_stop_limit = None if books_limit == 0 else validate_book_limit_per_stop(book_limit_per_stop)
        negotiation_limit = (0 if negotiation_budget is None else
                             _as_non_negative_int("negotiation_budget", negotiation_budget))
        plan_mode = int(negotiation_budget is None)
        negotiation_cap = None if plan_mode else negotiation_limit
        if isinstance(book_profit_threshold, bool):
            raise ValueError("book_profit_threshold must be an amount, not a boolean")
        threshold = _fraction(book_profit_threshold)
        if threshold < 0:
            raise ValueError("book_profit_threshold must be >= 0")
        start = str(start_city_id or "").strip()
        if not start or start not in self.fatigue_costs:
            raise ValueError(f"start_city_id '{start}' is not present in the fatigue graph")
        end_ids = None
        fixed_path = None
        actual_start = start
        reposition = []
        reposition_fatigue = 0
        fixed_route_offset = _as_non_negative_int("fixed_route_offset", fixed_route_offset)
        if type(segmented) is not bool:
            raise ValueError("segmented must be a boolean")
        segmented = segmented or formation_candidates is not None or fixed_route_offset != 0
        if mode != "fixed":
            if fixed_route_offset:
                raise ValueError("fixed_route_offset requires fixed mode")
            reposition_to_route = False
        if not isinstance(reposition_to_route, bool):
            raise ValueError("reposition_to_route must be a boolean")
        if mode == "fixed":
            if isinstance(fixed_route_city_ids, (str, bytes)) or not isinstance(fixed_route_city_ids, Sequence):
                raise ValueError("fixed_route_city_ids must be an ordered city sequence")
            fixed_path = tuple(str(city).strip() for city in fixed_route_city_ids)
            if len(fixed_path) < 2 or any(not city for city in fixed_path):
                raise ValueError("fixed_route_city_ids must contain at least two cities")
            fixed_end_city_id = validate_fixed_end_city(fixed_end_city_id, fixed_path)
            if fixed_end_city_id is not None:
                end_ids = (fixed_end_city_id,)
                segmented = True
            closed = fixed_path[0] == fixed_path[-1]
            cursor = fixed_route_offset % (len(fixed_path) - 1) if closed else fixed_route_offset
            if cursor >= len(fixed_path):
                raise ValueError("fixed route cursor is outside the route")
            if fixed_path[cursor] != start and (fixed_route_offset or not reposition_to_route):
                raise ValueError("fixed route position must match the actual start city")
            if any(city not in self.fatigue_costs for city in fixed_path):
                raise ValueError("fixed route contains cities outside the fatigue graph")
            if any(a == b for a, b in zip(fixed_path, fixed_path[1:])):
                raise ValueError("fixed route may not contain adjacent identical cities")
            if any(self.fatigue_costs.get(a, {}).get(b, 0) <= 0 for a, b in zip(fixed_path, fixed_path[1:])):
                raise ValueError("fixed route movement fatigue must be strictly positive on every edge")
            if fixed_path[cursor] != start:
                reposition = self._plan_reposition(start, fixed_path[0])
                reposition_fatigue = sum(option.travel_fatigue for option in reposition)
                start = fixed_path[0]
            planning_cities = sorted(set(fixed_path), key=self._sort_key)
        else:
            planning_cities = sorted(set(self.allowed_city_ids) | {start}, key=self._sort_key)
            if any(city not in self.fatigue_costs for city in planning_cities):
                raise ValueError("planning cities must be present in the fatigue graph")
            if required_end_city_ids is not None:
                if isinstance(required_end_city_ids, (str, bytes)) or not isinstance(required_end_city_ids, Sequence):
                    raise ValueError("required_end_city_ids must be a city sequence")
                end_ids = tuple(dict.fromkeys(str(city).strip() for city in required_end_city_ids))
                if not end_ids or any(city not in planning_cities for city in end_ids):
                    raise ValueError("required end cities must be selected planning cities")
        has_target = mode == "free" and target_profit is not None
        target = None
        if has_target:
            if isinstance(target_profit, bool):
                raise ValueError("target_profit must be an amount, not a boolean")
            target = _fraction(target_profit)
            if target <= 0:
                raise ValueError("target_profit must be greater than 0")
        if remaining_target_profit_exact is not None:
            if not segmented or not has_target:
                raise ValueError("a remaining target requires segmented target planning")
            target = _fraction(remaining_target_profit_exact)
            if target < 0:
                raise ValueError("remaining target must be nonnegative")

        unsupported = [city for city in planning_cities
                       if (city_rules.get(city) or {}).get("supported_currency") is False]
        if unsupported:
            raise ValueError(f"unsupported_trade_currency: {unsupported}")
        attempts = _as_bounded_int("negotiation_max_attempts", negotiation_max_attempts,
                                   minimum=1, maximum=MAX_NEGOTIATION_MAX_ATTEMPTS)
        bargain = self._normalize_negotiation_profile(side="bargain", max_attempts=attempts,
                    success_rates_bps=bargain_success_rates_bps, step_bps=bargain_step_bps)
        raising = self._normalize_negotiation_profile(side="raise", max_attempts=attempts,
                    success_rates_bps=raise_success_rates_bps, step_bps=raise_step_bps)
        prestige = self._normalize_city_prestige(city_prestige)
        unlocked = self._normalize_product_unlocks(product_unlocks)
        warnings = []
        verification = str((self.rules.get("source") or {}).get("verification_status") or "")
        if verification and verification != "game_samples_validated":
            warnings.append("trade rule metadata still requires validation against game samples")
        assumptions = self._build_assumptions(all_plan=plan_mode, trade_level=20,
                                             bargain_profile=bargain, raise_profile=raising)
        assumptions.update({"book_threshold_comparison": (
                                "not_applied_fill_to_first_full_load" if policy == "fill"
                                else "marginal > 0 and marginal >= threshold"),
                            "book_threshold_applies": policy == "profit" and books_limit != 0,
                            "book_policy": policy, "book_waste_limit": waste_limit, "negotiation_policy": negotiation,
                            "fixed_profitable_edges_require_trade": mode == "fixed",
                            "fixed_navigation_tail_allowed": False if mode == "fixed" else None})
        negotiation_fatigue_limit = None
        if mode == "fixed" and end_ids:
            negotiation_fatigue_limit = attempts * assumptions["negotiation_attempt_fatigue"]
            assumptions["expected_fatigue_is_hard_budget_cost"] = False
            assumptions["negotiation_fatigue_limit_per_transaction"] = negotiation_fatigue_limit
        route_fatigue_limit = max(fatigue_limit - reposition_fatigue, 0)
        counts = normalize_required_arrivals(required_arrivals) if mode == "free" else {}
        recycling_cities = rubbish_recycling_city_ids if mode == "free" else None
        requires_arrivals = bool(counts) or recycling_cities is not None
        arrivals, arrival_detail = (prepare_arrivals(
            counts, cities=planning_cities, costs=self.fatigue_costs,
            start=start, ends=end_ids, budget=route_fatigue_limit, any_of=recycling_cities,
        ) if requires_arrivals else (None, {}))
        from time import perf_counter as trade_perf_counter

        trade_started = trade_perf_counter()
        passenger_market = None
        if passenger_options is not None:
            if mode != "free":
                raise ValueError("passenger planning requires free freight mode")
            if passenger_max_flyers is not None:
                if passenger_inventory is None:
                    raise ValueError("a flyer cap requires an observed passenger inventory")
                if type(passenger_inventory) is not int or passenger_inventory < 0:
                    raise ValueError("passenger_inventory must be a nonnegative observed integer")
            if not segmented:
                passenger_market = create_passenger_market(
                    passenger_options, city_prestige, planning_cities, passenger_inventory,
                    passenger_target, max_flyers=passenger_max_flyers,
                    min_trip_revenue=passenger_min_trip_revenue,
                )
        joint_search = passenger_market is not None and (has_target or any(
            passenger_market.offers(city, passenger_market.inventory) for city in planning_cities))

        def passenger_projection(route):
            visits = [{"from_city_id": edge.from_city_id, "to_city_id": edge.to_city_id} for edge in route]
            return build_passenger_plan(visits, passenger_options, city_prestige=city_prestige,
                                        inventory=passenger_inventory, target_remaining=passenger_market.target,
                                        revenue_first=True, market=passenger_market)

        requested_pairs = None if fixed_path is None else set(zip(fixed_path, fixed_path[1:]))
        formations, current_formation_id = normalize_formations(
            formation_candidates, current_formation_id, capacity, (passenger_options or {}).get("seat_capacity", 0)
        )
        curve_families = {}
        shared_candidates = {}
        for cargo in dict.fromkeys(row["cargo_capacity"] for row in formations):
            if requires_arrivals and arrivals is None:
                curve_families[cargo] = ()
                continue
            def build_curves():
                return self._build_edge_curves(
                    city_ids=planning_cities, cargo_capacity=cargo, book_policy=policy,
                    threshold=threshold, book_waste_limit=waste_limit, negotiation_policy=negotiation,
                    book_limit_per_stop=per_stop_limit, bargain_profile=bargain, raise_profile=raising,
                    prestige_by_city=prestige, unlocked_products=unlocked, requested_pairs=requested_pairs,
                    allow_profitable_navigation=mode != "fixed", shared_candidates=shared_candidates,
                )
            curve_families[cargo] = (build_curves() if self._curve_cache is None
                                     else self._curve_cache(cargo, build_curves))
        all_curves = [curve for family in curve_families.values() for curve in family]
        internal_books = 0
        route_book_bound = 0
        if all_curves:
            rate = max(Fraction(curve.legal_limit, 1) / curve.baseline.expected_fatigue_cost
                       for curve in all_curves)
            route_book_bound = int(Fraction(route_fatigue_limit) * rate)
            if books_limit is not None:
                internal_books = min(books_limit, route_book_bound)
        unconstrained_books = books_limit is None or books_limit >= route_book_bound
        single_leg = bool(all_curves) and route_fatigue_limit < 2 * min(
            curve.baseline.expected_fatigue_cost for curve in all_curves)

        def compile_options(*, relaxed_books=False):
            return {
                cargo: self._compile_book_options(
                    curves, mode=mode, plan_mode=plan_mode, books_limit=books_limit, internal_books=internal_books,
                    unconstrained_books=unconstrained_books, single_leg=single_leg,
                    target=target if segmented else None, passenger_enabled=passenger_options is not None,
                    relaxed_books=relaxed_books,
                ) for cargo, curves in curve_families.items()
            }

        current = next(row for row in formations if row["id"] == current_formation_id)
        leg_formations = []
        passenger = None
        if segmented:
            from .resonance_pc_trade_segment_graph import solve_formation_graph

            def solve_graph(options_by_capacity, *, relaxed_books=False):
                return solve_formation_graph(
                    formations=formations, current_formation_id=current_formation_id,
                    options_by_formation={row["id"]: options_by_capacity[row["cargo_capacity"]] for row in formations},
                    cities=planning_cities, start=start, fatigue_budget=route_fatigue_limit,
                    book_budget=None if unconstrained_books or relaxed_books else internal_books,
                    negotiation_budget=negotiation_cap,
                    ends=end_ids, counts=counts, recycling_cities=recycling_cities, fixed_path=fixed_path,
                    fixed_route_offset=cursor if fixed_path else 0, target=target, prefer_target_profit=policy == "fill",
                    passenger_options=passenger_options, passenger_inventory=passenger_inventory,
                    passenger_target=passenger_target, passenger_max_flyers=passenger_max_flyers,
                    passenger_min_trip_revenue=passenger_min_trip_revenue, city_prestige=city_prestige,
                    city_name=self._city_name, first_segment_only=False if relaxed_books else None,
                    negotiation_fatigue_limit=negotiation_fatigue_limit,
                )

            graph_solution = None
            discarded_graph_seconds = 0.0
            # Only try the extra search when every individual allocation fits
            # and compiling the complete graph would price many extra counts.
            if (mode == "free" and target is None and fixed_path is None and not single_leg
                    and books_limit is not None and 256 <= books_limit < route_book_bound
                    and max(curve.legal_limit for curve in all_curves) <= books_limit
                    and sum(curve.legal_limit for curve in all_curves
                            if curve.baseline.expected_fatigue_cost <= route_fatigue_limit
                            and (negotiation_cap is None
                                 or curve.baseline.full_negotiation_used <= negotiation_cap)) >= 4096):
                try:
                    relaxed_options = compile_options(relaxed_books=True)
                except MemoryError:
                    relaxed_options = None

                if relaxed_options is not None:
                    graph_started = trade_perf_counter()
                    try:
                        witness = solve_graph(relaxed_options, relaxed_books=True)
                    except MemoryError:
                        witness = None

                    witness_result = witness[0] if witness is not None else None
                    # For any original edge, maximize profit at its fatigue and
                    # negotiation bounds, with the original edge key and input order
                    # breaking ties. The winner is a surviving per-curve best, so
                    # substitution preserves the movement and passenger choices.
                    # A surviving lower count outside this graph has strictly less
                    # profit than its curve's best and cannot tie the relaxed maximum.
                    if (witness_result is not None and witness[-1]["suffix_optimal"]
                            and witness_result.books_used <= books_limit):
                        graph_solution = witness
                        options_by_capacity = relaxed_options
                        economics_prepare_ms = int((graph_started - trade_started) * 1000)
                    else:
                        discarded_graph_seconds = trade_perf_counter() - graph_started
                    del witness, witness_result
                del relaxed_options

            if graph_solution is None:
                options_by_capacity = compile_options()
                economics_prepare_ms = int((trade_perf_counter() - trade_started - discarded_graph_seconds) * 1000)
                graph_solution = solve_graph(options_by_capacity)
            (result, combined_profit, maximum_profit, leg_formations, passenger,
             graph_backend, graph_stats) = graph_solution
            if discarded_graph_seconds:
                graph_stats = dict(graph_stats, discarded_relaxed_graph_ms=int(discarded_graph_seconds * 1000))
            options = options_by_capacity[current["cargo_capacity"]]
        else:
            options_by_capacity = compile_options()
            options = options_by_capacity[current["cargo_capacity"]]
            curves = curve_families[capacity]
            prepared = prepare_search(city_ids=planning_cities, start_city_id=start,
                        edge_options=options, fatigue_budget=route_fatigue_limit, book_budget=internal_books,
                        negotiation_budget=negotiation_limit, all_plan=plan_mode,
                        required_end_city_ids=end_ids, unbounded_books=unconstrained_books or single_leg,
                        arrivals=arrivals)
            result = None
            combined_profit = Fraction(0)
            maximum_profit = Fraction(0)
            if prepared is not None and reposition_fatigue <= fatigue_limit:
                if mode == "fixed":
                    result = solve_fixed(prepared, city_path=fixed_path, options=options)
                elif joint_search:
                    joint = (try_joint_dense(prepared, passenger_market)
                             if target is None and _backend != "sparse" else None)
                    if joint is None:
                        # A legal cargo-only optimum gives the sparse search an incumbent;
                        # its passenger batches are evaluated with the same objective.
                        seed = solve_prepared_search(prepared, backend=_backend)
                        seed_revenue = (Fraction(passenger_projection(seed.route)["expected_revenue_micros"], 1_000_000)
                                        if seed is not None else Fraction(0))
                        joint = solve_joint(prepared, passenger_market, seed, seed_revenue, target=target)
                    result, combined_profit, maximum_profit = joint
                else:
                    maximum = solve_prepared_search(prepared, backend=_backend)
                    if maximum is not None:
                        maximum_profit = maximum.expected_profit
                    if not has_target:
                        result = maximum
                    elif maximum is not None and maximum_profit >= target:
                        base_options = {}
                        for curve in curves:
                            base_options.setdefault((curve.baseline.from_city_id, curve.baseline.to_city_id), []).append(curve.baseline)
                        target_prepared = prepare_search(city_ids=planning_cities, start_city_id=start,
                                    edge_options=base_options, fatigue_budget=fatigue_limit,
                                    book_budget=internal_books, negotiation_budget=negotiation_limit,
                                    all_plan=plan_mode, required_end_city_ids=end_ids,
                                    unbounded_books=unconstrained_books, arrivals=arrivals)
                        result = solve_target(target_prepared, curves=curves,
                                              target=target, incumbent=maximum)
            if not joint_search and result is not None:
                combined_profit = result.expected_profit
        status = "ok" if result is not None and (mode == "fixed" or combined_profit > 0 or target == 0) else (
                 "fixed_route_infeasible" if mode == "fixed" else
                 RUBBISH_RECYCLING_UNREACHABLE if recycling_cities is not None else
                 "arrival_requirements_unmet" if counts else
                 "target_unreachable" if has_target else "no_plan")
        actual_profit = Fraction(0) if status != "ok" else result.expected_profit
        route_fatigue_used = Fraction(0) if status != "ok" else result.expected_fatigue_used
        fatigue_used = route_fatigue_used + (reposition_fatigue if status == "ok" else 0)
        books_used = 0 if status != "ok" else result.books_used
        negotiations_used = 0 if status != "ok" else result.full_negotiation_used
        selected = () if status != "ok" else result.route
        path = (start,) if status != "ok" else result.city_path
        route = [self._serialize_option(option) for option in selected]
        remaining_books_before = books_limit
        for index, leg in enumerate(route):
            leg["route_leg_index"] = index
            if leg_formations:
                leg["formation_id"] = leg_formations[index]
            leg["remaining_book_budget_before"] = remaining_books_before
            if remaining_books_before is not None:
                remaining_books_before -= leg["books_used"]
                if (not leg["is_full_load"] and leg["books_used"] < leg["legal_book_limit"]
                        and remaining_books_before == 0):
                    leg["book_stop_reason"] = "total_book_budget"
            leg["remaining_book_budget_after"] = remaining_books_before
            if mode == "fixed":
                leg["round_index"], leg["round_leg_index"] = divmod(fixed_route_offset + index, len(fixed_path) - 1)
        increment = sum((option.book_incremental_profit for option in selected), Fraction(0))
        average = None if books_used == 0 else increment / books_used
        remaining = Fraction(fatigue_limit) - fatigue_used
        visits = []
        for index, city in enumerate(path):
            previous = None if index == 0 else route[index - 1]
            following = None if index == len(route) else route[index]
            visits.append({"visit_index": index, "city_id": city, "city_name": self._city_name(city),
                           "sell_intent": None if previous is None or not previous["buys"] else {
                               "source_leg_index": index - 1, "raise_to_cap": previous["raise_to_cap"]},
                           "buy_intent": None if following is None or not following["buys"] else {
                               "source_leg_index": index, "books_used": following["books_used"],
                               "buy_products": following["buy_products"], "buys": following["buys"],
                               "bargain_to_cap": following["bargain_to_cap"]}})
        request = {"trade_mode": mode, "fatigue_budget": fatigue_limit, "cargo_capacity": capacity,
                   "start_city_id": actual_start, "route_start_city_id": start,
                   "book_budget": books_limit, "book_limit_per_stop": per_stop_limit,
                   "book_profit_threshold_exact": self._fraction_text(threshold),
                   "book_policy": policy, "book_waste_limit": waste_limit, "negotiation_policy": negotiation,
                   "negotiation_budget": negotiation_cap, "negotiation_max_attempts": attempts,
                   "available_city_ids": planning_cities, "required_end_city_ids": list(end_ids or []),
                   "bargain_success_rates_bps": list(bargain.success_rates_bps),
                   "bargain_step_bps": bargain.step_bps,
                   "raise_success_rates_bps": list(raising.success_rates_bps), "raise_step_bps": raising.step_bps,
                   "city_prestige": dict(prestige),
                   "city_tax_rates_bps": dict(self.city_tax_rates_bps),
                   "product_unlocks": None if unlocked is None else sorted(unlocked, key=self._sort_key)}
        if mode == "fixed":
            request.update(fixed_route_city_ids=list(fixed_path), fixed_end_city_id=fixed_end_city_id,
                           reposition_to_route=reposition_to_route)
        if has_target:
            request["target_profit_exact"] = self._fraction_text(target)
        if counts:
            request["required_arrivals"] = counts
        if recycling_cities is not None:
            request["require_rubbish_recycling"] = True
        response = {
            "status": status, "reason": None if status == "ok" else status,
            "trade_mode": mode, "book_policy": policy, "book_waste_limit": waste_limit, "negotiation_policy": negotiation,
            "request": request, "snapshot_id": self.snapshot.get("snapshot_id"),
            "required_end_city_ids": list(end_ids or []), "start_city_id": actual_start,
            "route_start_city_id": start,
            "route_fatigue_budget": route_fatigue_limit,
            "selected_end_city_id": path[-1] if status == "ok" else None,
            "selected_end_city_name": self._city_name(path[-1]) if status == "ok" else None,
            "expected_profit": self._fraction_number(actual_profit),
            "expected_profit_exact": self._fraction_text(actual_profit),
            "fatigue_budget": fatigue_limit, "expected_fatigue_used": float(fatigue_used),
            "expected_fatigue_used_exact": self._fraction_text(fatigue_used),
            "remaining_expected_fatigue": float(remaining),
            "remaining_expected_fatigue_exact": self._fraction_text(remaining),
            "book_budget": books_limit, "books_budget": books_limit, "books_used": books_used,
            "book_limit_per_stop": per_stop_limit,
            "remaining_books": None if books_limit is None else books_limit - books_used,
            "book_profit_threshold": self._fraction_number(threshold),
            "book_incremental_profit": self._fraction_number(increment),
            "book_incremental_profit_exact": self._fraction_text(increment),
            "average_book_profit": None if average is None else self._fraction_number(average),
            "average_book_profit_exact": None if average is None else self._fraction_text(average),
            "negotiation_budget": negotiation_cap, "negotiation_budget_ignored": plan_mode == 1,
            "full_negotiation_used": negotiations_used,
            "full_bargain_count": sum(int(option.bargain_to_cap) for option in selected),
            "full_raise_count": sum(int(option.raise_to_cap) for option in selected),
            "remaining_negotiation": None if plan_mode else negotiation_limit - negotiations_used,
            "city_path": [self._city_name(city) for city in path], "city_path_ids": list(path),
            "city_visits": visits, "route": route, "assumptions": assumptions, "warnings": warnings,
            "diagnostics": {},
            "solver_backend": graph_backend if segmented else (None if result is None else result.backend),
            "solver_stats": dict(graph_stats) if segmented else ({} if result is None else dict(result.stats)),
        }
        if passenger_market is not None:
            passenger = passenger_projection(selected)
        if passenger is not None:
            fare = Fraction(passenger["expected_revenue_micros"], 1_000_000)
            if actual_profit + fare != combined_profit:
                raise AssertionError("joint route and projected passenger batches disagree on revenue")
            request.update(passenger_options=dict(passenger_options), passenger_inventory=passenger_inventory,
                           passenger_target=passenger["target"], passenger_max_flyers=passenger_max_flyers,
                           passenger_min_trip_revenue=passenger_min_trip_revenue)
            response.update(passenger=passenger, expected_passenger_revenue=self._fraction_number(fare),
                            expected_combined_profit=self._fraction_number(combined_profit),
                            expected_combined_profit_exact=self._fraction_text(combined_profit))
        if has_target:
            response.update(target_profit=self._fraction_number(target),
                            target_profit_exact=self._fraction_text(target), target_reached=status == "ok",
                            target_gap=self._fraction_number(max(target - (combined_profit if status == "ok" else maximum_profit), Fraction(0))),
                            target_gap_exact=self._fraction_text(max(target - (combined_profit if status == "ok" else maximum_profit), Fraction(0))),
                            maximum_reachable_profit=self._fraction_number(maximum_profit),
                            maximum_reachable_profit_exact=self._fraction_text(maximum_profit))
            if status == "target_unreachable":
                response["diagnostics"] = {"code": "target_unreachable",
                                          "maximum_reachable_profit_exact": self._fraction_text(maximum_profit),
                                          "execution_allowed": False}
        if counts:
            if status != "ok" and not arrival_detail.get("code"):
                arrival_detail["code"] = ("arrival_profit_target_unreachable" if has_target and maximum_profit > 0
                                          else "arrival_no_profitable_route")
            response["arrival_requirements"] = {
                **arrival_detail,
                "status": "met" if status == "ok" else "unmet",
                "required": counts,
                "city_names": {city: self._city_name(city) for city in counts},
                "planned": {city: path[1:].count(city) for city in counts},
            }
            if status != "ok":
                response["diagnostics"] = {**arrival_detail, "execution_allowed": False}
        if recycling_cities is not None:
            if status == "ok":
                index, city = next((index, city) for index, city in enumerate(path[1:], 1)
                                   if city in recycling_cities)
                response["rubbish_recycling_plan"] = {
                    "city_id": city, "city_name": self._city_name(city), "city_index": index,
                }
            else:
                response["diagnostics"] = {
                    "code": status, "message": RUBBISH_RECYCLING_UNREACHABLE_MESSAGE,
                    "execution_allowed": False, "arrival_check": arrival_detail,
                }
        if mode == "fixed":
            final_cursor = fixed_route_offset + len(route)
            completed, partial = divmod(final_cursor, len(fixed_path) - 1)
            closed = fixed_path[0] == fixed_path[-1]
            stop_reason = "fixed_route_infeasible"
            if not closed and final_cursor == len(fixed_path) - 1:
                stop_reason = "open_route_completed"
            elif status == "ok":
                stop_reason = result.stats.get("stop_reason", "fatigue_budget")
                if segmented and stop_reason == "fatigue_budget":
                    # The full fixed search maximizes fatigue among legal finishes ending in trade.
                    next_position = partial if closed else final_cursor
                    next_pair = (fixed_path[next_position], fixed_path[next_position + 1])
                    remaining_route_fatigue = route_fatigue_limit - route_fatigue_used
                    last_formation_id = leg_formations[-1] if leg_formations else current_formation_id
                    last_formation = next(row for row in formations if row["id"] == last_formation_id)
                    transitions = last_formation.get("transitions", {})
                    if any(
                        not option.buys
                        and 0 < option.expected_fatigue_cost <= remaining_route_fatigue
                        and (unconstrained_books or books_used + option.books_used <= internal_books)
                        and (negotiation_cap is None
                             or negotiations_used + option.full_negotiation_used <= negotiation_cap)
                        for row in formations
                        if row["id"] == last_formation_id or transitions.get(row["id"], -1) >= 0
                        for option in options_by_capacity[row["cargo_capacity"]].get(next_pair, ())
                    ):
                        stop_reason = "no_further_trade_within_budget"
            response.update(fixed_route_city_ids=list(fixed_path), fixed_end_city_id=fixed_end_city_id,
                            fixed_route_closed=closed,
                            completed_circuits=completed if closed else 0,
                            partial_circuit_legs=partial if closed else 0,
                            partial_circuit_city_path_ids=list(fixed_path[:partial + 1]) if closed and partial else [],
                            termination_route_position=partial if closed else final_cursor,
                            termination_city_id=path[-1] if status == "ok" else None,
                            stop_reason=stop_reason,
                            reposition_to_route=reposition_to_route,
                            reposition_route=[dict(self._serialize_option(option), leg_type="reposition")
                                              for option in reposition] if status == "ok" else [],
                            reposition_city_path_ids=([actual_start] + [option.to_city_id for option in reposition])
                                                     if status == "ok" else [actual_start],
                            reposition_expected_fatigue=reposition_fatigue if status == "ok" else 0,
                            reposition_expected_fatigue_exact=str(reposition_fatigue if status == "ok" else 0),
                            route_expected_fatigue=float(route_fatigue_used),
                            route_expected_fatigue_exact=self._fraction_text(route_fatigue_used),
                            total_expected_fatigue=float(fatigue_used),
                            total_expected_fatigue_exact=self._fraction_text(fatigue_used))
            if status != "ok":
                response["diagnostics"] = {"code": "fixed_route_infeasible", "execution_allowed": False,
                                          "minimum_first_leg_fatigue": (self.fatigue_costs[fixed_path[cursor]][fixed_path[cursor + 1]]
                                                                       if cursor + 1 < len(fixed_path) else None),
                                          "reposition_required_fatigue": reposition_fatigue,
                                          "route_fatigue_budget": route_fatigue_limit}
            response["diagnostics"]["fixed_edge_rules"] = [
                {"from_city_id": a, "to_city_id": b,
                 "profitable_trade_required": any(option.buys for option in options.get((a, b), ())),
                 "navigation_allowed": any(not option.buys for option in options.get((a, b), ())),
                 "minimum_expected_fatigue_exact": min(
                     (option.expected_fatigue_cost for option in options.get((a, b), ())),
                     default=None)}
                for a, b in sorted(requested_pairs)
            ]
            for edge in response["diagnostics"]["fixed_edge_rules"]:
                cost = edge["minimum_expected_fatigue_exact"]
                edge["minimum_expected_fatigue_exact"] = None if cost is None else self._fraction_text(cost)
        if segmented:
            response.update(segment_projection(route, passenger, formations))
            request["fixed_route_offset"] = fixed_route_offset
            request["current_formation_id"] = current_formation_id
            response["solver_stats"].update(
                economics_prepare_ms=economics_prepare_ms,
                wall_ms=int((trade_perf_counter() - trade_started) * 1000),
            )
        return response

    def _compile_book_options(self, curves, *, mode, plan_mode, books_limit, internal_books,
                              unconstrained_books, single_leg, target, passenger_enabled, relaxed_books=False):
        options = {}
        curves_by_pair = {} if relaxed_books else None
        has_target = target is not None
        for curve in curves:
            check_solver_cancelled()
            limit = curve.legal_limit if books_limit is None else min(curve.legal_limit, internal_books)
            if limit == 0:
                book_counts = (0,)
            elif has_target and curve.policy == "profit" and (unconstrained_books or single_leg):
                # Beyond the first allocation that alone reaches the goal, only the
                # maximum is needed for maximum-reachable-income diagnostics.
                minimum = curve.minimum_books_for_profit(target, limit)
                upper = limit if minimum is None else minimum
                if single_leg and not passenger_enabled:
                    book_counts = sorted({0, upper, limit})
                else:
                    book_counts = range(upper + 1) if upper == limit else chain(range(upper + 1), (limit,))
            elif unconstrained_books or single_leg or relaxed_books:
                book_counts = (curve.best_book_count(limit),)
            else:
                book_counts = range(limit + 1)
            pair = (curve.baseline.from_city_id, curve.baseline.to_city_id)
            family = options.setdefault(pair, [])
            if curves_by_pair is not None:
                curves_by_pair.setdefault(pair, []).append(curve)
            for count in book_counts:
                if count % 256 == 0:
                    check_solver_cancelled()
                family.append(curve.option(count, budget=books_limit, target=has_target))
        for pair, family in options.items():
            if mode == "fixed":
                # Only an executable, profitable load requires a stop to trade.
                # Otherwise allow the ordinary movement cost, with no negotiation.
                trades = [option for option in family if option.buys and option.expected_profit > 0]
                options[pair] = trades or [option for option in family
                                           if not option.buys and not option.full_negotiation_used
                                           and not option.books_used]
            elif not has_target and len(family) > 1:
                # When surplus is irrelevant a lower-profit edge can still win a stable tie.
                if curves_by_pair is None:
                    options[pair] = self._prune_edge_options(family, all_plan=plan_mode)
                else:
                    options[pair] = self._prune_relaxed_book_options(
                        family, curves_by_pair[pair], books_limit=books_limit, all_plan=plan_mode,
                    )
        return options

    def _prune_relaxed_book_options(self, family, curves, *, books_limit, all_plan):
        """Keep exactly the per-curve best options that survive complete pruning."""
        keys = [self._edge_sort_key(option) for option in family]
        kept = []
        for index, key in enumerate(keys):
            check_solver_cancelled()
            fatigue, books, negotiations, negative_profit, _ = key
            for other_index, (curve, other_key) in enumerate(zip(curves, keys)):
                if (other_index == index or other_key[0] > fatigue or other_key[3] > negative_profit
                        or (all_plan == 0 and other_key[2] > negotiations)):
                    continue
                if other_key[1] > books:
                    # The highest profit and fewest tied books give this curve's
                    # strongest dominance candidate within the current count.
                    count = curve.best_book_count(books)
                    profit = curve.profit_at(count)
                    if profit < -negative_profit:
                        continue
                    if profit > -negative_profit or count < books:
                        break
                    other_key = self._edge_sort_key(curve.option(count, budget=books_limit))
                if (self._edge_option_key_dominates(other_key, key, all_plan=all_plan)
                        and (other_key != key or other_index < index)):
                    break
            else:
                kept.append((key, family[index]))

        # With unlimited negotiations each surviving (fatigue, books) prefix
        # is unique, so both complete pruning sorts agree on survivor order.
        # The graph retains the relative edge indices and signature ranks.
        kept.sort(key=lambda entry: entry[0])
        return [option for _, option in kept]

    def _plan_reposition(self, start: str, destination: str) -> List[TradeEdgeOption]:
        """Shortest positive-cost navigation, with deterministic full-path ties."""
        heap = [(0, 0, (start,), start)]
        best = {start: (0, 0, (start,))}
        while heap:
            fatigue, depth, path, city = heapq.heappop(heap)
            check_solver_cancelled()
            if best.get(city) != (fatigue, depth, path):
                continue
            if city == destination:
                return [TradeEdgeOption(a, b, 0, False, False, self.fatigue_costs[a][b],
                                        Fraction(0), Fraction(0), Fraction(0), (), (), ())
                        for a, b in zip(path, path[1:])]
            for next_city, cost in self.fatigue_costs.get(city, {}).items():
                if cost <= 0 or next_city not in self.fatigue_costs:
                    continue
                key = (fatigue + cost, depth + 1, path + (next_city,))
                if next_city not in best or key < best[next_city]:
                    best[next_city] = key
                    heapq.heappush(heap, (*key, next_city))
        raise ValueError("fixed route start is unreachable for reposition navigation")

    def _build_edge_curves(
        self, *, city_ids, cargo_capacity, book_policy, threshold, negotiation_policy, book_waste_limit=0,
        bargain_profile, raise_profile, prestige_by_city, unlocked_products, requested_pairs=None,
        allow_profitable_navigation=True, book_limit_per_stop=None, shared_candidates=None,
    ):
        from .resonance_pc_trade_settlement import prepare_load_candidates

        profiles = {"disabled": ((False, False),), "required": ((True, True),),
                    "auto": ((False, False), (False, True), (True, False), (True, True))}[negotiation_policy]
        zero = Fraction(0)
        curves = []
        for from_city in city_ids:
            check_solver_cancelled()
            travel_costs = self.fatigue_costs.get(from_city, {})
            for to_city in city_ids:
                if from_city == to_city or (requested_pairs is not None and (from_city, to_city) not in requested_pairs):
                    continue
                travel = travel_costs.get(to_city, 0)
                if travel <= 0:
                    continue
                navigation = TradeEdgeOption(from_city, to_city, 0, False, False, travel,
                                             zero, zero, zero, (), (), (),
                                             cargo_capacity=cargo_capacity)
                navigation_index = len(curves)
                has_trade_candidates = False
                curves.append(EdgeBookCurve.create(baseline=navigation, candidates=(),
                              capacity=cargo_capacity, policy=book_policy, threshold=threshold,
                              waste_limit=book_waste_limit))
                if cargo_capacity == 0:
                    continue
                for bargain, raising in profiles:
                    key = from_city, to_city, bargain, raising
                    cached = shared_candidates.get(key) if shared_candidates is not None else None
                    candidates = cached
                    if candidates is None:
                        candidates = self._prepare_edge_candidates(from_city=from_city, to_city=to_city,
                                 bargain_to_cap=bargain, raise_to_cap=raising,
                                 prestige_by_city=prestige_by_city, unlocked_products=unlocked_products,
                                 bargain_profile=bargain_profile, raise_profile=raise_profile)
                    candidates = prepare_load_candidates(candidates)
                    if shared_candidates is not None and candidates is not cached:
                        shared_candidates[key] = candidates
                    if not candidates:
                        continue
                    expected_bargain = bargain_profile.expected_fatigue if bargain else zero
                    expected_raise = raise_profile.expected_fatigue if raising else zero
                    if book_policy == "fill":
                        baseline = replace(navigation, bargain_to_cap=bargain, raise_to_cap=raising,
                                           expected_bargain_fatigue=expected_bargain,
                                           expected_raise_fatigue=expected_raise)
                    else:
                        baseline = self._build_edge_option_from_candidates(
                            from_city=from_city, to_city=to_city, books_used=0,
                            bargain_to_cap=bargain, raise_to_cap=raising, travel_fatigue=travel,
                            expected_bargain_fatigue=expected_bargain, expected_raise_fatigue=expected_raise,
                            cargo_capacity=cargo_capacity, candidates=candidates,
                        )
                        baseline = replace(baseline, cargo_capacity=cargo_capacity,
                                           loaded_quantity=sum(row[2] for row in baseline.buys))
                    curve = EdgeBookCurve.create(baseline=baseline, candidates=candidates,
                                  capacity=cargo_capacity, policy=book_policy, threshold=threshold,
                                  waste_limit=book_waste_limit, book_limit_per_stop=book_limit_per_stop)
                    if curve.candidates:
                        has_trade_candidates = True
                        curves.append(curve)
                if has_trade_candidates and allow_profitable_navigation:
                    curves[navigation_index] = replace(curves[navigation_index], limit_reason="navigation_only")
        return curves

    def _normalize_negotiation_profile(
        self,
        *,
        side: str,
        max_attempts: int,
        success_rates_bps: Optional[Sequence[Any]],
        step_bps: Optional[Any],
    ) -> _NegotiationProfile:
        rules = dict(self.rules.get("negotiation") or {})
        defaults = dict(rules.get("defaults") or {})
        rates_key = f"{side}_success_rates_bps"
        step_key = f"{side}_step_bps"
        raw_rates = defaults.get(rates_key) if success_rates_bps is None else success_rates_bps
        raw_step = defaults.get(step_key) if step_bps is None else step_bps
        rates = _normalize_success_rates(rates_key, raw_rates)
        step = _as_bounded_int(step_key, raw_step, minimum=1, maximum=2000)
        cap = _as_bounded_int(
            "negotiation.max_adjustment_bps",
            rules.get("max_adjustment_bps", 2000),
            minimum=1,
            maximum=10_000,
        )
        fatigue = _as_bounded_int(
            "negotiation.attempt_fatigue",
            rules.get("attempt_fatigue", 8),
            minimum=1,
        )
        return _bounded_negotiation(rates, step, cap, fatigue, max_attempts)

    def _prepare_edge_candidates(
        self,
        *,
        from_city: str,
        to_city: str,
        bargain_to_cap: bool,
        raise_to_cap: bool,
        bargain_profile: _NegotiationProfile,
        raise_profile: _NegotiationProfile,
        prestige_by_city: Mapping[str, int],
        unlocked_products: Optional[set[str]],
    ) -> Tuple[TradeCandidate, ...]:
        from_prestige = prestige_by_city[from_city]
        to_prestige = prestige_by_city[to_city]
        buy_tax_bps = self._tax_bps(from_city, from_prestige)
        sell_tax_bps = self._tax_bps(to_city, to_prestige)
        extra_buy_bps = self._prestige_rule(from_prestige)["extra_buy_bps"]
        city_rule = ((self.rules.get("tax") or {}).get("city_rules") or {}).get(from_city) or {}
        if "fixed_extra_buy_bps" in city_rule:
            extra_buy_bps = int(city_rule["fixed_extra_buy_bps"])
        buy_outcomes = bargain_profile.outcomes if bargain_to_cap else _NO_ADJUSTMENT_OUTCOMES
        sell_outcomes = raise_profile.outcomes if raise_to_cap else _NO_ADJUSTMENT_OUTCOMES
        buy_quote = _side_price_quotes(buy_outcomes, -1 if bargain_to_cap else 1)
        sell_quote = _side_price_quotes(sell_outcomes, 1)
        joint_probabilities = _joint_price_probabilities(buy_outcomes, sell_outcomes)

        candidates: List[TradeCandidate] = []
        city_lots = self.buy_lot.get(from_city) or {}
        for product_id in sorted(city_lots, key=self._sort_key):
            product_id = str(product_id)
            if unlocked_products is not None and product_id not in unlocked_products:
                continue
            base_lot = int(city_lots.get(product_id, 0))
            if base_lot <= 0:
                continue
            buy_price = self._market_price(product_id, "buy", from_city)
            sell_price = self._market_price(product_id, "sell", to_city)
            if buy_price is None or sell_price is None:
                continue
            prestige_lot = _round_tax(base_lot * (10_000 + extra_buy_bps))
            if prestige_lot <= 0:
                continue
            buys, mean_buy = buy_quote(buy_price.numerator, buy_price.denominator)
            sells, mean_sell = sell_quote(sell_price.numerator, sell_price.denominator)
            net_profit = ((mean_sell - mean_buy) * (10000 - sell_tax_bps) - mean_buy * buy_tax_bps) / 10000
            # One outcome applies to every item on the same side of the trade.
            outcomes = (
                tuple((probability, buy, sell)
                      for probability, (buy, sell) in zip(joint_probabilities, product(buys, sells)))
                if joint_probabilities else ()
            )
            product_name = self._product_name(product_id)
            candidates.append(
                TradeCandidate(
                    net_profit,
                    product_id,
                    product_name,
                    prestige_lot,
                    buys[0], sells[0], buy_tax_bps, sell_tax_bps, outcomes,
                )
            )

        candidates.sort(key=lambda row: (-row[0], self._sort_key(row[1])))
        return tuple(candidates)

    @staticmethod
    def _build_edge_option_from_candidates(
        *,
        from_city: str,
        to_city: str,
        books_used: int,
        bargain_to_cap: bool,
        raise_to_cap: bool,
        travel_fatigue: int,
        expected_bargain_fatigue: Fraction,
        expected_raise_fatigue: Fraction,
        cargo_capacity: int,
        candidates: Sequence[TradeCandidate],
    ) -> TradeEdgeOption:
        buys, settlement = optimal_load(candidates, int(cargo_capacity), int(books_used))

        return TradeEdgeOption(
            from_city_id=from_city,
            to_city_id=to_city,
            books_used=int(books_used),
            bargain_to_cap=bool(bargain_to_cap),
            raise_to_cap=bool(raise_to_cap),
            travel_fatigue=int(travel_fatigue),
            expected_bargain_fatigue=expected_bargain_fatigue,
            expected_raise_fatigue=expected_raise_fatigue,
            expected_profit=Fraction(settlement.net_profit),
            buy_product_ids=tuple(item[0] for item in buys),
            buy_product_names=tuple(item[1] for item in buys),
            buys=tuple(buys),
            settlement=settlement,
        )

    def _prune_edge_options(
        self, options: Sequence[TradeEdgeOption], *, all_plan: int
    ) -> List[TradeEdgeOption]:
        if len(options) <= 8:
            keyed_options = [(self._edge_sort_key(option), option) for option in options]
            keyed_options.sort(key=lambda entry: entry[0])
            dominates = self._edge_option_key_dominates
            kept: List[Tuple[Tuple[Any, ...], TradeEdgeOption]] = []
            for candidate_key, candidate in keyed_options:
                if any(
                    dominates(existing_key, candidate_key, all_plan=all_plan)
                    for existing_key, _ in kept
                ):
                    continue
                if all_plan != 0:
                    kept = [
                        (existing_key, existing)
                        for existing_key, existing in kept
                        if not dominates(candidate_key, existing_key, all_plan=all_plan)
                    ]
                kept.append((candidate_key, candidate))
            return [option for _, option in kept]

        constrain_negotiations = all_plan == 0
        keyed_options = []
        book_counts = set()
        negotiation_counts = set()
        for index, option in enumerate(options):
            if index % 256 == 0:
                check_solver_cancelled()
            key = self._edge_sort_key(option)
            keyed_options.append((key, option))
            book_counts.add(key[1])
            if constrain_negotiations:
                negotiation_counts.add(key[2])

        if constrain_negotiations:
            keyed_options.sort(key=lambda entry: entry[0])
        else:
            # Visit the highest profit first within each fatigue and book count.
            # At most one option survives per group, preserving output order.
            keyed_options.sort(key=lambda entry: (
                entry[0][0], entry[0][1], entry[0][3], entry[0][2], entry[0][4],
            ))
        check_solver_cancelled()

        negotiation_ranks = {
            count: rank for rank, count in enumerate(sorted(negotiation_counts), 1)
        }
        tier_count = len(negotiation_ranks) or 1
        # Each negotiation Fenwick node stores a Fenwick tree over book counts.
        # Actual edges have at most three negotiation counts and can share coordinates.
        if tier_count <= 3:
            books_by_tier = [[]] + [sorted(book_counts)] * tier_count
        else:
            # For wider inputs, allocate only coordinates that update each node.
            tier_books = [set() for _ in range(tier_count + 1)]
            for index, (key, _) in enumerate(keyed_options):
                if index % 256 == 0:
                    check_solver_cancelled()
                tier = negotiation_ranks[key[2]]
                while tier <= tier_count:
                    tier_books[tier].add(key[1])
                    tier += tier & -tier
            books_by_tier = [sorted(counts) for counts in tier_books]
            del tier_books

        # Store the minimum negative profit from each block for exact comparisons.
        profit_minima: List[List[Optional[Fraction | int]]] = [
            [None] * (len(counts) + 1) for counts in books_by_tier
        ]
        survivors: List[TradeEdgeOption] = []
        for index, (key, option) in enumerate(keyed_options):
            if index % 256 == 0:
                check_solver_cancelled()
            _, books_used, negotiations, negative_profit, _ = key
            rank = negotiation_ranks[negotiations] if constrain_negotiations else 1

            dominated = False
            tier = rank
            while tier and not dominated:
                minima = profit_minima[tier]
                node = bisect_right(books_by_tier[tier], books_used)
                while node:
                    best = minima[node]
                    if best is not None and best <= negative_profit:
                        dominated = True
                        break
                    node -= node & -node
                tier -= tier & -tier
            if dominated:
                continue

            survivors.append(option)
            tier = rank
            while tier <= tier_count:
                minima = profit_minima[tier]
                node = bisect_right(books_by_tier[tier], books_used)
                while node < len(minima):
                    best = minima[node]
                    if best is not None and best <= negative_profit:
                        # Every ancestor already includes this block's minimum.
                        break
                    minima[node] = negative_profit
                    node += node & -node
                tier += tier & -tier

        return survivors

    @staticmethod
    def _edge_option_dominates(
        candidate: TradeEdgeOption, existing: TradeEdgeOption, *, all_plan: int
    ) -> bool:
        if candidate.books_used > existing.books_used:
            return False
        sort_key = ResonancePcExactTradeSolver._edge_sort_key
        return ResonancePcExactTradeSolver._edge_option_key_dominates(
            sort_key(candidate), sort_key(existing), all_plan=all_plan
        )

    @staticmethod
    def _edge_option_key_dominates(
        candidate: Tuple[Any, ...], existing: Tuple[Any, ...], *, all_plan: int
    ) -> bool:
        candidate_fatigue, candidate_books, candidate_negotiation, candidate_negative_profit, candidate_signature = candidate
        existing_fatigue, existing_books, existing_negotiation, existing_negative_profit, existing_signature = existing
        if (
            candidate_books > existing_books
            or candidate_fatigue > existing_fatigue
            or (all_plan == 0 and candidate_negotiation > existing_negotiation)
            or candidate_negative_profit > existing_negative_profit
        ):
            return False
        return (
            candidate_books != existing_books
            or candidate_fatigue != existing_fatigue
            or candidate_negative_profit != existing_negative_profit
            or (all_plan == 0 and candidate_negotiation != existing_negotiation)
            or (candidate_negotiation, candidate_signature) <= (existing_negotiation, existing_signature)
        )

    def _normalize_city_prestige(self, payload: Optional[Mapping[str, Any]]) -> Dict[str, int]:
        raw = dict(payload or {})
        default_level = _as_integral("city_prestige.default", raw.get("default", 20))
        overrides = dict(raw.get("overrides") or {})
        levels = dict(self.rules.get("prestige_levels") or {})
        if str(default_level) not in levels:
            raise ValueError("city_prestige.default must be between 0 and 20")
        result: Dict[str, int] = {}
        for city_id in set(self.allowed_city_ids) | set(self.fatigue_costs):
            city_rule = ((self.rules.get("tax") or {}).get("city_rules") or {}).get(str(city_id)) or {}
            prestige_city = str(city_rule.get("prestige_city_id") or city_id)
            value = _as_integral(
                f"city prestige for '{city_id}'",
                overrides.get(prestige_city, default_level),
            )
            if str(value) not in levels:
                raise ValueError(f"city prestige for '{city_id}' must be between 0 and 20")
            result[str(city_id)] = value
        unknown = sorted(set(str(key) for key in overrides) - set(result), key=self._sort_key)
        if unknown:
            raise ValueError(f"city_prestige.overrides contains unknown city ids: {unknown}")
        return result

    def _normalize_product_unlocks(self, payload: Optional[Mapping[str, Any]]) -> Optional[set[str]]:
        raw = dict(payload or {})
        mode = str(raw.get("mode") or "all").strip().lower()
        product_ids = {
            str(item).strip()
            for item in (raw.get("product_ids") or [])
            if str(item).strip()
        }
        if mode == "all":
            return None
        if mode == "only":
            unknown = sorted(product_ids - set(self.products), key=self._sort_key)
            if unknown:
                raise ValueError(f"product_unlocks contains unknown product ids: {unknown}")
            if self.unlockable_product_ids is None:
                return product_ids
            always_available = set(self.products) - self.unlockable_product_ids
            return always_available | (product_ids & self.unlockable_product_ids)
        raise ValueError("product_unlocks.mode must be 'all' or 'only'")

    def _prestige_rule(self, level: int) -> Dict[str, int]:
        payload = (self.rules.get("prestige_levels") or {}).get(str(level))
        if not isinstance(payload, dict):
            raise ValueError(f"prestige rule for level {level} is missing")
        return {
            "general_tax_bps": int(payload.get("general_tax_bps", 0)),
            "extra_buy_bps": int(payload.get("extra_buy_bps", 0)),
        }

    def _tax_bps(self, city_id: str, prestige_level: int) -> int:
        if city_id in self.city_tax_rates_bps:
            return self.city_tax_rates_bps[city_id]
        prestige_rule = self._prestige_rule(prestige_level)
        tax_bps = int(prestige_rule["general_tax_bps"])
        tax_rules = dict(self.rules.get("tax") or {})
        city_rules = tax_rules.get("city_rules")
        if isinstance(city_rules, Mapping):
            city_rule = city_rules.get(str(city_id))
            if not isinstance(city_rule, Mapping):
                raise ValueError(f"native tax rule for city '{city_id}' is missing")
            if city_rule.get("supported_currency") is False:
                raise ValueError(f"unsupported_trade_currency: {city_id}")
            if "fixed_tax_bps" in city_rule:
                return int(city_rule["fixed_tax_bps"])
            return max(0, min(10000, tax_bps + int(city_rule.get("delta_bps", 0))))
        special_city_ids = {str(item) for item in list(tax_rules.get("special_city_ids") or [])}
        if str(city_id) in special_city_ids:
            tax_bps += int(tax_rules.get("special_city_delta_bps", 0))
        return max(tax_bps, 0)

    def _market_price(self, product_id: str, side: str, city_id: str) -> Optional[Fraction]:
        product = self.products.get(str(product_id))
        if not isinstance(product, dict):
            return None
        market = product.get("market") or {}
        quote = (market.get(str(side)) or {}).get(str(city_id))
        if not isinstance(quote, dict):
            return None
        value = quote.get("price")
        if value is None:
            return None
        if type(value) in (int, float, str):
            return _cached_market_price(value)
        return _positive_market_price(value)

    def _product_name(self, product_id: str) -> str:
        product = self.products.get(str(product_id))
        if isinstance(product, dict) and str(product.get("name") or "").strip():
            return str(product.get("name")).strip()
        return f"unknown_{product_id}"

    def _city_name(self, city_id: str) -> str:
        return str(self.city_names.get(str(city_id)) or city_id)

    def _build_assumptions(
        self,
        *,
        all_plan: int,
        trade_level: int,
        bargain_profile: _NegotiationProfile,
        raise_profile: _NegotiationProfile,
    ) -> Dict[str, Any]:
        negotiation_rules = dict(self.rules.get("negotiation") or {})
        return {
            "rule_schema_version": self.rules.get("schema_version"),
            "rule_model_version": self.rules.get("model_version"),
            "rounding_mode": (self.rules.get("rounding") or {}).get("mode"),
            "market_snapshot_frozen": True,
            "crew_effects_included": False,
            "active_events_included": False,
            "cash_constraint_included": False,
            "unit_cargo_size": True,
            "repeat_city_purchase_available": True,
            "negotiation_model": "bounded_attempts_expected_settlement",
            "negotiation_cap_bps": int(negotiation_rules.get("max_adjustment_bps", 2000)),
            "negotiation_attempt_fatigue": int(negotiation_rules.get("attempt_fatigue", 8)),
            "negotiation_attempt_limit_included": True,
            "negotiation_profit_assumes_cap_reached": False,
            "expected_fatigue_is_hard_budget_cost": True,
            "trade_level": trade_level,
            "trade_level_affects_negotiation": False,
            "all_plan": all_plan,
            "bargain_profile": self._serialize_profile(bargain_profile),
            "raise_profile": self._serialize_profile(raise_profile),
            "pricing_model": PRICING_MODEL,
            "rounding_mode": "game_num_round_half_away_with_strict_1e-4_tolerance",
            "buy_tax_base": "whole_purchase_goods_amount",
            "sell_tax_base": "positive_whole_sale_spread_excluding_purchase_tax",
            "inventory_cost_basis": "single_batch_negotiated_buy_price_excluding_tax",
            "unit_profit_is_unrounded_estimate": True,
            "planned_quantities_assumed_filled": True,
            "execution_quantities_verified": False,
            "city_tax_rates_bps": dict(self.city_tax_rates_bps),
        }



    def _serialize_option(self, option: TradeEdgeOption) -> Dict[str, Any]:
        expected_negotiation_fatigue = option.expected_negotiation_fatigue
        expected_fatigue_cost = option.expected_fatigue_cost
        return {
            "pricing_model": PRICING_MODEL,
            "settlement": option.settlement.to_dict(),
            "leg_type": "trade" if option.buys else "navigation",
            "selection_reason": ("profitable_goods_require_purchase" if option.buys
                                 else "no_profitable_products_transition"
                                 if option.book_stop_reason == "no_suitable_products"
                                 else "navigation_only"),
            "purchase_reason": ("base_stock_without_books" if option.buys and not option.books_used
                                else "planned_book_allocation" if option.buys else "no_goods_planned"),
            "cargo_capacity": option.cargo_capacity,
            "loaded_quantity": option.loaded_quantity,
            "is_full_load": option.cargo_capacity > 0 and option.loaded_quantity == option.cargo_capacity,
            "load_ratio": option.loaded_quantity / option.cargo_capacity if option.cargo_capacity else 0,
            "book_stop_reason": option.book_stop_reason,
            "book_waste_quantity": option.book_waste_quantity,
            "legal_book_limit": option.legal_book_limit,
            "next_book_marginal_profit_exact": self._fraction_text(option.next_book_marginal_profit),
            "from_city": self._city_name(option.from_city_id),
            "to_city": self._city_name(option.to_city_id),
            "from_city_id": option.from_city_id,
            "to_city_id": option.to_city_id,
            "buy_products": list(option.buy_product_names),
            "buy_product_ids": list(option.buy_product_ids),
            "buys": [
                {
                    "product_id": product_id,
                    "product_name": product_name,
                    "quantity": int(quantity),
                    "expected_unit_profit": float(unit_profit),
                    "expected_unit_profit_exact": self._fraction_text(unit_profit),
                    "unit_profit_basis": "linear_estimate_before_whole_order_tax_rounding",
                }
                for product_id, product_name, quantity, unit_profit in option.buys
            ],
            "books_used": int(option.books_used),
            "bargain_to_cap": bool(option.bargain_to_cap),
            "raise_to_cap": bool(option.raise_to_cap),
            "full_negotiation_used": int(option.full_negotiation_used),
            "travel_fatigue": int(option.travel_fatigue),
            "expected_bargain_fatigue": float(option.expected_bargain_fatigue),
            "expected_bargain_fatigue_exact": self._fraction_text(
                option.expected_bargain_fatigue
            ),
            "expected_raise_fatigue": float(option.expected_raise_fatigue),
            "expected_raise_fatigue_exact": self._fraction_text(option.expected_raise_fatigue),
            "expected_negotiation_fatigue": float(expected_negotiation_fatigue),
            "expected_negotiation_fatigue_exact": self._fraction_text(
                expected_negotiation_fatigue
            ),
            "expected_fatigue_cost": float(expected_fatigue_cost),
            "expected_fatigue_cost_exact": self._fraction_text(expected_fatigue_cost),
            "expected_profit": float(option.expected_profit),
            "expected_profit_exact": self._fraction_text(option.expected_profit),
            "book_incremental_profit": self._fraction_number(
                option.book_incremental_profit
            ),
            "book_incremental_profit_exact": self._fraction_text(
                option.book_incremental_profit
            ),
        }

    @classmethod
    def _serialize_profile(cls, profile: _NegotiationProfile) -> Dict[str, Any]:
        return {
            "success_rates_bps": list(profile.success_rates_bps),
            "step_bps": profile.step_bps,
            "required_successes": profile.required_successes,
            "max_attempts": profile.max_attempts,
            "outcomes": [{"adjustment_bps": bps, "probability_exact": cls._fraction_text(probability)}
                         for bps, probability in profile.outcomes],
            "expected_fatigue": float(profile.expected_fatigue),
            "expected_fatigue_exact": cls._fraction_text(profile.expected_fatigue),
        }

    @staticmethod
    def _fraction_text(value: Fraction) -> str:
        return str(value.numerator) if value.denominator == 1 else f"{value.numerator}/{value.denominator}"

    @staticmethod
    def _fraction_number(value: Fraction) -> Any:
        normalized = Fraction(value)
        if normalized.denominator == 1:
            return int(normalized)
        return float(normalized)

    @staticmethod
    def _sort_key(value: Any) -> Tuple[int, Any]:
        text = str(value)
        try:
            return (0, int(text))
        except (TypeError, ValueError):
            return (1, text)

    @classmethod
    def _edge_sort_key(cls, option: TradeEdgeOption) -> Tuple[Any, ...]:
        return (
            option.expected_fatigue_cost,
            option.books_used,
            option.full_negotiation_used,
            -option.expected_profit,
            option.stable_signature,
        )

__all__ = [
    "ResonancePcExactTradeSolver",
    "TradeEdgeOption",
    "expected_fatigue_to_cap",
    "js_round",
    "trade_solver_progress",
]
