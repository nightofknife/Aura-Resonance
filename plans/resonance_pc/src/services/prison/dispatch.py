"""Confirmed collection, roster matching and single-slot production transitions."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from math import ceil

from .model import action, lookup, number, positive, reward


def maximum_assignment(weights):
    """Maximum-weight one-to-one matching, with an unmatched option per job.

    Rows are jobs, columns are people. None is ineligible. Hungarian potentials
    keep a 108-slot roster practical without a native solver dependency.
    """
    if not weights:
        return []
    n, m = len(weights), len(weights[0])
    if any(len(row) != m for row in weights):
        raise ValueError("岗位权重矩阵列数不一致")
    width = m + n
    u, v, p, way = [0] * (n + 1), [0] * (width + 1), [0] * (width + 1), [0] * (width + 1)
    for i in range(1, n + 1):
        p[0], j = i, 0
        seen, slack = set(), [float("inf")] * (width + 1)
        while True:
            seen.add(j)
            row = p[j]
            delta, at = float("inf"), 0
            for col in range(1, width + 1):
                if col in seen:
                    continue
                value = weights[row - 1][col - 1] if col <= m else 0
                cost = -(value or 0) - u[row] - v[col]
                if cost < slack[col]:
                    slack[col], way[col] = cost, j
                if slack[col] < delta:
                    delta, at = slack[col], col
            for k in range(width + 1):
                if k in seen:
                    u[p[k]] += delta
                    v[k] -= delta
                else:
                    slack[k] -= delta
            j = at
            if p[j] == 0:
                break
        while j:
            prior = way[j]
            p[j] = p[prior]
            j = prior
    return sorted((p[j] - 1, j - 1) for j in range(1, m + 1)
                  if p[j] and (weights[p[j] - 1][j - 1] or 0) > 0)


def _quantity(row):
    return sum(number(row.get(field)) for field in ("collectable", "extra", "effect"))


def _verified_quantity(row):
    return all(number(row.get(k, 0), None) is not None for k in ("collectable", "extra", "effect"))


def _output(ctx, row, kind):
    recipe = lookup(ctx.catalog["recipes"], row.get("recipe_id"))
    gid = row.get("goods_id")
    if recipe:
        if recipe["kind"] != kind or (gid and gid != recipe["goods_id"]):
            return None
        gid = recipe["goods_id"]
    return gid if positive(gid) and str(gid) in ctx.catalog["goods"] else None


def collections(ctx):
    """Never split an existing workshop's collect-all operation."""
    for room, row in (ctx.s.get("rooms") or {}).items():
        n, gid = _quantity(row), _output(ctx, row, "raw")
        recipe = lookup(ctx.catalog["recipes"], row.get("recipe_id"), {})
        if (n and gid and _verified_quantity(row) and str(room).isdigit() and row.get("lossless") is not False
                and str(recipe.get("room_id")) == str(room)):
            yield ("raw", int(room)), "raw", action("collect_raw", room_id=int(room), outputs={str(gid): n})
    for workshop in ctx.s.get("workshops") or ():
        index = workshop.get("index")
        goods, extra_space = Counter(), Counter()
        if not positive(index) or workshop.get("lossless") is False:
            continue
        for slot in workshop.get("slots") or ():
            n, gid = _quantity(slot), _output(ctx, slot, "product")
            estimated = slot.get("exact") is False
            if (not _verified_quantity(slot) or (n and (not gid or estimated and not workshop.get("capacity_check")))
                    or (slot.get("state") == "ready" and not n)):
                ctx.reject(f"collect.{index}", f"{index} 号车间待领取货品或数量不完整")
                break
            if n:
                goods[str(gid)] += n
                if estimated:
                    extra_space[str(gid)] += n
        else:
            if goods:
                move = action("collect_products", workshop=index, outputs=dict(goods))
                if extra_space:
                    move["bonus_allowance"] = dict(extra_space)
                yield ("product", index), "product", move
    for card in ctx.s.get("procurement") or ():
        row = lookup(ctx.catalog["procurement"], card.get("id"))
        dest = card.get("warehouse", ctx.s.get("procurement_output"))
        if (row and dest in ("raw", "product", "train") and card.get("uid")
                and card.get("state") in ("ready", "claimable") and number(card.get("finish_at")) <= ctx.now):
            yield (("procurement", card["uid"]), dest,
                   action("procurement_claim", order_id=card["id"], uid=card["uid"],
                          outputs={str(row["goods_id"]): row["quantity"]}))
    for row in ctx.s.get("transfers") or ():
        dest, gid, n = row.get("destination"), row.get("goods_id"), row.get("quantity")
        if (dest in ("raw", "product", "train") and str(gid) in ctx.catalog["goods"] and positive(n)
                and row.get("state") == "claimable" and row.get("uid") and row.get("route_id")
                and number(row.get("finish_at")) <= ctx.now):
            yield (("transit", row["uid"]), dest,
                   action("receive", uid=row["uid"], route_id=row["route_id"], source=row.get("source"),
                          destination=dest, goods_id=gid, quantity=n, outputs={str(gid): n}))


def collect(state, candidate):
    token, warehouse, move = candidate
    next_state = state.step(move, token=token)
    if next_state and all(next_state.put(warehouse, int(gid), amount,
                                         amount + (move.get("bonus_allowance") or {}).get(gid, 0))
                          for gid, amount in move["outputs"].items()):
        return next_state
    return None


def _worker(ctx, person, finish, assigned=False):
    status = ("idle", "assigned", "working") if assigned else ("idle",)
    if (person.get("state") not in status or not person.get("uid") or person.get("sick")
            or person.get("confined") or person.get("busy") or person.get("leader") or person.get("backup")
            or number(person.get("leave_at")) <= finish):
        return None
    return lookup(ctx.catalog["people"], person.get("id"))


def _skill(worker, profile, recipe, tag):
    # Prefer the final rate if the UI already includes equipment or a monitor.
    if worker.get("final_rate") is not None:
        return int(worker["final_rate"] * 10000)
    match = worker.get("speciality_type", tag.get("type_id")) == recipe["type_id"]
    added = tag.get("parameters", {}).get("1", 0) if match else 0
    return int((profile["extra_rate"] + added) * 10000)


@dataclass(frozen=True)
class Slot:
    workshop: int
    row: int
    column: int
    uid: str
    staff: bool
    bonus_max: int | None

    @property
    def key(self):
        return ("slot", self.workshop, self.row, self.column)


def available_slots(state, recipe, duration):
    ctx = state.context
    finish = state.time + duration
    people = {str(r["uid"]): r for r in ctx.s.get("people") or () if r.get("uid")}
    jobs, idle, result = [], [], []
    assigned = {(move["workshop"], move["row"], move["column"]): move["uid"]
                for move in state.actions if move["operation"] == "staff"}
    occupied = {str(slot["uid"]) for workshop in ctx.s.get("workshops") or ()
                for slot in workshop.get("slots") or () if slot.get("uid")}
    occupied.update(assigned.values())
    for person in people.values():
        uid = str(person["uid"])
        profile = _worker(ctx, person, finish)
        if profile and uid not in occupied and ("worker", uid) not in state.used:
            tag = lookup(ctx.catalog["skills"], person.get("speciality"), {})
            idle.append((uid, _skill(person, profile, recipe, tag)))
    for workshop in ctx.s.get("workshops") or ():
        index = workshop.get("index")
        if not positive(index) or any(_quantity(r) for r in workshop.get("slots") or ()):
            continue
        for slot in workshop.get("slots") or ():
            row, column = slot.get("row"), slot.get("column")
            if (slot.get("state") not in ("idle", "empty") or not positive(slot.get("level"))
                    or slot.get("ill") or slot.get("event") or not positive(row) or not positive(column)
                    or number(slot.get("finish_at")) > ctx.now
                    or ("slot", index, row, column) in state.used):
                continue
            uid = str(slot.get("uid") or assigned.get((index, row, column), ""))
            bonus = number(slot.get("bonus_max"), None)
            if uid:
                person = people.get(uid, {})
                if (("worker", uid) not in state.used and _worker(ctx, person, finish, assigned=True)
                        and not slot.get("sick") and not slot.get("confined")):
                    result.append(Slot(index, row, column, uid, False, bonus))
            elif "staff" in ctx.capabilities:
                jobs.append((index, row, column, bonus, slot.get("eligible_uids")))
    if jobs and idle:
        weights = [[1 + score if allowed is None or uid in allowed else None for uid, score in idle]
                   for _, _, _, _, allowed in jobs]
        for j, w in maximum_assignment(weights):
            index, row, column, bonus, _ = jobs[j]
            result.append(Slot(index, row, column, idle[w][0], True, bonus))
    return result


def revisit_workshop(state):
    """Release projected jobs only at a supplied revisit, never during an absence."""
    s = state.context.s
    visits = s.get("visit_times") or [s.get("next_visit_at") or s.get("estimated_visit_at")]
    due = min((t for t in visits if positive(t) and t >= state.time), default=None)
    if due is None or due > state.context.horizon:
        return None
    unlocked, power = set(), 0
    for move in reversed(state.actions):
        if move["operation"] != "schedule" or move["finish_at"] > due:
            continue
        key = ("slot", move["workshop"], move["row"], move["column"])
        if key in unlocked or key not in state.used:
            continue
        unlocked.update((key, ("worker", move["uid"])))
        power += move["power"]
    if not unlocked:
        return None
    return replace(state.advance_to(due), used=state.used.difference(unlocked), power=state.power + power)


def plan_work(state, recipe_id, recipe, slot, cycles):
    if cycles not in recipe["cycles"] or state.power is None or state.power < recipe["power"]:
        return None
    if slot.key in state.used or ("worker", slot.uid) in state.used:
        return None
    if slot.staff:
        state = state.step(action("staff", workshop=slot.workshop, row=slot.row,
                                  column=slot.column, uid=slot.uid))
        if not state:
            return None
    gid, n = recipe["goods_id"], cycles * recipe["quantity"]
    # Base only counts towards fulfilment. Without a measured maximum leave
    # room for one whole extra batch. At pickup the exact amount is checked again.
    maximum = n + (slot.bonus_max if slot.bonus_max is not None else n)
    duration = cycles * recipe["period_seconds"]
    move = action("schedule", workshop=slot.workshop, row=slot.row, column=slot.column,
                  recipe_id=recipe_id, uid=slot.uid, duration_hours=duration // 3600,
                  duration_seconds=duration, power=recipe["power"], finish_at=state.time + duration,
                  inputs={k: v * cycles for k, v in recipe["inputs"].items()},
                  expected_outputs={str(gid): n}, reserve_quantity=maximum)
    result = state.step(move, elapsed=duration, token=slot.key)
    if (not result or not result.consume(move) or not result.put("product", gid, n, maximum)):
        return None
    result.used |= {("worker", slot.uid)}
    result.power -= recipe["power"]
    return result


def prepayment(recipe, *, workers, available_seconds, room_space, demand, balance, limit, bonus_max=None):
    """Smallest deposit covering the feasible integer number of raw cycles."""
    if (not positive(workers) or not positive(demand) or number(balance, None) is None
            or not positive(recipe["coins"]) or balance > limit):
        return None
    cycle_cost, batch = workers * recipe["coins"], workers * recipe["quantity"]
    safe_space = room_space - bonus_max if bonus_max is not None else room_space // 2
    possible = min(available_seconds // recipe["period_seconds"], safe_space // batch, limit // cycle_cost)
    if possible < 1 or balance // cycle_cost > possible:
        return None
    count = min(possible, max(ceil(demand / batch), balance // cycle_cost))
    return {"cycles": count, "amount": max(0, count * cycle_cost - balance),
            "output": count * batch, "expense": count * cycle_cost,
            "duration_seconds": count * recipe["period_seconds"]}


def plan_raw(state, recipe_id, recipe, demand):
    ctx = state.context
    room_id = recipe["room_id"]
    room = lookup(ctx.s.get("rooms"), room_id, {})
    token = ("raw_job", room_id)
    if (token in state.used or _quantity(room) or not positive(room.get("level"))
            or room.get("state") in ("running", "locked", "building", "blocked")
            or number(room.get("finish_at")) > ctx.now or number(room.get("start_ts")) > 0
            or not positive(room.get("workers"))
            or room.get("sick") or ctx.research < recipe["research_level"]):
        return None
    if room.get("recipe_id") not in (0, None, recipe_id) and room.get("can_switch") is not True:
        return None
    workers = room["workers"]
    duration = recipe["period_seconds"]
    people = {str(p.get("uid")): p for p in ctx.s.get("people") or ()}
    worker_ids = room.get("worker_uids") or room.get("worker_ids") or []
    deadlines = [number(ctx.s.get("next_visit_at")) or number(ctx.s.get("estimated_visit_at")) or state.time + duration]
    if worker_ids:
        if len(set(worker_ids)) != workers:
            return None
        for uid in worker_ids:
            person = people.get(str(uid), {})
            if ("worker", str(uid)) in state.used or not _worker(ctx, person, state.time + duration, assigned=True):
                return None
            deadlines.append(person["leave_at"])
    elif room.get("workers_until"):
        deadlines.append(room["workers_until"])
    else:
        # A headcount alone gives no guarantee of staffed cycles.
        return None
    extra = number(room.get("bonus_max"), None)
    schedule = prepayment(recipe, workers=workers, available_seconds=min(deadlines) - state.time,
                           room_space=state.free.get("raw", 0), demand=demand,
                           balance=lookup(ctx.s.get("prepaid"), room_id), limit=ctx.catalog["rules"]["prepaid_limit"],
                           bonus_max=extra)
    power = number(room.get("production_power"), workers * recipe["power"])
    if not schedule or state.power is None or state.power < power:
        return None
    n, gid = schedule["output"], recipe["goods_id"]
    maximum = n + (extra if extra is not None else n)
    move = action("maintain_raw", room_id=room_id, recipe_id=recipe_id, workers=workers,
                  amount=schedule["amount"], cycles=schedule["cycles"], power=power,
                  duration_seconds=schedule["duration_seconds"], finish_at=state.time + schedule["duration_seconds"],
                  expected_outputs={str(gid): n}, reserve_quantity=maximum, expense=schedule["expense"],
                  cost={"coins": schedule["amount"]})
    result = state.step(move, elapsed=schedule["duration_seconds"], token=token, category=None)
    if not result or not result.put("raw", gid, n, maximum):
        return None
    result.materials += schedule["expense"]
    result.power -= power
    result.used |= {("worker", str(uid)) for uid in worker_ids}
    return result


def quest_credit(state, op):
    """Only grant a forecast when the next observed increment suffices."""
    ctx = state.context
    if "claim_task" not in ctx.capabilities or not ctx.leveling:
        return state
    for qid, entry in ctx.active.items():
        q = lookup(ctx.catalog["quests"], qid)
        if (not q or q["operation"] != op or ("credit", qid) in state.used
                or q["required_level"] > ctx.level):
            continue
        progress = number(entry.get("progress"), None)
        if progress is None or progress >= q["target"]:
            continue
        moves = [x for x in state.actions if x["operation"] == op]
        if q.get("room_id"):
            moves = [m for m in moves if m.get("room_id") == q["room_id"]]
        if sum(m.get("count", 1) for m in moves) + progress < q["target"]:
            continue
        state.used |= {("credit", qid)}
        state.xp += q["xp"]
        state.tickets += q["tickets"]
        state.actions = (*state.actions[:-1], {**state.actions[-1], "expected_quest_id": qid,
                                             "expected_reward": reward(q)})
    return state


def personnel(ctx, state, needed):
    """Request only a measured gap. Capture never credits hypothetical arrivals."""
    s = ctx.s
    if not positive(needed):
        return
    beds, population = s.get("admission_limit", s.get("beds")), number(s.get("population"), None)
    if not positive(beds) or population is None or population >= beds:
        ctx.reject("beds", "床位不足或尚未核实在监人数")
        return
    if s.get("at_base") is not True and not (
        state.city != s.get("city") and state.city in ("云岫桥", "云岫桥基地")
    ):
        ctx.reject("admission_city", "直接办理入住需先核实停靠云岫桥")
        return
    count = number(s.get("waiting_count"), None)
    if count is None:
        return
    if count:
        choices = []
        for person in s.get("candidates") or ():
            profile = lookup(ctx.catalog["people"], person.get("id"))
            if (profile and person.get("uid") and person.get("state") in ("waiting", "available", "idle")
                    and not person.get("sick") and not person.get("confined")):
                choices.append((profile["daily_cost"], str(person["uid"])))
        choices.sort()
        take = min(needed, beds - population, count, len(choices))
        if not take or (not s.get("selective_admission") and take < count):
            ctx.reject("admission_count", "候补身份不完整或一键入住会超出实际岗位缺口")
            return
        fee = sum(cost for cost, _ in choices[:take])
        if number(s.get("balance")) < number(s.get("daily_cost")) + fee:
            ctx.reject("bond", "保证金不足以承担新增人员日费")
            return
        candidate = state.step(action("admit", count=take, uids=[uid for _, uid in choices[:take]], daily_fee=fee))
        if candidate:
            candidate.operating += fee
            yield quest_credit(candidate, "admit")
        return
    for row in s.get("capture_routes") or ():
        if (row.get("sweepable") is not True or row.get("humanoid") is not True
                or not row.get("route_id") or not positive(row.get("clarity")) or not positive(row.get("warrants"))
                or number(row.get("coins"), None) is None or row.get("unlocked") is False):
            continue
        move = action("capture", route_id=row["route_id"], sweeps=1, warrants=row["warrants"],
                      cost={k: row[k] for k in ("clarity", "warrants", "coins")})
        candidate = state.step(move)
        if candidate:
            yield candidate
