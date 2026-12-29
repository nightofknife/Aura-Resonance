"""Integer batch search using current station prices and train inventory.

The search compares spending the same input on different products with selling
that input as-is. Only the highest scoring bills are materialized as action
sequences. Real sales always require fresh quotes on physical stacks.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import copy
from dataclasses import replace
from functools import lru_cache
from heapq import heappush, heapreplace

from ..resonance_pc_trade_settlement import settle_amounts
from .model import number
from .optimizer import objective
from .supply import _quote_room, _trade, city_name


def _board(supply, start):
    return {q["goods_id"]: q for q in supply.quotes
            if q.get("side") == "sell" and q["goods_id"] in supply.recipes
            and city_name(q["city"]) == city_name(start.city) and not q.get("negotiation_fatigue")
            and q["expires_at"] > start.time and number(q.get("sell_tax_bps"), 10001) <= 10000}


def _offers(supply, start):
    """Only immediately available inputs, without a trip, refresh or rebate."""
    if "buy" not in supply.ctx.capabilities:
        return {}
    return {q["goods_id"]: q for q in supply.quotes
            if q.get("side") == "buy" and not q.get("projection") and not q.get("negotiation_fatigue")
            and city_name(q["city"]) == city_name(start.city) and q["expires_at"] > start.time
            and number(q.get("buy_tax_bps"), 10001) <= 10000 and _quote_room(start, q) > 0}


def _choices(supply, state, board, restock):
    """Raw revenue per fatigue orders the search only. Net totals decide it."""
    for gid, bid in board.items():
        if state.inventory["train", gid]:
            # Liquidation of existing stock has its own cost basis. The next
            # receipt supplies a new price for extending an existing stack.
            continue
        for fid, row in supply.train.get(gid, ()):
            if fid not in supply.available or not row["inputs"] or not row["fatigue"]:
                continue
            inputs = tuple((int(k), n) for k, n in row["inputs"].items())
            # The full supply search prices multi-warehouse alternatives.
            # Do not buy replacements here for stock the machine can access.
            if any(state.inventory[w, k] for w in supply.ctx.sources("manufacture") if w != "train"
                   for k, _ in inputs):
                continue
            if any(state.inventory["train", k] + restock.get(k, 0) < n for k, n in inputs):
                continue
            peak = row["maximum"] + sum(r["numMax"] for r in row["added"]) - sum(n for _, n in inputs)
            rate = row["minimum"] * bid["unit_price"] / row["fatigue"]
            yield rate, fid, row, inputs, peak


def _execute_bill(supply, start, board, offers, options, bill, *, combine, staged=False):
    """Re-price a shortlist as real visits, including every peak capacity check."""
    materials, groups = Counter(), {}
    for i, batches, quantity in bill:
        _, fid, row, inputs, _ = options[i]
        gid = row["goods_id"]
        for key, n in inputs:
            materials[key] += n * batches
        group = groups.setdefault(gid if combine else i, [])
        group.append((fid, row, batches, quantity))
    def buy_inputs(state, needs):
        for key, n in needs.items():
            missing = n - state.inventory["train", key]
            if missing > 0:
                if key not in offers:
                    return None
                state = _trade(state, offers[key], missing)
                if not state:
                    return None
        return state

    # Price one aggregate purchase per material first. If a combined load
    # cannot fit, also try buying for one product at a time, with its own tax.
    state = start if staged else buy_inputs(start, materials)
    for group in groups.values():
        if staged:
            needs = Counter()
            for _, row, batches, _ in group:
                needs.update({int(g): n * batches for g, n in row["inputs"].items()})
            state = buy_inputs(state, needs)
        if not state:
            return None
        gid = group[0][1]["goods_id"]
        selection = [(fid, row, n) for fid, row, n, _ in group]
        state = next(supply._manufacture(state, selection, (gid,)), None)
        if not state:
            return None
        quantity = sum(item[3] for item in group)
        state = _trade(state, dict(board[gid], projection=True, tax_basis=0), quantity)
        if not state:
            return None
    return supply.local_sales(state)


def portfolio(supply, start, limit):
    """Joint multi-product, multi-tier bills from a single order prefix.

    Split long production runs at the UI batch limit. Sale quantities may
    be lower than the last batch's output. Keep all of its costs in the
    comparison. The ordinary label checks still validate each proposed winner.
    """
    ctx = supply.ctx
    fatigue = ctx.budget["fatigue"] - start.spent["fatigue"]
    if (ctx.leveling or not {"sell", "manufacture"} <= ctx.capabilities or fatigue <= 0
            or ctx.s.get("train_output") != "train" or "train" not in ctx.sources("manufacture")
            or "train" not in start.free):
        return None
    board = _board(supply, start)
    offers = _offers(supply, start)
    restock = {g: _quote_room(start, q) for g, q in offers.items()}
    options = sorted(_choices(supply, start, board, restock), key=lambda x: (-x[0], x[1]))
    if not options:
        return None

    amounts = {g: start.inventory["train", g] for _, _, _, inputs, _ in options for g, _ in inputs}
    capacity = {g: _quote_room(start, bid) for g, bid in board.items()}
    quoted = {g: supply._sale_limit(start, bid) for g, bid in board.items()
              if g in amounts and not bid.get("projection")}
    available = dict(amounts)
    for g in amounts:
        protected = ctx.obligations[g]
        if protected:
            protected -= sum(m["quantity"] for m in start.actions
                             if m["operation"] == "weekly_deliver" and m["goods_id"] == g)
            held = sum(start.inventory[w, g] for w in ctx.sources("weekly_deliver"))
            available[g] = min(available[g], max(0, held - protected))
        if g in quoted:
            available[g] = min(available[g], amounts[g] - max(0, min(amounts[g], capacity[g]) - quoted[g]))

    owned = available.copy()
    for g in available:
        # Never consume a lot reserved for an order, even if the market
        # could theoretically sell us a replacement later in the visit.
        if owned[g] == amounts[g]:
            available[g] += restock.get(g, 0)

    @lru_cache(maxsize=None)
    def purchase(g, consumed):
        n = consumed - owned[g]
        if n <= 0:
            return 0
        q = offers[g]
        return settle_amounts(q["unit_price"] * n, 0, q["buy_tax_bps"], 0).buy_total

    @lru_cache(maxsize=None)
    def value(g, consumed):
        """FIFO debit plus the realizable value left on the train."""
        key = ("train", g)
        used = start.initial_used[key]
        before = ctx.cost_of(key, used)
        end = min(ctx.stock[key], used + consumed)
        cost = ctx.cost_of(key, end)
        if cost is None or before is None:
            return None
        debit = cost - before + purchase(g, consumed)
        n = min(quoted.get(g, 0), owned[g] - consumed)
        if n <= 0:
            return -debit
        bid = board[g]
        until = ctx.cost_of(key, min(ctx.stock[key], end + n))
        basis = number(bid.get("tax_basis"), None)
        if until is None or (basis is None and bid["sell_tax_bps"]):
            return -debit
        revenue = settle_amounts((basis or 0) * n, bid["unit_price"] * n, 0, bid["sell_tax_bps"]).sell_total
        return max(-debit, revenue - (until - before))

    @lru_cache(maxsize=None)
    def proceeds(g, n):
        # Until the next observation assume a zero tax basis on new stock.
        bid = board[g]
        return settle_amounts(0, bid["unit_price"] * n, 0, bid["sell_tax_bps"]).sell_total

    used, sold = Counter(), Counter()
    winners = []
    singles = {}
    nodes = 0

    def visit(offset, remaining, space, cash, score, bill, *, independent=False):
        nonlocal nodes
        for i in range(offset, len(options)):
            _, _, row, inputs, peak = options[i]
            gid, size, charge = row["goods_id"], row["minimum"], row["fatigue"]
            if remaining < charge:
                continue
            room = capacity[gid] - sold[gid]
            count = min(remaining // charge, (room + size - 1) // size)
            if peak > 0:
                count = min(count, space // peak)
            for key, n in inputs:
                count = min(count, (available[key] - used[key]) // n)
            for batches in range(count, 0, -1):
                if nodes >= limit:
                    ctx.truncated = True
                    return
                nodes += 1
                quantity = min(room, size * batches)
                delta = proceeds(gid, quantity)
                debit, load = 0, 0
                for key, n in inputs:
                    old = used[key]
                    new = old + n * batches
                    after = value(key, new)
                    if after is None:
                        break
                    if new > owned[key]:
                        debit += purchase(key, new) - purchase(key, old)
                        load += new - max(owned[key], old)
                    delta += after - value(key, old)
                else:
                    if debit > cash or load + max(0, batches * peak) > space:
                        continue
                    left = remaining - batches * charge
                    seq = (*bill, (i, batches, quantity))
                    score_now = score + delta
                    candidate = score_now, left, -len(seq), seq
                    if independent:
                        if gid not in singles or candidate > singles[gid]:
                            singles[gid] = candidate
                        continue
                    if len(winners) < 6:
                        heappush(winners, candidate)
                    elif candidate > winners[0]:
                        heapreplace(winners, candidate)
                    if left and i + 1 < len(options):
                        sold[gid] += quantity
                        for key, n in inputs:
                            used[key] += n * batches
                        visit(i + 1, left, space - load - batches * peak + quantity, cash - debit, score_now, seq)
                        for key, n in inputs:
                            used[key] -= n * batches
                        sold[gid] -= quantity
            if nodes >= limit:
                if i + 1 < len(options):
                    ctx.truncated = True
                return

    initial = (0, fatigue, start.free["train"], ctx.budget["coins"] - start.spent["coins"], 0, ())
    # Give each product a chance before a large mixed search exhausts its
    # node budget. Extra unlocked tiers must not hide a profitable basic bill.
    if len(options) > 4:
        visit(*initial, independent=True)
    visit(*initial)
    ctx.explored += nodes
    best = supply.local_sales(start)
    for _, _, _, bill in sorted(set(winners).union(singles.values()), reverse=True):
        # Several equipment tiers can produce the same item. Tax rounding
        # applies to each sale, so evaluate a combined sale as well.
        multiple = len({options[i][2]["goods_id"] for i, _, _ in bill}) < len(bill)
        for combine in ((False, True) if multiple else (False,)):
            candidate = _execute_bill(supply, start, board, offers, options, bill, combine=combine)
            if not candidate and offers and len(bill) > 1:
                candidate = _execute_bill(supply, start, board, offers, options, bill, combine=combine, staged=True)
            if candidate and objective(candidate) > objective(best):
                best = candidate
    return best if best.actions != start.actions else None


def stationary_bills(supply, start):
    """Give simple, learned recipes one independent search per equipment tier.

    A deep graph with many unlockable recipes may hit the general search
    bound before trying a known profitable input purchase. These prefixes
    use only stock and observed local listings, including intermediates.
    """
    ctx = supply.ctx
    if ctx.leveling or not {"buy", "sell", "manufacture"} <= ctx.capabilities:
        return
    city = city_name(start.city)
    board = [q for q in supply.quotes if city_name(q["city"]) == city and q["expires_at"] > start.time]
    if not any(bid.get("side") == "buy" for bid in board):
        return
    simple = copy(ctx)
    simple.capabilities = frozenset(("buy", "manufacture", "sell"))
    simple.truncated = False
    best = supply.local_sales(start)
    for tier in (1, 2, 3):
        fixed = copy(supply)
        fixed.ctx = simple
        fixed.search_steps = 0
        fixed.train = defaultdict(list)
        fixed.cards = []
        fixed.locked = set()
        fixed.onboard_only = False
        for gid, entries in supply.train.items():
            candidates = [(fid, row) for fid, row in entries if fid in supply.available and row["tier"] == tier]
            if candidates:
                fixed.train[gid] = candidates
        if not fixed.train:
            continue
        fixed.quotes = [q for q in board if q.get("side") == "buy" or q["goods_id"] in fixed.train]
        for candidate in fixed.sales(replace(start, context=simple)):
            priced = supply.local_sales(replace(candidate, context=ctx))
            if objective(priced) > objective(best):
                best = priced
        ctx.explored += fixed.search_steps
    ctx.truncated |= simple.truncated
    if best.actions != start.actions:
        yield best
