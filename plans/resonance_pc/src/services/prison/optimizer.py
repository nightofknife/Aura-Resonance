"""Deterministic search over paid investments and bounded delivery choices."""
from __future__ import annotations

from collections import Counter
from fractions import Fraction

from .areas import OPERATIONS as AREA_OPS, QUEST_OPS, expansion
from .catalog import load_catalog
from .model import action, lookup, number, positive, reward, round_cost


def objective(label):
    ctx = label.context
    value = label.net + label.estimated_gain
    tie = (label.committed_batches, -label.spent["fatigue"], -label.spent["tickets"],
           -len(label.actions), -label.time)
    if not ctx.leveling:
        return (value, *tie)
    gap = ctx.gap
    # At the next threshold rescan available quest chains, rewards and gates.
    # Extra paid XP above it must not force a longer route to that milestone.
    points, finish = label.xp, label.time
    for due, xp in ctx.pending_xp:
        if points >= gap:
            break
        points += xp
        finish = max(finish, due)
    # A small ordinary order can prevent a fully supplied weekly contract.
    # Preserve guaranteed overflow from existing stock in this visit only.
    # Paid construction still stops at the next unlock and must be replanned.
    cap = ctx.catalog["levels"].get(str(ctx.cap), {}).get("threshold")
    current = ctx.catalog["levels"].get(str(ctx.level), {}).get("threshold")
    overflow = max(0, label.stock_order_xp - gap)
    if cap is not None and current is not None:
        overflow = min(overflow, max(0, cap - current - number(ctx.s.get("xp")) - gap))
    return (min(points, gap), overflow, -finish if points >= gap else 0, value, *tie)


def room_sequence(ctx, room_id, target):
    if ctx.s.get("allowed_room_ids") is not None and room_id not in ctx.s["allowed_room_ids"]:
        return
    current = lookup(ctx.s.get("rooms"), room_id, {})
    level = number(current.get("level"), None)
    if (level is None or level >= target or current.get("busy") or current.get("collectable")
            or current.get("state") in ("locked", "running", "building", "blocked")
            or number(current.get("finish_at")) > ctx.now or current.get("can_upgrade") is False):
        return
    table = ctx.catalog["rooms"][str(room_id)]["levels"]
    for n in range(level + 1, target + 1):
        row = table[str(n)]
        prior = table.get(str(n - 1), {})
        actual = ctx.research if row["gate"] == "research" else ctx.level
        if actual < row["required_level"] or row.get("materials"):
            ctx.reject(f"gate.{room_id}", f"{room_id} 升至 {n} 级的前置未满足")
            return
        if n == level + 1:
            preview = current.get("preview")
            if preview is not None and any(
                preview.get(k) != v for k, v in (("coins", row["coins"]), ("tickets", row["tickets"]),
                                                 ("target_level", n))
            ):
                ctx.reject(f"preview.{room_id}", f"{room_id} 升级预览与目录不符")
                return
        power = row["power"] - prior.get("power", 0)
        capacity = row["power_limit"] - prior.get("power_limit", 0)
        move = action("upgrade", room_id=room_id, target_level=n, config_id=row["config_id"],
                      duration_seconds=row["duration_seconds"], power_delta=power, capacity_delta=capacity,
                      level_on_submit=row["config_id"] == 87400098 or current.get("level_on_submit") is True,
                      cost={"coins": row["coins"], "tickets": row["tickets"]})
        yield move


def _machine_sequence(ctx, target):
    table = ctx.catalog["machines"]["prison"]
    candidates = []
    for workshop in ctx.s.get("workshops") or ():
        for slot in workshop.get("slots") or ():
            position = (workshop.get("index"), slot.get("row"), slot.get("column"))
            if (slot.get("state") in ("idle", "empty") and not slot.get("collectable")
                    and positive(slot.get("level")) and all(map(positive, position))):
                candidates.append((slot["level"], position))
    if not candidates or max(candidates)[0] >= target:
        return
    level, (index, row, col) = max(candidates)
    for n in range(level + 1, target + 1):
        price = table[str(n)]
        if price.get("materials") or not price["research_level"] or price["research_level"] > ctx.research:
            return
        yield action("upgrade_machine", workshop=index, row=row, column=col, target_level=n,
                     cost={"coins": price["coins"], "tickets": price["tickets"]})


def investments(ctx):
    if not ctx.leveling or "claim_task" not in ctx.capabilities:
        return []
    groups = []
    catalog = ctx.catalog
    level = catalog["levels"].get(str(ctx.level))
    for qid in sorted(ctx.active):
        quest = lookup(catalog["quests"], qid)
        if not quest or quest["required_level"] > ctx.level:
            continue
        op, target = quest["operation"], quest["target"]
        if QUEST_OPS.get(op, op) not in ctx.capabilities:
            continue
        if op in QUEST_OPS:
            proposal = expansion(ctx, quest, ctx.active[qid])
            moves = [proposal] if proposal else []
        elif op == "upgrade":
            moves = list(room_sequence(ctx, quest["room_id"], target))
        elif op == "upgrade_machine":
            moves = list(_machine_sequence(ctx, target))
        elif op == "fleet":
            room = lookup(ctx.s.get("rooms"), 87500021, {})
            tier = lookup(catalog["rooms"]["87500021"]["levels"], room.get("level"), {})
            fees = catalog["rules"]["fleet_prices"]
            if (ctx.s.get("fleet_count") != target - 1 or number(tier.get("fleets")) < target
                    or not 0 < target <= len(fees) or not positive(fees[target - 1])
                    or number(room.get("finish_at")) > ctx.now):
                continue
            moves = [action("fleet", target_level=target, cost={"coins": fees[target - 1]})]
        elif op == "expand" and level:
            kind = quest["kind"]
            current = ctx.s.get(kind + "_limit")
            if not positive(current) or not current < target <= level[kind]:
                continue
            required = target - current
            moves = [action("expand", kind=kind, quantity=required, target_level=target,
                            cost={"coins": catalog["rules"]["per_slot"] * required})]
        else:
            continue
        if not moves or moves[-1]["target_level"] != target:
            continue
        # Only a later re-observation can authorize claiming this projected reward.
        if moves[-1].get("completes_quest", True):
            moves[-1]["expected_quest_id"] = qid
            moves[-1]["expected_reward"] = reward(quest)
        groups.append(moves)
    groups.sort(key=lambda seq: (not any(m.get("capacity_delta", 0) > 0 for m in seq),
                                 sum(m.get("duration_seconds", 0) for m in seq),
                                 seq[0].get("room_id") not in {87500017, 87500018, 87500019, 87500020},
                                 ctx.space.get(seq[0].get("kind"), 0),
                                 -catalog["quests"].get(str(seq[-1].get("expected_quest_id")), {}).get("required_level", 0),
                                 seq[-1].get("expected_quest_id", 0)))
    return groups


def invest(label, sequence):
    current = label
    for move in sequence:
        if move["operation"] == "upgrade":
            if current.power is None or current.power < move["power_delta"]:
                current.context.reject("power", "可用电力不足或未核实")
                return None
            if move["duration_seconds"] and any(
                x["kind"] == "room" and x["finish_at"] > current.time for x in current.context.commitments
            ) and not positive(current.context.s.get("free_construction_slots")):
                current.context.reject("construction", "已有计时建设，尚未确认并行施工空位")
                return None
        if move["operation"] in AREA_OPS and (current.power is None or current.power < move["power"]):
            current.context.reject("power", "当前可用电力不足以扩建该区域")
            return None
        current = current.step(move, category="investment", elapsed=move.get("duration_seconds", 0))
        if current is None:
            return None
        if move["operation"] in AREA_OPS:
            current.power -= move["power"]
        if move["operation"] == "upgrade":
            current.power += move["capacity_delta"] - move["power_delta"]
        if move["operation"] == "expand":
            kind = move["kind"]
            if kind in current.free:
                current.free[kind] += move["quantity"]
    projected = sequence[-1].get("expected_reward", {})
    current.xp += projected.get("xp", 0)
    current.tickets += projected.get("tickets", 0)
    return current


def best_investment(label, groups):
    """Binary inclusion DP with dominance at equal reach, finish and free power."""
    ctx = label.context
    frontier = [label]
    best = label
    for seq in groups:
        outcomes = {}
        for state in frontier:
            if state.xp >= ctx.gap:
                continue
            candidate = invest(state, seq)
            ctx.explored += 1
            if candidate and objective(candidate) > objective(best):
                best = candidate
            for item in (state, candidate):
                if item is None or item.xp >= ctx.gap:
                    continue
                key = (item.xp, item.time, item.power, item.spent["tickets"])
                if key not in outcomes or item.net > outcomes[key].net:
                    outcomes[key] = item
        frontier = list(outcomes.values())
    return best


def capacity_trials(ctx, state):
    """Generate bounded, attributable what-ifs. The caller must rerun actual
    fulfilment and compare with doing nothing before accepting any purchase."""
    if not ctx.demand and not any(r.get("side") == "sell" for r in ctx.s.get("quotes") or ()):
        return
    if "expand" in ctx.capabilities:
        limits = ctx.catalog["levels"][str(ctx.level)]
        for kind in ("raw", "product"):
            n = ctx.shortfalls.get(kind)
            before = number(ctx.s.get(kind + "_limit"))
            if n and before and n + before <= limits[kind]:
                yield [action("expand", kind=kind, quantity=n, target_level=n + before,
                              cost={"coins": n * ctx.catalog["rules"]["per_slot"]})], {}
    if "upgrade" in ctx.capabilities:
        if "production_power" in ctx.reasons and state.power is not None:
            center = 87500012
            level = number(lookup(ctx.s.get("rooms"), center, {}).get("level"))
            if 0 < level < ctx.level and level + 1 <= len(ctx.catalog["rooms"][str(center)]["levels"]):
                sequence = list(room_sequence(ctx, center, level + 1))
                if sequence:
                    yield sequence, {}
        for gate in sorted({row["research_level"] for row in ctx.catalog["recipes"].values()
                            if row["kind"] == "raw" and row["goods_id"] in ctx.demand
                            and ctx.research < row["research_level"] <= ctx.level}):
            sequence = list(room_sequence(ctx, 87500010, gate))
            if sequence and sequence[-1]["target_level"] == gate:
                yield sequence, {"research_level": gate}
    preview = ctx.s.get("train_upgrade") or {}
    target = number(ctx.s.get("train_level")) + 1
    config = lookup(ctx.catalog["machines"]["train"], target)
    if ("upgrade_train" not in ctx.capabilities or not config or target < 2 or not preview.get("verified")
            or preview.get("target_level") != target or preview.get("coins") != config["coins"]
            or preview.get("materials") != config["materials"] or not preview.get("train_recipes")):
        return
    material_cost = 0
    for key, n in config["materials"].items():
        price = number(lookup(ctx.s.get("material_costs"), key), None)
        if number(lookup(ctx.s.get("materials"), key)) < n or price is None:
            return
        material_cost += price * n
    move = action("upgrade_train", target_level=target, machine_id=config["id"],
                  materials=config["materials"], material_cost=material_cost,
                  cost={"coins": config["coins"], "tickets": config["tickets"]})
    yield [move], {"train_level": target, "train_recipes": preview["train_recipes"]}


def train_subsets(order_ids, *, tier, unit_costs, daily_cost=0, buy_books=(), catalog=None):
    """Exhaustive offline reference for one fixed train tier and at most 8 slots.

    This oracle assumes all inputs available, returns exact requirements, and
    prices each input only once after pooling integer batches. It does not
    authorize actual operations or treat normal prices as paid stock costs.
    """
    data = catalog or load_catalog()
    if len(order_ids) > 8 or tier not in (1, 2, 3):
        raise ValueError("一次仅比较同一档位的至多八单")
    orders = [data["orders"][str(i)] for i in order_ids]
    choices = {}
    for fid, row in data["train"].items():
        if row["tier"] == tier and not row["conflict"]:
            if row["goods_id"] in choices:
                raise ValueError(f"车载档位不唯一 {fid}")
            choices[row["goods_id"]] = row
    result = []
    for mask in range(1 << len(orders)):
        chosen = [row for i, row in enumerate(orders) if mask & (1 << i)]
        needs, inputs, batches, surplus = Counter(), Counter(), {}, {}
        for row in chosen:
            needs[row["goods_id"]] += row["required"]
        fatigue = investment = tickets = 0
        for gid, amount in needs.items():
            if gid not in choices:
                raise ValueError(f"物品 {gid} 无可核实的第 {tier} 档")
            formula = choices[gid]
            size = formula["minimum"]
            n = batches[gid] = (amount + size - 1) // size
            surplus[gid] = n * size - amount
            fatigue += n * formula["fatigue"]
            for item, qty in formula["inputs"].items():
                inputs[int(item)] += qty * n
            if gid in buy_books:
                book = formula["blueprint"]
                investment += book["coins"]
                tickets += book["tickets"]
        cost = 0
        for gid, n in inputs.items():
            price = lookup(unit_costs, gid)
            if price is None or Fraction(str(price)) < 0:
                raise ValueError(f"材料 {gid} 缺少可信到仓价")
            cost += round_cost(Fraction(str(price)) * n)
        gross = sum(r["coins"] for r in chosen)
        result.append({"mask": mask, "gross": gross, "xp": sum(r["xp"] for r in chosen),
                       "tickets": sum(r["tickets"] for r in chosen), "fatigue": fatigue, "materials": cost,
                       "investment": investment, "ticket_cost": tickets, "inputs": dict(inputs),
                       "batches": batches, "surplus": surplus, "net": gross - cost - investment - daily_cost})
    return result


def best_subset(rows, *, fatigue, available=None, xp_needed=0, ticket_limit=None, coin_limit=None):
    feasible = (
        row for row in rows if row["fatigue"] <= fatigue
        and (ticket_limit is None or row["ticket_cost"] <= ticket_limit)
        and (coin_limit is None or row["investment"] <= coin_limit)
        and all(row["inputs"].get(gid, 0) <= limit for gid, limit in (available or {}).items())
    )
    return max(feasible, key=lambda row: (min(xp_needed, row["xp"]), row["net"], -row["fatigue"], -row["mask"]))
