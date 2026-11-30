"""Exact reverse-time freight/passenger DP for modest fatigue and flyer grids."""

from fractions import Fraction
from functools import lru_cache
from math import lcm

import numpy as np

from .resonance_pc_trade_solver_common import ExactSearchResult, SolverProgress, check_solver_cancelled


def try_joint_dense(prepared, market):
    """Return an exact maximum-income route, or None to use the general search.

    A loaded cabin must reach its selected endpoint before it can finish or
    recruit again. At every other visit it may take any legal freight edge.
    """
    edges = prepared.edges
    if not edges or prepared.arrivals is not None or not prepared.all_plan or any(e.books_used for e in edges):
        return None
    cities = prepared.city_ids
    n = len(cities)
    budget = prepared.scale.budget_ticks
    depth = prepared.max_legs
    batch = int(getattr(market, "model", {}).get("flyer_batch", 10))
    if batch <= 0:
        return None
    last_slot = min(market.inventory // batch, (market.target + batch - 1) // batch)
    slots = last_slot + 1
    # Include the empty-cabin plane. Reconstruction follows at most one
    # boarding and one movement per leg and uses a bounded recursion depth.
    cells = (budget + 1) * n * (n + 1) * slots
    operations = (budget + 1) * slots * (len(edges) * (n + 1) + n * n)
    offer_cells = n * n * slots
    if (last_slot <= 0 or cells * 8 > 160 * 1024**2 or offer_cells > 100_000
            or operations > 500_000_000 or budget > 8192 or depth > 150):
        return None

    ids = {city: index for index, city in enumerate(cities)}
    denominator = lcm(1_000_000, *(e.option.expected_profit.denominator for e in edges))
    profit_units = [int(e.option.expected_profit * denominator) for e in edges]
    micros_unit = denominator // 1_000_000
    offers = [[] for _ in cities]
    largest_fare = 0
    for i, city in enumerate(cities):
        check_solver_cancelled()
        by_dest = {}
        for slot in range(last_slot):
            if slot % 128 == 0:
                check_solver_cancelled()
            seen = set()
            for dest, used, micros in market.offers(city, market.inventory - batch * slot):
                if dest not in ids or used <= 0 or micros <= 0:
                    continue
                if dest == city or dest in seen or used % batch or used > market.inventory - batch * slot:
                    return None
                seen.add(dest)
                value = int(micros) * micros_unit
                largest_fare = max(largest_fare, value)
                source, after, fares = by_dest.setdefault(ids[dest], ([], [], []))
                source.append(slot)
                after.append(min(last_slot, slot + used // batch))
                fares.append(value)
        offers[i] = list(by_dest.items())

    # For each fixed fatigue horizon, compare (income, -negotiations, -legs)
    # exactly in one signed integer. Resolve minimum fatigue across horizons.
    negotiation_weight = depth + 1
    weight = 2 * depth * negotiation_weight + depth + 1
    maximum = (max(abs(p) for p in profit_units) + largest_fare) * depth
    if (maximum + 1) * weight >= 2**59:
        return None
    outgoing = [[] for _ in cities]
    for index, (edge, profit) in enumerate(zip(edges, profit_units)):
        delta = profit * weight - edge.full_negotiation_used * negotiation_weight - 1
        outgoing[edge.from_index].append((index, edge.to_index, edge.fatigue_ticks, delta))
    for i, row in enumerate(offers):
        offers[i] = [(j, np.asarray(source), np.asarray(after), np.asarray(fares, dtype=np.int64) * weight)
                     for j, (source, after, fares) in row]

    impossible = -(2**61)
    empty = np.full((budget + 1, n, slots), impossible, dtype=np.int64)
    loaded = np.full((budget + 1, n, n, slots), impossible, dtype=np.int64)
    endpoints = prepared.required_end_indices or tuple(range(n))
    empty[:, endpoints, :] = 0
    progress = SolverProgress(backend="joint_passenger_dense", total=budget)
    for ticks in range(budget + 1):
        if ticks % 8 == 0:
            check_solver_cancelled()
            progress.emit(ticks)
        for i in range(n):
            cabin = empty[ticks, i]
            onboard = loaded[ticks, i]
            for _, j, cost, delta in outgoing[i]:
                if cost <= ticks:
                    np.maximum(cabin, empty[ticks - cost, j] + delta, out=cabin)
                    np.maximum(onboard, loaded[ticks - cost, j] + delta, out=onboard)
            for j, source, after, fares in offers[i]:
                cabin[source] = np.maximum(cabin[source], onboard[j, after] + fares)
            onboard[i] = cabin  # Mandatory settlement on arrival.

    start = prepared.start_index
    scores = empty[:, start, 0]
    value = int(scores[-1])
    if value <= 0:
        return None
    income = (value + weight - 1) // weight
    first_ticks = int(np.searchsorted(scores, (income - 1) * weight + 1))

    def path_order(path):
        return (tuple(cities[edges[index].to_index] for index in path),
                tuple(edges[index].option.stable_signature for index in path))

    @lru_cache(None)
    def recover(ticks, i, dest, slot):
        check_solver_cancelled()
        here = int(empty[ticks, i, slot] if dest < 0 else loaded[ticks, i, dest, slot])
        if dest < 0 and here == 0 and i in endpoints:
            return ()
        candidates = []
        for index, j, cost, delta in outgoing[i]:
            if cost > ticks:
                continue
            next_dest = -1 if j == dest else dest
            future = (empty[ticks-cost, j, slot] if next_dest < 0 else loaded[ticks-cost, j, next_dest, slot])
            if here == int(future) + delta:
                candidates.append((index,) + recover(ticks-cost, j, next_dest, slot))
        if dest < 0:
            for j, source, after, fares in offers[i]:
                k = int(np.searchsorted(source, slot))
                if k < len(source) and source[k] == slot:
                    next_slot = int(after[k])
                    if here == int(loaded[ticks, i, j, next_slot]) + int(fares[k]):
                        candidates.append(recover(ticks, i, j, next_slot))
        return min(candidates, key=path_order)

    try:
        path = recover(first_ticks, start, -1, 0)
    finally:
        recover.cache_clear()
        del recover  # Break its recursive closure and release both score arrays on return.
    route = tuple(edges[index].option for index in path)
    freight_profit = sum((leg.expected_profit for leg in route), Fraction())
    result = ExactSearchResult(freight_profit, prepared.scale.to_fraction(first_ticks), 0,
                               sum(leg.full_negotiation_used for leg in route),
                               (cities[start], *(leg.to_city_id for leg in route)), route,
                               "joint_passenger_dense", {"state_cells": cells})
    progress.emit(budget, force=True, state_cells=cells)
    return result, Fraction(income, denominator), Fraction(income, denominator)
