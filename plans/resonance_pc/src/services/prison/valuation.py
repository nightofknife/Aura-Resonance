"""Opportunity cost of selling stock reserved by already running batches."""
from __future__ import annotations

from collections import Counter, defaultdict

from ..resonance_pc_trade_settlement import settle_amounts
from .model import lookup, number, positive


def incoming_products(ctx, *, for_sourcing=False):
    """Use only guaranteed base pieces, never a projected bonus or a new hire."""
    supply = defaultdict(list)
    if "collect_products" not in ctx.capabilities:
        return supply
    people = {str(r.get("uid")): r for r in ctx.s.get("people") or ()}
    for workshop in ctx.s.get("workshops") or ():
        if workshop.get("lossless") is False:
            continue
        for slot in workshop.get("slots") or ():
            due = number(slot.get("finish_at"))
            person = people.get(str(slot.get("uid")), {})
            if slot.get("state") == "ready":
                recipe = lookup(ctx.catalog["recipes"], slot.get("recipe_id"))
                n = number(slot.get("collectable"))
                if n and recipe and recipe["kind"] == "product" and (slot.get("exact") is not False or workshop.get("capacity_check")):
                    supply[recipe["goods_id"]].append((ctx.now, n))
                continue
            if (slot.get("state") != "running" or not ctx.now < due <= ctx.horizon
                    or slot.get("event") or slot.get("ill") or person.get("state") in {"sick", "detained"}
                    or ((not for_sourcing or person.get("leave_at") is not None)
                        and number(person.get("leave_at")) <= due)):
                continue
            recipe = lookup(ctx.catalog["recipes"], slot.get("recipe_id"))
            if (recipe and recipe["kind"] == "product" and positive(slot.get("count"))
                    and slot["count"] in recipe["cycles"]):
                supply[recipe["goods_id"]].append((due, slot["count"] * recipe["quantity"]))
    return supply


def reserve_for_orders(ctx, state, quote, incoming):
    """Protect the best deliverable subset when its net exceeds liquidation.

    Forecasting is limited to already running work. A fresh receipt, a missed
    deadline, a failed job or a higher sale bid releases this reservation.
    """
    gid = quote["goods_id"]
    if not incoming.get(gid) or "deliver" not in ctx.capabilities:
        return 0
    on_hand = sum(state.inventory[w, gid] for w in ctx.sources("deliver"))
    if not on_hand:
        return 0
    jobs = sorted(incoming[gid])
    pending = sum(qty for _, qty in jobs)
    fulfilled = {a["index"] for a in state.actions if a["operation"] == "deliver"}
    orders = [r for r in ctx.s.get("orders") or () if r.get("goods_id") == gid and r.get("index") not in fulfilled
              and r.get("state") in ("available", "active", "insufficient", "deliverable", "ready")]
    ids = Counter(r.get("id") for r in orders)
    revenue = {0: 0}
    for order in orders:
        row = lookup(ctx.catalog["orders"], order.get("id"))
        if not row or row["goods_id"] != gid or row["required"] != order.get("required") or ids[order["id"]] != 1:
            continue
        amount = row["required"]
        before_due = sum(q for due, q in jobs if due < number(order.get("deadline"), ctx.horizon + 1))
        for n, coins in list(revenue.items()):
            if n + amount <= on_hand + before_due:
                revenue[n + amount] = max(revenue.get(n + amount, 0), coins + row["coins"])
    winner = (0, 0)
    for n, coins in revenue.items():
        if not on_hand < n <= on_hand + pending:
            continue  # The order solver already compares currently fillable orders.
        ready = on_hand
        for finish_at, q in jobs:
            ready += q
            if ready >= n:
                due = finish_at
                break
        else:
            continue
        days = max(0, (due + 10800) // 86400 - (ctx.now + 10800) // 86400)
        tax = number(quote.get("sell_tax_bps"))
        net = settle_amounts(number(quote.get("tax_basis")) * n, quote["unit_price"] * n, 0, tax).sell_total
        advantage = coins - net - days * number(ctx.s.get("daily_cost"))
        if advantage > 0:
            winner = max(winner, (advantage, max(0, n - pending)))
    return winner[1]
