"""Pure snapshot, resource and inventory accounting for possible future actions.

A label is one feasible prefix, never a receipt. Revenue, drops and unlocked
rewards cannot increase this visit's spending authority.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from fractions import Fraction
from math import ceil

from .catalog import load_catalog

RESOURCES = ("coins", "tickets", "fatigue", "warrants", "clarity")
WAREHOUSES = ("product", "raw", "train")
REWARDS = ("coins", "tickets", "xp")
LABELS = {"product": "成品", "raw": "原料", "train": "列车货", "coins": "铁盟币",
          "fatigue": "疲劳", "clarity": "战斗体力", "warrants": "逮捕令", "tickets": "工票"}


def number(x, default=0):
    return x if type(x) is int and x >= 0 else default


def positive(x):
    return number(x) > 0


def lookup(mapping, key, default=None):
    if not isinstance(mapping, dict):
        return default
    return mapping.get(str(key), mapping.get(key, default))


def reward(row):
    result = {k: number(row.get(k)) for k in REWARDS}
    if row.get("items"):
        result["items"] = row["items"]
    return result


def action(operation, *, cost=None, **fields):
    cost = cost or {}
    if any(k not in RESOURCES or number(v, None) is None for k, v in cost.items()):
        raise ValueError(f"{operation} 费用或币种未核实")
    return {"operation": operation, **fields, "cost": {key: cost.get(key, 0) for key in RESOURCES}}


def _unit(value):
    try:
        if isinstance(value, bool) or value is None:
            return None
        rate = Fraction(str(value))
        return rate if rate >= 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def round_cost(value):
    return (value.numerator * 2 + value.denominator) // (2 * value.denominator)


def available_budget(snapshot, budget):
    """Fatigue is accumulated, all other snapshot balances are remaining."""
    reserved = snapshot.get("reserved") or {}
    result = {}
    for key in RESOURCES:
        amount = number(snapshot.get(key))
        if key == "fatigue":
            amount = (max(0, number(snapshot.get("fatigue_max")) - amount)
                      if number(snapshot.get("fatigue"), None) is not None else 0)
        if key == "coins":
            amount -= sum(number(snapshot.get(k)) for k in
                          ("pending_purchases", "pending_transfers", "automatic_debit"))
            balance = number(snapshot.get("balance"))
            fee = number(snapshot.get("daily_cost"), None)
            if fee is None:
                fee = number(snapshot.get("population")) * max(p["daily_cost"] for p in load_catalog()["people"].values())
            rules = load_catalog()["rules"]
            if (fee and snapshot.get("auto_top_up") is True and snapshot.get("automatic_debit") is None
                    and (balance - fee) * 10000 < rules["deposit_limit"] * rules["auto_top_up_bps"]):
                amount -= max(0, rules["deposit_limit"] - balance + fee)
            elif not (snapshot.get("top_up_exact") is True and "top_up" in (snapshot.get("capabilities") or ())
                      and snapshot.get("auto_top_up") is False and number(budget.get("coins")) >= fee - balance
                      and amount - number(reserved.get("coins")) >= fee - balance):
                amount -= max(0, fee - balance)
        result[key] = min(number(budget.get(key)), max(0, amount - number(reserved.get(key))))
    return result


class Context:
    def __init__(self, snapshot, budget, history=None):
        if snapshot.get("raw_rooms"):
            rooms = dict(snapshot.get("rooms") or {})
            for key, details in snapshot["raw_rooms"].items():
                rooms[str(key)] = {**lookup(rooms, key, {}), **details}
            snapshot = {**snapshot, "rooms": rooms}
        self.s = snapshot
        self.catalog = load_catalog()
        self.history = history or {}
        self.now = number(snapshot.get("now"))
        self.level = number(snapshot.get("level"))
        self.cap = number(snapshot.get("level_cap")) or len(self.catalog["levels"])
        self.leveling = self.level < self.cap
        self.research = (number(snapshot.get("research_level")) or
                         number(lookup(snapshot.get("rooms"), 87500010, {}).get("level")))
        self.capabilities = frozenset(snapshot.get("capabilities") or ())
        self.budget = available_budget(snapshot, budget or {})
        self.quest_counts = Counter(r.get("id") for r in snapshot.get("quests") or ())
        self.active = {r["id"]: r for r in snapshot.get("quests") or ()
                       if r.get("state") == "active" and positive(r.get("id")) and self.quest_counts[r["id"]] == 1}
        self.reasons = {}
        self.commitments = []
        self.pending_xp = []
        self.stock = Counter()
        self.observed_stock = Counter()
        self.space = {}
        self.shortfalls = {}
        self.lots = defaultdict(list)
        self.unit_costs = {}
        # A planning context is discarded on every new observation. Cache
        # opening FIFO prefixes only, never purchases or projected moves.
        self._prefix_costs = {}
        self._warehouses = {}
        self.truncated = False
        self.explored = 0
        self.gap = 0
        self.alternatives = {}
        self.demand = Counter()
        self.obligations = Counter()
        self.horizon = number(snapshot.get("planning_until")) or self.now + 7 * 86400
        self._inventory()
        self._timers()
        self._reserve_arrivals()

    def reject(self, code, message):
        if len(self.reasons) < 40:
            self.reasons.setdefault(code, message)

    def _inventory(self):
        for warehouse, items in (self.s.get("stock") or {}).items():
            if not isinstance(items, dict):
                continue
            for goods, qty in items.items():
                if str(goods) not in self.catalog["goods"]:
                    continue
                key = (warehouse, int(goods))
                reserved = number(lookup((self.s.get("reserved_stock") or {}).get(warehouse), goods))
                self.observed_stock[key] = number(qty)
                self.stock[key] = max(0, number(qty) - reserved)
                cost = lookup((self.s.get("warehouse_costs") or {}).get(warehouse), goods)
                self.unit_costs[key] = _unit(cost if cost is not None else lookup(self.s.get("unit_costs"), goods))
        for warehouse in WAREHOUSES:
            limit, used = (number(self.s.get(f"{warehouse}_{k}"), None) for k in ("limit", "used"))
            if limit is not None and used is not None and used <= limit:
                counted = sum(self.slots(warehouse, gid, n) for (w, gid), n in self.observed_stock.items()
                              if w == warehouse)
                if counted > used:
                    self.reject(f"count.{warehouse}", f"{LABELS[warehouse]}仓已用数量与货品明细不符")
                    for key in self.stock:
                        if key[0] == warehouse:
                            self.stock[key] = 0
                    continue
                free = limit - used - number((self.s.get("reserved_space") or {}).get(warehouse))
                self.space[warehouse] = max(0, free)
        for lot in self.history.get("lots") or ():
            key = (lot.get("warehouse"), lot.get("goods_id"))
            if key in self.stock and positive(lot.get("quantity")):
                self.lots[key].append((lot["quantity"], _unit(lot.get("cost"))))

    def cost_of(self, key, qty):
        """Cost of the *prefix* of existing FIFO lots, rounded once per good."""
        if not qty:
            return 0
        prefix = (key, qty)
        if prefix not in self._prefix_costs:
            self._prefix_costs[prefix] = self._prefix_cost(key, qty)
        return self._prefix_costs[prefix]

    def _prefix_cost(self, key, qty):
        remaining, value = qty, Fraction()
        rate = self.unit_costs.get(key)
        lots = self.lots.get(key, ())
        if lots and sum(x[0] for x in lots) == self.observed_stock[key]:
            for n, cost in lots:
                unit = rate if cost is None else cost / n
                if unit is None:
                    return None
                take = min(n, remaining)
                # A confirmed FIFO lot keeps its integer remainder in the
                # unconsumed tail. Estimates use one rounding per good.
                value += unit * take if cost is None else cost * take // n
                remaining -= take
                if not remaining:
                    break
        if remaining and rate is None:
            return None
        return round_cost(value + (rate * remaining if remaining else 0))

    def _timers(self):
        def add(kind, key, obj):
            due = number(obj.get("finish_at"))
            if due > self.now:
                self.commitments.append({"kind": kind, "id": key, "finish_at": due})

        for room, row in (self.s.get("rooms") or {}).items():
            add("room", str(room), row)
            if (number(row.get("finish_at")) > self.now and positive(row.get("level"))
                    and row.get("target_level") == row["level"] + 1
                    and "claim_task" in self.capabilities):
                for qid in self.active:
                    q = lookup(self.catalog["quests"], qid, {})
                    if (str(q.get("room_id")) == str(room) and q.get("operation") == "upgrade"
                            and q["target"] == row["level"] + 1):
                        self.pending_xp.append((row["finish_at"], q["xp"]))
        self.pending_xp.sort()
        for workshop in self.s.get("workshops") or ():
            for slot in workshop.get("slots") or ():
                add("production", [workshop.get("index"), slot.get("row"), slot.get("column")], slot)
        for section in ("procurement", "transfers"):
            for row in self.s.get(section) or ():
                add(section, row.get("uid"), row)
                if section == "transfers" and row.get("return_at"):
                    add("fleet_return", row.get("fleet_uid"), {"finish_at": row["return_at"]})
        for row in self.s.get("orders") or ():
            if row.get("state") == "refreshing":
                add("order", row.get("index"), {"finish_at": row.get("refresh_at")})
        for row in self.s.get("weekly") or ():
            if row.get("state") == "accepted":
                due = number(row.get("deadline", self.s.get("weekly_deadline")))
                add("weekly", row.get("index"), {"finish_at": due})
                contract = lookup(self.catalog["weekly"], row.get("id"))
                if contract and (not due or due > self.now):
                    remaining = max(0, contract["total"] - number(row.get("progress")))
                    self.obligations[contract["goods_id"]] += remaining
        self.commitments.sort(key=lambda x: (x["finish_at"], x["kind"], str(x["id"])))

    def _reserve_arrivals(self):
        """Keep space for observed work and fleet arrivals, excluding optional
        legacy collect-all piles which can safely remain unclaimed."""
        reserved = self.s.get("reserved_space") or {}

        def reserve(warehouse, n):
            if warehouse not in self.space or warehouse in reserved:
                return
            if not positive(n):
                self.space.pop(warehouse)
                self.reject(f"pending.{warehouse}", f"{LABELS[warehouse]}仓在途数量上界未核实")
            else:
                self.space[warehouse] = max(0, self.space[warehouse] - n)

        for w in self.s.get("workshops") or ():
            for slot in w.get("slots") or ():
                if number(slot.get("finish_at")) > self.now:
                    row = lookup(self.catalog["recipes"], slot.get("recipe_id"), {})
                    ceiling = slot.get("reserve_quantity")
                    if not positive(ceiling) and slot.get("count") in (row.get("cycles") or ()):
                        ceiling = 2 * row["quantity"] * slot["count"]
                    reserve("product", ceiling)
        for room in (self.s.get("rooms") or {}).values():
            if room.get("state") == "running" and number(room.get("finish_at")) > self.now:
                reserve("raw", room.get("reserve_quantity"))
        for card in self.s.get("procurement") or ():
            if number(card.get("finish_at")) > self.now:
                row = lookup(self.catalog["procurement"], card.get("id"), {})
                reserve(card.get("warehouse", self.s.get("procurement_output")), row.get("quantity"))
        for trip in self.s.get("transfers") or ():
            if number(trip.get("finish_at")) > self.now:
                reserve(trip.get("destination"), trip.get("quantity"))

    def sources(self, operation):
        if operation not in self._warehouses:
            self._warehouses[operation] = self._declared_sources(operation)
        return self._warehouses[operation]

    def _declared_sources(self, operation):
        declared = (self.s.get("input_warehouses") or {}).get(operation)
        if operation in (self.s.get("input_warehouses") or {}):
            if not isinstance(declared, (list, tuple)) or any(w not in WAREHOUSES for w in declared):
                return ()
            if len(declared) != len(set(declared)):
                return ()
            if operation == "schedule" and (self.s.get("at_base") is not True or self.s.get("moving")):
                return tuple(w for w in declared if w != "train")
            return tuple(declared)
        if operation in ("deliver", "weekly_deliver"):
            return WAREHOUSES
        if operation == "schedule":
            return ("raw", "product")
        return ()

    def slots(self, warehouse, gid, quantity):
        if warehouse != "train":
            return quantity
        return ceil(self.catalog["goods"][str(gid)]["space"] * quantity)


@dataclass
class Label:
    context: Context
    actions: tuple = ()
    spent: Counter = field(default_factory=Counter)
    inventory: Counter = field(default_factory=Counter)
    initial_used: Counter = field(default_factory=Counter)
    relocated: dict = field(default_factory=dict)
    free: dict = field(default_factory=dict)
    used: frozenset = frozenset()
    time: int = 0
    city: str = ""
    power: int | None = None
    xp: int = 0
    tickets: int = 0
    gross: int = 0
    investment: int = 0
    materials: int = 0
    operating: int = 0
    estimated_gain: int = 0
    committed_batches: int = 0
    stock_order_xp: int = 0

    @classmethod
    def start(cls, context):
        s = context.s
        power = None
        if number(s.get("power_limit"), None) is not None and number(s.get("power_used"), None) is not None:
            power = s["power_limit"] - s["power_used"] - number(s.get("reserved_power"))
        return cls(context=context, inventory=context.stock.copy(), free=context.space.copy(),
                   time=context.now, city=s.get("city", ""), power=power, operating=number(s.get("daily_cost")))

    @property
    def net(self):
        return self.gross - self.materials - self.operating - self.investment

    def advance_to(self, due):
        if due < self.time or due > self.context.horizon:
            return None
        before, after = (max(1, (t + 10800) // 86400 - (self.context.now + 10800) // 86400)
                         for t in (self.time, due))
        return replace(self, time=due, operating=self.operating + (after - before) * number(self.context.s.get("daily_cost")))

    def step(self, move, *, category="operating", token=None, elapsed=0):
        """Clone only mutable prefix data. Failed branches cannot leak into siblings."""
        ctx = self.context
        if (move["operation"] not in ctx.capabilities or (token is not None and token in self.used)
                or self.time + elapsed > ctx.horizon):
            return None
        for resource, amount in move["cost"].items():
            if amount + self.spent[resource] > ctx.budget[resource]:
                ctx.reject(resource, f"{LABELS[resource]}可用预算不足，保留已承诺额度")
                return None
        move = dict(move)
        if self.time > ctx.now:
            move["not_before"] = self.time
        result = replace(self, actions=(*self.actions, move), spent=self.spent.copy(),
                         inventory=self.inventory.copy(), initial_used=self.initial_used.copy(),
                         relocated=self.relocated.copy(), free=self.free.copy(), time=self.time + elapsed)
        if token is not None:
            result.used = result.used | {token}
        result.spent.update(move["cost"])
        if category:
            setattr(result, category, getattr(result, category) + move["cost"]["coins"])
        if elapsed:
            before, after = (max(1, (t + 10800) // 86400 - (ctx.now + 10800) // 86400)
                             for t in (self.time, result.time))
            result.operating += (after - before) * number(ctx.s.get("daily_cost"))
        credit = move.get("reward", {})
        result.gross += credit.get("coins", 0)
        result.xp += credit.get("xp", 0)
        if (ctx.leveling and move["operation"] in {"deliver", "weekly_deliver", "weekly_claim"}
                and not any(result.spent.values()) and result.time <= ctx.now + 3600
                and not any(m["operation"] in {"schedule", "procurement_start", "maintain_raw", "transfer", "dispatch"}
                            for m in self.actions)):
            result.stock_order_xp += credit.get("xp", 0)
        result.tickets += credit.get("tickets", 0)
        return result

    def consume(self, move):
        """Consume only from warehouses verified for the actual operation."""
        op = move["operation"]
        ordered = op in (self.context.s.get("input_warehouses") or {})
        return all(self.take(self.context.sources(op), int(gid), qty, ordered=ordered)
                   for gid, qty in move.get("inputs", {}).items())

    def put(self, warehouse, gid, amount, maximum=None):
        needed = self.context.slots(warehouse, gid, amount if maximum is None else maximum)
        if self.free.get(warehouse, -1) < needed:
            if warehouse in self.free:
                missing = needed - self.free[warehouse]
                self.context.shortfalls[warehouse] = min(missing, self.context.shortfalls.get(warehouse, missing))
            self.context.reject(f"space.{warehouse}", f"{LABELS.get(warehouse, warehouse)}仓空位不足或未知，不能保证整批无损入库")
            return False
        self.free[warehouse] -= needed
        self.inventory[warehouse, gid] += amount
        return True

    def transfer(self, source, destination, gid, quantity):
        """Move basis intact. Releasing a full warehouse is not a sale."""
        before = self.materials
        if not self.take((source,), gid, quantity) or not self.put(destination, gid, quantity):
            return False
        key = (destination, gid)
        self.relocated[key] = (*self.relocated.get(key, ()), (quantity, self.materials - before))
        self.materials = before
        return True

    def take(self, sources, gid, quantity, *, ordered=False):
        """Use an exact source, or an explicitly verified cross-warehouse order."""
        keys = [(w, gid) for w in sources if self.inventory[w, gid] > 0]
        available = sum(self.inventory[k] for k in keys)
        if available < quantity:
            return False
        if self.context.obligations[gid] and self.actions and self.actions[-1]["operation"] not in (
            "weekly_deliver", "deposit", "withdraw", "dispatch"
        ):
            remaining = self.context.obligations[gid] - sum(
                move["quantity"] for move in self.actions if move["operation"] == "weekly_deliver"
                and move["goods_id"] == gid)
            held = sum(self.inventory[w, gid] for w in self.context.sources("weekly_deliver"))
            if held - quantity < remaining:
                self.context.reject(f"weekly.reserve.{gid}", f"货品 {gid} 已为接受的周单预留")
                return False
        if not ordered and len(keys) > 1 and available != quantity:
            self.context.reject("source", "同一货品有多个来源，尚未核实实际扣仓顺序")
            return False
        for key in keys:
            take = min(self.inventory[key], quantity)
            before = self.initial_used[key]
            after = min(before + take, self.context.stock[key])
            cost = self.context.cost_of(key, after)
            if cost is None:
                self.context.reject(f"unknown.{gid}", f"货品 {gid} 的旧批次成本未核实")
                return False
            self.materials += cost - self.context.cost_of(key, before)
            new_take = take - (after - before)
            moved = self.relocated.get(key, ())
            while new_take and moved:
                n, basis = moved[0]
                consumed = min(n, new_take)
                debit = basis * consumed // n
                self.materials += debit
                moved = moved[1:] if n == consumed else ((n - consumed, basis - debit), *moved[1:])
                self.relocated[key] = moved
                new_take -= consumed
            self.initial_used[key] = after
            self.inventory[key] -= take
            if key[0] in self.free:
                self.free[key[0]] += self.context.slots(key[0], gid, take)
            quantity -= take
            if not quantity:
                return True
        return False
