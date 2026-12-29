"""Station market quotes and travel. A route is a candidate until the game confirms it."""
from __future__ import annotations

import asyncio
import json
import time
from functools import lru_cache
from uuid import uuid4

from .catalog import DEFAULT_PATH, load_catalog
from .history import TTL
from .observation import Pause, check_cancel
from .supply import city_name, matrix_fatigue

MAIN = "UI/MainUI/MainUI"
MARKET = "UI/HomeTrade/HomeTrade"


@lru_cache(maxsize=1)
def stations():
    data = json.loads(DEFAULT_PATH.with_name("trailer_route_distances.json").read_text(encoding="utf8"))
    return {city_name(v): data["native_city_ids"][k] for k, v in data["cities"].items()
            if k in data["native_city_ids"]}


def travel_limit(s):
    # The departure screen shows only the initial refill. The station can
    # also debit the rush charges used while auto-cruising.
    if not all(type(s.get(k)) is int and s[k] >= 0 for k in ("refuel_cost", "fuel_limit", "fuel_unit")):
        return None
    return s["refuel_cost"] + s["fuel_limit"] * s["fuel_unit"]


def routes(s):
    if travel_limit(s) is None or not s.get("durability") or not s.get("city"):
        return []
    origin = city_name(s["city"])
    return [{"origin": origin, "city": city, "fatigue": fatigue, "coins": travel_limit(s),
             "duration_seconds": max(60, (fatigue - 14) * 10)}
            for city in stations() if city != origin and (fatigue := matrix_fatigue(origin, city))]


def quotes(row, *, include_unstocked=False):
    """Never treat a catalog listing, a cart or an expired observation as stock."""
    if (row["panel"] != MARKET or not row.get("trade_active") or row.get("trade_station") != row["city_id"]
            or row.get("trade_money") != row.get("coins") or row.get("trade_cart") != []
            or row.get("trade_activity_tax") != 0 or row.get("market_side") not in {"buy", "sell"}):
        return []
    side, tax = row["market_side"], row.get("market_tax")
    if type(tax) not in (float, int) or not 0 <= tax <= 1:
        return []
    rate = round(tax * 10000)
    if abs(tax * 10000 - rate) > 0.00001:
        return []
    result = []
    for item in row.get("market", []):
        gid = item.get("goods_id")
        if (str(gid) not in load_catalog()["goods"] or item.get("banned")
                or type(item.get("quantity")) is not int or item["quantity"] <= 0
                or type(item.get("unit_price")) is not int or item["unit_price"] <= 0):
            continue
        if side == "buy" and (item.get("quest") is not True or item.get("reputation") is not True):
            continue
        if side == "sell" and (item.get("is_local") or not item.get("active")):
            continue
        result.append({"city": city_name(row["city"]), "goods_id": gid, "listing_id": item["id"],
                       "side": side, "quantity": item["quantity"], "unit_price": item["unit_price"],
                       "tax_basis": item.get("avg_price"), side + "_tax_bps": rate,
                       "expires_at": row["now"] + TTL, "observed_at": row["now"]})
    if include_unstocked and side == "sell":
        # The local acquisition board has live unit bids even for products
        # we do not yet carry. Estimate tax against a zero basis until the
        # finished stack is aboard. A bid cannot populate a sale cart.
        listed = {q["goods_id"] for q in result}
        for offer in row.get("offers") or ():
            gid = offer.get("goods_id")
            price = offer.get("unit_price")
            if (str(gid) not in load_catalog()["goods"] or gid in listed or type(price) is not int
                    or price <= 0 or not row.get("train_limit")):
                continue
            result.append({"city": city_name(row["city"]), "goods_id": gid, "listing_id": offer["id"],
                           "side": side, "quantity": row["train_limit"], "unit_price": price,
                           "tax_basis": 0, "sell_tax_bps": rate, "projection": True,
                           "expires_at": row["now"] + TTL, "observed_at": row["now"]})
            listed.add(gid)
    return result


class Market:
    def __init__(self, ui):
        self.ui = ui
        self.visited = set()
        self.live = {}
        self.surveyed = set()

    def restore(self, history, city):
        # Require a fresh local survey; remote prices can support a short
        # journey only within their original lifetime.
        self.live = {key: rows for key, rows in history.last.items()
                     if key[0] in stations() and key[0] != city_name(city)}

    def current(self, now):
        values = []
        for key, rows in tuple(self.live.items()):
            fresh = [q for q in rows if q["observed_at"] <= now < q["expires_at"]]
            if rows and not fresh:
                self.visited.discard(key)
                self.live.pop(key)
            else:
                values.extend(fresh)
        return values

    async def map(self):
        row = await self.ui.panel()
        if row["panel"] != MAIN:
            row = await self.ui.return_main()
        if not row.get("map_open"):
            await self.ui.navigate(row, "open_map")
        return await self.ui.wait(MAIN, test=lambda p: p.get("map_open") is True)

    async def select(self, station):
        row = await self.map()
        if row.get("destination_preview") != station:
            await self.ui.navigate(row, "select_station", station_id=station)
        return await self.ui.wait(MAIN, test=lambda p: p.get("map_open") and p.get("destination_preview") == station)

    async def close(self, row):
        if row["panel"] == MARKET and row.get("station_warehouse"):
            if row.get("station_dirty") is not False:
                raise Pause("站点仓库调拨尚未核实。")
            await self.ui.navigate(row, "trade_close")
            row = await self.ui.wait(MARKET, test=lambda p: not p.get("station_warehouse"))
        if row["panel"] == MARKET and row.get("trade_active"):
            if row.get("trade_cart"):
                raise Pause("交易所有未结算货物，已保留现场。")
            await self.ui.navigate(row, "trade_close")
            row = await self.ui.wait(MARKET, test=lambda p: not p.get("trade_active"))
        if row["panel"] == MARKET:
            await self.ui.navigate(row, "trade_close")
            row = await self.ui.wait(MAIN)
        if row["panel"] == MAIN and row.get("map_open"):
            await self.ui.navigate(row, "close_map")
            row = await self.ui.wait(MAIN, test=lambda p: not p.get("map_open"))
            # HomeMapType changes before the closing animation releases the profile button.
            await asyncio.sleep(0.8)
        return row

    async def open(self, side):
        row = await self.ui.panel()
        if row["panel"] == MARKET and row.get("trade_active") and row.get("market_side") != side:
            row = await self.close(row)
        if row["panel"] != MARKET:
            row = await self.select(row["city_id"])
            if not row.get("can_trade"):
                raise Pause("当前车站没有可核实的交易所入口。")
            await self.ui.navigate(row, "open_market", station_id=row["city_id"])
            row = await self.ui.wait(MARKET)
        if not row.get("trade_active"):
            await self.ui.navigate(row, "trade_" + side)
        return await self.ui.wait(MARKET, test=lambda p: p.get("market_side") == side and "market" in p)

    async def refresh(self, side):
        row = await self.open(side)
        if row.get("trade_cart"):
            raise Pause("已存在人工选货，停止自动选货。")
        key = (city_name(row["city"]), side)
        self.visited.add(key)
        self.surveyed.add(key)
        self.live[key] = quotes(row, include_unstocked=True)
        return row

    def invalidate(self, *sides):
        for key in tuple(self.live):
            if key[1] in sides:
                del self.live[key]
                self.visited.discard(key)

    async def compare(self, snapshot, capabilities):
        """Collect one consistent buy/sell board at the current station."""
        if not snapshot.get("city_id") or not snapshot.get("city") or snapshot.get("arrived") != 2:
            return False
        city = city_name(snapshot["city"])
        self.current(snapshot["now"])
        need = [side for side in ("sell", "buy") if side in capabilities and (city, side) not in self.visited]
        if not need:
            return False
        row = await self.select(snapshot["city_id"])
        if not row.get("can_trade"):
            self.visited.update((city, side) for side in need)
            await self.close(row)
            return False
        for side in need:
            row = await self.refresh(side)
        await self.close(row)
        return True

    async def departure(self, action):
        target = stations()[city_name(action["city"])]
        row = await self.select(target)
        cost = action["cost"]
        if (not row.get("can_travel") or not row.get("durability") or row.get("train_used", 0) > row["train_limit"]
                or row["city_id"] != stations()[city_name(action["origin"])]
                or row.get("travel_fatigue") != cost["fatigue"] or travel_limit(row) != cost["coins"]):
            raise Pause("地图、燃料费用或行车疲劳与原计划不一致，未发车。")
        return {"origin_id": row["city_id"], "station_id": target, "fatigue": cost["fatigue"], "coins": cost["coins"]}

    async def arrival(self, action, *, resume=False):
        end = time.monotonic() + max(600, action["duration_seconds"] * 3)
        target = stations()[city_name(action["city"])]
        continued, entered = resume, False
        max_used = 0
        while time.monotonic() < end:
            check_cancel()
            row = await self.ui.panel()
            max_used = max(max_used, row.get("fatigue") or 0)
            if row.get("empty_tip") and not continued:
                await self.ui.navigate(row, "confirm_departure", station_id=target)
                continued = True
            elif row["panel"] == MAIN and row.get("can_arrive") and not entered:
                await self.ui.navigate(row, "arrive", station_id=target)
                entered = True
            elif (row["panel"] == MAIN and not row.get("map_open") and row.get("city_id") == target
                  and not row.get("traveling") and row.get("station_status") == -1 and row.get("arrived") == 2):
                for side in ("buy", "sell"):
                    self.live.pop((city_name(action["city"]), side), None)
                self.visited.clear()
                return max_used
            await asyncio.sleep(0.9)
        raise Pause("未核实目标站到达，已保留行车记录。")

    async def clear_selection(self, params):
        """Undo only our own unsent selection. No price or trade confirmation."""
        row = await self.ui.panel()
        if (row["panel"] != MARKET or row.get("market_side") != params["side"]
                or row.get("city_id") != params["station_id"] or row.get("trade_cart") != [
                    {"id": params["listing_id"], "quantity": params["quantity"]}]):
            raise Pause("交易所选货已变化，已保留现场。")
        await self.ui.navigate(row, "clear_selection", selection=params["selection"])
        await self.ui.wait(MARKET, test=lambda p: p.get("trade_cart") == [])
        self.invalidate(params["side"])

    async def cart(self, action):
        side = action["operation"]
        row = await self.open(side)
        matches = [q for q in quotes(row) if q["goods_id"] == action["goods_id"]]
        if len(matches) != 1 or row["now"] >= action["expires_at"] or city_name(row["city"]) != city_name(action["city"]):
            raise Pause("当前货品、城市或报价时效已变化。")
        quote = matches[0]
        if action["quantity"] > quote["quantity"] or action["unit_price"] != quote["unit_price"]:
            raise Pause("实际价格或余量与预览不符。")
        if action.get("projection"):
            raise Pause("预估售价必须先刷新为当前实物报价。")
        args = {k: action[k] for k in ("quantity", "unit_price", "goods_id", "expires_at")}
        amount = action["cost"]["coins"] if side == "buy" else action["reward"]["coins"]
        args.update(side=side, listing_id=quote["listing_id"], station_id=row["city_id"], amount=amount,
                    selection=uuid4().hex)
        await self.ui.navigate(row, "select_goods", **args)
        await self.ui.wait(MARKET, test=lambda p: p.get("trade_cart") == [
            {"id": quote["listing_id"], "quantity": action["quantity"]}])
        return args
