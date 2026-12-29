"""Only named game UI operations and verified bridge page transitions."""
from __future__ import annotations

import asyncio
import time
from uuid import uuid4

from . import areas, equipment, incidents, resources, transit
from .catalog import load_catalog
from .market import MARKET, Market
from .observation import Pause, check_cancel
from .roster import CAPTURE_PAGES, ROSTER, Roster

MAIN = "UI/MainUI/MainUI"
PROFILE = "UI/MainUI/ESC"
OVERVIEW = "UI/Prison/Overview/Prison"
TASKS = "UI/Prison/PrisonTask/PrisonTask"
LEVELS = "UI/Prison/Overview/PrisonLevel/PrisonLevel"
BUILD = "UI/Prison/PrisonBuildingUpgrade/PrisonBuildingUpgrade"
WORKSHOP = "UI/Prison/Main/PrisonMain"
EDIT = "UI/Prison/Manage/PrisonEdit"
PRODUCTION = "UI/Prison/PrisonerProduction/PrisonProductionEdit"
ORDER = "UI/Prison/HYOrderStation/HYOrderStation"
ARRANGEMENT = "UI/Prison/PrisonerList/PrisonerArrangement"
SHOP = "UI/Prison/PrisonShop/PrisonShop"
EXCHANGE = "UI/Common/ExchangeTips"
MACHINING = "UI/Home_MachiningMenu/Home_MachiningMenu"
SEWING = "UI/Home_MachiningLathe/SewingMachine/Home_SewingMachine"
WAREHOUSE = "UI/Prison/PrisonWarehouse/PrisonWarehouse"
SPACE_OPTIONS = "UI/Prison/PrisonWarehouse/WarehouseNew/PrisonWarehouseOption"
SPACE_BUY = "UI/Prison/PrisonWarehouse/WarehouseNew/PrisonWarehouseBuy"
STORAGE = {WAREHOUSE, SPACE_OPTIONS, SPACE_BUY}
SUBPAGES = {TASKS, LEVELS, BUILD, WORKSHOP, EDIT, PRODUCTION, ORDER, SHOP, EXCHANGE, ROSTER} | STORAGE | set(resources.BACK) | {transit.PANEL, areas.DORM, incidents.EVENT}
OPERATIONS = {"claim_task", "claim_level", "upgrade", "upgrade_machine", "upgrade_train", "staff", "schedule",
              "collect_products", "weekly_accept", "weekly_deliver", "weekly_bonus", "deliver",
              "travel", "buy", "sell", "unlock_recipe", "manufacture", "admit", "capture", "expand", "deposit", "withdraw", "transfer", "station_load", "fleet"} | resources.OPERATIONS | areas.OPERATIONS | incidents.OPERATIONS


def check_price(prices, cost):
    amounts = {"coins": 0, "tickets": 0}
    for row in prices or ():
        field = {11400001: "coins", 11400119: "tickets"}.get(row.get("id"))
        if not field or type(row.get("num")) is not int or row["num"] < 0:
            raise Pause("预览出现计划之外的消耗。")
        amounts[field] += row["num"]
    if any(cost.get(key, 0) != value for key, value in amounts.items()):
        raise Pause("预览费用与计划不符。")
    return amounts


class Controls:
    def __init__(self, reader, execution=None):
        self.reader = reader
        self.bridge = reader.bridge
        self.execution = execution
        self.market = Market(self)
        self.roster = Roster(self)

    async def panel(self):
        return await self.reader.section("panel")

    async def wait(self, *pages, test=None, timeout=7):
        until = time.monotonic() + timeout
        while True:
            row = await self.panel()
            if row["panel"] in pages and (test is None or test(row)):
                return row
            if time.monotonic() >= until:
                raise Pause("未能核实目标页面或选中项，已停止操作。")
            await asyncio.sleep(0.18)

    async def click(self, page, x, y):
        check_cancel()
        if (await self.panel())["panel"] != page:
            raise Pause("桥接点击前页面已变化。")
        identity = self.reader.identity
        width, height = identity["viewport_width"], identity["viewport_height"]
        if abs(width / height - 16 / 9) > 0.01:
            raise Pause("当前游戏画面比例无法安全定位入口。")
        await self.bridge.run_async(self.bridge.click, round(x * width / 1280), round(y * height / 720))
        await asyncio.sleep(0.58)

    async def command(self, panel, command, request_id, **params):
        await self.reader.guard()
        return await self.bridge.run_async(self.bridge.execute_prison_action, panel, command, request_id, **params)

    async def navigate(self, screen, cmd, **params):
        result = await self.command(screen, cmd, uuid4().hex, **params)
        if result["status"] != "sent":
            raise Pause(f"游戏未允许当前页面操作（{result.get('reason', cmd)}）。")
        await asyncio.sleep(0.45)

    async def settle(self):
        """A reward may first require the card opening gesture, then a separate item overlay."""
        row = await self.panel()
        for _ in range(2):
            report = row.get("report") or resources.REPORTS.get(row["panel"])
            if report not in ("release", "escape"):
                break
            await self.navigate(row, "dismiss_" + report)
            row = await self.panel()
        if row["panel"] == ARRANGEMENT:
            await self.click(ARRANGEMENT, 645, 661)
            row = await self.wait(ROSTER, OVERVIEW)
        if row.get("trade_settlement"):
            await self.navigate(row, "settle_trade")
            row = await self.wait(MARKET, MAIN)
        pack = "UI/CollectionCard/CardDrawing"
        if row["panel"] == pack:
            await asyncio.sleep(1.5)
            if (await self.panel())["panel"] == pack:
                identity = self.reader.identity
                scale = identity["viewport_width"] / 1280
                await self.bridge.run_async(self.bridge.drag, round(490*scale), round(182*scale),
                                            round(799*scale), round(182*scale), duration=0.48)
                await asyncio.sleep(2.7)
                for _ in range(9):
                    if (await self.panel())["panel"] != pack:
                        break
                    await self.click(pack, 647, 652)
            row = await self.panel()
        for _ in range(3):
            if not row.get("reward_visible"):
                return
            if not row.get("rewards"):
                raise Pause("奖励列表还未加载，已保留现场。")
            await asyncio.sleep(0.6)
            await self.navigate(row, "dismiss_reward", rewards=row["rewards"])
            row = await self.panel()
        if row.get("reward_visible"):
            raise Pause("物品展示页尚未关闭。")

    async def overview(self, *, allow_margin=False):
        row = await self.panel()
        if row["panel"] == incidents.EVENT:
            # A crash or a user stop can leave the event overlay on top of
            # a workshop. Only dismiss the detail, never resolve it on entry.
            await self.navigate(row, "close_incident")
            row = await self.wait(WORKSHOP)
        if row.get("area_prompt") or row.get("area_success"):
            raise Pause("已有扩建确认或完成页，已保留现场。")
        if row["panel"] == MARKET or row.get("map_open"):
            row = await self.market.close(row)
        if row["panel"] == ARRANGEMENT or row["panel"] in resources.REPORTS or row.get("report"):
            await self.settle()
            row = await self.panel()
        if row["panel"] in CAPTURE_PAGES or row["panel"] in (MACHINING, SEWING):
            row = await self.return_main()
        if row.get("reward_visible") and row["panel"] in SUBPAGES:
            await self.settle()
            row = await self.panel()
        page = row["panel"]
        if page == resources.MARGIN and (allow_margin or row.get("balance") == 0):
            if allow_margin:
                return row
            raise Pause("保证金已用完，需核对可用铁盟币和补充金额。")
        if page == MAIN:
            if row.get("arrived") != 2 or row.get("station_status") != -1:
                raise Pause("当前不在已停靠的车站。")
            await self.navigate(row, "open_profile")
            row = await self.wait(PROFILE)
            page = PROFILE
        if page == PROFILE:
            await self.navigate(row, "open_overview")
        elif page == areas.DORM:
            await self.navigate(row, "leave_dorm")
        elif page == transit.PANEL:
            await self.navigate(row, "leave_transit")
        elif page in resources.BACK:
            await self.navigate(row, resources.BACK[page])
        elif page in STORAGE:
            for _ in range(2):
                if row["panel"] == WAREHOUSE:
                    break
                await self.navigate(row, "space_cancel")
                row = await self.wait(SPACE_OPTIONS, WAREHOUSE)
            if row["panel"] != WAREHOUSE or row.get("warehouse_dirty") is not False:
                raise Pause("仓库存在未结算变化。")
            await self.navigate(row, "leave_warehouse")
        elif page == ROSTER:
            await self.navigate(row, "leave_roster")
            row = await self.wait(ROSTER, OVERVIEW)
            if row["panel"] == ROSTER and row.get("residents"):
                await self.navigate(row, "leave_roster")
        elif page in (EXCHANGE, SHOP):
            if page == EXCHANGE:
                if row.get("shop_id") != 40300063:
                    raise Pause("当前兑换页不属于整顿中心。")
                await self.navigate(row, "close_tip")
                row = await self.wait(SHOP)
            await self.navigate(row, "leave_store")
        elif page == ORDER:
            if row["order_tab"] != 0:
                await self.navigate(row, "leave_orders")
                row = await self.wait(ORDER, test=lambda p: p.get("order_tab") == 0)
            await self.navigate(row, "leave_orders")
        elif page in SUBPAGES:
            if page in (EDIT, PRODUCTION):
                await self.navigate(row, "back" if page == EDIT else "leave_schedule")
                row = await self.wait(WORKSHOP)
            await self.navigate(row, "back")
        elif page != OVERVIEW:
            raise Pause("未知前台页面，已保留现场。")
        row = await self.wait(OVERVIEW, *resources.REPORTS, resources.MARGIN, test=lambda p: not p.get("focus"))
        if row.get("report") or row.get("reward_visible") or row["panel"] in resources.REPORTS:
            await self.settle()
            row = await self.wait(OVERVIEW, resources.MARGIN)
        if row["panel"] == resources.MARGIN and not allow_margin:
            raise Pause("保证金不足，需先核实补充界面的金额与余额。")
        return row

    async def return_main(self):
        row = await self.panel()
        if row["panel"] == MARKET or row.get("map_open"):
            row = await self.market.close(row)
        if row["panel"] in CAPTURE_PAGES:
            row = await self.roster.leave(row)
        if row["panel"] in (SEWING, MACHINING):
            for _ in range(3):
                if row["panel"] not in (SEWING, MACHINING):
                    break
                await self.navigate(row, "leave_train")
                row = await self.wait(SEWING, MACHINING, PROFILE, MAIN)
        if row["panel"] in SUBPAGES:
            row = await self.overview()
        if row["panel"] == OVERVIEW:
            await self.navigate(row, "back")
            row = await self.wait(PROFILE, MAIN)
        if row["panel"] == PROFILE:
            await self.navigate(row, "close_profile")
            row = await self.wait(MAIN)
        if row["panel"] == MAIN:
            row = await self.wait(MAIN, test=lambda p: not p.get("map_open") and not p.get("reward_visible")
                                  and p.get("arrived") == 2 and p.get("station_status") == -1)
        else:
            raise Pause("操作后未能核实已返回主界面。")
        return row

    async def orders(self, weekly=False):
        row = await self.panel()
        if row["panel"] != ORDER:
            await self.navigate(await self.overview(), "room", room_id=87500007)
            row = await self.wait(ORDER)
        target = 2 if weekly else 1
        if row.get("order_tab") != target:
            if row.get("order_tab") != 0:
                await self.navigate(row, "leave_orders")
                row = await self.wait(ORDER, test=lambda p: p.get("order_tab") == 0)
            await self.navigate(row, "weekly_list" if weekly else "order_list")
        return await self.wait(ORDER, test=lambda p: p.get("order_tab") == target
                               and p.get("weekly" if weekly else "orders") is not None)

    async def select_order(self, action):
        weekly = action["operation"] != "deliver"
        row = await self.orders(weekly)
        if action["operation"] == "weekly_bonus":
            if not row.get("weekly_bonus_claimable"):
                raise Pause("本周额外奖励已变化。")
            return {}
        key = "weekly" if weekly else "orders"
        selected = "weekly_index" if weekly else "order_index"
        items = [i for i in row[key] if i.get("index") == action["index"] and i.get("id") == action["order_id"]]
        if len(items) != 1 or (not weekly and items[0].get("uid") != action.get("uid")):
            raise Pause("当前订单已刷新，原操作不再适用。")
        params = {k: action[k] for k in ("index", "order_id", "goods_id", "quantity", "progress", "batches",
                                         "deadline", "reserved_quantity") if k in action}
        spec = load_catalog()[key][str(action["order_id"])]
        terms = {name: spec[name] for name in ("coins", "xp", "tickets")}
        if items[0].get("terms") != terms:
            raise Pause("游戏订单的铁盟币、经验或工票奖励已变化，未交付。")
        params["terms"] = terms
        if weekly:
            if (items[0].get("tail") != spec["tail"] or not action.get("deadline")
                    or row.get("weekly_deadline") != action["deadline"]):
                raise Pause("周订单尾奖或本周截止时间已变化。")
            params.update(tail=spec["tail"], goods_id=spec["goods_id"], quantity=spec["batch"], total=spec["total"])
        else:
            params["server_index"] = items[0]["server_index"]
            params["refresh_ts"] = items[0]["refresh_ts"]
        if row.get(selected) != action["index"]:
            await self.navigate(row, "weekly_select" if weekly else "order_select", **params)
            await self.wait(ORDER, test=lambda p: p.get(selected) == action["index"])
        return params

    async def workshop(self, index):
        row = await self.panel()
        if row["panel"] != WORKSHOP or row.get("workshop") != index:
            await self.navigate(await self.overview(), "workshop", workshop=index)
        return await self.wait(WORKSHOP, test=lambda p: p.get("workshop") == index)

    async def edit_slot(self, position):
        index = position["workshop"]
        row = await self.panel()
        if row["panel"] != EDIT or row.get("edit_workshop") != index:
            await self.navigate(await self.workshop(index), "open_work_edit", workshop=index)
            row = await self.wait(EDIT, test=lambda p: p.get("edit_workshop") == index)
        if row.get("edit_dirty") is not False:
            raise Pause("车间有尚未保存的人工调整。")
        slot = 3 * (position["column"] - 1) + position["row"]
        if row.get("selected_slot") != slot:
            await self.navigate(row, "select_slot", **position)
        return await self.wait(EDIT, test=lambda p: p.get("selected_slot") == slot)

    async def books(self):
        row = await self.panel()
        if row["panel"] != SHOP:
            await self.navigate(await self.overview(), "room", room_id=87500010)
        row = await self.wait(SHOP, test=lambda p: p.get("commodities") is not None)
        if row["shop_id"] != 40300063:
            await self.navigate(row, "view_recipes")
            row = await self.wait(SHOP, test=lambda p: p.get("shop_id") == 40300063)
        return row

    async def preview(self, action):
        cmd = action["operation"]
        row = await self.panel()
        if cmd == "upgrade_train":
            return await equipment.preview(self, action)
        if cmd in incidents.OPERATIONS:
            return await incidents.preview(self, action)
        if cmd in areas.OPERATIONS:
            if row.get("area_prompt"):
                raise Pause("已经打开扩建预览，请先核对现有选择。")
            return await areas.preview(self, action)
        if cmd in {"transfer", "station_load", "fleet"}:
            return await transit.preview(self, action)
        if cmd in resources.OPERATIONS:
            return await resources.preview(self, action)
        if cmd in {"deposit", "withdraw", "expand"}:
            kind = action.get("kind", action.get("source") if cmd == "withdraw" else action.get("destination"))
            if kind not in {"raw", "product"}:
                raise Pause("仓库目的地未核实。")
            if row["panel"] != WAREHOUSE:
                await self.navigate(await self.overview(), "room", room_id=87500005 if kind == "product" else 87500006)
            row = await self.wait(WAREHOUSE, test=lambda p: p.get("warehouse_dirty") is False)
            if cmd in {"deposit", "withdraw"}:
                if row.get("warehouse_city") != 83000017 or not row.get("at_base"):
                    raise Pause("仓库调拨需要列车停靠云岫桥基地。")
                return {k: action[k] for k in ("goods_id", "quantity", "source", "destination")}
            page = 2 if kind == "product" else 1
            params = {"warehouse_type": page, "quantity": action["quantity"]}
            await self.navigate(row, "open_capacity", warehouse_type=page)
            row = await self.wait(SPACE_OPTIONS, test=lambda p: p.get("warehouse_type") == page)
            if row.get("slot_limit", 0) < action["quantity"]:
                raise Pause("可用铁盟币购买的仓位不足。")
            await self.navigate(row, "preview_space", **params)
            row = await self.wait(SPACE_BUY, test=lambda p: p.get("warehouse_type") == page and p.get("slot_mode") == 1)
            await self.navigate(row, "space_gold", **params)
            row = await self.wait(SPACE_BUY, test=lambda p: p.get("slot_mode") == 1 and p.get("quantity") == action["quantity"])
            prices = [{"id": q["id"], "num": q["num"] * action["quantity"]} for q in row.get("unit_costs", [])]
            return {**params, "coins": check_price(prices, action["cost"])["coins"]}
        if cmd in ("capture", "admit"):
            return await self.roster.preview(action)
        if cmd == "travel":
            return await self.market.departure(action)
        if cmd in {"buy", "sell"}:
            return await self.market.cart(action)
        if cmd == "unlock_recipe":
            params = {k: action[k] for k in ("commodity_id", "item_id", "recipe_id")}
            row = await self.books()
            items = [item for item in row["commodities"] if item.get("commodity_id") == params["commodity_id"]
                     and item.get("item_id") == params["item_id"] and item.get("remain") == 1]
            if len(items) != 1:
                raise Pause("对应图纸未在研发中心上架或已兑换。")
            await self.navigate(row, "view_commodity", index=items[0]["index"], **params)
            row = await self.wait(EXCHANGE, test=lambda p: p.get("commodity_id") == params["commodity_id"]
                                  and p.get("item_id") == params["item_id"] and p.get("quantity") == 1
                                  and p.get("shop_id") == 40300063 and p.get("exchange_index") == items[0]["index"])
            return {**params, **check_price(row.get("prices"), action["cost"])}
        if cmd == "manufacture":
            if row["panel"] != SEWING:
                await self.navigate(await self.return_main(), "open_profile")
                await self.navigate(await self.wait(PROFILE), "open_machining")
                menu = await self.wait(MACHINING, test=lambda p: p.get("sewing_panel") == SEWING)
                await self.navigate(menu, "open_machine", index=menu["sewing_index"])
            row = await self.wait(SEWING, test=lambda p: p.get("sewing_formulas") is not None)
            options = [v for v in row["sewing_formulas"] if v.get("formula_id") == action["formula_id"]]
            if len(options) != 1:
                raise Pause("车载缝纫机档位、图纸或核心未满足。")
            params = {k: action[k] for k in ("batches", "formula_id", "inputs", "reserve_quantity")}
            gid, quantity = next(iter(action["outputs"].items()))
            params.update(index=options[0]["index"], fatigue=action["cost"]["fatigue"],
                          goods_id=int(gid), quantity=quantity,
                          input_split=action.get("input_split") or {k: {"train": n} for k, n in action["inputs"].items()})
            await self.navigate(row, "select_formula", **params)
            selected = await self.wait(SEWING, test=lambda p: p.get("selected_formula") == action["formula_id"]
                                       and p.get("batches") == action["batches"] and p.get("inputs") == action["inputs"])
            if (selected.get("sewing_output") != {"goods_id": int(gid), "minimum": quantity,
                                                   "maximum": action["reserve_quantity"]}
                    or (selected.get("max_batches") or 0) < action["batches"]):
                raise Pause("缝纫机的产量范围或最大可生产批数已变化。")
            for key, sources in params["input_split"].items():
                stock = (selected.get("sewing_stock") or {}).get(key) or {}
                if (stock.get("train", -1) < sources.get("train", 0)
                        or stock.get("shared", -1) < sources.get("raw", 0) + sources.get("product", 0)):
                    raise Pause("车载配方可使用的分仓库存不足。")
            return params
        if cmd == "claim_task":
            if row["panel"] != TASKS:
                await self.navigate(await self.overview(), "open_tasks")
            qid = action["quest_id"]
            await self.wait(TASKS, test=lambda r: qid in (r.get("task_list") or []))
            return {"quest_id": qid}
        if cmd == "claim_level":
            if row["panel"] != LEVELS:
                await self.navigate(await self.overview(), "open_levels")
            row = await self.wait(LEVELS)
            lv = action["level"]
            if row.get("selected_level") != lv:
                await self.navigate(row, "select_level", level=lv)
            await self.wait(LEVELS, test=lambda r: r.get("selected_level") == lv)
            return {"level": lv}
        if cmd == "upgrade":
            params = {k: action[k] for k in ("room_id", "config_id", "target_level")}
            if row["panel"] != BUILD or row.get("room_id") != action["room_id"]:
                await self.navigate(await self.overview(), "open_build", room_id=action["room_id"])
            row = await self.wait(BUILD, test=lambda r: all(r.get(k) == v for k, v in params.items()))
            if row.get("can_upgrade") is not True:
                raise Pause("游戏提示该设施暂不可升级。")
            return {**params, **check_price(row.get("prices"), action["cost"])}
        if cmd in {"deliver", "weekly_accept", "weekly_deliver", "weekly_bonus"}:
            return await self.select_order(action)
        if cmd == "collect_products":
            await self.workshop(action["workshop"])
            return {"workshop": action["workshop"], "outputs": action["outputs"]}
        if cmd == "schedule":
            index = action["workshop"]
            await self.navigate(await self.workshop(index), "production_page", workshop=index)
            row = await self.wait(PRODUCTION, test=lambda p: p.get("edit_workshop") == index)
            params = {k: action[k] for k in ("workshop", "row", "column", "uid", "recipe_id", "duration_seconds",
                                              "inputs", "reserve_quantity", "power")}
            await self.navigate(row, "select_schedule", **params)
            position = (action["column"] - 1) * 3 + action["row"]
            await self.wait(PRODUCTION, test=lambda p: p.get("slot_count") == 1 and p.get("selected_slot") == position
                            and all(action[k] == p.get(k) for k in ("recipe_id", "duration_seconds", "inputs", "power")))
            return params
        if cmd in {"upgrade_machine", "staff"}:
            pos = {k: action[k] for k in ("workshop", "row", "column")}
            row = await self.edit_slot(pos)
            if cmd == "staff":
                return {**pos, "uid": action["uid"]}
            target = action["target_level"]
            machine_id = load_catalog()["machines"]["prison"][str(target)]["id"]
            if (row.get("machine_can_upgrade") is not True or row.get("machine_id") != machine_id
                    or row.get("machine_level") != target - 1):
                raise Pause("缝纫机等级或升级条件有变化。")
            return {**pos, "target_level": target, "machine_id": machine_id,
                    **check_price(row.get("prices"), action["cost"])}
        raise Pause("缺少已核实的整顿中心操作入口。")
