"""Inspect one facility, or carry out the explicitly requested funding/building operation."""
import re
import cv2

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope

from . import _prison_management_visual as visual
from . import _reforming_center_clicks as clicks
from . import _reforming_center_room_templates as rooms
from .prison_warehouse_pc_actions import _check_cancelled


BUILDINGS = {"安保中心", "放风场地", "餐厅", "探视室", "电力中心"}
SPECIAL = {"财务中心", "研发中心", "医务室", "禁闭室", "假释室", "转运中心"}
FINANCE = "财务中心"


def _finance(frame, ocr):
    spec = rooms.load_catalog()["rooms"][FINANCE]
    if not rooms.destination_confirmed(frame, spec):
        return None
    amount = visual.number(frame, ocr, (840, 322, 246, 45), r"(\d+)/(\d+)")
    if not amount or amount[1] <= 0 or amount[0] > amount[1]:
        return None
    on = visual.control(frame, "finance_auto_on") is not None
    off = visual.control(frame, "finance_auto_off") is not None
    return {"balance": amount[0], "capacity": amount[1], "auto_top_up": on if on != off else None}


def _payment_prompt(frame, ocr):
    words = visual.text_rows(frame, ocr, (280, 208, 720, 279))
    message = "".join(word for word, _ in words).replace(",", "").replace(" ", "")
    amount = re.search(r"是否消耗(\d+)铁盟币补充保证金", message)
    point = visual.label(frame, ocr, (635, 389, 492, 238), {"确定", "确认"})
    return (int(amount[1]), point) if amount and point else None


def _finance_job(app, ocr, settings, result):
    room = FINANCE
    state = clicks.wait_confirmed(app, lambda f: _finance(f, ocr))
    result["before"] = state
    operation = settings["operation"]
    if operation == "top_up" and state["balance"] < state["capacity"]:
        needed = state["capacity"] - state["balance"]
        if needed > settings["coin_budget"]:
            result.update(status="blocked", reason="coin_budget_exceeded")
        else:
            frame = clicks.read_frame(app)
            marker = rooms.load_catalog()["rooms"][room]["destination_markers"][1]
            deposit = rooms.match_asset(frame, marker)
            if not deposit or _finance(frame, ocr) != state:
                raise clicks.CheckedClickError("finance_balance_changed")
            prompt = clicks.checked_click(app, deposit["center"], lambda f: _payment_prompt(f, ocr))["ready_evidence"]
            if prompt[0] != needed:
                raise clicks.CheckedClickError("finance_confirmation_amount_changed")
            fresh = _payment_prompt(clicks.read_frame(app), ocr)
            if fresh != prompt:
                raise clicks.CheckedClickError("finance_confirmation_changed")
            result["submitted"] = True
            def paid(frame):
                after = _finance(frame, ocr)
                return after if after and after["balance"] == state["capacity"] else None
            result["after"] = clicks.checked_click(app, prompt[1], paid)["ready_evidence"]
    elif operation in {"auto_on", "auto_off"}:
        wanted = operation == "auto_on"
        if state["auto_top_up"] is None:
            result.update(status="blocked", reason="auto_switch_unconfirmed")
        elif state["auto_top_up"] != wanted:
            frame = clicks.read_frame(app)
            switch = visual.control(frame, "finance_auto_off" if wanted else "finance_auto_on")
            if not switch or _finance(frame, ocr) != state:
                raise clicks.CheckedClickError("auto_switch_changed")
            def toggled(frame):
                current = _finance(frame, ocr)
                return current if current and current["auto_top_up"] is wanted else None
            result["submitted"] = True
            result["after"] = clicks.checked_click(app, switch["center"], toggled)["ready_evidence"]
    # Normal contract modal closes via its full-screen background button. A
    # forced zero-balance modal can block closing; it must never trigger payment.
    result.update(visual.return_from_room(app, room, lambda f: _finance(f, ocr), lambda f: (105, 360)))


def _power_building(frame, ocr):
    if not (visual.control(frame, "power_tab_live") and visual.control(frame, "power_title_live")):
        return None
    level = visual.number(frame, ocr, (598,386,70,45), r"LV\.?\s*(\d+)")
    levels = visual.catalog()["facility_level_names"]["电力中心"]
    if not level or str(level[0]) not in levels:
        return None
    data = {"level": level[0]}
    for key, x in (("power_total",108), ("power_used",284), ("power_extra",477)):
        value = visual.number(frame, ocr, (x,451,125,36))
        if value is None:
            return None
        data[key] = value[0]
    target = visual.number(frame, ocr, (975,98,66,58)) if visual.control(frame, "power_target_live") else None
    data["selected_upgrade_level"] = target[0] if target and str(target[0]) in levels else None
    data["displayed_coin_cost"] = None
    data["verified_coin_cost"] = None
    if visual.control(frame, "power_coin_live"):
        rows = visual.text_rows(frame, ocr, (777,522,152,31))
        # Only an entire required/owned pair confirms an untruncated price.
        pair = re.fullmatch(r"(\d+(?:\.\d+)?[kKmM]?)/(\d+(?:\.\d+)?[kKmM]?)",
                            re.sub(r"[\s,]", "", rows[0][0])) if len(rows) == 1 else None
        if pair:
            text = pair[1]
            data["displayed_coin_cost"] = text
            price = visual.catalog()["facility_upgrade_coins"]["电力中心"].get(str(level[0]+1))
            if (data["selected_upgrade_level"] == level[0]+1 and text.isdigit() and str(price) == text):
                data["verified_coin_cost"] = price
    return data


def _building(frame, ocr, room):
    if room == "电力中心":
        power = _power_building(frame, ocr)
        if power is not None:
            return power
    if not visual.control(frame, "building_upgrade_tab"):
        return None
    power_page = bool(visual.control(frame, "building_power"))
    if (room == "电力中心") != power_page:
        return None
    level = visual.number(frame, ocr, (567, 475, 123, 48), r"(?:LV\.?|等级)?(\d+)")
    if not power_page:
        if not visual.control(frame, "building_level_label") or not level:
            return None
        # The construction button and price are shared by different facilities.
        # The left-hand built facility name is bound to the current room/level.
        name = visual.catalog()["facility_level_names"][room].get(str(level[0]))
        if not name or not visual.label(frame, ocr, (46, 455, 333, 80), {name}):
            return None
    data = {"level": level[0] if level else None}
    if room == "电力中心":
        for key, x in (("power_total", 108), ("power_used", 284), ("power_extra", 477)):
            value = visual.number(frame, ocr, (x, 451, 125, 36))
            data[key] = value[0] if value else None
    return data


def _build_point(frame, *, live_power=False):
    if live_power:
        hit = visual.control(frame, "power_build_live")
        if hit:
            x,y,w,h = hit["rect"]
            active = rooms._asset(visual.catalog()["controls"]["power_build_live"]["image"])
            if cv2.absdiff(frame[y:y+h,x:x+w], active).mean() < 20:
                return hit["center"]
        return None
    hit = visual.control(frame, "building_start")
    return hit["center"] if hit else None


def _building_job(app, ocr, room, settings, result):
    spec = rooms.load_catalog()["rooms"][room]
    def entry(frame):
        return rooms.entry_button(frame, spec, rooms.load_catalog()["buttons"]["construction"])
    selected = clicks.wait_confirmed(app, lambda f: (entry(f) or {}).get("center"))
    before = clicks.checked_click(app, selected, lambda f: _building(f, ocr, room))["ready_evidence"]
    result["before"] = before
    if settings["operation"] == "upgrade":
        target = settings["target_level"]
        costs = visual.catalog()["facility_upgrade_coins"][room]
        if before["level"] is None:
            result.update(status="blocked", reason="facility_level_unread")
        elif before["level"] >= target:
            result["status"] = "already_at_level"
        else:
            price = costs.get(str(before["level"] + 1))
            frame = clicks.read_frame(app)
            fresh = _building(frame, ocr, room)
            live_power = "selected_upgrade_level" in before
            if live_power:
                verified = (fresh or {}).get("verified_coin_cost")
                cost = (verified,) if verified is not None else None
            else:
                cost = visual.number(frame, ocr, (831, 648, 169, 47))
            button = _build_point(frame, live_power=live_power)
            if price is None or price > settings["coin_budget"]:
                result.update(status="blocked", reason="facility_cost_outside_budget")
            elif cost != (price,) or not button or fresh != before:
                result.update(status="blocked", reason="facility_next_build_not_confirmed")
            else:
                result["submitted"] = True
                def started(frame):
                    after = _building(frame, ocr, room)
                    if after and after["level"] == before["level"] + 1:
                        return "upgraded"
                    if after and not _build_point(frame, live_power=live_power) and visual.label(
                            frame, ocr, (708, 496, 553, 202), {"加速", "立即完成", "建造中"}):
                        return "building"
                    return None
                result["status"] = clicks.checked_click(app, button, started)["ready_evidence"]
                result["target_level"] = target
                result["level_started"] = before["level"] + 1
    result.update(visual.return_from_room(app, room, lambda f: _building(f, ocr, room), visual.back_point))


@action_info(name="resonance_pc.prison_facility_request", public=True, read_only=True,
             description="检查目标设施、操作和资源上限。")
def facility_request(room_name: str, operation: str, target_level: int, coin_budget: int):
    if room_name not in BUILDINGS | SPECIAL:
        raise ValueError("不支持的设施名称")
    if operation not in {"inspect", "upgrade", "top_up", "auto_on", "auto_off"}:
        raise ValueError("未知设施操作")
    if operation == "upgrade" and (room_name not in BUILDINGS or type(target_level) is not int
            or str(target_level) not in visual.catalog()["facility_upgrade_coins"].get(room_name, {})):
        raise ValueError("请为可建设设施指定有效目标等级")
    if operation in {"top_up", "auto_on", "auto_off"} and room_name != FINANCE:
        raise ValueError("保证金操作仅适用于财务中心")
    if type(coin_budget) is not int or coin_budget < 0:
        raise ValueError("铁盟币预算必须为非负整数")
    return {"room_name": room_name, "operation": operation, "coin_budget": coin_budget, "target_level": target_level}


@action_info(name="resonance_pc.manage_prison_facility", public=True, read_only=False,
             description="按可见画面盘点设施、补保证金、设置自动补款或启动一次建设。")
@requires_services(app="plans/aura_base/app", ocr="plans/aura_base/ocr", interaction="plans/aura_base/interaction")
def manage_prison_facility(settings: dict, navigation: dict, app=None, ocr=None, interaction=None):
    room = settings["room_name"]
    result = {"success": False, "status": "completed", "reason": "", "room_name": room, "submitted": False,
              "returned_to_overview": False, "page_after": "unknown"}
    nav_status = "selected_only" if room in BUILDINGS else "completed"
    if (navigation.get("room_name") != room or navigation.get("success") is not True
            or navigation.get("status") != nav_status):
        return {**result, "status": "failed", "reason": "facility_navigation_unconfirmed"}
    scope = OperationScope(60, parent=current_operation_scope(), target=getattr(app, "target_runtime", None),
                           cancel_check=_check_cancelled)
    with clicks.interaction_context(interaction, scope):
        try:
            if room == FINANCE:
                _finance_job(app, ocr, settings, result)
            elif room in BUILDINGS:
                _building_job(app, ocr, room, settings, result)
            else:
                spec = rooms.load_catalog()["rooms"][room]
                def read(frame):
                    if rooms.destination_confirmed(frame, spec):
                        return [text for text, _ in visual.text_rows(frame, ocr, (20, 65, 1240, 627))] or None
                result["visible_text"] = clicks.wait_confirmed(app, read)
                result.update(visual.return_from_room(app, room, lambda f: rooms.destination_confirmed(f, spec),
                                                       visual.back_point))
            result["success"] = result["status"] != "blocked"
        except clicks.CheckedClickError as exc:
            result.update(status="failed", reason=exc.reason)
    return result
