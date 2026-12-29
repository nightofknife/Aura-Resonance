"""Backward material search with explicit stock, route and work transitions."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
from functools import lru_cache
import json
from math import ceil

from ..resonance_pc_trade_settlement import settle_amounts
from .catalog import DEFAULT_PATH
from .valuation import incoming_products, reserve_for_orders
from .dispatch import available_slots, personnel, plan_raw, plan_work, quest_credit, revisit_workshop
from .model import action, lookup, number, positive
from .optimizer import objective


def city_name(value):
    return {"7号自由港": "七号自由港", "云岫桥": "云岫桥基地"}.get(value, value)


@lru_cache(maxsize=1)
def _matrix():
    path = DEFAULT_PATH.with_name("city_travel_fatigue.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    return {v: k for k, v in data["cities"].items()}, data["costs"]


def matrix_fatigue(origin, destination):
    cities, matrix = _matrix()
    return matrix.get(cities.get(city_name(origin)), {}).get(cities.get(city_name(destination)))


def restock_bound(origin, destination, needed, per_visit, end=None):
    """Fatigue lower bound only, conditional on confirmed replenishment.

    The matrix covers a lower bound on movement, never actual stock, vehicle
    expenses, negotiated purchases or a train already under way.
    """
    if not positive(per_visit) or not positive(needed):
        return None
    inbound = matrix_fatigue(origin, destination)
    outbound = matrix_fatigue(destination, end) if end else 0
    if inbound is None or outbound is None:
        return None
    loops = []
    for via in _matrix()[0]:
        a, b = matrix_fatigue(destination, via), matrix_fatigue(via, destination)
        if a and b:
            loops.append((a + b, via))
    if not loops:
        return None
    fuel, city = min(loops)
    visits = ceil(needed / per_visit)
    return {"visits": visits, "via": city, "loop_fatigue": fuel,
            "movement_minimum": inbound + fuel * (visits - 1) + outbound}


def quantity(state, gid, warehouses):
    return sum(state.inventory[w, gid] for w in warehouses)


def _depart(state, route):
    if city_name(route.get("origin")) != city_name(state.city) or not route.get("city") or route.get("available") is False:
        return None
    fatigue = route.get("fatigue")
    if fatigue is None and route.get("base_verified") is True:
        fatigue = matrix_fatigue(state.city, route["city"])
    if (not positive(fatigue) or number(route.get("coins"), None) is None
            or not positive(route.get("duration_seconds"))):
        return None
    cost = {"fatigue": fatigue + number(route.get("extra_fatigue")), "coins": route["coins"]}
    move = action("travel", origin=state.city, city=route["city"], duration_seconds=route["duration_seconds"],
                  cost=cost)
    result = state.step(move, elapsed=route["duration_seconds"])
    if result:
        result.city = route["city"]
    return result


def _paths(state, city, revisit):
    """Prune equivalent movements before branching on order combinations."""
    ctx = state.context
    if not hasattr(ctx, "travel_paths"):
        ctx.travel_paths = {}
        ctx.edges = defaultdict(list)
        for route in ctx.s.get("travel_routes") or ctx.s.get("routes") or ():
            if (not isinstance(route, dict) or not route.get("origin") or not route.get("city")
                    or route.get("available") is False):
                continue
            ctx.edges[city_name(route["origin"])].append(route)
    origin, destination = city_name(state.city), city_name(city)
    key = origin, destination, revisit
    if key in ctx.travel_paths:
        return ctx.travel_paths[key]
    candidates = []
    for first in ctx.edges.get(origin, ()):
        via = city_name(first["city"])
        if via == destination:
            if not revisit:
                candidates.append((first,))
        elif via != origin:
            candidates.extend((first, second) for second in ctx.edges.get(via, ())
                              if city_name(second.get("city")) == destination)
    frontier = []
    for legs in candidates:
        amounts = []
        for route in legs:
            fuel = route.get("fatigue")
            if fuel is None and route.get("base_verified") is True:
                fuel = matrix_fatigue(route["origin"], route["city"])
            if (not positive(fuel) or number(route.get("coins"), None) is None
                    or not positive(route.get("duration_seconds"))):
                break
            amounts.append((fuel + number(route.get("extra_fatigue")), route["coins"], route["duration_seconds"]))
        if len(amounts) != len(legs):
            continue
        score = (*map(sum, zip(*amounts)), len(legs))
        if any(all(a <= b for a, b in zip(existing, score)) for existing, _ in frontier):
            continue
        frontier = [(old, path) for old, path in frontier if not all(a <= b for a, b in zip(score, old))]
        frontier.append((score, legs))
    ctx.travel_paths[key] = [legs for _, legs in frontier]
    return ctx.travel_paths[key]


def travel(state, city, *, revisit=False):
    if not revisit and city and city_name(city) == city_name(state.city):
        yield state
        return
    if not city or not state.city or "travel" not in state.context.capabilities:
        return
    # Only verified, reachable legs can be used. The matrix alone is not
    # authority for a trip, nor evidence that a price will still be offered.
    for path in _paths(state, city, revisit):
        candidate = state
        for route in path:
            candidate = _depart(candidate, route)
            if candidate is None:
                break
        if candidate:
            yield candidate


def _quote_valid(row, now):
    return (positive(row.get("goods_id")) and row.get("city") and positive(row.get("unit_price"))
            and number(row.get("quantity"), None) is not None and positive(now) and number(row.get("expires_at")) > now
            and row.get("currency", "coins") == "coins" and row.get("verified") is not False
            and not row.get("banned") and row.get("reputation") is not False and row.get("quest") is not False
            and number(row.get("negotiation_fatigue", 0), None) is not None)


def _quote_room(state, row):
    return row["quantity"] - sum(
        step["quantity"] for step in state.actions if step["operation"] == row["side"]
        and step["goods_id"] == row["goods_id"] and city_name(step["city"]) == city_name(row["city"])
        and step.get("stock_epoch") == row.get("stock_epoch")
    )


def _market_windows(state, quote):
    """Only a verified station reset or timed replenishment creates new stock.

    The per-visit stock index is local to this forecast. Following each actual
    transaction the live list and available quantity replace it.
    """
    city = city_name(quote["city"])
    returns = quote.get("restock_on_return") is True and positive(quote.get("restock_quantity"))
    timed = [r for r in quote.get("restocks") or ()
             if r.get("verified") is True and positive(r.get("available_at")) and positive(r.get("quantity"))
             and positive(r.get("unit_price")) and number(r.get("buy_tax_bps"), None) is not None
             and number(r.get("expires_at")) > r["available_at"]]
    if returns and timed:
        state.context.reject("restock_conflict", "返站补货与定时补货同时出现，需先确认库存刷新口径")
        return
    if returns:
        arrivals = sum(m["operation"] == "travel" and city_name(m["city"]) == city for m in state.actions)
        origin_is_here = city_name(state.context.s.get("city")) == city
        epoch = max(0, arrivals - int(not origin_is_here and quote["quantity"] > 0))
        if epoch:
            quote = {**quote, "stock_epoch": epoch, "quantity": quote["restock_quantity"],
                     "unit_price": quote.get("restock_unit_price", quote["unit_price"])}
        if _quote_room(state, quote) > 0:
            yield state, quote
            return
        for loop in travel(state, city, revisit=True):
            if loop.time >= quote["expires_at"]:
                continue
            yield loop, {**quote, "stock_epoch": epoch + 1, "quantity": quote["restock_quantity"],
                         "unit_price": quote.get("restock_unit_price", quote["unit_price"])}
        return
    if _quote_room(state, quote) > 0 and not any(r["available_at"] <= state.time for r in timed):
        yield state, quote
    for row in sorted(timed, key=lambda r: r["available_at"]):
        due = max(row["available_at"], state.time)
        if (due >= row["expires_at"] or due > state.context.horizon
                or any(row["available_at"] < r["available_at"] <= due for r in timed)):
            continue
        current = {**quote, **{k: row[k] for k in ("quantity", "unit_price", "buy_tax_bps", "expires_at")},
                   "stock_epoch": row["available_at"]}
        if _quote_room(state, current) > 0:
            yield replace(state, time=due), current


def _trade(state, row, n):
    if (not _quote_valid(row, state.time) or n <= 0 or n > _quote_room(state, row)
            or city_name(row["city"]) != city_name(state.city)):
        return None
    gid, side, price = row["goods_id"], row["side"], row["unit_price"]
    bps = number(row.get(side + "_tax_bps"), None)
    if bps is None or bps > 10000:
        return None
    fields = dict(goods_id=gid, quantity=n, unit_price=price, city=state.city, expires_at=row["expires_at"])
    if row.get("stock_epoch") is not None:
        fields["stock_epoch"] = row["stock_epoch"]
    fatigue = number(row.get("negotiation_fatigue"))
    if side == "buy":
        settlement = settle_amounts(price * n, 0, bps, 0)
        move = action("buy", **fields, outputs={str(gid): n}, buy_tax=settlement.buy_tax,
                      cost={"coins": settlement.buy_total, "fatigue": fatigue})
        candidate = state.step(move, category="materials")
        if candidate and candidate.put("train", gid, n):
            return candidate
    if side == "sell":
        if row.get("projection"):
            # A board price for a product we do not carry is only a forecast.
            # A real receipt for new stock must precede a trade at this price.
            added = state.inventory["train", gid] - state.context.stock["train", gid] + state.initial_used["train", gid]
            if added < n:
                return None
            fields["projection"] = True
        basis = number(row.get("tax_basis"), None)
        if basis is None and bps:
            return None
        settlement = settle_amounts((basis or 0) * n, price * n, 0, bps)
        move = action("sell", **fields, inputs={str(gid): n}, sell_tax=settlement.sell_tax,
                      reward={"coins": settlement.sell_total, "tickets": 0, "xp": 0}, cost={"fatigue": fatigue})
        candidate = state.step(move)
        if candidate and candidate.take(("train",), gid, n):
            return candidate
    return None


def _relocate(state, gid, needed, destinations):
    from .transit import arrivals

    yield from arrivals(state, gid, needed, destinations)
    at_base = (state.context.s.get("at_base") is True if state.city == state.context.s.get("city")
               else city_name(state.city) == "云岫桥基地")
    if at_base and not state.context.s.get("moving"):
        for source, target, op in (("raw", "train", "withdraw"), ("product", "train", "withdraw"),
                                   ("train", "raw", "deposit"), ("train", "product", "deposit")):
            if source in destinations or target not in destinations or state.inventory[source, gid] < needed:
                continue
            move = action(op, goods_id=gid, quantity=needed, source=source, destination=target,
                          inputs={str(gid): needed}, outputs={str(gid): needed})
            candidate = state.step(move)
            if candidate and candidate.transfer(source, target, gid, needed):
                yield candidate
    for route in state.context.s.get("transfer_routes") or ():
        source, target = route.get("source"), route.get("destination")
        if ("receive" not in state.context.capabilities or not route.get("uid")
                or not route.get("route_id") or source in destinations or target not in destinations
                or route.get("unlocked") is not True or not route.get("fleet_uid")
                or route.get("available") is not True or state.inventory[source, gid] < needed
                or number(route.get("capacity")) < needed or not positive(route.get("duration_seconds"))
                or number(route.get("unit_cost"), None) is None):
            continue
        move = action("dispatch", uid=route["uid"], goods_id=gid, quantity=needed, source=source, destination=target,
                      route_id=route["route_id"], fleet_uid=route["fleet_uid"],
                      cost={"coins": needed * route["unit_cost"]}, duration_seconds=route["duration_seconds"],
                      inputs={str(gid): needed}, expected_outputs={str(gid): needed},
                      finish_at=state.time + route["duration_seconds"])
        candidate = state.step(move, token=("fleet", route["fleet_uid"]), elapsed=route["duration_seconds"])
        if candidate and candidate.transfer(source, target, gid, needed):
            yield candidate


def _unlock(state, rid, book):
    token = ("book", book.get("item_id"))
    if book.get("basic") or token in state.used:
        return state
    if (not book.get("commodity_id") or book.get("materials")
            or state.context.research < book["research_level"]):
        return None
    move = action("unlock_recipe", recipe_id=rid, commodity_id=book["commodity_id"],
                  item_id=book["item_id"], cost={"coins": book["coins"], "tickets": book["tickets"]})
    return state.step(move, category="investment", token=token)


def train_combinations(formulas, needed, fatigue):
    """All inclusion-minimal integer mixes. Never rely on a random extra."""
    def walk(i, required, remaining, selected, smallest):
        if required <= 0:
            if -required < smallest:
                yield selected
            return
        if i >= len(formulas):
            return
        fid, row = formulas[i]
        size, charge = row["minimum"], row["fatigue"]
        top = min(ceil(required / size), remaining // charge)
        bottom = ceil(required / size) if i + 1 == len(formulas) else 0
        for n in range(top, bottom - 1, -1):
            if not n:
                yield from walk(i + 1, required, remaining, selected, smallest)
            else:
                yield from walk(i + 1, required - n * size, remaining - n * charge,
                                (*selected, (fid, row, n)), min(size, smallest))
    if needed > 0:
        yield from walk(0, needed, fatigue, (), float("inf"))


class Supply:
    """Build only complete feasible supply prefixes for the selected demand."""

    def __init__(self, context):
        self.ctx = context
        self.incoming = incoming_products(context)
        self.recipes = {row["goods_id"]: (int(rid), row) for rid, row in context.catalog["recipes"].items()}
        self.train = defaultdict(list)
        self.unlocked = set(context.s.get("unlocked_recipes") or ())
        books = set(context.s.get("formulas") or ())
        self.unlocked.update(rid for rid, row in self.recipes.values()
                             if row["blueprint"].get("item_id") in books or row["blueprint"].get("basic"))
        self.available = set(context.s.get("train_recipes") or ())
        self.locked = set(context.s.get("locked_train_recipes") or ())
        verified = set(context.s.get("verified_train_conflicts") or ())
        for fid in sorted(self.available | self.locked):
            row = lookup(context.catalog["train"], fid)
            if (not row or not positive(fid) or (row["conflict"] and fid not in verified)
                    or number(context.s.get("train_level")) < row["tier"]):
                continue
            core = context.s.get("train_core")
            if core is not None and any(number(lookup(core, k)) < n for k, n in row["core"].items()):
                context.reject(f"core.{fid}", "车载制造所需引擎核心等级不足或未核实")
                continue
            self.train[row["goods_id"]].append((fid, row))
        for values in self.train.values():
            values.sort(key=lambda pair: (-pair[1]["tier"], pair[0]))
        self.quotes = []
        quotes = [r for r in context.s.get("quotes") or () if _quote_valid(r, context.now)]
        counts = Counter((r["goods_id"], city_name(r["city"]), r.get("side")) for r in quotes)
        for row in quotes:
            if counts[row["goods_id"], city_name(row["city"]), row.get("side")] == 1:
                self.quotes.append(row)
            else:
                context.reject("price", "同城同品报价有歧义，等待行情更新")
        self.cards = [card for card in context.s.get("procurement") or () if card.get("state") == "available"
                      and card.get("uid") and str(card.get("id")) in context.catalog["procurement"]]
        self.search_steps = 0
        self.search_limit = 20000
        self._profiles = {}
        self._sale_sizes = {}
        self._initial_slots = {}
        # For a fixed onboard bill, inputs are paid from a single warehouse.
        # In this restricted case candidate mixes can be compared once, then
        # reused by every order subset. Mixed supply still uses full recursion.
        self.onboard_only = (
            context.sources("manufacture") == ("train",) and context.s.get("train_output") == "train"
            and not context.capabilities.intersection(
                {"buy", "deposit", "withdraw", "dispatch", "procurement_start", "schedule", "maintain_raw"})
            and not self.locked and all(g["space"] == 1 for g in context.catalog["goods"].values())
        )

    def _onboard_mixes(self, gid, needed):
        key = (gid, needed)
        if key not in self._profiles:
            groups = defaultdict(list)
            for i, selection in enumerate(train_combinations(self.train[gid], needed, self.ctx.budget["fatigue"])):
                if i >= 512:
                    self.ctx.truncated = True
                    break
                inputs = Counter()
                base = peak = burden = fatigue = moves = 0
                for _, row, n in selection:
                    inputs.update({int(k): n * v for k, v in row["inputs"].items()})
                    base += row["minimum"] * n
                    extra = sum(drop["numMax"] for drop in row["added"])
                    burden += n * (row["maximum"] + extra - sum(row["inputs"].values()))
                    peak = max(peak, burden)
                    fatigue += n * row["fatigue"]
                    moves += ceil(n / row["batch_limit"])
                # Same exact inputs and guaranteed output leave the same future
                # opportunities. Discard only component-wise dominated labels.
                group = groups[tuple(sorted(inputs.items())), base]
                score = (fatigue, peak, burden, moves)
                if any(all(a <= b for a, b in zip(previous, score)) for previous, _ in group):
                    continue
                group[:] = [(prior, seq) for prior, seq in group if not all(a <= b for a, b in zip(score, prior))]
                group.append((score, selection))
            self._profiles[key] = [(required, score, selection) for (required, _), group in groups.items()
                                   for score, selection in group]
        return self._profiles[key]

    def _train_for(self, state, gid, needed, stack):
        fatigue = self.ctx.budget["fatigue"] - state.spent["fatigue"]
        formulas = self.train[gid]
        if self.onboard_only and not any(int(g) in self.train for _, r in formulas for g in r["inputs"]):
            for inputs, (fee, peak, _, _), selection in self._onboard_mixes(gid, needed):
                if (fee <= fatigue and peak <= state.free.get("train", -1)
                        and all(n <= state.inventory["train", item] for item, n in inputs)):
                    yield from self._manufacture(state, selection, stack)
            return
        for i, selection in enumerate(train_combinations(formulas, needed, fatigue)):
            if i >= 256:
                self.ctx.truncated = True
                break
            yield from self._manufacture(state, selection, stack)

    def _trim(self, labels, limit=48):
        values = list(labels)
        if len(values) > limit:
            self.ctx.truncated = True
            values.sort(key=objective, reverse=True)
        return values[:limit]

    def material_states(self, state, operation, inputs, stack):
        """Resolve the entire bill before issuing a move. Recheck at consumption
        since two ingredients can themselves compete for one intermediate."""
        sources = self.ctx.sources(operation)
        if not sources:
            self.ctx.reject(f"source.{operation}", f"{operation} 的材料来源尚未核实")
            return
        labels = [state]
        for key, need in inputs.items():
            labels = self._trim(outcome for label in labels
                                for outcome in self.ensure(label, int(key), need, sources, stack))
            if not labels:
                return
        yield from labels

    def _train_inputs(self, state, inputs):
        """Prove where each material comes from without assuming a mixed-stack priority."""
        if not self.ctx.s.get("train_shares_prison"):
            return state, None
        at_base = city_name(state.city) == "云岫桥基地"
        locations = self.ctx.sources("manufacture") if at_base else ("train",)
        split = {}
        for gid, needed in inputs.items():
            item = int(gid)
            held = {wh: state.inventory[wh, item] for wh in locations if state.inventory[wh, item]}
            total = sum(held.values())
            if total < needed:
                return None, None
            if len(held) > 1 and total != needed:
                # At the base only the sum is shown, not the order of debit.
                # Consolidate the matching known lots before manufacturing.
                # This is a separate, verified move and is never a sale.
                for source, n in held.items():
                    if source == "train":
                        continue
                    move = action("withdraw", goods_id=item, quantity=n, source=source, destination="train",
                                  inputs={gid: n}, outputs={gid: n})
                    state = state.step(move)
                    if not state or not state.transfer(source, "train", item, n):
                        self.ctx.reject(f"split.{gid}", "车载材料分属多个仓库，无法核实扣料顺序")
                        return None, None
                held = {"train": total}
            split[gid] = {wh: min(n, needed) for wh, n in held.items()}
        return state, split

    def _manufacture(self, state, selection, stack):
        labels = [state]
        for fid, recipe, count in selection:
            while count:
                n = min(count, recipe["batch_limit"])
                inputs = {k: v * n for k, v in recipe["inputs"].items()}
                gid, base = recipe["goods_id"], recipe["minimum"] * n
                maximum = n * (recipe["maximum"] + sum(r["numMax"] for r in recipe["added"]))
                move = action("manufacture", formula_id=fid, batches=n, inputs=inputs,
                              outputs={str(gid): base}, reserve_quantity=maximum,
                              cost={"fatigue": n * recipe["fatigue"]})
                results = []
                for label in labels:
                    if fid not in self.available:
                        rid, prison = self.recipes.get(gid, (None, {}))
                        if prison.get("blueprint", {}).get("item_id") != recipe["blueprint"].get("item_id"):
                            rid = recipe["recipe_id"]
                        label = _unlock(label, rid, recipe["blueprint"])
                    if not label:
                        continue
                    for supplied in self.material_states(label, "manufacture", inputs, stack):
                        supplied, split = self._train_inputs(supplied, inputs)
                        if not supplied:
                            continue
                        order = move if split is None else dict(move, input_split=split)
                        candidate = supplied.step(order)
                        if (candidate and candidate.consume(order)
                                and candidate.put(self.ctx.s["train_output"], gid, base, maximum)):
                            results.append(candidate)
                labels = self._trim(results)
                if not labels:
                    return
                count -= n
        yield from labels

    def purchase(self, state, card, stack):
        row = lookup(self.ctx.catalog["procurement"], card["id"])
        target = card.get("warehouse", self.ctx.s.get("procurement_output"))
        if (target not in ("raw", "product", "train") or "procurement_claim" not in self.ctx.capabilities
                or ("procurement", card["uid"]) in state.used or card.get("finish_at", 0)):
            return
        for supplied in self.material_states(state, "procurement_start", row["inputs"], stack):
            if number(card.get("expires_at"), supplied.time + 1) <= supplied.time:
                continue
            n, gid = row["quantity"], row["goods_id"]
            move = action("procurement_start", order_id=card["id"], uid=card["uid"], inputs=row["inputs"],
                          expected_outputs={str(gid): n}, duration_seconds=row["duration_seconds"],
                          finish_at=supplied.time + row["duration_seconds"])
            candidate = supplied.step(move, token=("procurement", card["uid"]), elapsed=row["duration_seconds"])
            if candidate and candidate.consume(move) and candidate.put(target, gid, n):
                yield quest_credit(candidate, "procurement_start")

    def _slots(self, state, recipe_id, recipe, duration):
        # Several order subsets often consider the exact same first shift.
        # Assignments and forecast personnel changes always need a fresh match.
        if (any(t[0] in ("worker", "slot") for t in state.used)
                or any(a["operation"] in {"staff", "staff_raw", "admit"} for a in state.actions)):
            return available_slots(state, recipe, duration)
        key = (recipe_id, state.time + duration, "staff" in self.ctx.capabilities)
        if key not in self._initial_slots:
            slots = available_slots(state, recipe, duration)
            if len(self._initial_slots) >= 512:
                return slots
            self._initial_slots[key] = slots
        return self._initial_slots[key]

    def work(self, state, gid, needed, stack):
        rid, recipe = self.recipes[gid]
        if recipe["kind"] == "raw":
            if "maintain_raw" in self.ctx.capabilities and "collect_raw" in self.ctx.capabilities:
                candidate = plan_raw(state, rid, recipe, needed)
                if candidate:
                    yield quest_credit(candidate, "maintain_raw")
            return
        if not {"schedule", "collect_products"} <= self.ctx.capabilities:
            return
        if rid not in self.unlocked:
            if rid not in (self.ctx.s.get("exchangeable_recipes") or ()):
                self.ctx.reject(f"recipe.{rid}", f"{recipe['name']}尚未核实已学会或可兑换")
                return
            state = _unlock(state, rid, recipe["blueprint"])
            if state is None:
                return
        if state.power is not None and state.power < recipe["power"]:
            state = revisit_workshop(state) or state
        if state.power is None or state.power < recipe["power"]:
            self.ctx.reject("production_power", "排产所需峰值电力不足或未知")
            return
        feasible = False
        for cycles in sorted(recipe["cycles"], key=lambda c: (abs(needed - c * recipe["quantity"]), c)):
            duration = cycles * recipe["period_seconds"]
            slots = self._slots(state, rid, recipe, duration)
            if not slots:
                continue
            feasible = True
            inputs = {k: v * cycles for k, v in recipe["inputs"].items()}
            for supplied in self.material_states(state, "schedule", inputs, stack):
                # If material production advanced time, recheck the sentence.
                choices = slots if state.time == supplied.time else self._slots(supplied, rid, recipe, duration)
                for slot in choices[:1]:
                    candidate = plan_work(supplied, rid, recipe, slot, cycles)
                    if candidate:
                        yield quest_credit(candidate, "schedule")
        if not feasible:
            revisited = revisit_workshop(state)
            if revisited:
                yield from self.work(revisited, gid, needed, stack)

    def ensure(self, state, gid, required, warehouses, stack=(), allow_purchase=True):
        available = quantity(state, gid, warehouses)
        needed = required - available
        if needed <= 0:
            yield state
            return
        if gid in stack or not warehouses:
            return
        if self.search_steps >= self.search_limit:
            self.ctx.truncated = True
            return
        self.search_steps += 1
        next_stack = (*stack, gid)
        yield from _relocate(state, gid, needed, warehouses)
        deposit = ("train" not in warehouses and "deposit" in self.ctx.capabilities
                   and any(w in warehouses for w in ("raw", "product")))
        if ("train" in warehouses or deposit) and "buy" in self.ctx.capabilities and allow_purchase:
            for quote in self.quotes:
                if quote.get("side") != "buy" or quote["goods_id"] != gid:
                    continue
                for reached in travel(state, quote["city"]):
                    for city_state, offer in _market_windows(reached, quote):
                        missing = needed - (city_state.inventory["train", gid] if deposit else 0)
                        maximum = min(missing, _quote_room(city_state, offer))
                        amounts = {maximum}
                        if not deposit and self.ctx.s.get("train_output") in warehouses:
                            # Buying 90 before making 12 × 8 wastes six shirts.
                            # Also compare each useful batch boundary such as 84.
                            for _, recipe in self.train.get(gid, ()):
                                size = recipe["minimum"]
                                amounts.update(n for n in range(missing % size or size, maximum, size))
                        for n in sorted(amounts, reverse=True):
                            candidate = _trade(city_state, offer, n)
                            if not candidate:
                                continue
                            if deposit and n == missing:
                                for base in travel(candidate, "云岫桥基地"):
                                    yield from _relocate(base, gid, needed, warehouses)
                            else:
                                yield from self.ensure(candidate, gid, required, warehouses, stack,
                                                       allow_purchase=n == maximum)
        if "procurement_start" in self.ctx.capabilities and allow_purchase:
            for card in self.cards:
                row = lookup(self.ctx.catalog["procurement"], card["id"])
                if (row["goods_id"] == gid
                        and card.get("warehouse", self.ctx.s.get("procurement_output")) in warehouses):
                    for candidate in self.purchase(state, card, next_stack):
                        yield from self.ensure(candidate, gid, required, warehouses, stack)
        if ("manufacture" in self.ctx.capabilities and self.train.get(gid)
                and self.ctx.s.get("train_output") in warehouses):
            yield from self._train_for(state, gid, needed, next_stack)
        if gid in self.recipes and self.recipes[gid][1]["kind"] in warehouses:
            for candidate in self.work(state, gid, needed, next_stack):
                yield from self.ensure(candidate, gid, required, warehouses, stack, allow_purchase)

    def _sale_limit(self, state, quote):
        capacity = _quote_room(state, quote)
        if self.ctx.leveling:
            return capacity
        keep = reserve_for_orders(self.ctx, state, quote, self.incoming)
        if keep:
            gid = quote["goods_id"]
            on_hand = quantity(state, gid, self.ctx.sources("deliver"))
            capacity = min(capacity, max(0, on_hand - keep))
        return capacity

    def _best_sale_size(self, state, bid, maximum):
        """A profitable FIFO prefix need not include every expensive old lot."""
        gid = bid["goods_id"]
        key = ("train", gid)
        lots = self.ctx.lots.get(key)
        if not lots or len(lots) < 2 or maximum < 2 or state.relocated.get(key):
            return maximum
        used = state.initial_used[key]
        signature = (gid, city_name(bid["city"]), used, maximum)
        if signature in self._sale_sizes:
            return self._sale_sizes[signature]
        price, basis = bid["unit_price"], number(bid.get("tax_basis"))
        tax = number(bid.get("sell_tax_bps"))
        old = self.ctx.cost_of(key, used)
        winner = (0, 0)
        if old is not None:
            for n in range(1, maximum + 1):
                cost = self.ctx.cost_of(key, min(self.ctx.stock[key], used + n))
                if cost is None:
                    break  # Never skip a lot with unknown basis to sell the next one.
                net = settle_amounts(basis * n, price * n, 0, tax).sell_total - (cost - old)
                if net > winner[0]:
                    winner = net, n
        self._sale_sizes[signature] = winner[1]
        return winner[1]

    def local_sales(self, state):
        """Combine disjoint in-stock bids for each candidate order subset."""
        if self.ctx.leveling or "sell" not in self.ctx.capabilities:
            return state
        for bid in self.quotes:
            gid = bid["goods_id"]
            if (bid.get("side") != "sell" or gid not in self.recipes or bid.get("projection")
                    or bid.get("negotiation_fatigue") or city_name(bid.get("city")) != city_name(state.city)):
                continue
            n = min(self._sale_limit(state, bid), state.inventory["train", gid])
            n = self._best_sale_size(state, bid, n)
            if n:
                candidate = _trade(state, bid, n)
                if candidate and candidate.net > state.net:
                    state = candidate
        return state

    def sales(self, state):
        if "sell" not in self.ctx.capabilities:
            return
        self.search_limit = min(20000, self.search_steps + 500)
        for quote in self.quotes:
            gid = quote["goods_id"]
            if quote.get("side") != "sell" or gid not in self.recipes:
                continue
            # No generic cargo arbitrage. Either use a prison batch, or
            # manufacture the actual textile being sold.
            maximum = self._sale_limit(state, quote)
            if self.ctx.leveling:
                # Keep a partially assembled upgrade order intact while
                # gathering the remaining materials in other cities.
                reserved = self.ctx.demand[gid] - sum(
                    m["quantity"] for m in state.actions if m["operation"] == "deliver" and m["goods_id"] == gid)
                for item, n in self.ctx.demand.items():
                    if item == gid or not n or item not in self.recipes:
                        continue
                    recipe = self.recipes[item][1]
                    reserved += ceil(n / recipe["quantity"]) * recipe["inputs"].get(str(gid), 0)
                if reserved > 0:
                    maximum = min(maximum, max(0, state.inventory["train", gid] - reserved))
            if maximum <= 0:
                continue
            ready = state.inventory["train", gid]
            if quote.get("projection") and self.ctx.observed_stock["train", gid]:
                continue
            local = city_name(quote["city"]) == city_name(state.city)
            options = {min(ready, maximum)}
            if "withdraw" in self.ctx.capabilities:
                for source in ("product", "raw"):
                    options.add(min(maximum, ready + state.inventory[source, gid]))
            # Local immediately supplied manufacture is handled in portfolio().
            # The recursive search handles timed supply, remote bids and input
            # purchases. Compare viable batch boundaries before larger requests.
            recipes = self.train.get(gid, ())
            indirect = (self.ctx.leveling or not local or bool(self.cards) or self.ctx.s.get("train_shares_prison")
                        or any(fid in self.locked for fid, _ in recipes)
                        or any(q.get("side") == "buy" for q in self.quotes)
                        or any(int(k) in self.train for _, recipe in recipes for k in recipe["inputs"]))
            if indirect or not quote.get("projection"):
                options.add(maximum)
            if indirect:
                for _, recipe in recipes:
                    size = recipe["minimum"]
                    upper = min(recipe["batch_limit"], maximum // size,
                                (self.ctx.budget["fatigue"] - state.spent["fatigue"]) // recipe["fatigue"])
                    if upper:
                        options.update(n * size for n in (1, upper, max(1, upper // 2)))
            for amount in sorted(options, reverse=True):
                if not amount or (local and not self.ctx.leveling and amount <= ready and not quote.get("negotiation_fatigue")):
                    continue
                if self.search_steps >= self.search_limit:
                    self.ctx.truncated = True
                    return
                for supplied in self.ensure(state, gid, amount, ("train",), allow_purchase=False):
                    for reached in travel(supplied, quote["city"]):
                        result = _trade(reached, quote, amount)
                        if result:
                            yield result

    def staged_order(self, state, route):
        """Continue an upgrade-phase order only after its whole bill is in
        hand. Never commit a route estimate, assumed hires or future revenue."""
        ctx = self.ctx
        if (not ctx.leveling or ctx.s.get("at_base") is not True or route["purchases"] or route["route"]
                or not route["inputs"] or not route["workshop_hours"]
                or not {"deliver", "schedule", "collect_products"} <= ctx.capabilities):
            return None
        gid, rid, fid = route["goods_id"], route["recipe_id"], route["formula_id"]
        formula = lookup(ctx.catalog["train"], fid)
        recipe = lookup(ctx.catalog["recipes"], rid)
        batches = route["batches"]
        if not formula or not recipe or state.power is None or state.power < recipe["power"]:
            return None
        if batches and ("manufacture" not in ctx.capabilities or not any(i == fid for i, _ in self.train.get(gid, ()))
                        or ctx.s.get("train_output") not in ctx.sources("deliver")):
            return None
        # Prove every material can actually reach the operation using it. The
        # preview's summed warehouse figure is intentionally insufficient.
        sources = ctx.sources("schedule")
        can_deposit = "deposit" in ctx.capabilities and any(k in sources for k in ("raw", "product"))
        for item, n in route["inputs"].items():
            key = int(item)
            train_n = route["train_inputs"].get(item, 0)
            if quantity(state, key, ctx.sources("manufacture")) < train_n:
                return None
            allowed = set(sources)
            if train_n or can_deposit:
                allowed.add("train")
            if not can_deposit and quantity(state, key, sources) < n - train_n:
                return None
            if quantity(state, key, allowed) < n:
                return None
            for w in allowed:
                present = min(n, state.inventory[w, key])
                if present and ctx.cost_of((w, key), present) is None:
                    return None
        if rid not in self.unlocked and rid not in (ctx.s.get("exchangeable_recipes") or ()):
            return None
        minimum = min(recipe["cycles"])
        seconds = minimum * recipe["period_seconds"]
        if route["pending"] and state.free.get("product", 0) < 2 * minimum * recipe["quantity"]:
            return None
        enough = available_slots(state, recipe, seconds)
        if not enough:
            if "staff" not in ctx.capabilities or route["worker_gap"] <= 0 or route["workers"] <= 0:
                return None
            return next(personnel(ctx, state, route["worker_gap"]), None)
        if rid not in self.unlocked:
            state = _unlock(state, rid, recipe["blueprint"])
            if not state:
                return None
        if batches:
            # The train part can only draw existing inputs at this point.
            state = next(self._manufacture(state, ((fid, formula, batches),), (gid,)), None)
            if not state:
                return None
        if "product" not in state.free:
            return None
        reserve = 2 * minimum * recipe["quantity"]
        short = max(0, reserve - state.free["product"])
        if short:
            move = action("withdraw", source="product", destination="train", goods_id=gid, quantity=short,
                          inputs={str(gid): short}, outputs={str(gid): short})
            state = state.step(move)
            if not state or not state.transfer("product", "train", gid, short):
                return None
        # Select the longest useful programme that actually fits. A later
        # collection or cross-warehouse move must be observed before resuming.
        hours = max(route["workshop_hours"])
        candidates = [r for r in self.work(state, gid, route["workshop_output"], (gid,))
                      if r.actions[-1]["duration_hours"] <= hours
                      and not any(m["operation"] in ("buy", "travel", "procurement_start")
                                  for m in r.actions[len(state.actions):])]
        if not candidates:
            return None
        return max(candidates, key=lambda r: (r.actions[-1]["duration_hours"], r.net))
