"""Material rooms, procurement and deposit accounting at the game UI boundary."""
from __future__ import annotations

from .catalog import load_catalog
from .dispatch import plan_raw, prepayment
from .model import Context, Label, action, available_budget

from .observation import Pause

RAW = "UI/Prison/MaterialProduction/MaterialProductionEdit"
CARDS = "UI/Prison/PurchaseOrder/PurchaseOrder"
MARGIN = "UI/Prison/Contract/PrisonContractManage/PrisonContractManage"
REPORTS = {
    "UI/Prison/PrisonerList/PrisonerRelease/PrisonerRelease": "release",
    "UI/Prison/PrisonerList/PrisonerEscape/PrisonerEscape": "escape",
}
BACK = {RAW: "leave_raw", CARDS: "leave_procurement", MARGIN: "leave_contract"}
OPERATIONS = {"staff_raw", "prepay_raw", "maintain_raw", "collect_raw",
              "procurement_start", "procurement_claim", "top_up"}


def normalize_resources(s, table):
    rules = table["rules"]
    if s.get("auto_top_up") in (0, 1):
        s["auto_top_up"] = bool(s["auto_top_up"])
    if s.get("auto_top_up") and s["balance"] * 10000 < rules["deposit_limit"] * rules["auto_top_up_bps"]:
        s["automatic_debit"] = min(s["coins"], rules["deposit_limit"] - s["balance"])
    s["input_warehouses"]["procurement_start"] = ["raw", "product", "train"]
    for key, room in s["rooms"].items():
        if key not in s["prepaid"] or "workers" not in room:
            continue
        if room.get("start_ts", 0) > 0:
            room.update(state="running", can_switch=False)
            recipe = table["recipes"].get(str(room.get("recipe_id")))
            if recipe and room["workers"] and type(s["prepaid"].get(key)) is int:
                # Next cycle is a read point. Do not assume that all funds will
                # be spent before a health interruption or the next visit.
                interval = recipe["period_seconds"]
                cycles = s["prepaid"][key] // (recipe["coins"] * room["workers"])
                done = max(0, (s["now"] - room["start_ts"]) // interval)
                room["finish_at"] = room["start_ts"] + (done + 1) * interval
                room["reserve_quantity"] = 2 * cycles * room["workers"] * recipe["quantity"]
        else:
            room["can_switch"] = room.get("collectable") == 0 and room.get("finish_at", 0) <= s["now"]
            if room.get("backups") or room.get("workers", 0) > 1:
                # The current editor displays a single-line preview even for
                # several workers. A single worker has an unambiguous yield.
                room["state"] = "blocked"


def entry_funding(s, capabilities, remaining):
    """Opening the overview itself can transfer money from the wallet."""
    amount = s.get("automatic_debit")
    automatic = s.get("auto_top_up") is True
    if not amount and s["balance"] > 0:
        return None
    if not automatic and s.get("auto_top_up") is False and s["balance"] == 0:
        amount = load_catalog()["rules"]["deposit_limit"]
    if (not amount or "top_up" not in capabilities
            or amount > min(s["coins"], remaining.get("coins", 0))):
        raise Pause("打开总览需要补充保证金，金额未确认或超出本轮额度。")
    return action("top_up", quantity=amount, automatic=automatic, cost={"coins": amount})


def _assign_raw(s, budget):
    """Place one idle worker only when the prepaid run fits an actual vacancy."""
    if not {"maintain_raw", "collect_raw", "staff_raw"} <= set(s["capabilities"]):
        return
    table = load_catalog()
    goals = {table["quests"].get(str(q["id"]), {}).get("operation") for q in s["quests"]
             if q["state"] == "active"}
    if "maintain_raw" not in goals:
        return
    idle = [p for p in s["people"] if p["state"] == "idle" and not p.get("leader") and p.get("uid")
            and type(p.get("leave_at")) is int and not p.get("sick") and not p.get("confined")]
    if not idle:
        return
    person = max(idle, key=lambda p: p["leave_at"])
    if not s.get("research_level"):
        return
    for rid, recipe in sorted(table["recipes"].items(), key=lambda pair: pair[1]["period_seconds"]):
        if recipe["kind"] != "raw" or s["research_level"] < recipe["research_level"]:
            continue
        room_id = str(recipe["room_id"])
        room = s["rooms"].get(room_id, {})
        if not room.get("can_switch") or room.get("workers") != 0 or room.get("backups") or not room.get("level"):
            continue
        seconds = recipe["period_seconds"]
        if s["power_limit"] - s["power_used"] < recipe["power"] or person["leave_at"] <= s["now"] + seconds:
            continue
        schedule = prepayment(recipe, workers=1, available_seconds=seconds,
                              room_space=s["raw_limit"] - s["raw_used"], demand=recipe["quantity"],
                              balance=s["prepaid"].get(room_id), limit=table["rules"]["prepaid_limit"])
        if schedule and schedule["amount"] <= budget["coins"]:
            yield action("staff_raw", room_id=int(room_id), uid=str(person["uid"]), recipe_id=int(rid))


def resource_plan(forecast, s, budget):
    """Give isolated deposits their own receipts before starting any timer."""
    active = set(s["capabilities"])
    budget = available_budget(s, budget)
    if forecast["actions"]:
        first = forecast["actions"][0]
        if first["operation"] == "maintain_raw" and first["amount"] > 0:
            if "prepay_raw" not in active:
                return {**forecast, "actions": [], "reason": "缺少原料预存的可核实入口。"}
            forecast["actions"] = [{**first, "operation": "prepay_raw"}]
            forecast["reason"] = f"按排产缺口预存 {first['amount']:,} 铁盟币，确认余额后再启动"
        return forecast
    if s.get("pending_action") or s.get("tutorial") or s.get("contracted") is False:
        return forecast
    if (s.get("auto_top_up") is False and s.get("daily_cost") and s["balance"] < s["daily_cost"]
            and "top_up" in active):
        amount = load_catalog()["rules"]["deposit_limit"] - s["balance"]
        if 0 < amount <= s["coins"] and budget["coins"] + s["daily_cost"] - s["balance"] >= amount:
            forecast["actions"] = [action("top_up", quantity=amount, cost={"coins": amount})]
            forecast["reason"] = "保证金不足一个结算日，核对游戏允许的补足金额"
            return forecast
    if forecast["phase"] != "leveling" or forecast.get("inspect_market"):
        return forecast
    if "maintain_raw" in active:
        if "collect_raw" in active and any(
            q["state"] == "active" and load_catalog()["quests"].get(str(q["id"]), {}).get("operation") == "maintain_raw"
            for q in s["quests"]
        ):
            ctx = Context(s, budget)
            state = Label.start(ctx)
            for rid, recipe in ctx.catalog["recipes"].items():
                if recipe["kind"] != "raw":
                    continue
                ready = plan_raw(state, int(rid), recipe, recipe["quantity"])
                if ready:
                    forecast.update(actions=[ready.actions[0]], reason="按核实的周期和仓容推进原料生产事项")
                    return resource_plan(forecast, s, budget)
            move = next(_assign_raw(s, budget), None)
            if move:
                forecast.update(actions=[move], reason="按原料生产事项为可控的一批安排空闲人员")
    return forecast


async def preview(ui, move):
    op = move["operation"]
    screen = await ui.panel()
    if op == "top_up":
        if move.get("automatic"):
            from .controls import PROFILE
            if screen["panel"] != PROFILE:
                await ui.navigate(await ui.return_main(), "open_profile")
                await ui.wait(PROFILE)
            return {"quantity": move["quantity"]}
        if screen["panel"] != MARGIN:
            screen = await ui.overview(allow_margin=True)
            if screen["panel"] != MARGIN:
                await ui.navigate(screen, "room", room_id=87500011)
        screen = await ui.wait(MARGIN)
        if screen.get("margin_max", 0) - screen["balance"] != move["quantity"]:
            raise Pause("实际可补保证金与预算不符。")
        return {"quantity": move["quantity"]}
    if op.startswith("procurement_"):
        if screen["panel"] != CARDS:
            await ui.navigate(await ui.overview(), "room", room_id=87500008)
        screen = await ui.wait(CARDS, test=lambda p: p.get("cards") is not None)
        cards = [r for r in screen["cards"] if r["order_id"] == move["order_id"] and r["uid"] == move["uid"]]
        if len(cards) != 1:
            raise Pause("采购单已刷新或无法与原卡片对应。")
        row = load_catalog()["procurement"][str(move["order_id"])]
        return {**cards[0], **{k: row[k] for k in ("goods_id", "quantity", "duration_seconds", "inputs")}}
    room = move["room_id"]
    if screen["panel"] != RAW or screen.get("raw_id") != room:
        await ui.navigate(await ui.overview(), "room", room_id=room)
    screen = await ui.wait(RAW, test=lambda p: p.get("raw_id") == room)
    if op == "collect_raw":
        return {"room_id": room, "quantity": sum(move["outputs"].values()), "recipe_id": screen["raw_recipe"]}
    rid = move["recipe_id"]
    options = [r for r in screen.get("raw_plans", ()) if r["id"] == rid and r["available"] is True]
    if not options or screen.get("raw_active") is not False:
        raise Pause("该原料配方未开放或车间仍在生产。")
    if op == "staff_raw":
        return {"room_id": room, "uid": move["uid"]}
    if screen.get("raw_recipe") != rid:
        await ui.navigate(screen, "raw_recipe", room_id=room, index=options[0]["index"], recipe_id=rid)
        screen = await ui.wait(RAW, test=lambda p: p.get("raw_recipe") == rid)
    cost = load_catalog()["recipes"][str(rid)]["coins"] * move["workers"]
    if screen["raw_workers"] != move["workers"] or screen.get("raw_cost") != cost:
        raise Pause("生产人数或每周期成本变化。")
    params = {key: move[key] for key in ("room_id", "recipe_id", "workers", "amount", "cycles",
                                          "duration_seconds", "power", "reserve_quantity")}
    params["cycle_cost"] = cost
    params["quantity"] = sum(move["expected_outputs"].values())
    if op == "prepay_raw":
        await ui.navigate(screen, "raw_deposit", **params)
        await ui.wait(RAW, test=lambda p: p.get("raw_amount") == move["amount"])
    elif screen.get("raw_duration") != move["duration_seconds"] or screen.get("raw_forecast") != params["quantity"]:
        raise Pause("原料车间预估时间或产量与计划不符。")
    return params
