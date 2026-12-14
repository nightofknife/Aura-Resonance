"""Bounded route search for the alternating Wulinyuan market.

Keep two wallets and gross purchasing outlay separate. The normal solver's
scalar profit bound is invalid for these legs. Never discard a legal finish
just because the prefix would fall outside the next search frontier.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction
from heapq import nlargest
from math import lcm

from packages.resonance_shared.freight_parameters import WULIN_CITY_ID as HUB

from .resonance_pc_jiaozi_pricing import jiaozi_rate
from .resonance_pc_trade_candidate_model import TradeEdgeOption
from .resonance_pc_trade_solver_common import SolverProgress, check_solver_cancelled


def amounts(option):
    """Signed jiaozi, signed iron, gross iron spent, gross jiaozi spent."""
    buy = option.settlement.buy_total
    sell = option.settlement.sell_total
    if option.to_city_id == HUB:
        return sell, -buy, buy, 0
    return -buy, sell, 0, buy


@dataclass(frozen=True, slots=True)
class _Edge:
    option: TradeEdgeOption
    fatigue: int
    net: int
    iron: int
    spent: int
    return_profit: int


@dataclass(frozen=True, slots=True)
class _Path:
    fatigue: int
    net: int
    iron: int
    return_profit: int
    spent: int
    books: int
    negotiations: int
    missing: tuple[int, ...]
    route: tuple


def _shortlist(paths, width, target, stats, loaded):
    # Keep distinct resource trade-offs, including cheap next purchases and
    # lighter, faster paths. The result is explicitly a bounded estimate.
    if len(paths) <= width:
        return paths
    stats["frontier_limited"] = True
    ranks = [
        lambda p: (p.net, p.iron, -p.fatigue, -p.books),
        lambda p: (p.net / max(1, p.fatigue), p.net, p.iron),
        lambda p: (-p.spent, p.net, -p.fatigue),
        lambda p: (-p.fatigue, p.net, p.iron),
        lambda p: (-p.books, p.net, -p.fatigue),
        lambda p: (p.iron, p.net, -p.fatigue),
        lambda p: (-sum(p.missing), p.net, -p.fatigue),
    ]
    if loaded:
        ranks.append(lambda p: (p.return_profit, p.net, p.iron, -p.fatigue))
    if target is not None:
        ranks.append(lambda p: (min(target, p.net), -p.fatigue, p.iron, p.net))
    keep = {}
    for rank in ranks:
        for row in nlargest(max(1, width // len(ranks)), paths, key=rank):
            keep[id(row)] = row
    return list(keep.values())


def _compact(paths, width, target, stats, *, limited_money, limited_negotiations, loaded):
    # Keep different balances: a more profitable return may leave less money
    # for the next departure. Optional returns retain the original dominance.
    best = {}
    for row in paths:
        key = (row.fatigue, row.books, row.missing, row.spent if limited_money else 0,
               row.negotiations if limited_negotiations else 0, row.net if loaded or target is not None else 0)
        old = best.get(key)
        if old is None or (row.return_profit, row.net, row.iron) > (old.return_profit, old.net, old.iron):
            best[key] = row
    return _shortlist(list(best.values()), width, target, stats, loaded)


def search(solver, inputs, options, capacity):
    start = inputs["start_city_id"]
    suppliers = [city for city in solver.allowed_city_ids if city != HUB]
    ends = set(inputs["required_end_city_ids"] or [HUB])
    prior = inputs["jiaozi_progress"]
    delivered = bool(prior.get("delivered"))
    carried_net = Fraction(prior.get("net_exact", 0))
    carried_spent = Fraction(prior.get("iron_spent_exact", 0))
    target = inputs["target_jiaozi"]
    loaded = not inputs["allow_empty_return"]
    rate = jiaozi_rate(solver.rules["jiaozi"])
    purchase_limit = inputs["iron_purchase_limit"]
    book_limit = inputs["book_budget"]
    negotiation_limit = inputs["negotiation_budget"]
    required = inputs.get("required_arrivals", {})
    recycling = inputs.get("rubbish_recycling_city_ids")
    missing = tuple(required.values()) + ((1,) if recycling is not None else ())
    slots = {city: i for i, city in enumerate(required)}
    movements = solver.fatigue_costs
    stats = dict(frontier_limited=False, expanded_labels=0, suffix_optimal=False)
    raw = list(options)

    def navigation(source, dest):
        travel = movements.get(source, {}).get(dest, 0)
        if travel > 0:
            raw.append(TradeEdgeOption(source, dest, 0, False, False, travel, Fraction(0),
                                       Fraction(0), Fraction(0), (), (), (), cargo_capacity=capacity))

    for city in suppliers:
        if inputs["allow_empty_return"]:
            navigation(HUB, city)
        if start != HUB and not prior.get("started") and city != start:
            navigation(start, city)

    # Exact integer ticks make the inner loop independent of quotation scale.
    scale = lcm(carried_net.denominator, carried_spent.denominator)
    time_scale = 1
    for option in raw:
        scale = lcm(scale, *(v.denominator for v in amounts(option)))
        time_scale = lcm(time_scale, option.expected_fatigue_cost.denominator)
    outgoing = {}
    return_curves = {}
    for option in raw:
        net, iron, spent, _ = amounts(option)
        net, iron = int(net * scale), int(iron * scale)
        returning = loaded and option.from_city_id == HUB
        # Compare in exact common units without changing either wallet.
        profit = iron * rate.numerator + net * rate.denominator if returning else 0
        edge = _Edge(option, int(option.expected_fatigue_cost * time_scale),
                     net, iron, int(spent * scale), profit)
        if edge.fatigue <= 0:
            continue
        pair = (option.from_city_id, option.to_city_id)
        if returning and target is None and not missing:
            # Each pricing profile has increasing cost and profit. Explicit
            # goals or required visits can need cheaper orders to stay feasible.
            profile = (option.bargain_to_cap, option.raise_to_cap)
            return_curves.setdefault(pair, {}).setdefault(profile, []).append(edge)
        else:
            outgoing.setdefault(pair, []).append(edge)
    stats["freight_edges"] = len(raw)
    budget = inputs["fatigue_budget"] * time_scale
    allowance = inputs["opening_jiaozi_allowance"] * scale
    if target is not None:
        target *= scale
    if purchase_limit is not None:
        purchase_limit *= scale
    root = _Path(0, int(carried_net * scale), 0, 0, int(carried_spent * scale), 0, 0, missing, ())
    progress = SolverProgress(backend="jiaozi_bounded", total=inputs["fatigue_budget"])
    winner = best_key = None

    def consider(path, city):
        nonlocal winner, best_key
        if city not in ends or any(path.missing) or (not loaded and path.net <= 0 and not delivered):
            return
        if target is not None and path.net >= target:
            score = (1, -path.fatigue, path.return_profit, path.iron, -path.books, path.net)
        else:
            score = (0, path.return_profit, path.net, path.iron, -path.fatigue, -path.books)
        if best_key is None or score > best_key:
            winner, best_key = path, score

    def affordable_returns(curves, wallet):
        for curve in curves:
            end = bisect_right(curve, wallet, key=lambda edge: -edge.net)
            if end:
                yield curve[end - 1]

    def expand(paths, source, dest, *, final):
        edges = outgoing.get((source, dest))
        curves = return_curves.get((source, dest))
        if not edges and not curves:
            return []
        check_solver_cancelled()
        result = []
        for path in paths:
            stats["expanded_labels"] += 1
            left = path.missing
            if dest in slots and left[slots[dest]]:
                i = slots[dest]
                left = left[:i] + (left[i] - 1,) + left[i+1:]
            if recycling and dest in recycling and left[-1]:
                left = left[:-1] + (0,)
            candidates = affordable_returns(curves.values(), allowance + path.net) if curves else edges
            for edge in candidates:
                option = edge.option
                fatigue = path.fatigue + edge.fatigue
                if fatigue > budget or (best_key and best_key[0] and fatigue > winner.fatigue):
                    continue
                books = path.books + option.books_used
                if book_limit is not None and books > book_limit:
                    continue
                negotiations = path.negotiations + option.full_negotiation_used
                if negotiation_limit is not None and negotiations > negotiation_limit:
                    continue
                net = path.net + edge.net
                spent = path.spent + edge.spent
                if net < -allowance or (purchase_limit is not None and spent > purchase_limit):
                    continue
                row = _Path(fatigue, net, path.iron + edge.iron, path.return_profit + edge.return_profit,
                            spent, books, negotiations,
                            left, path.route + (option,))
                if final:
                    consider(row, dest)
                if fatigue < budget and not (best_key and best_key[0] and fatigue >= winner.fatigue):
                    result.append(row)
        return result

    def trim(rows, width):
        return _compact(rows, width, target, stats, limited_money=purchase_limit is not None,
                        limited_negotiations=negotiation_limit is not None, loaded=loaded)

    if delivered and (start == HUB or prior.get("return_completed")):
        consider(root, start)
    if start == HUB:
        hub_paths = [root]
    else:
        first = expand([root], start, HUB, final=True)
        if not prior.get("started"):
            for city in suppliers:
                if city != start:
                    reposition = expand([root], start, city, final=False)
                    first.extend(expand(reposition, city, HUB, final=True))
        hub_paths = trim(first, 96)

    while hub_paths:
        progress.emit(min(row.fatigue for row in hub_paths) // time_scale)
        following = []
        for city in suppliers:
            # The first departure from the hub cannot itself satisfy the task.
            returning = expand(hub_paths, HUB, city, final=delivered or bool(hub_paths[0].route))
            if not returning:
                continue
            outbound = trim(returning, 24)
            following.extend(expand(outbound, city, HUB, final=True))
        hub_paths = trim(following, 96)
    progress.emit(inputs["fatigue_budget"], force=True)
    return winner.route if winner else (), stats, winner is root
