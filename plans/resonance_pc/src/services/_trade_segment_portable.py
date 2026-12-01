"""Exact sparse segment search for source checkouts without the native solver."""

from __future__ import annotations

import heapq
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from math import gcd, lcm

from .resonance_pc_trade_passenger_solver import _freight_bound
from .resonance_pc_trade_solver_common import SolverProgress, check_solver_cancelled


@dataclass(slots=True)
class _Label:
    score: int
    books: int
    negotiations: int
    swaps: int
    steps: tuple[tuple[int, int], ...]


def solve_portable(*, city_count, formation_count, start_city, start_formation,
                   fatigue_budget, edges, offers, transitions, required_ends,
                   required_arrivals, book_budget, negotiation_budget, target_profit,
                   prefer_target_profit, fixed_route, fixed_offset, recycling_cities,
                   initial_transitions=None):
    check_solver_cancelled()
    if not edges or fatigue_budget <= 0:
        return (), Fraction(0), 0, 0

    # Exact lattices also avoid Fraction arithmetic inside the search loop.
    energy_unit = lcm(*(edge.fatigue.denominator for edge in edges))
    costs = [int(edge.fatigue * energy_unit) for edge in edges]
    if min(costs) <= 0:
        raise ValueError("segment travel requires positive fatigue")
    divisor = gcd(*costs)
    costs = [cost // divisor for cost in costs]
    budget = int(fatigue_budget * energy_unit) // divisor
    minimum = min(costs)
    if budget < minimum:
        return (), Fraction(0), 0, 0
    money_unit = lcm(*(edge.profit.denominator for edge in edges),
                     *(offer.revenue.denominator for offer in offers),
                     target_profit.denominator if target_profit is not None else 1)
    profits = [int(edge.profit * money_unit) for edge in edges]
    fares = [int(offer.revenue * money_unit) for offer in offers]
    goal = None if target_profit is None else int(target_profit * money_unit)
    plain_target = goal is not None and not prefer_target_profit
    fixed = bool(fixed_route)
    closed = fixed and fixed_route[0] == fixed_route[-1]
    ends = None if required_ends is None else frozenset(required_ends)
    recyclers = frozenset(recycling_cities or ())
    if ends == frozenset() or (recycling_cities is not None and not recyclers):
        return (), Fraction(0), 0, 0

    outbound = defaultdict(list)
    relaxed = [{} for _ in range(city_count)]
    for index, edge in enumerate(edges):
        if costs[index] <= budget:
            outbound[edge.formation, edge.source].append(index)
            pair = edge.destination, costs[index]
            row = relaxed[edge.source]
            row[pair] = max(row.get(pair, 0), profits[index])
    if not outbound:
        return (), Fraction(0), 0, 0
    freight_bound = None if fixed else _freight_bound(
        [[(dest, ticks, score) for (dest, ticks), score in row.items()] for row in relaxed],
        budget,
    )

    boarding = defaultdict(list)
    offers_by_spent = defaultdict(list)
    for index, offer in enumerate(offers):
        if offer.used <= 0:
            raise ValueError("segment passenger offers require positive flyer consumption")
        boarding[offer.formation, offer.source, offer.spent].append(index)
        offers_by_spent[offer.spent].append(index)
    # Relax the station, seating and travel constraints. Positive debits make
    # this upper-bound problem acyclic even for an enormous flyer inventory.
    fare_bound = {}
    for spent in sorted(offers_by_spent, reverse=True):
        fare_bound[spent] = max(0, max(fares[i] + fare_bound.get(spent + offers[i].used, 0)
                                       for i in offers_by_spent[spent]))
    max_fare = max(0, max(fares, default=0))

    required = required_arrivals or {}
    slots = {city: slot for slot, city in enumerate(required)}
    initial_counts = tuple(required.values()) + ((1,) if recyclers else ())
    complete = (0,) * len(initial_counts)

    @lru_cache(maxsize=65536)
    def arrive(counts, city):
        slot = slots.get(city)
        if slot is not None and counts[slot]:
            counts = counts[:slot] + (counts[slot] - 1,) + counts[slot + 1:]
        if city in recyclers and counts[-1]:
            counts = counts[:-1] + (0,)
        return counts

    def tie(label):
        return (label.books, label.negotiations, len(label.steps),
                tuple(edges[i].destination for i, _ in label.steps),
                tuple(edges[i].signature_rank for i, _ in label.steps),
                label.swaps, label.steps)

    def dominates(a, b):
        # Called only for equal fatigue and identical remaining hard resources.
        # A lower-profit prefix can still win a target with a better tie order.
        if a.score < b.score:
            return False
        return (not plain_target and a.score > b.score) or tie(a) <= tie(b)

    @lru_cache(maxsize=128)
    def choices(source):
        return tuple((formation, cost) for formation, cost in enumerate(transitions[source]) if cost >= 0)

    first_choices = choices(start_formation) if initial_transitions is None else tuple(
        (formation, cost) for formation, cost in enumerate(initial_transitions) if cost >= 0)

    initial = (start_city, start_formation, -1, 0, fixed_offset, initial_counts, 0, 0, False)
    layers = {0: {initial: [_Label(0, 0, 0, 0, ())]}}
    ticks_queue = [0]
    settled = {}
    chosen = best_key = None
    maximum = expanded = generated = 0
    # Keep labels in the active fatigue layer pending until each is processed.
    pending_labels = peak_pending_labels = 1
    progress = SolverProgress(backend="segmented_portable", total=budget)
    while ticks_queue:
        ticks = heapq.heappop(ticks_queue)
        check_solver_cancelled()
        progress.emit(ticks, expanded_labels=expanded)
        for state, labels in layers.pop(ticks).items():
            city, formation, loaded, spent, offset, counts, _, _, tradable = state
            earlier = settled.get(state)
            terminal = (loaded == -1 and counts == complete and (ends is None or city in ends)
                        and (not fixed or tradable))
            next_offset = offset + 1 if fixed else offset
            required_dest = fixed_route[next_offset] if fixed and next_offset < len(fixed_route) else None
            if closed and next_offset == len(fixed_route) - 1:
                next_offset = 0
            for label in labels:
                pending_labels -= 1
                if earlier is not None and earlier >= label.score:
                    continue
                if terminal and label.steps and (label.score > 0 or (goal == 0 and label.score == 0)):
                    maximum = max(maximum, label.score)
                    if goal is None:
                        key = (-ticks, -label.score) if fixed else (-label.score, ticks)
                    elif label.score >= goal:
                        key = (ticks, -label.score) if prefer_target_profit else (ticks,)
                    else:
                        key = None
                    if key is not None and (best_key is None or key < best_key
                                            or (key == best_key and tie(label) < tie(chosen))):
                        chosen, best_key = label, key
                remaining = budget - ticks
                if (fixed and required_dest is None) or remaining < minimum:
                    continue
                if freight_bound is not None:
                    ceiling = (label.score + freight_bound(city, remaining)
                               + min(fare_bound.get(spent, 0), (remaining // minimum) * max_fare))
                    can_improve_goal = (goal is not None and ceiling >= goal and
                                        (best_key is None or ticks < best_key[0]))
                    if ceiling < maximum and not can_improve_goal:
                        continue
                if not label.steps:
                    available = first_choices
                elif loaded == -1:
                    available = choices(formation)
                else:
                    available = ((formation, 0),)
                expanded += 1
                for new_formation, swaps in available:
                    passenger_choices = [-1]
                    if loaded == -1:
                        passenger_choices.extend(boarding.get((new_formation, city, spent), ()))
                    for edge_index in outbound.get((new_formation, city), ()):
                        edge = edges[edge_index]
                        destination = edge.destination
                        next_ticks = ticks + costs[edge_index]
                        if next_ticks > budget or (fixed and destination != required_dest):
                            continue
                        books = label.books + edge.books
                        negotiations = label.negotiations + edge.negotiations
                        if ((book_budget is not None and books > book_budget)
                                or (negotiation_budget is not None and negotiations > negotiation_budget)):
                            continue
                        next_counts = arrive(counts, destination)
                        for offer_index in passenger_choices:
                            generated += 1
                            if generated % 2048 == 0:
                                check_solver_cancelled()
                            next_loaded, next_spent = loaded, spent
                            score = label.score + profits[edge_index]
                            if offer_index != -1:
                                offer = offers[offer_index]
                                next_loaded = offer.destination
                                next_spent += offer.used
                                score += fares[offer_index]
                            if next_loaded == destination:
                                next_loaded = -1
                            key = (destination, new_formation, next_loaded, next_spent, next_offset,
                                   next_counts, books if book_budget is not None else 0,
                                   negotiations if negotiation_budget is not None else 0,
                                   fixed and edge.has_buys)
                            earlier_score = settled.get(key)
                            if earlier_score is not None and earlier_score >= score:
                                continue
                            candidate = _Label(score, books, negotiations, label.swaps + swaps,
                                               label.steps + ((edge_index, offer_index),))
                            if next_ticks not in layers:
                                layers[next_ticks] = {}
                                heapq.heappush(ticks_queue, next_ticks)
                            frontier = layers[next_ticks].setdefault(key, [])
                            if any(dominates(old, candidate) for old in frontier):
                                continue
                            previous_size = len(frontier)
                            frontier[:] = [old for old in frontier if not dominates(candidate, old)]
                            frontier.append(candidate)
                            pending_labels += len(frontier) - previous_size
                            if pending_labels > peak_pending_labels:
                                peak_pending_labels = pending_labels
            # With identical hard resources and a strictly earlier arrival,
            # the same suffix fits and keeps its income. Fixed routes reward
            # spending fatigue, so this dominance relation does not apply.
            if not fixed and ticks:
                layer_max = max(label.score for label in labels)
                settled[state] = layer_max if earlier is None else max(earlier, layer_max)

    check_solver_cancelled()
    progress.emit(budget, force=True, expanded_labels=expanded)
    steps = chosen.steps if chosen is not None else ()
    return steps, Fraction(maximum, money_unit), expanded, peak_pending_labels
