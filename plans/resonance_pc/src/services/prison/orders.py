"""Joint normal and weekly order selection, using native identity and slot."""
from __future__ import annotations

from collections import Counter

from .dispatch import quest_credit
from .model import action, lookup, number, positive, reward
from .optimizer import objective
from .supply import quantity


def verified_orders(ctx, weekly=False):
    section = "weekly" if weekly else "orders"
    observed = ctx.s.get(section) or ()
    indices = Counter(r.get("index") for r in observed)
    duplicates = Counter(r.get("id") for r in observed)
    max_slots = (ctx.catalog["rules"]["weekly_slots"] if weekly
                 else ctx.catalog["levels"][str(ctx.level)]["orders"])
    for view in observed:
        oid, index = view.get("id"), view.get("index")
        row = lookup(ctx.catalog[section], oid)
        if (not positive(oid) or not row or not positive(index) or index > max_slots
                or indices[index] != 1 or duplicates[oid] != 1):
            ctx.reject(f"{section}.{index}", "订单身份、槽位或同规格刷新结果无法唯一核实")
            continue
        if weekly:
            if ctx.level < ctx.catalog["rules"]["weekly_level"]:
                continue
            if view.get("state") not in ("accepted", "unaccepted", "claimable"):
                continue
            stock = sum(ctx.observed_stock[w, row["goods_id"]] for w in ctx.sources("weekly_deliver"))
            if view.get("owned") is not None and view["owned"] != stock:
                ctx.reject(f"weekly.{index}.stock", "周单货品合计与分仓明细不一致")
                continue
            fields = ("batch", "total")
        else:
            if view.get("state") not in ("available", "ready", "deliverable", "insufficient", "active"):
                continue
            fields = ("goods_id", "required")
        terms = {key: row[key] for key in ("coins", "xp", "tickets")}
        if (any(view.get(k) != row[k] for k in fields)
                or view.get("terms", terms) != terms or (weekly and view.get("tail", row["tail"]) != row["tail"])
                or any(view.get(k, row[k]) != row[k] for k in ("goods_id", "coins", "xp", "tickets"))):
            ctx.reject(f"{section}.{index}", f"第 {index} 单货品、数量或奖励与目录不一致")
            continue
        if not weekly:
            wh = ctx.sources("deliver")
            stock = sum(ctx.observed_stock[w, row["goods_id"]] for w in wh)
            if ((view.get("owned") is not None and stock != view["owned"])
                    or (stock >= row["required"] and view["state"] == "insufficient")):
                ctx.reject(f"{section}.{index}", f"第 {index} 单库存与可用量不一致")
                continue
            ctx.demand[row["goods_id"]] += row["required"]
        yield view, row


def _normal(state, pair, supply):
    ctx = state.context
    if "deliver" not in ctx.capabilities:
        return
    view, row = pair
    gid, amount = row["goods_id"], row["required"]
    available = quantity(state, gid, ctx.sources("deliver"))
    if available < amount:
        due = number(view.get("deadline"), ctx.horizon + 1)
        incoming = sum(q for time, q in supply.incoming.get(gid, ()) if time < due)
        if available + incoming >= amount:
            ctx.reject(f"order.running.{view['index']}", "现有生产可补齐订单，等待入库后再交付")
            return
        if incoming and ctx.leveling:
            # The mixed supply planner below prices the residual shortage.
            # Expanding the full order here would duplicate the in-flight lot.
            return
    fields = {"order_id": view["id"], "index": view["index"]}
    if view.get("uid"):
        fields["uid"] = view["uid"]
    move = action("deliver", **fields, goods_id=gid, quantity=amount, inputs={str(gid): amount}, reward=reward(row))
    for label in supply.ensure(state, gid, amount, ctx.sources("deliver")):
        if number(view.get("deadline"), label.time + 1) <= label.time:
            continue
        candidate = label.step(move, token=("order", view["index"]))
        if candidate and candidate.consume(move):
            yield quest_credit(candidate, "deliver")


def _weekly(state, pair, supply):
    ctx = state.context
    view, row = pair
    oid, index = view["id"], view["index"]
    progress = number(view.get("progress"), None)
    batch, total, gid = row["batch"], row["total"], row["goods_id"]
    if progress is None or progress > total or progress % batch:
        ctx.reject(f"weekly.{index}.progress", f"第 {index} 张周单的进度单位或批数未核实")
        return
    fields = {"order_id": oid, "index": index}
    combined = ctx.s.get("weekly_tail_combined") is True
    deadline = number(view.get("deadline", ctx.s.get("weekly_deadline")))
    if view["state"] == "claimable":
        if not combined and progress == total and (not deadline or deadline > state.time):
            candidate = state.step(action("weekly_claim", **fields, reward=reward(row["tail"])))
            if candidate:
                yield candidate
        return
    if (not ctx.now or deadline <= state.time or "weekly_deliver" not in ctx.capabilities or progress == total):
        ctx.reject(f"weekly.{index}.deadline", f"第 {index} 张周单剩余期限或交付权限不足")
        return
    accepted = view["state"] == "accepted"
    remaining = (total - progress) // batch
    if not accepted:
        count = number(ctx.s.get("weekly_completed"), None)
        already = sum(r.get("state") in ("accepted", "claimable") for r in ctx.s.get("weekly") or ())
        new = sum(m["operation"] == "weekly_accept" for m in state.actions)
        if (progress or count is None or count + already + new >= ctx.catalog["rules"]["weekly_limit"]
                or "weekly_accept" not in ctx.capabilities or (not combined and "weekly_claim" not in ctx.capabilities)):
            ctx.reject(f"weekly.{index}.quota", "周单可用名额未核实或本周承诺已满")
            return
    sources = ctx.sources("weekly_deliver")
    seconds = number(ctx.s.get("weekly_batch_seconds")) or 30
    # Elapsed time in another order is not an absence. Only a production
    # timer or a fleet movement requires an independently known return visit.
    timers = {"schedule", "maintain_raw", "procurement_start", "transfer", "dispatch"}

    def batches(supplied, n, partial=False):
        candidate = supplied
        if any(m["operation"] in timers for m in supplied.actions):
            visits = ctx.s.get("visit_times") or (ctx.s.get("next_visit_at"),)
            revisit = min((t for t in visits if positive(t) and t >= supplied.time), default=None)
            if revisit is None:
                return
            if revisit > supplied.time:
                candidate = supplied.advance_to(revisit)
        if not candidate or candidate.time + n * seconds >= deadline:
            return
        # Weekly receipts specify the actual debits. If the consumption
        # order is unknown, aggregate only an entire verified multi-store
        # bill, never a partial prefix or a guessed release of one warehouse.
        pooled = (sum(supplied.inventory[w, gid] > 0 for w in sources) > 1
                  and "weekly_deliver" not in (ctx.s.get("input_warehouses") or {}))
        if pooled:
            if n != remaining or view.get("owned") != n * batch or quantity(supplied, gid, sources) != n * batch:
                return
            partial = False
        if not accepted:
            candidate = candidate.step(action("weekly_accept", **fields, deadline=deadline,
                                              reserved_quantity=n * batch), token=("accept", index))
            if not candidate:
                return
        for j in range(n):
            credit = reward(row)
            if combined and j + 1 == remaining:
                for name in ("coins", "xp", "tickets"):
                    credit[name] += row["tail"][name]
            move = action("weekly_deliver", **fields, batches=1, goods_id=gid, quantity=batch, deadline=deadline,
                          progress=progress + j * batch, inputs={str(gid): batch}, reward=credit)
            if pooled:
                move["pooled"] = True
            candidate = candidate.step(move, elapsed=seconds)
            if not candidate:
                return
            if pooled:
                if not candidate.take(sources, gid, batch, ordered=True):
                    return
            elif not candidate.consume(move):
                return
            if accepted:
                candidate.committed_batches += 1
            if not combined and j + 1 == remaining and "weekly_claim" in ctx.capabilities:
                candidate = candidate.step(action("weekly_claim", **fields, reward=reward(row["tail"])))
            if candidate and (partial or j + 1 == n):
                yield candidate

    # Build the in-stock prefixes once, not 20+19+...+1 times per order.
    # All units of an accepted weekly contract are already reserved.
    ready = min(remaining, quantity(state, gid, sources) // batch,
                max(0, (deadline - 1 - state.time) // seconds))
    if accepted and ready:
        sequence = list(batches(state, ready, partial=True))
        latest = sequence[-1] if sequence else None
        time_left = deadline - state.time
        all_in_time = time_left > seconds * ctx.catalog["rules"]["weekly_limit"] * 20
        if (latest and len(sequence) == remaining and all_in_time
                and not any(m["operation"] in timers for m in state.actions)
                and all(s.net <= latest.net for s in sequence)):
            yield latest
        else:
            yield from reversed(sequence)
    # Unaccepted orders need the entire remaining bill before acceptance.
    sizes = range(remaining, ready, -1) if accepted else (remaining,)
    for n in sizes:
        if state.time + n * seconds >= deadline:
            continue
        for supplied in supply.ensure(state, gid, n * batch, sources):
            yield from batches(supplied, n)


def order_frontier(ctx, state, supply):
    """Keep all 2**8 ordinary subsets for fixed supply. Larger mixed frontiers
    are limited deterministically and reported as estimates."""
    ordinary = list(verified_orders(ctx))
    weekly = list(verified_orders(ctx, weekly=True))
    ordinary.sort(key=lambda pair: (
        quantity(state, pair[1]["goods_id"], ctx.sources("deliver")) < pair[1]["required"],
        pair[0]["index"],
    ))
    jobs = [(_weekly, pair) for pair in weekly if pair[0]["state"] != "unaccepted"]
    jobs += [(_normal, pair) for pair in ordinary]
    jobs += [(_weekly, pair) for pair in weekly if pair[0]["state"] == "unaccepted"]
    frontier = [state]
    for evaluate, pair in jobs:
        additions = []
        for prefix in frontier:
            ctx.explored += 1
            additions.extend(supply._trim(evaluate(prefix, pair, supply)))
        frontier.extend(additions)
        if len(frontier) > 512:
            ctx.truncated = True
            # Hundreds of near-identical production mixes for a single
            # subset must not crowd out a profitable smaller order plus
            # sales. Keep each order subset's best prefix before filling
            # the remaining space with alternative bills of materials.
            frontier.sort(key=objective, reverse=True)
            representatives, alternatives = {}, []
            for candidate in frontier:
                if candidate is state:
                    continue
                subset = tuple((m["operation"], m["index"]) for m in candidate.actions
                               if m["operation"] in ("deliver", "weekly_deliver"))
                if subset in representatives:
                    alternatives.append(candidate)
                else:
                    representatives[subset] = candidate
            frontier = [*representatives.values(), *alternatives][:511] + [state]
    return frontier
