"""Exact free-route search with at most one passenger batch on board.

A fare is credited on boarding and its destination becomes mandatory. Only
empty-cabin labels can finish. On the first visit to the destination the cabin
is freed, including when the route revisits cities. Passenger income has the
same six-decimal resolution as the passenger model.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
import heapq
from math import ceil, lcm

from .resonance_pc_trade_solver_common import ExactSearchResult, SolverProgress, check_solver_cancelled

MICROS = 1_000_000


@dataclass(slots=True)
class _Label:
    score: int
    books: int
    negotiations: int
    route: tuple[int, ...]


def _freight_bound(rows, budget):
    """Upper bound ignoring book, negotiation, arrival and terminal requirements.

    Round movement costs down only in this auxiliary table. Real transitions
    always use their exact fatigue ticks.
    """
    minimum = min(cost for row in rows for _, cost, _ in row)
    unit = max(1, (budget + 4095) // 4096)
    if unit > minimum:
        rate = max(Fraction(score, cost) for row in rows for _, cost, score in row)
        return lambda city, left: ceil(left * rate)
    size = budget // unit + 1
    table = [[0] * size for _ in rows]
    for index in range(size):
        if index % 128 == 0:
            check_solver_cancelled()
        for city, row in enumerate(rows):
            table[city][index] = max((score + table[dest][index - cost // unit]
                                      for dest, cost, score in row if cost // unit <= index),
                                     default=0)
    return lambda city, left: table[city][left // unit]


def solve_joint(prepared, market, seed, seed_revenue, *, target=None):
    """Return the selected freight edges, selected combined income and maximum income."""
    cities, edges = prepared.city_ids, prepared.edges
    ids = {city: index for index, city in enumerate(cities)}
    budget = prepared.scale.budget_ticks
    denom = lcm(MICROS, *(edge.option.expected_profit.denominator for edge in edges))
    micro_unit = denom // MICROS
    by_city = [[] for _ in cities]
    relaxed = [{} for _ in cities]
    for index, edge in enumerate(edges):
        score = int(edge.option.expected_profit * denom)
        by_city[edge.from_index].append((index, edge, score))
        pair = edge.to_index, edge.fatigue_ticks
        row = relaxed[edge.from_index]
        row[pair] = max(row.get(pair, 0), score)
    rows = [[(dest, cost, score) for (dest, cost), score in row.items()] for row in relaxed]
    freight_bound = _freight_bound(rows, budget)
    minimum = min(edge.fatigue_ticks for edge in edges)
    empty = -1

    @lru_cache(None)
    def offers(city, spent):
        if spent >= market.target:
            return ()
        return tuple((ids[dest], used, revenue * micro_unit)
                     for dest, used, revenue in market.offers(cities[city], market.inventory - spent)
                     if used > 0 and revenue > 0)

    # Upper bound on fares: allow instantaneous repositioning and ignore
    # occupied seats on intervening legs. Each real batch uses at least 10 flyers.
    batch_size = market.model["flyer_batch"]
    maximum_fare = max((fare for city in range(len(cities)) for _, _, fare in offers(city, 0)), default=0)
    @lru_cache(None)
    def passenger_bound(spent):
        if spent >= market.target or market.inventory - spent < batch_size:
            return 0
        batches = min((market.target - spent + batch_size - 1) // batch_size, (market.inventory - spent) // batch_size)
        if batches > 64:
            return batches * maximum_fare
        best_per_use = {}
        for city in range(len(cities)):
            for _, used, fare in offers(city, spent):
                best_per_use[used] = max(best_per_use.get(used, 0), fare)
        return max((fare + passenger_bound(spent + used) for used, fare in best_per_use.items()), default=0)

    ends = prepared.required_end_indices
    arrivals = prepared.arrivals
    goal = None if target is None else ceil(target * denom)
    edge_indices = {id(edge.option): index for index, edge in enumerate(edges)}
    origin = _Label(0, 0, 0, ())
    best = None
    best_ticks = budget
    if seed is not None:
        seed_ticks = sum(edges[edge_indices[id(option)]].fatigue_ticks for option in seed.route)
        best = _Label(int((seed.expected_profit + seed_revenue) * denom), seed.books_used,
                            seed.full_negotiation_used, tuple(edge_indices[id(option)] for option in seed.route))
        best_ticks = seed_ticks
    earliest = None
    earliest_ticks = budget
    if goal is not None and best is not None and best.score >= goal:
        earliest, earliest_ticks = best, best_ticks

    def tie(label):
        return (label.books, label.negotiations, len(label.route),
                tuple(cities[edges[i].to_index] for i in label.route),
                tuple(edges[i].option.stable_signature for i in label.route))

    initial_counts = arrivals.initial if arrivals else ()
    start_key = (prepared.start_index, empty, 0, 0, 0, initial_counts)
    layers = {0: {start_key: origin}}
    queue = [0]
    settled = {}
    expanded = 0
    progress = SolverProgress(backend="joint_passenger_sparse", total=budget)
    while queue:
        ticks = heapq.heappop(queue)
        layer = layers.pop(ticks)
        check_solver_cancelled()
        progress.emit(ticks, expanded_labels=expanded)
        for key, label in layer.items():
            city, loaded, spent, _, _, counts = key
            if settled.get(key, -1) >= label.score:
                continue
            settled[key] = label.score
            if loaded == empty and label.score > 0 and (ends is None or city in ends) and (
                    not arrivals or counts == arrivals.complete):
                if (best is None or label.score > best.score or
                    (label.score == best.score and (ticks, tie(label)) < (best_ticks, tie(best)))):
                    best, best_ticks = label, ticks
                if goal is not None and label.score >= goal and (
                        earliest is None or ticks < earliest_ticks or
                        (ticks == earliest_ticks and (-label.score, tie(label)) < (-earliest.score, tie(earliest)))):
                    earliest, earliest_ticks = label, ticks
            left = budget - ticks
            if left < minimum:
                continue
            expanded += 1
            if expanded % 256 == 0:
                check_solver_cancelled()
            extra = min(passenger_bound(spent), (left // minimum) * maximum_fare)
            ceiling = label.score + freight_bound(city, left) + extra
            can_improve_goal = (goal is not None and ticks < earliest_ticks and ceiling >= goal)
            if best is not None and ceiling < best.score and not can_improve_goal:
                continue
            boarding = offers(city, spent) if loaded == empty else ()
            for dest, used, fare in ((loaded, 0, 0), *boarding):
                next_spent = min(spent + used, market.target)
                # Once the target is met, the exact overshoot no longer affects any suffix.
                for edge_index, edge, freight in by_city[city]:
                    new_ticks = ticks + edge.fatigue_ticks
                    if new_ticks > budget:
                        continue
                    books = label.books + edge.books_used
                    negotiations = label.negotiations + edge.full_negotiation_used
                    if ((not prepared.unbounded_books and books > prepared.book_budget) or
                            (prepared.all_plan == 0 and negotiations > prepared.negotiation_budget)):
                        continue
                    next_city = edge.to_index
                    next_loaded = empty if dest == next_city else dest
                    remaining = budget - new_ticks
                    if next_loaded != empty and remaining < minimum:
                        continue
                    next_counts = arrivals.arrive(counts, cities[next_city]) if arrivals else ()
                    if arrivals and not prepared.arrivals_fit(cities[next_city], next_counts, remaining):
                        continue
                    score = label.score + fare + freight
                    future = min(passenger_bound(next_spent), (remaining // minimum) * maximum_fare)
                    upper = score + freight_bound(next_city, remaining) + future
                    if best is not None and upper < best.score and not (
                            goal is not None and new_ticks <= earliest_ticks and upper >= goal):
                        continue
                    state = (next_city, next_loaded, next_spent, 0 if prepared.unbounded_books else books,
                             0 if prepared.all_plan else negotiations, next_counts)
                    if settled.get(state, -1) >= score:
                        continue
                    if new_ticks not in layers:
                        heapq.heappush(queue, new_ticks)
                        layers[new_ticks] = {}
                    old = layers[new_ticks].get(state)
                    if old is not None and old.score > score:
                        continue
                    candidate = _Label(score, books, negotiations, label.route + (edge_index,))
                    if old is None or score > old.score or tie(candidate) < tie(old):
                        layers[new_ticks][state] = candidate
    check_solver_cancelled()
    progress.emit(budget, force=True, expanded_labels=expanded)
    maximum = Fraction(best.score, denom) if best is not None else Fraction(0)
    chosen, ticks = (best, best_ticks) if goal is None else (earliest, earliest_ticks)
    if chosen is None:
        return None, Fraction(0), maximum
    route = tuple(edges[index].option for index in chosen.route)
    result = ExactSearchResult(sum((opt.expected_profit for opt in route), Fraction(0)),
                               prepared.scale.to_fraction(ticks), chosen.books, chosen.negotiations,
                               (cities[prepared.start_index], *(opt.to_city_id for opt in route)), route,
                               "joint_passenger_sparse", {"expanded_labels": expanded})
    return result, Fraction(chosen.score, denom), maximum
