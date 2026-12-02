"""Translate freight lots and passenger quotes into one rolling route search."""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from fractions import Fraction
from functools import lru_cache
from time import perf_counter

from ..actions._freight_passenger_planner import build_passenger_plan, create_passenger_market
from .resonance_pc_trade_segment_native import NativeEdge, NativeOffer, solve_segment_graph
from .resonance_pc_trade_segment_options import has_unconfirmed_swaps
from .resonance_pc_trade_solver_common import ExactSearchResult, check_solver_cancelled


class _TransitionRow(Sequence):
    """Translate an indexed native lookup without allocating a square matrix."""

    def __init__(self, source, formation_ids):
        self.source = source["id"]
        self.costs = source.get("transitions", {})
        self.ids = formation_ids

    def __len__(self):
        return len(self.ids)

    def __getitem__(self, index):
        destination = self.ids[index]
        if destination == self.source:
            return 0
        return self.costs.get(destination, -1)


def _compile_edges(formations, options_by_formation, city_indices, fatigue_budget,
                   book_budget, negotiation_budget, negotiation_fatigue_limit):
    # Several formations can share all freight lots while differing in seats
    # or future swap costs. Price and rank each capacity's lots only once.
    templates = {}
    signatures = set()
    for formation in formations:
        families = options_by_formation[formation["id"]]
        if id(families) in templates:
            continue
        rows = []
        for family in families.values():
            check_solver_cancelled()
            for option in family:
                cost = option.expected_fatigue_cost
                if negotiation_fatigue_limit is not None:
                    # Reserve the driving budget even if every negotiation uses all attempts.
                    cost = Fraction(option.travel_fatigue + option.full_negotiation_used * negotiation_fatigue_limit)
                if not 0 < cost <= fatigue_budget:
                    continue
                if book_budget is not None and option.books_used > book_budget:
                    continue
                if negotiation_budget is not None and option.full_negotiation_used > negotiation_budget:
                    continue
                signature = option.stable_signature
                signatures.add(signature)
                rows.append((option, city_indices[option.from_city_id], city_indices[option.to_city_id],
                             cost, signature))
        templates[id(families)] = rows
    ranks = {signature: index for index, signature in enumerate(sorted(signatures))}
    options, edges = [], []
    for index, formation in enumerate(formations):
        check_solver_cancelled()
        rows = templates[id(options_by_formation[formation["id"]])]
        for option, source, destination, cost, signature in rows:
            options.append(option)
            edges.append(NativeEdge(index, source, destination, cost, option.expected_profit,
                                    option.books_used, option.full_negotiation_used, ranks[signature], bool(option.buys)))
    return options, edges


def _passenger_markets(formations, passenger_options, city_prestige, cities, inventory,
                       target, max_flyers, min_trip_revenue):
    """Each seat count shares a market; zero seats cannot recruit."""
    if passenger_options is None:
        return [], None

    by_capacity = {}

    def market_for(capacity):
        if capacity not in by_capacity:
            options = dict(passenger_options, seat_capacity=capacity)
            by_capacity[capacity] = create_passenger_market(
                options, city_prestige, cities, inventory, target,
                max_flyers=max_flyers, min_trip_revenue=min_trip_revenue, reuse_pricing=True,
            )
        return by_capacity[capacity]

    markets = [market_for(formation["seat_capacity"]) if formation["seat_capacity"] else None
               for formation in formations]
    # Keep the common model assumptions and allowance diagnostics even on a
    # route which never boards. A metadata-only market supplies no graph offers.
    metadata_market = next((market for market in markets if market is not None), None)
    if metadata_market is None:
        metadata_market = market_for(passenger_options["seat_capacity"])
    summary = build_passenger_plan(
        [], metadata_market.options, inventory=inventory,
        target_remaining=metadata_market.target, market=metadata_market,
    )
    return markets, summary


@lru_cache(maxsize=4096)
def _offer_revenue(micros):
    return Fraction(micros, 1_000_000)


def _compile_offers(markets, city_indices, max_legs):
    """Enumerate reachable net debits, independent of the numeric inventory size.

    One recruitment occupies at least one movement. Breadth-first order visits
    each spend at its minimum number of boardings, so no feasible quote is lost.
    """
    offers = []
    if not markets or not max_legs:
        return offers
    active = [(form, market) for form, market in enumerate(markets) if market is not None]
    pending = deque([(0, 0)])
    seen = {0}
    while pending:
        spent, boardings = pending.popleft()
        check_solver_cancelled()
        rows_by_market = {}
        next_boardings = boardings + 1
        for form, market in active:
            check_solver_cancelled()
            rows = rows_by_market.get(market)
            if rows is None:
                remaining = market.inventory - spent
                rows = []
                for source in market.pairs:
                    check_solver_cancelled()
                    source_index = city_indices[source]
                    for destination, used, micros in market.offers(source, remaining):
                        if used <= 0 or micros <= 0:
                            continue
                        rows.append((source_index, city_indices[destination], used, _offer_revenue(micros)))
                        next_spent = spent + used
                        if (next_boardings < max_legs and next_spent not in seen
                                and next_spent < market.target and next_spent < market.inventory):
                            seen.add(next_spent)
                            pending.append((next_spent, next_boardings))
                rows_by_market[market] = rows
            # Keep the native offer index for every physical formation in input order.
            offers.extend(NativeOffer(form, source, destination, spent, used, revenue)
                          for source, destination, used, revenue in rows)
    return offers


def _empty_trip_reason(route, formation_ids, route_markets):
    """Explain an empty plan using the seats actually present on each leg."""
    reachable_destinations = set()
    rejections = set()
    next_formation = None
    for leg, formation, market in reversed(list(zip(route, formation_ids, route_markets))):
        if formation != next_formation:
            reachable_destinations.clear()
            next_formation = formation
        reachable_destinations.add(leg.to_city_id)
        if market is None:
            continue
        pairs = market.pairs.get(leg.from_city_id, {})
        for destination in pairs.keys() & reachable_destinations:
            quote, _ = market.quote(pairs[destination], market.inventory)
            reason = market.rejection_reason(quote, 0)
            if reason is None:
                return "route_exhausted"
            rejections.add(reason)
    if "passenger_revenue_below_minimum" in rejections:
        return "passenger_revenue_below_minimum"
    if "passenger_max_flyers_exceeded" in rejections:
        return "passenger_max_flyers_exceeded"
    return "no_eligible_trips"


def _restore_trips(steps, offers, route_markets, summary, cities, city_name, route, formation_ids):
    """Attach the solver's actual boardings to the first matching arrival."""
    if summary is None:
        return Fraction(0)
    fare_micros = 0
    spent = 0
    onboard = None
    for index, ((_, offer_index), leg) in enumerate(zip(steps, route)):
        if offer_index >= 0:
            offer = offers[offer_index]
            market = route_markets[index]
            source, destination = cities[offer.source], cities[offer.destination]
            if market is None or onboard is not None or source != leg.from_city_id or offer.spent != spent:
                raise RuntimeError("Passenger solver returned an inconsistent boarding")
            quote, micros = market.quote(market.pairs[source][destination], market.inventory - spent)
            onboard = dict(quote, from_city=city_name(source), to_city=city_name(destination),
                           from_index=index, formation_id=formation_ids[index],
                           seat_capacity=market.options["seat_capacity"])
            if market.max_flyers is not None:
                batch = market.model["flyer_batch"]
                onboard["maximum_flyers"] = (market.inventory - spent) // batch * batch
            spent += offer.used
            fare_micros += micros
        if onboard is not None:
            if formation_ids[index] != onboard["formation_id"]:
                raise RuntimeError("Passenger solver changed formation while carrying a batch")
            if leg.to_city_id == onboard["to_city_id"]:
                onboard["to_index"] = index + 1
                summary["trips"].append(onboard)
                onboard = None
    if onboard is not None:
        raise RuntimeError("Passenger solver ended before settling the last batch")
    summary.update(expected_flyers_used=spent, expected_revenue_micros=fare_micros,
                   expected_revenue=fare_micros / 1_000_000)
    if summary["trips"]:
        last_pickup = summary["trips"][-1]["from_index"]
        batch_size = route_markets[last_pickup].model["flyer_batch"]
        if spent >= summary["target"]:
            reason = "max_flyers_reached" if "max_flyers" in summary else "target_completed"
        elif summary["inventory"] - spent < batch_size:
            reason = "inventory_exhausted"
        else:
            reason = "route_exhausted"
        summary["stop_reason"] = reason
    elif summary["stop_reason"] == "no_eligible_trips":
        summary["stop_reason"] = _empty_trip_reason(route, formation_ids, route_markets)
    return Fraction(fare_micros, 1_000_000)


def solve_formation_graph(*, formations, current_formation_id, options_by_formation, cities, start,
                          fatigue_budget, book_budget, negotiation_budget, ends, counts,
                          recycling_cities, fixed_path, fixed_route_offset, target, prefer_target_profit,
                          passenger_options, passenger_inventory, passenger_target, passenger_max_flyers,
                          passenger_min_trip_revenue, city_prestige, city_name, first_segment_only=None,
                          negotiation_fatigue_limit=None):
    """Solve across all supplied formations and restore selected exact lot objects."""
    started = perf_counter()
    # Native city indices compare in the same order as the public route tie
    # breaker, which compares tuples of city-ID strings.
    cities = sorted(cities)
    indices = {city: index for index, city in enumerate(cities)}
    ids = [formation["id"] for formation in formations]
    options, edges = _compile_edges(
        formations, options_by_formation, indices, fatigue_budget, book_budget, negotiation_budget,
        negotiation_fatigue_limit,
    )
    markets, summary = _passenger_markets(
        formations, passenger_options, city_prestige, cities, passenger_inventory,
        passenger_target, passenger_max_flyers, passenger_min_trip_revenue,
    )
    if not options:
        stats = {
            "expanded_labels": 0,
            "peak_pending_labels": 0,
            "formation_count": len(ids),
            "freight_edges": 0,
            "passenger_offers": 0,
            "graph_prepare_ms": int((perf_counter() - started) * 1000),
            "suffix_optimal": False,
            "search_ms": 0,
        }
        return None, Fraction(0), Fraction(0), [], summary, None, stats
    max_legs = fatigue_budget // min(edge.fatigue for edge in edges)
    if fixed_path and fixed_path[0] != fixed_path[-1]:
        max_legs = min(max_legs, len(fixed_path) - fixed_route_offset - 1)
    offers = _compile_offers(markets, indices, max_legs)
    if first_segment_only is None:
        # A full route exposes the later swaps that can determine the first segment.
        first_segment_only = (target is None and fixed_path is None
                              and not has_unconfirmed_swaps(formations))
    prep_ms = int((perf_counter() - started) * 1000)
    check_solver_cancelled()
    solution = solve_segment_graph(
        city_count=len(cities), formation_count=len(ids), start_city=indices[start],
        start_formation=ids.index(current_formation_id), fatigue_budget=fatigue_budget,
        edges=edges, offers=offers, transitions=[_TransitionRow(form, ids) for form in formations],
        required_ends=None if ends is None else [indices[city] for city in ends],
        required_arrivals={indices[city]: count for city, count in counts.items()},
        recycling_cities=None if recycling_cities is None else [indices[city] for city in recycling_cities],
        book_budget=book_budget, negotiation_budget=negotiation_budget,
        target_profit=target, prefer_target_profit=prefer_target_profit,
        fixed_route=None if fixed_path is None else [indices[city] for city in fixed_path],
        fixed_offset=fixed_route_offset,
        first_segment_only=first_segment_only,
    )
    stats = {
        "expanded_labels": solution.expanded,
        "peak_pending_labels": solution.peak_pending_labels,
        "formation_count": len(ids),
        "freight_edges": len(edges),
        "passenger_offers": len(offers),
        "graph_prepare_ms": prep_ms,
        "suffix_optimal": solution.suffix_optimal,
    }
    if not solution.steps:
        stats["search_ms"] = int((perf_counter() - started) * 1000) - prep_ms
        return None, Fraction(0), solution.maximum_profit, [], summary, solution.backend, stats
    route = tuple(options[edge] for edge, _ in solution.steps)
    picked_formations = [edges[edge].formation for edge, _ in solution.steps]
    picked_ids = [ids[form] for form in picked_formations]
    route_markets = [markets[form] for form in picked_formations] if markets else []
    fare = _restore_trips(solution.steps, offers, route_markets, summary, cities, city_name, route, picked_ids)
    freight_profit = sum((option.expected_profit for option in route), Fraction(0))
    result = ExactSearchResult(
        expected_profit=freight_profit,
        expected_fatigue_used=sum((option.expected_fatigue_cost for option in route), Fraction(0)),
        books_used=sum(option.books_used for option in route),
        full_negotiation_used=sum(option.full_negotiation_used for option in route),
        city_path=(start, *(option.to_city_id for option in route)), route=route, backend=solution.backend,
        stats=dict(stats, search_ms=int((perf_counter() - started) * 1000) - prep_ms),
    )
    return result, freight_profit + fare, solution.maximum_profit, picked_ids, summary, result.backend, result.stats
