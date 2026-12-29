"""Offline paired replay of the real planning interface. Never imports a driver.

The simulator advances confirmed calendar events while offline. New orders,
prices, manual stock changes, recovered fatigue, and sweep results are injected
by a scenario, never inferred from nominal client prices or drop chances.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from fractions import Fraction
from random import Random
from statistics import median

from ..resonance_pc_trade_settlement import settle_amounts
from .catalog import advance_level, cumulative_xp, load_catalog
from .model import Context, Label, RESOURCES, lookup, number, positive, reward, round_cost
from .planner import plan
from .supply import city_name

POLICIES = ("daily", "fixed", "greedy", "planner")
DAY = 86400
STATION_OFFSET = 3 * 3600  # UTC+08 and a 05:00 reset


def _day(t):
    return (t + STATION_OFFSET) // DAY


def _week(t):
    return (_day(t) + 3) // 7


def _only(rows, **keys):
    item, = (r for r in rows if all(r.get(k) == v for k, v in keys.items()))
    return item


def _point(s, move):
    room = _only(s["workshops"], index=move["workshop"])
    return _only(room["slots"], row=move["row"], column=move["column"])


def _order_inputs(s):
    warehouses = (s.get("input_warehouses") or {}).get("deliver", ("raw", "product", "train"))
    for row in s.get("orders") or ():
        if row.get("state") in ("refreshing", "locked", "complete"):
            continue
        count = sum(number(lookup(s["stock"].get(w), row["goods_id"])) for w in warehouses)
        row.update(owned=count, state="ready" if count >= row["required"] else "insufficient")


def _select(s, remaining, policy, fixed, lots):
    def choose(**changes):
        return plan({**s, **changes}, budget=remaining, history={"lots": lots})

    if policy == "planner":
        return choose()
    if policy == "daily":
        allowed = {"deliver", "collect_products", "collect_raw"}
        return choose(capabilities=[op for op in s["capabilities"] if op in allowed])
    offers = [r for r in s.get("quotes") or () if r.get("side") != "sell"]
    bids = [r for r in s.get("quotes") or () if r.get("side") == "sell"]
    week = [r for r in s.get("weekly") or () if r.get("state") in ("unaccepted", "accepted", "claimable")]
    if policy == "fixed":
        return choose(orders=[r for r in s.get("orders", []) if r["goods_id"] == fixed],
                      quotes=offers + [r for r in bids if r["goods_id"] == fixed],
                      weekly=[r for r in week if lookup(load_catalog()["weekly"], r["id"], {}).get("goods_id") == fixed])
    if policy == "greedy":
        # Let the same supply solver price each single commitment. Including
        # every sell bid here would accidentally give this baseline a portfolio.
        ongoing = [r for r in week if r["state"] in ("accepted", "claimable")]
        if ongoing:
            return choose(orders=[], weekly=ongoing, quotes=offers)
        choices = [choose(orders=[row], weekly=[], quotes=offers) for row in s.get("orders") or ()]
        choices.extend(choose(orders=[], weekly=[row], quotes=offers) for row in week)
        choices.extend(choose(orders=[], weekly=[], quotes=offers + [row]) for row in bids)
        choices.append(choose(orders=[], weekly=[], quotes=offers))
        return max(choices, key=lambda x: (x["metrics"]["estimated_net"], x["metrics"]["estimated_xp"],
                                           -x["metrics"]["spend"]["fatigue"]))
    raise ValueError(f"未知仿真策略 {policy}")


class Scenario:
    def __init__(self, snapshot, seed, fault_rate, bonus):
        self.s = deepcopy(snapshot)
        self.catalog = load_catalog()
        self.seed, self.fault_rate, self.bonus = seed, fault_rate, bonus
        self.start = self.s["now"]
        self.s.setdefault("stock", {})
        self.s.setdefault("warehouse_costs", {})
        self.s.setdefault("coins", 0)
        self.s.setdefault("xp", 0)
        self.low_cash = self.s["coins"]
        self.start_xp = cumulative_xp(self.s["level"], self.s["xp"])
        self.milestones = {self.s["level"]: 0}
        self.flows = Counter()
        self.pending = {}
        self.log = []
        self.timeline = []
        self.unverified = []
        self.stops = []
        self.items = Counter()
        self.lots = []
        self.weekly_log = []
        self.draws = Counter()
        self.opening_funds = self._funds()
        self._seed_lots()
        self.opening_stock = self._stock_cost()
        self.peak_storage = {w: number(self.s.get(w + "_used")) for w in ("raw", "product", "train")}

    def _funds(self):
        return (self.s["coins"] + number(self.s.get("balance"))
                + sum(number(n) for n in (self.s.get("prepaid") or {}).values()))

    def _stock_cost(self):
        if any(lot["cost"] is None for lot in self.lots):
            return None
        return sum(lot["cost"] for lot in self.lots)

    def _seed_lots(self):
        self.lots.clear()
        for wh, stock in self.s["stock"].items():
            for key, amount in stock.items():
                if not positive(amount):
                    continue
                rate = lookup(self.s["warehouse_costs"].get(wh), key, lookup(self.s.get("unit_costs"), key))
                cost = round_cost(Fraction(str(rate)) * amount) if rate is not None else None
                self.lots.append({"warehouse": wh, "goods_id": int(key), "quantity": amount, "cost": cost})

    def observe(self, patch):
        """Book manual inventory and cash changes separately from the policy."""
        before, stock = self._funds(), self._stock_cost()
        self.s.update(deepcopy(patch))
        if "stock" in patch:
            self._seed_lots()
            after = self._stock_cost()
            if stock is None or after is None:
                self.unverified.append({"now": self.s["now"], "reason": "external_stock_cost"})
            else:
                self.flows["external_stock_cost"] += after - stock
        self.flows["external_funds"] += self._funds() - before
        self.low_cash = min(self.low_cash, self.s["coins"])
        self._check_capacity()
        self._refresh_board()
        _order_inputs(self.s)

    def _check_capacity(self):
        for wh in self.peak_storage:
            used = number(self.s.get(wh + "_used"))
            limit = self.s.get(wh + "_limit")
            if limit is not None and used > limit:
                raise ValueError(f"仿真超仓 {wh}")
            self.peak_storage[wh] = max(self.peak_storage[wh], used)
        if number(self.s.get("power_used")) > number(self.s.get("power_limit"), 10**9):
            raise ValueError("仿真超出电力上限")

    def _refresh_board(self):
        """An unheld bid is not a sale receipt. Only an explicit scenario
        observation can supply the price and tax basis after acquiring stock."""
        s = self.s
        for q in s.get("quotes") or ():
            if q.get("side") == "buy":
                windows = sorted((r for r in q.get("restocks") or () if r.get("verified") is True
                                  and positive(r.get("available_at")) and r["available_at"] <= s["now"]),
                                 key=lambda r: r["available_at"])
                if windows and windows[-1]["available_at"] > number(q.get("stock_epoch")):
                    slot = windows[-1]
                    q.update({k: slot[k] for k in ("quantity", "unit_price", "buy_tax_bps", "expires_at")})
                    q.update(stock_epoch=slot["available_at"],
                             restocks=[r for r in q["restocks"] if r["available_at"] > slot["available_at"]])
                continue
            actual = q.get("on_stock")
            if not actual or q.get("side") != "sell":
                continue
            if "_board" not in q:
                q["_board"] = {k: q[k] for k in ("unit_price", "sell_tax_bps", "quantity", "expires_at")}
            owned = number(lookup(s["stock"].get("train"), q["goods_id"]))
            if not owned:
                q.update(q["_board"], projection=True, tax_basis=0)
            else:
                q.update(unit_price=actual["unit_price"], tax_basis=actual["tax_basis"], projection=False,
                         quantity=min(owned, q["_board"]["quantity"]),
                         sell_tax_bps=actual.get("sell_tax_bps", q["_board"]["sell_tax_bps"]),
                         expires_at=actual.get("expires_at", q["_board"]["expires_at"]))

    def _xp(self, points):
        level = self.s["level"]
        new, xp = advance_level(level, self.s["xp"], points)
        self.s.update(level=new, xp=xp)
        for n in range(level + 1, new + 1):
            self.milestones[n] = self.s["now"] - self.start
            self.s.setdefault("claimable_levels", []).append(n)

    def _quest(self, move):
        op = move["operation"]
        if op in ("schedule", "maintain_raw", "procurement_start", "admit", "deliver", "capture", "work_area", "living_area"):
            for observed in self.s.get("quests") or ():
                task = lookup(self.catalog["quests"], observed["id"])
                if not task or observed.get("state") != "active" or task["operation"] != op:
                    continue
                if task.get("room_id") and task["room_id"] != move.get("room_id"):
                    continue
                if number(observed.get("progress"), None) is not None:
                    observed["progress"] += move.get("count", 1)
                    if observed["progress"] >= task["target"]:
                        observed["state"] = "claimable"
        elif move.get("expected_quest_id"):
            target = _only(self.s["quests"], id=move["expected_quest_id"])
            target["state"] = "claimable"

    def _input_cost(self, move):
        if not move.get("inputs"):
            return 0
        ctx = Context(self.s, {}, {"lots": self.lots})
        state = Label.start(ctx)
        op = move["operation"]
        for key, amount in move["inputs"].items():
            sources = ctx.sources(op)
            if op in ("dispatch", "transfer", "station_load", "deposit", "withdraw"):
                sources = (move["source"],)
            if op == "sell":
                sources = ("train",)
            if not state.take(sources, int(key), amount, ordered=True):
                raise ValueError(f"仿真投入不足或成本未核实 {op}/{key}")
        for (wh, gid), n in state.initial_used.items():
            self.s["stock"][wh][str(gid)] -= n
            if wh.startswith("station_"):
                _only(self.s["destinations"], warehouse=wh)["used"] -= n
            else:
                self.s[wh + "_used"] -= ctx.slots(wh, gid, n)
            remaining = n
            for lot in self.lots:
                if lot["warehouse"] == wh and lot["goods_id"] == gid:
                    take = min(remaining, lot["quantity"])
                    # As in the production journal, integer remainders stay
                    # with the last units rather than rounding each sale.
                    lot["cost"] -= lot["cost"] * take // lot["quantity"]
                    lot["quantity"] -= take
                    remaining -= take
                    if not remaining:
                        break
            if remaining:
                raise ValueError(f"仿真批次缺失 {wh}/{gid}")
        self.lots = [lot for lot in self.lots if lot["quantity"]]
        return state.materials

    def _put(self, wh, gid, n, cost):
        key = str(gid)
        stock = self.s["stock"].setdefault(wh, {})
        old = stock.get(key, 0)
        if cost is None:
            self.unverified.append({"now": self.s["now"], "goods_id": gid, "quantity": n})
            self.s["warehouse_costs"].get(wh, {}).pop(key, None)
            self.s.get("unit_costs", {}).pop(key, None)
        self.lots.append({"warehouse": wh, "goods_id": int(gid), "quantity": n, "cost": cost})
        stock[key] = old + n
        if wh.startswith("station_"):
            dest = _only(self.s["destinations"], warehouse=wh)
            dest["used"] += n
            if dest["used"] > dest["limit"]:
                raise ValueError("仿真超出站点仓容")
            return
        self.s[wh + "_used"] += Context(self.s, {}).slots(wh, gid, n)
        if self.s[wh + "_used"] > self.s[wh + "_limit"]:
            raise ValueError(f"仿真超仓 {wh}")

    def _room_finished(self, move):
        room = self.s["rooms"][str(move["room_id"])]
        room.update(level=move["target_level"], finish_at=0)
        if move["room_id"] == 87500010:
            self.s["research_level"] = room["level"]
        self.s["power_used"] += move["power_delta"]
        self.s["power_limit"] += move["capacity_delta"]
        if not move.get("level_on_submit") or not move.get("duration_seconds"):
            self._quest(move)

    def _mature(self, entry):
        s, move = self.s, entry["move"]
        op = move["operation"]
        if op == "upgrade":
            self._room_finished(move)
            return
        if op in ("schedule", "maintain_raw"):
            slot = _point(s, move) if op == "schedule" else s["rooms"][str(move["room_id"])]
            if slot.get("state") == "suspended":
                return
            slot.update(collectable=sum(move["expected_outputs"].values()), state="ready", finish_at=0)
            s["power_used"] -= move["power"]
            if op == "maintain_raw":
                s["prepaid"][str(move["room_id"])] -= move["expense"]
        elif op == "procurement_start":
            _only(s["procurement"], uid=move["uid"]).update(state="claimable", finish_at=0)
        elif op == "dispatch":
            _only(s["transfers"], uid=move["uid"]).update(state="claimable", finish_at=0)
        elif op == "transfer":
            trip = _only(s["transfers"], fleet_uid=move["fleet_uid"], state="moving")
            self._put(move["destination"], move["goods_id"], move["quantity"], entry["cost"])
            trip.update(state="arrived")
            entry.update(move={"operation": "fleet_return", "finish_at": trip["return_at"],
                               "fleet_uid": move["fleet_uid"]}, mature=False, cost=0)
            self.flows["station_arrivals"] += 1
        elif op == "fleet_return":
            trip = _only(s["transfers"], fleet_uid=move["fleet_uid"], state="arrived")
            s["transfers"].remove(trip)
            s["free_fleets"].append(move["fleet_uid"])
            self.flows["fleet_returns"] += 1

    def _reset(self, when, weekly):
        s = self.s
        self.flows["days"] += 1
        daily = number(s.get("daily_cost"))
        self.flows["daily_fees"] += daily
        bond = min(number(s.get("balance")), daily)
        s["balance"] = number(s.get("balance")) - bond
        s["coins"] -= daily - bond
        rules = self.catalog["rules"]
        if (daily and s.get("auto_top_up") is True
                and s["balance"] * 10000 < rules["deposit_limit"] * rules["auto_top_up_bps"]):
            amount = rules["deposit_limit"] - s["balance"]
            if amount <= s["coins"]:
                self.flows["deposit_transfers"] += amount
                s["balance"] += amount
                s["coins"] -= amount
        if s["coins"] < 0:
            raise ValueError("日费超出仿真可用资金")
        self.low_cash = min(self.low_cash, s["coins"])
        for p in s.get("people") or ():
            if p.get("state") == "sick":
                p["state"] = "idle"
            if p.get("state") == "idle" and Random(f"{self.seed}:{when}:{p['uid']}").random() < self.fault_rate:
                p["state"] = "sick"
                self.flows["sick_days"] += 1
        if "procurement" in s:
            s["procurement"] = [card for card in s["procurement"] if card["state"] in ("running", "claimable")]
        if weekly:
            self.flows["weekly_resets"] += 1
            self.flows["expired"] += sum(x["state"] == "accepted" for x in s.get("weekly", []))
            s.update(weekly=[], weekly_completed=0, weekly_bonus_claimable=False, weekly_bonus_claimed=False)
            s.pop("weekly_deadline", None)

    def advance(self, now):
        """Move the event clock. No button-dependent rewards are auto-collected."""
        s = self.s
        if now < s["now"]:
            raise ValueError("回访时间早于当前仿真时间")
        while s["now"] < now:
            next_day = (_day(s["now"]) + 1) * DAY - STATION_OFFSET
            events = [r["move"]["finish_at"] for r in self.pending.values() if not r["mature"]]
            releases = [p["leave_at"] for p in s.get("people", []) if number(p.get("leave_at")) > s["now"]]
            tick = min(now, next_day, *events, *releases)
            s["now"] = tick
            if tick == next_day:
                self._reset(tick, _week(tick) != _week(tick - 1))
            for key, entry in list(self.pending.items()):
                if not entry["mature"] and entry["move"]["finish_at"] == tick:
                    entry["mature"] = True
                    self._mature(entry)
                    if entry["mature"] and entry["move"]["operation"] in ("upgrade", "fleet_return"):
                        del self.pending[key]
            for person in list(s.get("people") or ()):
                if person.get("leave_at") == tick:
                    s["people"].remove(person)
                    s["population"] = max(0, number(s.get("population")) - 1)
                    fee = lookup(self.catalog["people"], person.get("id"), {}).get("daily_cost", 0)
                    s["daily_cost"] = max(0, number(s.get("daily_cost")) - fee)
                    self.flows["released"] += 1
                    self._xp(1)

    def _start(self, move, materials):
        s = self.s
        op = move["operation"]
        if op == "schedule":
            record = _point(s, move)
            key = ("product", move["workshop"], move["row"], move["column"])
        elif op == "maintain_raw":
            record = s["rooms"][str(move["room_id"])]
            key = ("raw", move["room_id"])
            s["prepaid"][str(move["room_id"])] += move["amount"]
            materials = move["expense"]
        elif op == "procurement_start":
            record = _only(s["procurement"], uid=move["uid"])
            key = ("procurement", move["uid"])
        elif op == "transfer":
            uid = move["fleet_uid"]
            s["free_fleets"].remove(next(f for f in s["free_fleets"] if str(f) == uid))
            record = {**move, "uid": f"{uid}/{s['now']}", "start_ts": s["now"],
                      "return_at": move["finish_at"] + move["duration_seconds"]}
            s.setdefault("transfers", []).append(record)
            key = ("fleet", uid)
            materials += move["cost"]["coins"]
        else:
            record = dict(move)
            s.setdefault("transfers", []).append(record)
            key = ("transit", move["uid"])
            materials += move["cost"]["coins"]
        if key in self.pending:
            raise ValueError("在产工位已被占用")
        if op in ("schedule", "maintain_raw"):
            s["power_used"] += move["power"]
            recipe = lookup(self.catalog["recipes"], move["recipe_id"])
            record.update(recipe_id=move["recipe_id"], collectable=0, reserve_quantity=move["reserve_quantity"],
                          count=move["duration_seconds"] // recipe["period_seconds"])
        record.update(state="moving" if op == "transfer" else "running", finish_at=move["finish_at"])
        self.pending[key] = {"move": move, "cost": materials, "mature": False}

    def _collect(self, move):
        s, op = self.s, move["operation"]
        selected = []
        if op == "collect_products":
            for slot in _only(s["workshops"], index=move["workshop"])["slots"]:
                if slot.get("collectable"):
                    key = ("product", move["workshop"], slot["row"], slot["column"])
                    selected.append(key)
                    slot.update(state="idle", collectable=0, extra=0, effect=0)
            wh = "product"
        elif op == "collect_raw":
            selected.append(("raw", move["room_id"]))
            s["rooms"][str(move["room_id"])].update(state="idle", collectable=0, extra=0, effect=0)
            wh = "raw"
        elif op == "procurement_claim":
            selected.append(("procurement", move["uid"]))
            card = _only(s["procurement"], uid=move["uid"])
            card["state"] = "claimed"
            wh = card.get("warehouse", s.get("procurement_output"))
        else:
            selected.append(("transit", move["uid"]))
            trip = _only(s["transfers"], uid=move["uid"])
            trip["state"] = "claimed"
            wh = trip["destination"]
        costs, counts = Counter(), Counter()
        for key in selected:
            batch = self.pending.pop(key, None)
            if batch:
                item, = batch["move"]["expected_outputs"].items()
                gid, n = item
                counts[gid] += n
                costs[gid] += batch["cost"]
                self._quest(batch["move"])
        for gid, n in move["outputs"].items():
            self._put(wh, gid, n, costs[gid] if counts[gid] == n else None)

    def _check_weekly(self, move):
        """Validate each receipt against the native contract independently
        of the planner's forecast, including the exact last-batch boundary."""
        s, op = self.s, move["operation"]
        rules = self.catalog["rules"]
        if op == "weekly_bonus":
            if (not s.get("weekly_bonus_claimable") or s.get("weekly_bonus_claimed")
                    or number(s.get("weekly_completed")) < rules["weekly_limit"]
                    or move.get("reward") != reward({"items": rules["weekly_reward"]})):
                raise ValueError("每周额外奖励未满足或重复领取")
            return
        row = _only(s["weekly"], id=move["order_id"], index=move["index"])
        config = lookup(self.catalog["weekly"], row["id"])
        if (not config or s["level"] < rules["weekly_level"] or row["batch"] != config["batch"]
                or row["total"] != config["total"] or row["progress"] % row["batch"]):
            raise ValueError("周单规格或进度无效")
        due = min(number(row.get("deadline", s.get("weekly_deadline"))),
                  ((_week(s["now"]) + 1) * 7 - 3) * DAY - STATION_OFFSET)
        combined = s.get("weekly_tail_combined") is True
        if op == "weekly_accept":
            active = sum(r["state"] in ("accepted", "claimable") for r in s["weekly"])
            if (row["state"] != "unaccepted" or row["progress"] or s["now"] >= due
                    or active + number(s.get("weekly_completed")) >= rules["weekly_limit"]
                    or move.get("reward") or move.get("inputs")):
                raise ValueError("周单无法再接取")
        elif op == "weekly_deliver":
            elapsed = number(s.get("weekly_batch_seconds")) or 30
            if (row["state"] != "accepted" or move["progress"] != row["progress"]
                    or move["batches"] != 1 or row["progress"] + row["batch"] > row["total"]
                    or move["inputs"] != {str(config["goods_id"]): row["batch"]} or s["now"] + elapsed >= due):
                raise ValueError("周单批数、余量或截止时间不符")
            expected = reward(config)
            if combined and row["progress"] + row["batch"] == row["total"]:
                for k in ("coins", "xp", "tickets"):
                    expected[k] += config["tail"][k]
            if move.get("reward") != expected:
                raise ValueError("周单本批金额或尾奖不符")
        elif (op != "weekly_claim" or combined or row["state"] != "claimable" or s["now"] >= due
              or row["progress"] != row["total"] or move.get("reward") != reward(config["tail"])):
            raise ValueError("尾奖不可单独领取")

    def _record_weekly(self, move):
        s, op = self.s, move["operation"]
        if op == "weekly_bonus":
            s.update(weekly_bonus_claimable=False, weekly_bonus_claimed=True)
            self.flows["weekly_bonuses"] += 1
            self.weekly_log.append({"week": _week(s["now"]), "time": s["now"], "event": "bonus",
                                    "items": dict(move["reward"]["items"])})
            return
        row = _only(s["weekly"], id=move["order_id"], index=move["index"])
        config = lookup(self.catalog["weekly"], row["id"])
        if op == "weekly_accept":
            row["state"] = "accepted"
            self.flows["accepted"] += 1
            return
        if op == "weekly_deliver":
            row["progress"] += move["quantity"]
            self.flows["weekly_batches"] += 1
            self.flows["weekly_units"] += move["quantity"]
            self.flows["weekly_batch_income"] += config["coins"]
            if row["progress"] < row["total"]:
                return
            if s.get("weekly_tail_combined") is not True:
                row["state"] = "claimable"
                return
        row["state"] = "claimed"
        s["weekly_completed"] = number(s.get("weekly_completed")) + 1
        self.flows["fulfilled"] += 1
        self.flows["weekly_tail_income"] += config["tail"]["coins"]
        if s["weekly_completed"] == self.catalog["rules"]["weekly_limit"] and not s.get("weekly_bonus_claimed"):
            s["weekly_bonus_claimable"] = True
        self.weekly_log.append({"week": _week(s["now"]), "time": s["now"], "event": "complete",
                                "order_id": row["id"], "quantity": row["total"],
                                "tail_combined": op == "weekly_deliver", "tail": config["tail"]})

    def _check_trade(self, move):
        s, side, gid, n = self.s, move["operation"], move["goods_id"], move["quantity"]
        q = _only([r for r in s["quotes"] if city_name(r["city"]) == city_name(s["city"])],
                  goods_id=gid, side=side)
        if (not positive(n) or n > q["quantity"] or q["expires_at"] <= s["now"]
                or move["unit_price"] != q["unit_price"] or q.get("projection") or move.get("projection")):
            raise ValueError("仿真成交缺少有效实物报价")
        if side == "buy":
            bill = settle_amounts(q["unit_price"] * n, 0, q["buy_tax_bps"], 0)
            if bill.buy_total != move["cost"]["coins"] or bill.buy_tax != move["buy_tax"]:
                raise ValueError("仿真买入税费不符")
        else:
            bill = settle_amounts(q.get("tax_basis", 0) * n, q["unit_price"] * n, 0, q["sell_tax_bps"])
            if bill.sell_total != move["reward"]["coins"] or bill.sell_tax != move["sell_tax"]:
                raise ValueError("仿真卖出税费不符")
        return q

    def apply(self, move):
        s, op = self.s, move["operation"]
        if move.get("duration_seconds"):
            move = {**move, "finish_at": s["now"] + move["duration_seconds"]}
        if move.get("not_before", 0) > s["now"]:
            raise ValueError("动作尚未到可执行时间")
        if op.startswith("weekly_"):
            self._check_weekly(move)
        if op in ("buy", "sell"):
            quote = self._check_trade(move)
        self.log.append({"time": s["now"], **deepcopy(move)})
        if op == "weekly_deliver":
            self.advance(s["now"] + (number(s.get("weekly_batch_seconds")) or 30))
            self.log[-1]["receipt_at"] = s["now"]
        costs, credit = move["cost"], move.get("reward", {})
        for k in RESOURCES:
            if costs[k] or credit.get(k):
                s[k] = s.get(k, 0) + (costs[k] if k == "fatigue" else credit.get(k, 0) - costs[k])
        if credit.get("items", {}).get("11400265"):
            s["warrants"] = number(s.get("warrants")) + credit["items"]["11400265"]
        self.items.update(credit.get("items") or {})
        self._xp(credit.get("xp", 0))
        self.low_cash = min(self.low_cash, s["coins"])
        self.flows["income"] += credit.get("coins", 0)
        self.flows["fatigue"] += costs["fatigue"]
        self.flows["tickets_earned"] += credit.get("tickets", 0)
        self.flows["tickets_spent"] += costs["tickets"]
        inputs = self._input_cost(move)
        if op in ("deliver", "weekly_deliver", "sell"):
            self.flows["sold_cost"] += inputs
        if op in ("upgrade", "upgrade_machine", "upgrade_train", "expand", "unlock_recipe",
                  "work_area", "living_area", "new_workshop", "new_dormitory", "fleet"):
            self.flows["investment"] += costs["coins"] + move.get("material_cost", 0)
        if op == "upgrade":
            if move["duration_seconds"]:
                room = s["rooms"][str(move["room_id"])]
                room["finish_at"] = s["now"] + move["duration_seconds"]
                room["target_level"] = move["target_level"]
                # In 1.7.975 the animal-fibre 1→2 upgrade advances the
                # displayed level and quest before its 900 s production lock.
                if move.get("level_on_submit"):
                    room["level"] = move["target_level"]
                    self._quest(move)
                self.pending["room", move["room_id"]] = {
                    "move": dict(move, finish_at=room["finish_at"]), "cost": 0, "mature": False}
            else:
                self._room_finished(move)
        elif op in ("work_area", "new_workshop", "living_area", "new_dormitory"):
            work = op in ("work_area", "new_workshop")
            rooms = s["workshops" if work else "dormitories"]
            if op.startswith("new_"):
                rooms.append({"index": move["room"], **({"slots": []} if work else {"areas": [], "unlocked": 0})})
            room = _only(rooms, index=move["room"])
            added = [move["area"]] if "area" in move else range(1, move["added_areas"] + 1)
            for area in added:
                if work:
                    room["slots"].extend({"row": row, "column": area, "uid": "", "state": "empty", "level": 1}
                                         for row in range(1, 4))
                else:
                    room["areas"].append(area)
                    room["unlocked"] += 1
                    for key in ("beds", "free_beds", "admission_limit"):
                        if key in s:
                            s[key] += self.catalog["rules"]["room_beds"]
            s["power_used"] += move["power"]
            self._quest(move)
        elif op == "fleet":
            s["fleet_count"] = move["target_level"]
            self._quest(move)
        elif op == "upgrade_machine":
            _point(s, move)["level"] = move["target_level"]
            self._quest(move)
        elif op == "upgrade_train":
            self.flows["equipment_inputs"] += move["material_cost"]
            for key, amount in move["materials"].items():
                s["materials"][key] -= amount
            s.update(train_level=move["target_level"], train_recipes=s["train_upgrade"]["train_recipes"])
            s.pop("train_upgrade")
        elif op == "expand":
            s[move["kind"] + "_limit"] += move["quantity"]
            self._quest(move)
        elif op == "claim_task":
            row = _only(s["quests"], id=move["quest_id"])
            row["state"] = "claimed"
            # Only injected historical progress can make a successor claimable.
            for qid in lookup(self.catalog["quests"], row["id"])["next"]:
                if not any(r["id"] == qid for r in s["quests"]):
                    s["quests"].append({"id": qid, "state": "active"})
        elif op == "claim_level":
            s.setdefault("claimed_levels", []).append(move["level"])
            s["claimable_levels"].remove(move["level"])
        elif op == "unlock_recipe":
            s.setdefault("unlocked_recipes", []).append(move["recipe_id"])
            s.setdefault("formulas", []).append(move["item_id"])
            for fid in list(s.get("locked_train_recipes", [])):
                if lookup(self.catalog["train"], fid)["blueprint"].get("item_id") == move["item_id"]:
                    s["locked_train_recipes"].remove(fid)
                    s.setdefault("train_recipes", []).append(fid)
        elif op == "deliver":
            row = _only(s["orders"], id=move["order_id"], index=move["index"])
            s["orders"].remove(row)
            self._quest(move)
        elif op.startswith("weekly_"):
            self._record_weekly(move)
        elif op == "manufacture":
            formula = lookup(self.catalog["train"], move["formula_id"])
            n = sum(move["outputs"].values())
            if self.bonus:
                for _ in range(move["batches"]):
                    # Pair the nth batch of each formula across policies even
                    # when the UI grouped the same batches differently.
                    fid = move["formula_id"]
                    rng = Random(f"{self.seed}:{fid}:{self.draws[fid]}")
                    self.draws[fid] += 1
                    for drop in formula["added"]:
                        if rng.random() < drop["chance"]:
                            n += rng.randint(drop["numMin"], drop["numMax"])
            self._put(s["train_output"], formula["goods_id"], n, inputs)
        elif op in ("withdraw", "deposit", "station_load"):
            self._put(move["destination"], move["goods_id"], move["quantity"], inputs)
        elif op in ("schedule", "maintain_raw", "procurement_start", "dispatch", "transfer"):
            self._start(move, inputs)
        elif op in ("collect_products", "collect_raw", "procurement_claim", "receive"):
            self._collect(move)
        elif op in ("buy", "sell"):
            quote["quantity"] -= move["quantity"]
            if "_board" in quote:
                quote["_board"]["quantity"] -= move["quantity"]
            self.flows[op + "_tax"] += move[op + "_tax"]
            if op == "buy":
                self.flows["purchased"] += costs["coins"]
                self._put("train", move["goods_id"], move["quantity"], costs["coins"])
        elif op == "travel":
            self.flows["operating"] += costs["coins"]
            self.advance(s["now"] + move["duration_seconds"])
            s.update(city=move["city"], at_base=move["city"] in ("云岫桥", "云岫桥基地"))
            for quote in s.get("quotes") or ():
                if (city_name(quote["city"]) == city_name(move["city"]) and quote.get("restock_on_return") is True
                        and positive(quote.get("restock_quantity")) and not quote.get("quantity")):
                    quote.update(quantity=quote["restock_quantity"],
                                 unit_price=quote.get("restock_unit_price", quote["unit_price"]))
        elif op == "top_up":
            s["balance"] += move["quantity"]
        elif op == "staff":
            _point(s, move).update(uid=move["uid"], state="idle")
            _only(s["people"], uid=move["uid"])["state"] = "assigned"
        elif op == "admit":
            for uid in move["uids"]:
                person = _only(s["candidates"], uid=uid)
                s["candidates"].remove(person)
                s.setdefault("people", []).append(dict(person, state="idle"))
            s["waiting_count"] -= move["count"]
            s["population"] += move["count"]
            s["daily_cost"] = number(s.get("daily_cost")) + move["daily_fee"]
            self._quest(move)
        elif op == "capture":
            self.flows["operating"] += costs["coins"]
            arrivals = s.get("capture_outcomes")
            captured = arrivals.pop(0) if arrivals else []
            s.setdefault("candidates", []).extend(captured)
            s["waiting_count"] += len(captured)
            self._quest(dict(move, count=len(captured)))
        else:
            raise ValueError(f"未实现仿真动作 {op}")
        self._refresh_board()
        self._check_capacity()
        _order_inputs(s)
        if s["coins"] < 0 or number(s.get("fatigue")) > number(s.get("fatigue_max"), 10**9):
            raise ValueError("仿真预算越界")

    @property
    def net(self):
        return self.flows["income"] - sum(self.flows[k] for k in ("investment", "sold_cost", "daily_fees", "operating"))

    def report(self):
        s = self.s
        stock = self._stock_cost()
        work = sum(row["cost"] for row in self.pending.values()
                   if row["mature"] or row["move"]["operation"] != "maintain_raw")
        funds_delta = self._funds() - self.opening_funds
        difference = None
        if stock is not None and self.opening_stock is not None and not self.unverified:
            difference = (funds_delta + stock + work - self.opening_stock - self.flows["external_stock_cost"]
                          - self.flows["external_funds"] - self.flows["equipment_inputs"] - self.net)
        return {
            "evidence": "offline_simulation", "net": self.net, "flows": dict(self.flows), "cash_min": self.low_cash,
            "cash_end": s["coins"], "funds_delta": funds_delta, "opening_stock_cost": self.opening_stock,
            "ending_stock_cost": stock, "reconciliation_difference": difference, "peak_storage": self.peak_storage,
            "weekly_log": self.weekly_log, "items_earned": dict(self.items),
            "net_per_100_fatigue": round(100 * self.net / self.flows["fatigue"], 2) if self.flows["fatigue"] else None,
            "level": s["level"], "xp": s["xp"], "xp_gain": cumulative_xp(s["level"], s["xp"]) - self.start_xp,
            "seconds_to_level": self.milestones, "pending": len(self.pending), "stock": s["stock"],
            "ending_work_cost": work,
            "unverified": self.unverified, "actions": self.log, "visits": self.timeline, "stops": self.stops,
        }


def simulate(snapshot, *, visits, budget, policy="planner", fixed_goods_id=None, observations=None, seed=0,
             fault_rate=0.0, bonus=False, max_actions=128, audit_single=False):
    """Run the exact same policy at ordered UTC-second visits, replanning every step.

    observations[t] replaces just the specified fields at that visit. A day
    reset accrues fees but does not restore fatigue without an observation.
    The optional comparison prices a second strategy at each *identical*
    decision point. It never applies that alternative or reads a future bid.
    """
    checks = []
    if not 0 <= fault_rate <= 1 or not positive(max_actions):
        raise ValueError("仿真参数无效")
    sim = Scenario(snapshot, seed, fault_rate, bonus)
    visits = list(visits)
    if not visits or any(t < snapshot["now"] for t in visits) or visits != sorted(set(visits)):
        raise ValueError("回访日历应严格递增")
    for index, t in enumerate(visits):
        if t < sim.s["now"]:
            sim.stops.append({"time": t, "reason": "仍在行车"})
            continue
        sim.advance(t)
        sim.observe(lookup(observations, t, {}))
        sim.s["next_visit_at"] = visits[index + 1] if index + 1 < len(visits) else None
        sim.s["visit_times"] = visits[index + 1:]
        left = {k: number(budget.get(k)) for k in RESOURCES}
        for _ in range(max_actions):
            result = _select(sim.s, left, policy, fixed_goods_id, sim.lots)
            if audit_single and policy == "planner":
                other = _select(sim.s, left, "greedy", fixed_goods_id, sim.lots)
                checks.append({"time": sim.s["now"], "actions_before": len(sim.log),
                               "joint": result["metrics"]["estimated_net"],
                               "single": other["metrics"]["estimated_net"],
                               "truncated": result["metrics"]["truncated"]})
            if not result["actions"]:
                break
            move = result["actions"][0]
            for key, amount in move["cost"].items():
                left[key] -= amount
                if left[key] < 0:
                    raise ValueError(f"仿真超出 {key} 预算")
            sim.apply(move)
            if move["operation"] == "capture" and not sim.s.get("waiting_count"):
                break
        else:
            sim.stops.append({"time": t, "reason": "达到单次动作上限"})
        sim.timeline.append({"time": t, "ended_at": sim.s["now"], "level": sim.s["level"], "xp": sim.s["xp"], "net": sim.net,
                             "actions": len(sim.log), "pending": len(sim.pending)})
    report = sim.report()
    if audit_single and policy == "planner":
        report["decision_checks"] = checks
    return report


def compare_strategies(snapshot, *, seeds, fixed_goods_id, **scenario):
    """Pair exogenous events by seed, server day and entity, independent of policy."""
    seeds = tuple(seeds)
    if not seeds:
        raise ValueError("需要至少一个配对种子")
    rows = {}
    for name in POLICIES:
        results = [simulate(snapshot, seed=seed, policy=name, fixed_goods_id=fixed_goods_id, **scenario)
                   for seed in seeds]
        net = sorted(r["net"] for r in results)
        rows[name] = {"median_net": median(net), "p10_net": net[(len(net) - 1) // 10],
                      "worst_net": net[0], "median_xp": median(r["xp_gain"] for r in results),
                      "cash_min": min(r["cash_min"] for r in results),
                      "runs": [dict(seed=seed, **{k: r[k] for k in (
                          "net", "xp_gain", "level", "seconds_to_level", "stock", "flows", "peak_storage",
                          "cash_min", "cash_end", "net_per_100_fatigue", "ending_stock_cost",
                          "ending_work_cost", "reconciliation_difference", "items_earned", "weekly_log", "stops")})
                          for seed, r in zip(seeds, results)]}
    return rows
