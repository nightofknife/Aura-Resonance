"""Read-only alternatives. Static listings are leads, never spending authority."""
from __future__ import annotations

from collections import Counter
from itertools import permutations, product
from math import ceil, gcd

from ..resonance_pc_trade_settlement import settle_amounts
from .model import Context, Label, lookup, number, positive
from .supply import Supply, city_name, matrix_fatigue, quantity, restock_bound

BASE = "云岫桥基地"


def _market(ctx, supply, gid, n):
    origin = ctx.s.get("city")
    listings = {city_name(r["city"]): r for r in ctx.catalog["market"].values() if r["goods_id"] == gid}
    quotes = {city_name(r["city"]): r for r in supply.quotes if r["goods_id"] == gid and r.get("side") == "buy"}
    rows = []
    for city in sorted(listings.keys() | quotes.keys()):
        ref, quote = listings.get(city, {}), quotes.get(city)
        available = quote["quantity"] if quote else None
        amount = None
        if quote and number(quote.get("buy_tax_bps"), 10001) <= 10000 and available >= n:
            amount = settle_amounts(quote["unit_price"] * n, 0, quote["buy_tax_bps"], 0).buy_total
        per_visit = available if quote else ref.get("quantity")
        lower = restock_bound(origin, city, n, per_visit, ctx.s.get("return_city"))
        if lower:
            lower.update(verified=bool(quote and quote.get("restock_on_return") is True
                                       and quote.get("restock_quantity") == per_visit),
                         within_fatigue=lower["movement_minimum"] <= ctx.budget["fatigue"])
        rows.append({"city": city, "goods_id": gid, "needed": n, "available": available,
                     "reference_quantity": ref.get("quantity"), "reference_unit_price": ref.get("price"),
                     "unit_price": quote["unit_price"] if quote else None, "purchase_total": amount,
                     "expires_at": quote["expires_at"] if quote else None,
                     "matrix_fatigue": matrix_fatigue(origin, city),
                     "if_restocked": lower,
                     "evidence": "verified_quote" if quote else "static_listing"})
    return rows


def _materials(ctx, state, supply, inputs, operation):
    result = []
    for gid, qty in inputs.items():
        gid = int(gid)
        available = quantity(state, gid, ctx.sources(operation))
        missing = max(0, qty - available)
        result.append({"goods_id": gid, "name": ctx.catalog["goods"][str(gid)]["name"],
                       "required": qty, "available": available, "missing": missing,
                       "market": _market(ctx, supply, gid, missing) if missing else []})
    return result


def _train(ctx, state, supply, gid, needed):
    if not needed:
        return []
    rows = []
    for key, recipe in ctx.catalog["train"].items():
        if recipe["goods_id"] != gid or recipe["tier"] > number(ctx.s.get("train_level")):
            continue
        n = ceil(needed / recipe["minimum"])
        charge = n * recipe["fatigue"]
        inputs = {k: v * n for k, v in recipe["inputs"].items()}
        rows.append({"formula_id": int(key), "tier": recipe["tier"], "batches": n,
                     "minimum": recipe["minimum"] * n, "fatigue": charge,
                     "within_fatigue": charge <= ctx.budget["fatigue"],
                     "available": any(fid == int(key) for fid, _ in supply.train[gid]) and int(key) in supply.available,
                     "blueprint": recipe["blueprint"], "inputs": _materials(ctx, state, supply, inputs, "manufacture")})
    return rows


def _progress(ctx, operation, pending=0):
    goals = []
    for qid, active in ctx.active.items():
        quest = lookup(ctx.catalog["quests"], qid)
        progress = number(active.get("progress"), None)
        if quest and quest["operation"] == operation and progress is not None and progress + pending < quest["target"]:
            goals.append({"quest_id": qid, "progress": progress, "target": quest["target"],
                          "pending": pending, "remaining": quest["target"] - progress - pending, "xp": quest["xp"]})
    return goals


def outlook(ctx, state, supply):
    """Expose enough information for an operator to verify the next source."""
    orders, starters = [], []
    progress = _progress(ctx, "deliver")
    for observed in ctx.s.get("orders") or ():
        oid = observed.get("id")
        row = lookup(ctx.catalog["orders"], oid)
        if (not row or observed.get("goods_id") != row["goods_id"]
                or observed.get("required") != row["required"] or row["goods_id"] not in ctx.demand):
            continue
        gid = row["goods_id"]
        short = max(0, row["required"] - quantity(state, gid, ctx.sources("deliver")))
        orders.append({
            "kind": "order", "order_id": oid, "index": observed.get("index"), "goods_id": gid,
            "name": ctx.catalog["goods"][str(gid)]["name"], "required": row["required"], "missing": short,
            "coins": row["coins"], "xp": row["xp"], "quest_xp": sum(g["xp"] for g in progress if g["remaining"] == 1),
            "market": _market(ctx, supply, gid, short) if short else [],
            "train": _train(ctx, state, supply, gid, short),
        })
    # Collecting one 2/4/8-hour slot advances the quest once. A job already
    # in progress can cover the gap, but earns no XP until the reward is seen.
    pending = sum(len(jobs) for jobs in supply.incoming.values())
    tasks = _progress(ctx, "schedule", pending) if ctx.leveling and "claim_task" in ctx.capabilities else []
    slots = sum(positive(slot.get("level")) and slot.get("state") == "empty" and not slot.get("uid")
                for w in ctx.s.get("workshops") or () for slot in w.get("slots") or ())
    for gid, (rid, recipe) in supply.recipes.items():
        if recipe["kind"] != "product" or rid not in supply.unlocked:
            continue
        if not tasks:
            required = ctx.demand.get(gid, 0)
            held = quantity(state, gid, ctx.sources("deliver"))
            if required <= held + sum(n for _, n in supply.incoming.get(gid, ())):
                continue
        cycles = min(recipe["cycles"])
        n, duration = recipe["quantity"] * cycles, recipe["period_seconds"] * cycles
        if "product" not in state.free or state.power is None or state.power < recipe["power"]:
            continue
        space_gap = max(0, n * 2 - state.free["product"])
        if space_gap and ("withdraw" not in ctx.capabilities or ctx.s.get("at_base") is not True
                          or state.inventory["product", gid] < space_gap
                          or state.free.get("train", 0) < ctx.slots("train", gid, space_gap)):
            continue
        inputs = {key: value * cycles for key, value in recipe["inputs"].items()}
        materials = _materials(ctx, state, supply, inputs, "schedule")
        # Favour a recipe with a single known nearby source over a speculative
        # chain. This is a setup choice only, never an award of quest XP.
        local = all(not r["missing"] or any(quote["city"] == BASE for quote in r["market"]) for r in materials)
        nominal = sum(ctx.catalog["goods"][k]["price"] * v for k, v in inputs.items())
        starters.append({"kind": "workshop", "recipe_id": rid, "goods_id": gid,
                         "name": ctx.catalog["goods"][str(gid)]["name"], "duration_seconds": duration,
                         "output": n, "materials": materials, "local_sources": local, "space_gap": space_gap,
                         "reference_material_total": nominal, "train": _train(ctx, state, supply, gid, n)})
    starters.sort(key=lambda r: (not r["local_sources"], r["reference_material_total"], r["recipe_id"]))
    active = sum(p.get("state") == "idle" and not p.get("sick") and not p.get("confined")
                 and not p.get("leader") and not p.get("backup") and not p.get("busy")
                 and number(p.get("leave_at")) > ctx.now + (starters[0]["duration_seconds"] if starters else 0)
                 for p in ctx.s.get("people") or ())
    # A worker already at an idle machine is listed as "working" in the
    # personnel view. Reuse the same eligibility test as real scheduling.
    needed = min(slots, 1) if starters else 0
    if needed and not active:
        from .dispatch import available_slots

        if any(available_slots(state, ctx.catalog["recipes"][str(r["recipe_id"])], r["duration_seconds"])
               for r in starters[:3]):
            needed = 0
    staffing = {"open_slots": slots, "idle": active, "waiting": ctx.s.get("waiting_count"),
                "needed": max(0, needed - active), "production_goals": tasks,
                "admission_goals": _progress(ctx, "admit"), "capture_goals": _progress(ctx, "capture")}
    return orders + starters[:3], staffing


def _in_production(ctx, gid):
    """Guaranteed base still at a machine. Never count a forecast as stock."""
    from .valuation import incoming_products
    # A partial advisory replay can lack a roster. Suppress duplicate
    # provisioning for known jobs, without using them as cash or sellable stock.
    supplies = incoming_products(ctx, for_sourcing=True).get(gid, ())
    return sum(n for _, n in supplies), max((t for t, _ in supplies), default=None)


def _hours(recipe, shortage, slots):
    """Find a short parallel programme, favour two or three occupied machines
    over a separate employee for every two-hour fragment."""
    if shortage <= 0:
        return []
    counts = sorted(recipe["cycles"], reverse=True)
    cycles = ceil(shortage / (recipe["quantity"] * counts[-1])) * counts[-1]
    capacity = max(1, min(slots, 3))
    options = []
    for longest in counts:
        remaining, jobs = cycles, []
        for n in counts:
            if n <= longest:
                jobs.extend([n] * (remaining // n))
                remaining %= n
        if not remaining:
            loads = [0] * capacity
            for n in jobs:
                j = loads.index(min(loads))
                loads[j] += n
            options.append((max(loads), len(jobs), jobs))
    _, _, jobs = min(options)
    return [n * recipe["period_seconds"] // 3600 for n in jobs]


def _route(ctx, places, base):
    origin = city_name(ctx.s.get("city"))
    destinations = set(places)
    destinations.discard(origin)
    if base:
        destinations.discard(BASE)
    rates = {(city_name(r.get("origin")), city_name(r.get("city"))): r
             for r in ctx.s.get("travel_routes") or () if isinstance(r, dict)}
    choices = []
    for path in permutations(sorted(destinations)):
        if base and (path or origin != BASE):
            path = (*path, BASE)
        fuel, fee, seconds, verified, city = 0, 0, 0, True, origin
        for destination in path:
            leg = rates.get((city, destination), {})
            cost = leg.get("fatigue", matrix_fatigue(city, destination))
            if not positive(cost) or leg.get("available") is False:
                break
            verified &= bool(leg and positive(leg.get("duration_seconds")) and number(leg.get("coins"), None) is not None)
            fuel += cost + number(leg.get("extra_fatigue"))
            fee += number(leg.get("coins"))
            seconds += number(leg.get("duration_seconds"))
            city = destination
        else:
            choices.append((fuel, fee, seconds, not verified, path))
    return min(choices) if choices else None


def _purchase_options(ctx, supply, missing):
    if not missing:
        yield []
        return
    sources = [_market(ctx, supply, gid, n) for gid, n in sorted(missing.items())]
    if not all(sources):
        return
    for combination in product(*sources):
        yield [dict(r, quantity=r["needed"], name=ctx.catalog["goods"][str(r["goods_id"])]["name"])
               for r in combination]


def _route_variants(ctx, state, supply, order, recipe_id, recipe, train):
    gid = order["goods_id"]
    pending, finish = _in_production(ctx, gid)
    ready = quantity(state, gid, ctx.sources("deliver"))
    need = max(0, order["required"] - pending - ready)
    fid, formula = train
    if not need:
        if pending and ready < order["required"]:
            yield {"order_id": order["id"], "index": order["index"], "goods_id": gid, "required": order["required"],
                   "route": [], "purchases": [], "travel_fatigue": 0, "production_fatigue": 0, "fatigue": 0,
                   "formula_id": fid, "batches": 0, "recipe_id": recipe_id, "workshop_hours": [],
                   "workers": 0, "worker_gap": 0, "blueprint": recipe["blueprint"], "investment": 0, "tickets": 0,
                   "inputs": {}, "train_inputs": {}, "workshop_inputs": {}, "train_output": 0, "workshop_output": 0,
                   "direct": 0, "owned": ready, "pending": pending, "finish_at": finish,
                   "guaranteed_total": ready + pending, "reference_material_total": 0, "travel_seconds": 0,
                   "travel_cost": 0, "estimated_net": None, "blockers": ["等待已有生产入库，无需重复备料"],
                   "preview_only": True}
        return
    book = recipe["blueprint"]
    learned = recipe_id in supply.unlocked or fid in supply.available or book.get("basic")
    if not learned and not book.get("commodity_id"):
        return
    if not learned and (book["research_level"] > ctx.research or book["tickets"] > ctx.budget["tickets"]):
        return
    investment = 0 if learned else book["coins"]
    if investment > ctx.budget["coins"]:
        return
    worker_slots = [slot for w in ctx.s.get("workshops") or () for slot in w.get("slots") or ()
                    if positive(slot.get("level")) and slot.get("state") in ("empty", "idle")
                    and not slot.get("ill") and not slot.get("event")]
    available = sum(p.get("state") == "idle" for p in ctx.s.get("people") or ())
    available += sum(bool(slot.get("uid")) for slot in worker_slots)
    # Compare manufacturing everything with buying the amount that removes
    # one or more whole batches. Respect observed purchase caps independently.
    sizes = gcd(min(recipe["cycles"]) * recipe["quantity"], formula["minimum"])
    amounts = {0}
    for source in _market(ctx, supply, gid, need):
        n = source["available"] if source["available"] is not None else source["reference_quantity"]
        maximum = min(need, number(n))
        effective = maximum - (maximum - need) % sizes
        if 0 < effective < need:
            amounts.add(effective)
    result = {}
    cache = {}
    for direct in sorted(amounts):
        remaining = need - direct
        most = min(ceil(remaining / formula["minimum"]), ctx.budget["fatigue"] // formula["fatigue"])
        for n in range(most, -1, -1):
            train_qty = n * formula["minimum"]
            slots = min(len(worker_slots), available or 3)
            hours = _hours(recipe, remaining - train_qty, slots)
            cycles = sum(hours) * 3600 // recipe["period_seconds"]
            train_fatigue = n * formula["fatigue"]
            onboard = {k: v * n for k, v in formula["inputs"].items() if n}
            plant = {k: v * cycles for k, v in recipe["inputs"].items() if cycles}
            ingredients = Counter({int(k): v for k, v in onboard.items()})
            ingredients.update({int(k): v for k, v in plant.items()})
            missing, stock_value = {}, 0
            uncertain = False
            for item, amount in ingredients.items():
                for wh in ("train", "raw", "product"):
                    count = min(amount, state.inventory[wh, item])
                    value = ctx.cost_of((wh, item), count)
                    uncertain |= value is None
                    stock_value += value or 0
                    amount -= count
                if amount:
                    missing[item] = amount
            if direct:
                missing[gid] = direct
            for purchases in _purchase_options(ctx, supply, missing):
                cities = tuple(sorted({r["city"] for r in purchases}))
                route_key = cities, bool(hours)
                if route_key not in cache:
                    cache[route_key] = _route(ctx, cities, bool(hours))
                movement = cache[route_key]
                if not movement or movement[0] + train_fatigue > ctx.budget["fatigue"]:
                    continue
                travel_fatigue, fee, seconds, estimated, path = movement
                if any(r["available"] is not None and r["available"] < r["quantity"] for r in purchases):
                    continue
                if sum(r["quantity"] for r in purchases) > state.free.get("train", 0):
                    continue
                purchases.sort(key=lambda r: path.index(r["city"]) if r["city"] in path else -1)
                paid = sum(r["purchase_total"] or 0 for r in purchases)
                nominal = sum((r["reference_unit_price"] or r["unit_price"]) * r["quantity"] for r in purchases)
                if paid + investment + fee > ctx.budget["coins"]:
                    continue
                workers = min(slots, len(hours), 3)
                blockers = []
                if estimated:
                    blockers.append("部分行车费用与时长需按到站复核")
                if any(r["purchase_total"] is None for r in purchases):
                    blockers.append("需确认各站含税价格与实际可买量")
                if any(r["city"] != city_name(ctx.s.get("city")) and r["expires_at"]
                       and r["expires_at"] <= ctx.now + seconds for r in purchases):
                    blockers.append("到站时重新核实过期报价")
                if n and fid not in supply.available:
                    blockers.append("需确认车载机档位、核心和图纸")
                if not learned:
                    blockers.append("需确认研发兑换及图纸生效")
                if hours and (not workers or available < workers):
                    blockers.append("需先补足实际可上岗人员")
                if hours and (state.power is None or state.power < recipe["power"] * workers):
                    blockers.append("需确认工位峰值电力")
                if uncertain or ready or pending:
                    blockers.append("核对已有货物及在制品批次成本")
                workshop_qty = cycles * recipe["quantity"]
                if workshop_qty > state.free.get("product", 0):
                    blockers.append("成品仓需按实际产出分批转运")
                max_train = n * (formula["maximum"] + sum(row["numMax"] for row in formula["added"]))
                if sum(r["quantity"] for r in purchases) + max_train > state.free.get("train", 0):
                    blockers.append("核对列车制造期间峰值仓容")
                result_key = (path, direct)
                candidate = {
                    "order_id": order["id"], "index": order["index"], "goods_id": gid, "required": order["required"],
                    "route": list(path), "purchases": purchases, "travel_fatigue": travel_fatigue,
                    "production_fatigue": train_fatigue, "fatigue": travel_fatigue + train_fatigue,
                    "formula_id": fid, "batches": n, "recipe_id": recipe_id, "workshop_hours": hours,
                    "workers": workers, "worker_gap": max(0, workers - available), "blueprint": book,
                    "investment": investment, "tickets": 0 if learned else book["tickets"],
                    "inputs": {str(i): v for i, v in ingredients.items()}, "train_inputs": onboard,
                    "workshop_inputs": plant, "train_output": train_qty,
                    "workshop_output": workshop_qty, "direct": direct, "owned": ready, "pending": pending,
                    "finish_at": finish, "guaranteed_total": ready + pending + direct + train_qty + workshop_qty,
                    "reference_material_total": nominal, "travel_seconds": seconds, "travel_cost": fee,
                    "estimated_net": None if blockers else (order["coins"] - investment - paid - stock_value
                                                             - fee - number(ctx.s.get("daily_cost"))),
                    "blockers": blockers, "preview_only": True,
                }
                if result_key not in result or sum(hours) < sum(result[result_key]["workshop_hours"]):
                    result[result_key] = candidate
    yield from result.values()


def supply_routes(snapshot, *, budget):
    """Advisory multi-stop candidates. Never authorise a purchase from this
    output. Re-evaluate the ordinary plan after each actual arrival or receipt."""
    ctx = Context(snapshot, budget)
    return mixed_routes(ctx, Label.start(ctx), Supply(ctx))


def mixed_routes(ctx, state, supply):
    snapshot = ctx.s
    choices = []
    for row in snapshot.get("orders") or ():
        order = lookup(ctx.catalog["orders"], row.get("id"))
        if (not order or row.get("state") not in ("insufficient", "active", "available")
                or row.get("goods_id") != order["goods_id"] or row.get("required") != order["required"]
                or order["goods_id"] not in supply.recipes):
            continue
        rid, recipe = supply.recipes[order["goods_id"]]
        if recipe["kind"] != "product":
            continue
        for key, train in ctx.catalog["train"].items():
            if (train["goods_id"] == order["goods_id"] and not train["conflict"]
                    and train["tier"] <= number(snapshot.get("train_level"))):
                choices.extend(_route_variants(ctx, state, supply, {**row, **order}, rid, recipe, (int(key), train)))
    choices.sort(key=lambda r: (bool(r["blockers"]), len(r["route"]), sum(r["workshop_hours"]),
                                r["investment"] + r["reference_material_total"], r["fatigue"]))
    unique = {}
    for row in choices:
        key = (row["order_id"], tuple(row["route"]), row["direct"], row["batches"] and row["formula_id"])
        unique.setdefault(key, row)
    return list(unique.values())
