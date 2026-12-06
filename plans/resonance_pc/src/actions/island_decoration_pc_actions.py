"""Stock and recycle Mirage Island furniture using the decoration shop bridge."""

from __future__ import annotations

from dataclasses import dataclass
import time

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ._island_arrangement import _save_and_verify, arrange_available_islands, wait_for_island_overview


# The game uses a configuration ID per region, independent of its account-specific room UID.
ISLAND_CONFIGS = (81200015, 81200014, 81200016, 81200017, 81200018, 81200019)


@dataclass(frozen=True)
class Furniture:
    name: str
    furniture_id: int
    commodity_id: int | None
    main: int = 0
    annex: int = 0


# Main island and common annex layout transcribed from the author's two layout sheets.
_COMMON = (
    Furniture("冰淇淋摊", 81300428, 40200958, 1, 1),
    Furniture("游泳用品店", 81300432, 40200980, 1, 1),
    Furniture("船只租赁处", 81300435, 40200982, 1),
    Furniture("西瓜摊", 81300426, 40200955, 1, 1),
    Furniture("炒面摊", 81300429, 40200959, 1, 1),
    Furniture("饮料摊", 81300427, 40200961, 1, 1),
    Furniture("露天影院", 81300433, 40200978, 1, 1),
    Furniture("渔具店", 81300434, 40200979, 1, 1),
    Furniture("纪念品摊", 81300430, 40200967, 1, 1),
    Furniture("冲浪设施摊", 81300431, 40200981, 1, 1),
    Furniture("沙滩排球场", 81300437, None, 1),
    Furniture("条纹躺椅·豪华", 81300399, 40200994, 1),
    Furniture("橘色救生椅", 81300439, 40201016, 1),
    Furniture("木色救生椅", 81300537, 40201008, 1),
    Furniture("吉他", 81300397, 40201013, annex=1),
    Furniture("大黄鸭游泳圈", 81300407, 40201033, annex=1),
    Furniture("椰子树套组1", 81300539, 40201093, annex=1),
    Furniture("椰子树套组3", 81300541, 40201095, annex=1),
    Furniture("海滨欢聚桌椅套组", 81300402, 40201001, annex=1),
    Furniture("海滨休闲桌椅套组", 81300401, 40201003, annex=2),
    Furniture("挺拔椰子树", 81300460, 40201092, annex=4),
)
PRESETS = {
    "garbage": (*_COMMON, Furniture("海岛堆叠式水族箱", 81300560, 40201207, 24, 90)),
    "non_garbage": (
        *_COMMON, Furniture("海岛堆叠式水族箱", 81300560, 40201207, 24),
        Furniture("大型智能海岛水族箱", 81300561, 40201208, annex=14),
        Furniture("简易卫生间", 81300450, 40200944, annex=2),
    ),
}

_BUY_BLOCKERS = {
    "commodity_locked", "commodity_not_found", "commodity_item_changed", "unsupported_commodity",
    "quantity_unavailable", "insufficient_balance",
}
_REASONS = {
    "recycle_disabled": "一键回收未开启。",
    "island_or_shop_unavailable": "请先进入自己的蜃息岛或装修商店。",
    "shop_open_timeout": "装修商店未能打开。",
    "shop_close_timeout": "未能从装修商店返回海岛总览。",
    "island_overview_timeout": "装修界面退出后未能确认海岛总览。",
    "island_inventory_unavailable": "未能确认岛屿和家具库存。",
    "no_selected_islands_unlocked": "所选岛屿均未开放或未勾选岛屿。",
    "previous_trade_pending": "上一笔交易仍待核对。",
    "transaction_unconfirmed": "交易结果待核对，已停止后续交易。",
    "no_shop_commodity": "装修商店不出售此家具。",
    "quantity_unavailable": "已达到商店限购量。",
    "insufficient_balance": "铁盟币或资材券不足。",
    "commodity_locked": "商品尚未解锁。",
    "commodity_not_found": "商店没有此商品。",
    "commodity_item_changed": "商店商品与方案家具不符。",
    "unsupported_commodity": "商店无法核对该商品。",
    "instance_not_sellable": "装修商店不回收此家具。",
    "instance_not_available": "家具当前不在仓库。",
    "island_editor_timeout": "未能打开所选岛屿的装修界面。",
    "island_editor_state_changed": "装修界面所在岛屿或布局发生变化。",
    "placement_unconfirmed": "铺设保存待核对，已停止后续操作。",
    "island_saved_layout_mismatch": "应用后重新进岛，家具格位与保存回执不一致。",
    "island_saved_stack_mismatch": "应用后重新进岛，水族箱层数与保存回执不一致。",
    "inventory_shortage": "库存不足",
    "preset_position_unavailable": "指定格位不可用",
    "furniture_unavailable": "家具当前不可摆放",
    "furniture_move_unavailable": "设施当前不可移动",
    "furniture_move_collision": "原生设施在指定格位发生碰撞",
    "inventory_instance_unavailable": "库存实例不可用",
    "stack_support_unavailable": "缺少下方水族箱",
    "tile_collision": "指定格位发生碰撞",
    "placement_out_of_bounds": "指定格位越界",
}


def _selected_islands(summary, selected):
    unlocked = {row["config_id"]: row["room_id"] for row in summary["islands"]}
    return {number: unlocked[config] for number, config in enumerate(ISLAND_CONFIGS, 1)
            if number in selected and config in unlocked}


def _shopping_rows(stock, rooms, preset):
    main = int(1 in rooms)
    annexes = len(rooms) - main
    usable_rooms = set(rooms.values())
    rows = []
    for item in PRESETS[preset]:
        target = item.main * main + item.annex * annexes
        if not target:
            continue
        current = stock.get(item.furniture_id, {})
        usable = current.get("available", 0) + sum(
            count for room, count in (current.get("placed_by_room") or {}).items() if room in usable_rooms
        )
        rows.append({
            "name": item.name, "furniture_id": item.furniture_id, "commodity_id": item.commodity_id,
            "target": target, "owned": usable, "remaining": max(0, target - usable), "bought": 0,
        })
    return rows


def _open_shop(bridge, checkpoint):
    page = bridge.read_island_shop_page()
    if page.get("page") == "shop" or page.get("status") == "blocked":
        return page
    page = bridge.open_island_decoration_shop()
    if page.get("status") != "opening":
        return page
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        checkpoint()
        page = bridge.read_island_shop_page()
        if page.get("page") == "shop":
            return page
        time.sleep(0.15)
    return {"status": "blocked", "reason": "shop_open_timeout"}


def _close_shop(bridge, checkpoint):
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        checkpoint()
        page = bridge.close_island_decoration_shop()
        if page.get("page") == "island":
            return None
        if page["status"] != "opening":
            return page
        time.sleep(0.15)
    return {"status": "blocked", "reason": "shop_close_timeout"}


def _trade(attempt, checkpoint):
    deadline = time.monotonic() + 8.0
    while True:
        checkpoint()
        receipt = attempt()
        if receipt.get("reason") != "settling_previous_trade" or time.monotonic() >= deadline:
            return receipt
        time.sleep(0.15)


def _add_wallet_delta(result, receipt):
    for currency, value in receipt["expected_wallet_delta"].items():
        result["wallet_delta"][currency] += value


def _buy(bridge, result, checkpoint):
    for row in result["rows"]:
        choice = row["remaining"]
        if choice and row["commodity_id"] is None:
            row["reason"] = "no_shop_commodity"
            continue
        while choice:
            receipt = _trade(lambda: bridge.buy_island_commodity(
                commodity_id=row["commodity_id"], quantity=choice,
                expected_furniture_id=row["furniture_id"],
            ), checkpoint)
            status = receipt["status"]
            reason = receipt.get("reason")
            if status == "confirmed":
                if (receipt["furniture_id"] != row["furniture_id"] or receipt["quantity"] != choice
                        or len(receipt["instance_ids"]) != choice):
                    return {"reason": "transaction_unconfirmed", "request_id": receipt["request_id"]}
                row["remaining"] -= choice
                row["bought"] += choice
                result["bought"] += choice
                _add_wallet_delta(result, receipt)
                choice = row["remaining"]
                continue
            if status == "blocked" and reason in _BUY_BLOCKERS:
                maximum = receipt.get("max_quantity")
                if reason == "quantity_unavailable" and type(maximum) is int and 0 < maximum < choice:
                    choice = maximum
                    continue
                if reason == "insufficient_balance" and choice > 1:
                    choice //= 2
                    continue
                row["reason"] = reason
                break
            return receipt
    return None


def _sell(bridge, result, stock, checkpoint):
    # A preset protects all its listed types, including those intended for a later annex.
    keep = {item.furniture_id for item in PRESETS[result["preset"]]}
    for furniture_id, item in stock.items():
        if furniture_id in keep or not item.get("can_store") or not item.get("available"):
            continue
        checkpoint()
        instances = bridge.read_island_stored_instances(furniture_id)
        if instances["status"] != "ready":
            return instances
        row = {"name": item.get("name") or str(furniture_id), "furniture_id": furniture_id,
               "sold": 0, "remaining": len(instances["instance_ids"])}
        result["rows"].append(row)
        for instance_id in instances["instance_ids"]:
            receipt = _trade(lambda: bridge.sell_island_instance(instance_id=instance_id), checkpoint)
            if receipt["status"] == "confirmed":
                if receipt["furniture_id"] != furniture_id or receipt["instance_ids"] != [instance_id]:
                    return {"reason": "transaction_unconfirmed", "request_id": receipt["request_id"]}
                row["sold"] += 1
                result["sold"] += 1
                row["remaining"] -= 1
                _add_wallet_delta(result, receipt)
            elif receipt["status"] == "blocked" and receipt.get("reason") == "instance_not_sellable":
                row["reason"] = "instance_not_sellable"
                break
            elif receipt["status"] == "blocked" and receipt.get("reason") == "instance_not_available":
                row["reason"] = "instance_not_available"
            else:
                return receipt
    return None


def run_island_decoration(bridge, *, operation, preset, islands, recycle_enabled=False, arrange=False, checkpoint):
    if operation not in ("restock", "recycle") or preset not in PRESETS:
        raise ValueError("无效的蜃息岛操作或铺设方案。")
    if any(type(number) is not int or not 1 <= number <= len(ISLAND_CONFIGS) for number in islands):
        raise ValueError("岛屿编号须为 1 至 6。")
    result = {"success": False, "status": "blocked", "operation": operation, "preset": preset,
              "islands": [], "skipped_islands": [], "rows": [], "preparation": [], "arrangements": [], "bought": 0, "sold": 0,
              "wallet_delta": {"gold": 0, "vouchers": 0}}
    if operation == "recycle" and recycle_enabled is not True:
        return dict(result, reason="recycle_disabled", message=_REASONS["recycle_disabled"])

    def stopped(receipt, default_reason):
        reason = receipt.get("reason") or default_reason
        if receipt.get("status") in {"pending", "unknown"} and reason != "placement_unconfirmed":
            reason = "transaction_unconfirmed"
        result.update(reason=reason, message=_REASONS.get(reason, receipt.get("message", reason)))
        request_id = receipt.get("pending_request_id") or receipt.get("request_id")
        if request_id and reason in {"transaction_unconfirmed", "previous_trade_pending"}:
            result["request_id"] = request_id
        if receipt.get("operation_id"):
            result["placement_operation_id"] = receipt["operation_id"]
        return result

    try:
        checkpoint()
        page = bridge.read_island_shop_page()
        if page.get("page") not in ("island", "shop"):
            editor = bridge.read_island_inventory() if arrange and operation == "restock" else {}
            if editor.get("status") != "ready":
                return stopped(page, "island_or_shop_unavailable")
            if pending_id := editor.get("pending_operation_id"):
                pending = _save_and_verify(bridge, {"status": "pending", "operation_id": pending_id}, checkpoint)
                if pending["status"] != "applied":
                    return stopped(pending, "placement_unconfirmed")
            elif editor["unsaved"]:
                return stopped({"reason": "island_editor_state_changed"}, "island_editor_state_changed")
            else:
                closed = bridge.close_island_editor(room_id=editor["room_id"], revision=editor["revision"])
                if closed["status"] != "closed":
                    return stopped(closed, "island_editor_state_changed")
            if problem := wait_for_island_overview(bridge, checkpoint):
                return stopped(problem, "island_overview_timeout")
            page = {"page": "island"}
        if (pending_id := page.get("pending_request_id")) is not None:
            pending = bridge.read_island_shop_trade(pending_id)
            if pending["status"] != "confirmed":
                return stopped({"reason": "previous_trade_pending", "request_id": pending_id},
                               "previous_trade_pending")
        summary = bridge.read_island_inventory_summary()
        if summary["status"] != "ready" or not summary["islands"]:
            return stopped(summary, "island_inventory_unavailable")
        rooms = _selected_islands(summary, set(islands))
        result["islands"] = list(rooms)
        if operation == "restock":
            result["skipped_islands"] = sorted(set(islands) - rooms.keys())
        if operation == "restock" and not rooms:
            return dict(result, success=True, status="nothing_to_do", reason="no_selected_islands_unlocked",
                        message=_REASONS["no_selected_islands_unlocked"])
        shopped = False
        if operation == "restock":
            if arrange:
                if page["page"] == "shop":
                    problem = _close_shop(bridge, checkpoint)
                    if problem is not None:
                        return stopped(problem, "shop_close_timeout")
                problem = arrange_available_islands(
                    bridge, rooms, PRESETS[preset], result["preparation"], checkpoint,
                    preset_name=preset, existing_only=True,
                )
                if problem is not None:
                    return stopped(problem, "placement_unconfirmed")
                summary = bridge.read_island_inventory_summary()
                if summary["status"] != "ready" or _selected_islands(summary, set(islands)) != rooms:
                    return stopped({"reason": "island_inventory_unavailable"}, "island_inventory_unavailable")
            stock = {row["furniture_id"]: row for row in summary["inventory"]}
            result["rows"] = _shopping_rows(stock, rooms, preset)
            if any(row["remaining"] and row["commodity_id"] is not None for row in result["rows"]):
                page = _open_shop(bridge, checkpoint)
                if page.get("page") != "shop":
                    return stopped(page, "island_or_shop_unavailable")
                shopped = True
            problem = _buy(bridge, result, checkpoint)
        else:
            page = _open_shop(bridge, checkpoint)
            if page.get("page") != "shop":
                return stopped(page, "island_or_shop_unavailable")
            shopped = True
            stock = {row["furniture_id"]: row for row in summary["inventory"]}
            problem = _sell(bridge, result, stock, checkpoint)
        if problem is not None:
            return stopped(problem, "transaction_unconfirmed")
        if arrange and shopped:
            problem = _close_shop(bridge, checkpoint)
            if problem is not None:
                return stopped(problem, "shop_close_timeout")
        if operation == "restock" and arrange:
            problem = arrange_available_islands(
                bridge, rooms, PRESETS[preset], result["arrangements"], checkpoint, preset_name=preset,
            )
            if problem is not None:
                return stopped(problem, "placement_unconfirmed")
    except TargetRuntimeError as exc:
        return stopped({"reason": exc.code, "message": str(exc)}, "island_shop_unavailable")
    missing = [entry for room in result["arrangements"] + result["preparation"] for entry in room["missing"]]
    for row in result["rows"] + missing:
        if "reason" in row:
            row["message"] = _REASONS.get(row["reason"], row["reason"])
    partial = operation == "restock" and (any(row["remaining"] for row in result["rows"])
                                         or any(row["missing"] for row in result["arrangements"]))
    return dict(result, success=True, status="partial" if partial else "completed")


@action_info(name="resonance_pc.run_island_decoration", public=True, read_only=False,
             description="Restock and arrange a Mirage Island preset, or recycle stored furniture outside the preset.")
@requires_services(bridge="resonance_pc_input_bridge")
async def resonance_pc_run_island_decoration(operation: str, preset: str, islands: list[int],
                                             recycle_enabled: bool = False, *, bridge=None) -> dict:
    scope = OperationScope(parent=current_operation_scope(), target=bridge.target_runtime)
    return await scope.run_async(lambda: run_island_decoration(
        bridge, operation=operation, preset=preset, islands=islands,
        recycle_enabled=recycle_enabled, arrange=True, checkpoint=scope.checkpoint,
    ))
