"""Template-driven entry, exit and warehouse observation for standalone prison tasks."""
from packages.aura_core.api import action_info, requires_services
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope

from ._city_panel_vision import open_city_panel
from ._prison_product_snapshot import VisiblePrisonProductRuntime, normalize_goods
from ._prison_warehouse_runtime import WarehouseTransferError
from .city_trade_flow_pc_actions import resonance_pc_go_city_main_direct
from .player_data_pc_actions import _close_profile_panel_to_main
from .prison_warehouse_pc_actions import _check_cancelled
from .product_workflow_pc_actions import (
    resonance_pc_product_workflow_enter_from_city, resonance_pc_product_workflow_return_city,
)
from .station_main_navigation_pc_actions import open_station_page


BASE_CITY = "yunxiuqiao_base"
OVERVIEW = "reforming_center_overview"


def _runtime(app, vision, ocr, interaction):
    scope = OperationScope(120, parent=current_operation_scope(),
                           target=getattr(app, "target_runtime", None), cancel_check=_check_cancelled)
    return VisiblePrisonProductRuntime(app, vision, ocr, interaction, scope, _check_cancelled)


def _confirm(runtime, pages):
    observed = runtime.interaction.confirm(
        runtime._capture, scope=runtime.scope.child(8), stable_scans=2,
        poll_seconds=runtime.options["poll_sec"], accept=lambda v: v["page"] in pages,
        equivalent=lambda a, b: a["page"] == b["page"], before_probe=False,
        sleep=runtime._sleep, check_cancelled=runtime.cancel_check,
    )
    if not observed:
        raise WarehouseTransferError("prison_page_unconfirmed", expected=sorted(pages))
    return observed["page"]


@action_info(name="resonance_pc.prison_visit_enter", public=True, read_only=False,
             description="按指定起点确认进入整顿中心总览，处理囚犯释放日报。")
@requires_services(app="plans/aura_base/app", vision="plans/aura_base/vision", ocr="plans/aura_base/ocr",
                   interaction="plans/aura_base/interaction", shops="resonance_pc_city_shop_data")
def prison_visit_enter(start_page: str = "main", require_base: bool = False,
                       app=None, vision=None, ocr=None, interaction=None, shops=None):
    if start_page not in {"main", "profile", "overview", "base_city"}:
        raise ValueError("未知整顿中心起点")
    if require_base and start_page in {"profile", "overview"}:
        raise ValueError("包含列车取货时，从云岫桥的列车主界面或城市建筑页启动以确认停靠地点")
    runtime = _runtime(app, vision, ocr, interaction)
    parked_at_base = True if start_page == "base_city" else None
    with runtime.scope.activate():
        if start_page == "main" and require_base:
            _confirm(runtime, {"main"})
            city = open_city_panel(app=app, vision=vision, check_cancelled=_check_cancelled)
            parked_at_base = city["city"]["city_key"] == BASE_CITY
            if not parked_at_base:
                restored = resonance_pc_go_city_main_direct(app=app, vision=vision)
                if restored.get("success") is not True:
                    return restored
        via_city = parked_at_base is True
        if via_city:
            entry = resonance_pc_product_workflow_enter_from_city(
                BASE_CITY, app, vision, interaction, shops)
            if entry.get("success") is not True:
                if not entry.get("entry_attempted") or runtime._capture()["page"] != "daily_report":
                    return entry
                _confirm(runtime, {"daily_report"})
                runtime._dismiss_daily_report()
        else:
            if start_page == "main":
                _confirm(runtime, {"main"})
                open_station_page("个人资料", app=app, interaction=interaction, check_start=True)
            if start_page in {"profile", "main"}:
                _confirm(runtime, {"profile"})
                runtime.enter_from_profile()
            elif _confirm(runtime, {"overview", "daily_report"}) == "daily_report":
                runtime._dismiss_daily_report()
        if _confirm(runtime, {"overview", "daily_report"}) == "daily_report":
            runtime._dismiss_daily_report()
        return {"success": True, "status": "ready", "page_after": OVERVIEW, "via_city": via_city,
                "parked_at_base": parked_at_base, "start_page": start_page}


@action_info(name="resonance_pc.prison_visit_exit", public=True, read_only=False,
             description="从总览按入场路径返回并核对起始画面。")
@requires_services(app="plans/aura_base/app", vision="plans/aura_base/vision",
                   ocr="plans/aura_base/ocr", interaction="plans/aura_base/interaction")
def prison_visit_exit(start_page: str, via_city: bool, app=None, vision=None, ocr=None, interaction=None):
    if start_page not in {"main", "profile", "overview", "base_city"} or (
            via_city and start_page not in {"main", "base_city"} or not via_city and start_page == "base_city"):
        raise ValueError("起点与返回路径不匹配")
    runtime = _runtime(app, vision, ocr, interaction)
    with runtime.scope.activate():
        _confirm(runtime, {"overview"})
        if via_city:
            city = resonance_pc_product_workflow_return_city(BASE_CITY, app, vision, interaction)
            if city.get("success") is not True:
                return city
            if start_page == "main":
                restored = resonance_pc_go_city_main_direct(app=app, vision=vision)
                if restored.get("success") is not True:
                    return restored
        elif start_page != "overview":
            page = runtime._transition("exit_center", lambda v: v["page"] in {"profile", "main"},
                                       lambda v: v["page"] == "overview", "back", retry=False)
            if start_page == "main" and page == "profile":
                _close_profile_panel_to_main(app, vision)
            elif start_page == "profile" and page == "main":
                open_station_page("个人资料", app=app, interaction=interaction, check_start=True)
            _confirm(runtime, {start_page})
        return {"success": True, "status": "completed", "page_after": start_page}


@action_info(name="resonance_pc.prison_visit_inventory", public=True, read_only=False,
             description="从总览进仓，只读取稳定视口并返回总览。")
@requires_services(app="plans/aura_base/app", vision="plans/aura_base/vision",
                   ocr="plans/aura_base/ocr", interaction="plans/aura_base/interaction")
def prison_visit_inventory(goods: list = None, app=None, vision=None, ocr=None, interaction=None):
    wanted = normalize_goods(goods)
    runtime = _runtime(app, vision, ocr, interaction)
    runtime.read_product_capacity = True
    with runtime.scope.activate():
        _confirm(runtime, {"overview"})
        return runtime.read_from_overview(wanted)
