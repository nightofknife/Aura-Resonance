"""Turn a shortage into a bounded next stop. A reference price never authorizes a trade."""
from __future__ import annotations

from ..resonance_pc_trade_settlement import settle_amounts
from .catalog import load_catalog
from .model import action, available_budget
from .supply import city_name


def _first_leg(s, route, budget, visited):
    items = route["purchases"]
    table = load_catalog()
    here = city_name(s["city"])
    order = next((o for o in s["orders"] if o["index"] == route["index"] and o["id"] == route["order_id"]), None)
    if (not order or order.get("state") not in ("available", "insufficient", "active")
            or order.get("goods_id") != route["goods_id"] or order.get("required") != route["required"]
            or sum(o["id"] == order["id"] for o in s["orders"]) != 1
            or route["guaranteed_total"] < order["required"] or route["fatigue"] > budget["fatigue"]
            or route["tickets"] > budget["tickets"]):
        return
    capabilities = set(s["capabilities"])
    if route["batches"]:
        if "manufacture" not in capabilities:
            return
        recipe = table["train"][str(route["formula_id"])]
        if recipe["conflict"] or any((s.get("train_core") or {}).get(k, 0) < n for k, n in recipe["core"].items()):
            return
    if route["workshop_hours"] and ("schedule" not in capabilities or "collect_products" not in capabilities):
        return
    if route["investment"] and ("unlock_recipe" not in capabilities
                                or s.get("research_level", 0) < route["blueprint"]["research_level"]):
        return
    if budget["coins"] < route["investment"] + route["reference_material_total"] + route["travel_cost"]:
        return
    # A failed survey does not keep driving around or buying half an order.
    if any((p["city"], "buy") in visited and p["available"] is None for p in items):
        return
    local = [p for p in items if city_name(p["city"]) == here]
    if local and "buy" in capabilities:
        item = local[0]
        offers = [q for q in s["quotes"] if q["side"] == "buy" and city_name(q["city"]) == here
                  and q["goods_id"] == item["goods_id"] and q["expires_at"] > s["now"]]
        if not offers:
            if (here, "buy") not in visited:
                yield "inspect", None, f"进站核对{item['name']}的含税价格和库存"
            return
        if len(offers) != 1:
            return
        q, n = offers[0], item["quantity"]
        if (not 0 < n <= q["quantity"] or n > s["train_limit"] - s["train_used"]
                or q.get("unit_price") != item["unit_price"]):
            return
        bill = settle_amounts(n * q["unit_price"], 0, q["buy_tax_bps"], 0)
        if bill.buy_total != item["purchase_total"] or bill.buy_total > budget["coins"]:
            return
        move = action("buy", city=here, goods_id=q["goods_id"], quantity=n, unit_price=q["unit_price"],
                      expires_at=q["expires_at"], outputs={str(q["goods_id"]): n}, buy_tax=bill.buy_tax,
                      cost={"coins": bill.buy_total})
        yield "move", move, f"采购{item['name']} {n} 件，含税 {bill.buy_total:,} 铁盟币"
        return
    if local:
        return
    if route["route"] and "travel" in capabilities and "buy" in capabilities:
        dest = city_name(route["route"][0])
        travel = next((r for r in s["travel_routes"] if r["city"] == dest and r["origin"] == here), None)
        if (not travel or (dest, "buy") in visited or travel["coins"] > budget["coins"]
                or travel["fatigue"] > budget["fatigue"] or not s["durability"]):
            return
        move = action("travel", origin=here, city=dest, duration_seconds=travel["duration_seconds"],
                      cost={"fatigue": travel["fatigue"], "coins": travel["coins"]})
        yield "move", move, f"为{table['goods'][str(order['goods_id'])]['name']}订单前往{dest}，到站复核库存"
        return
    if (not items and not route["route"] and route["investment"] and not route["pending"]
            and route["recipe_id"] not in s["unlocked_recipes"]):
        book = route["blueprint"]
        move = action("unlock_recipe", recipe_id=route["recipe_id"], commodity_id=book["commodity_id"],
                      item_id=book["item_id"], cost={"coins": book["coins"], "tickets": book["tickets"]})
        yield "move", move, "已备齐该订单的材料，核实对应制造书及兑换费用"


def extend_plan(forecast, s, budget, visited):
    """Only explore during leveling. At cap only the priced optimizer can spend."""
    if (forecast["actions"] or forecast["phase"] != "leveling" or not s.get("city")
            or s.get("pending_action") or s.get("contracted") is False or s.get("tutorial")
            or s.get("arrived") != 2 or s.get("station_status") != -1):
        return forecast
    available = available_budget(s, budget)
    for candidate in forecast.get("supply_routes", ()):
        for kind, move, reason in _first_leg(s, candidate, available, visited):
            forecast["reason"] = reason
            if kind == "inspect":
                forecast["inspect_market"] = "buy"
            else:
                forecast["actions"] = [move]
                forecast["metrics"]["spend"] = move["cost"]
                forecast["metrics"]["estimated_net"] = candidate.get("estimated_net")
            return forecast
    return forecast
