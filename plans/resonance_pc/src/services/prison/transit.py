"""Distinguish a prison fleet, a station warehouse and the train it serves."""
from __future__ import annotations

from .model import action, positive
from .observation import Pause

PANEL = "UI/Prison/TransitCenter/TransitCenter"


def current_destination(s):
    city = s.get("city_id")
    if not city or s.get("station_status") != -1 or s.get("arrived") != 2:
        return None
    matches = [row for row in s.get("destinations", ()) if row["station_id"] == city
               and row["warehouse"] == f"station_{city}"]
    return matches[0] if len(matches) == 1 else None


def shipment_move(snapshot, catalog, source, gid, n):
    """Compute rounded cost once for this consignment. A vehicle remains
    occupied on its return leg, even after the goods become available."""
    dest = current_destination(snapshot)
    fleet = snapshot.get("free_fleets") or []
    level = (snapshot.get("rooms", {}).get("87500021") or {}).get("level")
    table = catalog["rooms"]["87500021"]["levels"].get(str(level))
    if not table or not dest or not fleet or source not in ("product", "raw") or not positive(n):
        return
    d = dest.get("distance")
    if (not positive(d) or not positive(dest.get("limit")) or type(dest.get("used")) is not int
            or not 0 <= dest["used"] <= dest["limit"] - n or not positive(table.get("goods_per_100km"))
            or not positive(table.get("seconds_per_100km"))):
        return
    sid = dest["station_id"]
    if any(r.get("route_id") == sid and r.get("state") == "moving" for r in snapshot.get("transfers", ())):
        return
    fee = (d * n * table["goods_per_100km"] + 50) // 100
    duration = (d * table["seconds_per_100km"] + 99) // 100
    goods = {str(gid): n}
    return action("transfer", goods_id=gid, quantity=n, source=source, destination=dest["warehouse"],
                  fleet_uid=str(fleet[0]), route_id=sid, distance=d, duration_seconds=duration,
                  seconds_per_100km=table["seconds_per_100km"], finish_at=snapshot["now"] + duration,
                  inputs=goods, expected_outputs=goods, cost={"coins": fee})


def arrivals(state, gid, needed, destinations):
    """Plan a fleet only when the train at its destination actually needs it."""
    ctx = state.context
    if ("train" not in destinations or "station_load" not in ctx.capabilities
            or state.city != ctx.s.get("city") or not positive(needed)):
        return
    dest = current_destination(ctx.s)
    if not dest or not positive(dest.get("limit")):
        return
    source = dest["warehouse"]
    amount = {str(gid): needed}
    load = action("station_load", source=source, destination="train", station_id=dest["station_id"],
                  goods_id=gid, quantity=needed, inputs=amount, outputs=amount)
    if state.inventory[source, gid] >= needed:
        next_state = state.step(load)
        if next_state and next_state.transfer(source, "train", gid, needed):
            yield next_state
    if "transfer" not in ctx.capabilities:
        return
    for origin in ("product", "raw"):
        if origin in destinations or state.inventory[origin, gid] < needed:
            continue
        move = shipment_move(ctx.s, ctx.catalog, origin, gid, needed)
        if not move:
            continue
        route = state.step(move, elapsed=move["duration_seconds"], token=("fleet", move["fleet_uid"]))
        if route:
            # This projected subsequent move must never execute until a real
            # station read and a confirmed arrival have closed the batch.
            route = route.step(load)
            if route and route.transfer(origin, "train", gid, needed):
                yield route


async def preview(ui, move):
    if move["operation"] == "station_load":
        from .market import MARKET

        row = await ui.market.select(move["station_id"])
        if not row.get("can_trade") or row["city_id"] != move["station_id"]:
            raise Pause("目的地未停稳或仓库未开放。")
        await ui.navigate(row, "open_market", station_id=move["station_id"])
        await ui.navigate(await ui.wait(MARKET), "open_station_store", station_id=move["station_id"])
        row = await ui.wait(MARKET, test=lambda p: p.get("station_warehouse") and p.get("station_dirty") is False)
        goods = [q for q in row.get("station_goods", ()) if q["goods_id"] == move["goods_id"]
                 and q["quantity"] >= move["quantity"]]
        if len(goods) != 1:
            raise Pause("站点未确认收到对应货物。")
        return {**goods[0], "station_id": move["station_id"], "quantity": move["quantity"]}
    await ui.navigate(await ui.overview(), "room", room_id=87500021)
    row = await ui.wait(PANEL, test=lambda p: p.get("fleet_routes") is not None)
    if move["operation"] == "fleet":
        target, coins = move["target_level"], move["cost"]["coins"]
        cost = row.get("fleet_price") or {}
        if (row.get("fleet_count") != target - 1 or row.get("fleet_limit", 0) < target
                or cost.get("id") != 11400001 or cost.get("num") != coins or row.get("ship_quantity") != 0):
            raise Pause("转运车队数量、允许上限或费用有变化。")
        return {"target_level": target, "coins": coins}
    routes = [r for r in row["fleet_routes"] if r.get("id") == move["route_id"]]
    if (len(routes) != 1 or routes[0]["limit"] - routes[0]["used"] < move["quantity"]
            or str(row.get("fleet_index")) != move["fleet_uid"] or row.get("ship_quantity") != 0):
        raise Pause("转运车队、路线或目的仓可用空间已变化。")
    params = {k: move[k] for k in ("source", "fleet_uid", "route_id", "distance", "quantity", "goods_id",
                                   "seconds_per_100km")}
    params.update(index=routes[0]["index"], coins=move["cost"]["coins"])
    await ui.navigate(row, "shipment_preview", **params)
    row = await ui.wait(PANEL, test=lambda p: p.get("route_selected") == move["route_id"]
                        and p.get("ship_quantity") == move["quantity"])
    fee = (row["transit_rate"] * row["route_distance"] * row["ship_quantity"] + 50) // 100
    if fee != params["coins"] or row.get("route_distance") != move["distance"]:
        raise Pause("转运费用或里程与预期不符。")
    return params
