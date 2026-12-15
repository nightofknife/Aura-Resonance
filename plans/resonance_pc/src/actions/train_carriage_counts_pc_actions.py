"""Count mounted and garage carriages on the formation browsing screen."""

from __future__ import annotations

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.observability.failure_evidence import attach_evidence, evidence_from
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope
from packages.aura_core.utils.exceptions import StopTaskException

from . import city_trade_flow_pc_actions
from ._train_carriage_catalog import CARRIAGE_NAMES, PROTECTED_HEAD_CARRIAGE_COUNT
from ._train_formation_vision import TrainFormationVision
from .runtime_preflight_pc_actions import resonance_pc_require_client_resolution
from .train_formation_pc_actions import VIEW, TrainFormationBrowser


def _count_carriages(names: list[str], expected: int) -> dict[str, int]:
    if expected < 0 or len(names) != expected:
        raise ValueError(f"界面显示 {expected} 节，实际读到 {len(names)} 节。")
    counts = dict.fromkeys(CARRIAGE_NAMES, 0)
    for number, name in enumerate(names, start=1):
        if name not in counts:
            raise ValueError(f"第 {number} 节的车型「{name}」无法与游戏车型目录匹配。")
        counts[name] += 1
    return counts


@action_info(
    name="resonance_pc.read_train_carriage_counts", public=True, read_only=False,
    description="从站场主界面进入编组浏览页，按车型盘点列车和车库并确认回站。",
)
@requires_services(app="plans/aura_base/app", vision="plans/aura_base/vision", ocr="plans/aura_base/ocr")
def read_train_carriage_counts(app=None, vision=None, ocr=None) -> dict:
    scope = OperationScope(parent=current_operation_scope(), target=getattr(app, "target_runtime", None))
    with scope.activate():
        resonance_pc_require_client_resolution(app=app)
        browser = TrainFormationBrowser(app, TrainFormationVision(app, vision, ocr), scope)
        read_error = None
        try:
            names = browser.read_from_station()
            counts = _count_carriages(names, browser.length)
            if browser.capacity is None or counts["车长室"] != 1:
                browser.fail("未确认车长室和列车节数上限。")
            head = names[:PROTECTED_HEAD_CARRIAGE_COUNT]
            protected_counts = _count_carriages(head, len(head))
            garage_names, garage_used, garage_capacity = browser.read_garage()
            garage_counts = _count_carriages(garage_names, garage_used)
        except Exception as exc:
            browser.record_failure(exc)
            # Leave another starting screen or an unrecognized page alone.
            if not browser.left_station or browser.frame.get("page") not in ("station", "maintenance", VIEW):
                raise
            read_error = exc

        scope.checkpoint()
        try:
            home = city_trade_flow_pc_actions.resonance_pc_go_city_main_direct(app=app, vision=vision)
            if home.get("success") is not True or home.get("page_state") != "city_main":
                raise RuntimeError("未确认站场主界面的启程按钮。")
        except Exception as exc:
            scope.checkpoint()
            message = f"未确认返回站场主界面。{exc}"
            details = {"code": "formation_return_unconfirmed", "page_state": "unknown",
                       "navigation_error": str(exc)}
            if read_error is not None:
                attach_evidence(exc, evidence_from(read_error))
                details["read_error"] = str(read_error)
                message = f"编组读取失败。{read_error} {message}"
            raise StopTaskException(message, success=False, details=details, cause=exc) from exc

        scope.checkpoint()
        if read_error is not None:
            raise StopTaskException(f"已返回站场主界面，列车盘点未完成。{read_error}", success=False,
                                    details={"code": "formation_read_incomplete", "page_state": "city_main"},
                                    cause=read_error) from read_error
        return {"success": True, "total_carriages": browser.length, "train_capacity": browser.capacity,
                "carriage_counts": counts, "protected_carriage_counts": protected_counts,
                "garage_counts": garage_counts, "garage_used": garage_used,
                "garage_capacity": garage_capacity, "page_state": "city_main"}
