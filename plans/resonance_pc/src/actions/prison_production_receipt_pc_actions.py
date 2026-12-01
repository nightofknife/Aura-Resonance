"""Inspect specified positions in the workshop editor using navigation inputs only."""
from __future__ import annotations

from math import ceil
from time import monotonic

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope
from . import _prison_product_schedule_ui as ui
from . import _reforming_center_clicks as clicks
from .prison_product_schedule_pc_actions import ProductSchedule
from .product_collection_pc_actions import _cancelled
from .reforming_center_navigation_pc_actions import resonance_pc_open_reforming_center_room


def _positions(slots):
    if not isinstance(slots, list) or not 1 <= len(slots) <= 18:
        return None
    positions = []
    for entry in slots:
        if not isinstance(entry, dict) or set(entry) != {"row", "column"}:
            return None
        row, column = entry["row"], entry["column"]
        if (type(row) is not int or not 1 <= row <= 3 or type(column) is not int
                or not 1 <= column <= 6 or (row, column) in positions):
            return None
        positions.append((row, column))
    return positions


def _inspect_slots(run, receipts):
    previous = {}
    for attempt in range(6):
        if attempt:
            clicks._sleep(.6)
        frame = clicks.read_frame(run.app)
        captured = monotonic()
        view = run.view(frame)
        if view is None:
            raise clicks.CheckedClickError("production_editor_not_confirmed")
        for receipt in receipts:
            if receipt["verified"]:
                continue
            receipt["reason"] = "running_product_countdown_unconfirmed"
            row, column = key = (receipt["row"], receipt["column"])
            # Physical 6-column, 3-row grid at the required 1280x720 resolution.
            rect = (44 + (column - 1) * 200, 101 + (row - 1) * 120, 193, 113)
            evidence = ui.running_evidence(frame, view, rect, run.recipe, run.hours)
            if evidence is None:
                previous.pop(key, None)
                continue
            remaining = evidence["remaining_seconds"]
            prior = previous.get(key)
            if prior:
                first_time, first_remaining = prior
                decrease = first_remaining - remaining
                if 0 < decrease <= ceil(captured - first_time) + 1:
                    receipt.update(evidence, verified=True, reason="", first_remaining_seconds=first_remaining)
                    continue
                if decrease == 0:
                    continue
            previous[key] = (captured, remaining)
        if all(receipt["verified"] for receipt in receipts):
            return True
    return False


@action_info(name="resonance_pc.inspect_prison_production_receipts", public=False, read_only=False,
             timeout=240, description="进入生产编辑页，核对指定工位的产物和倒计时并返回总览。")
@requires_services(app="plans/aura_base/app", ocr="plans/aura_base/ocr",
                   vision="plans/aura_base/vision", interaction="plans/aura_base/interaction")
def inspect_prison_production_receipts(room_name: str, recipe: str, duration_hours: int, slots: list,
                                       app=None, ocr=None, vision=None, interaction=None):
    result = {"success": False, "status": "blocked", "reason": "", "room_name": room_name,
              "recipe": recipe, "duration_hours": duration_hours, "receipts": [],
              "production_verified": False, "returned_to_overview": False, "return_error": None, "page_after": None,
              "clicks": []}
    config, reason = ui.resolve(room_name, recipe, duration_hours)
    if config is None:
        return {**result, "reason": reason}
    positions = _positions(slots)
    if positions is None:
        return {**result, "reason": "invalid_production_slots"}
    result["receipts"] = [
        {"row": row, "column": column, "slot": {"row": row, "column": column},
         "verified": False, "goods_id": None, "product": None, "remaining_seconds": None,
         "reason": "not_observed"} for row, column in positions
    ]
    scope = OperationScope(240, parent=current_operation_scope(), target=getattr(app, "target_runtime", None),
                           cancel_check=_cancelled)
    with clicks.interaction_context(interaction, scope):
        nav = resonance_pc_open_reforming_center_room(room_name, app=app, vision=vision, interaction=interaction)
        if nav.get("success") is not True or nav.get("room_entered") is not True:
            return {**result, "reason": nav.get("reason") or "room_entry_not_confirmed"}
        run = ProductSchedule(app, ocr, vision, room_name, config, int(duration_hours), result)
        try:
            run.enter_editor()
            result["production_verified"] = _inspect_slots(run, result["receipts"])
            if not result["production_verified"]:
                result["reason"] = "production_receipts_unconfirmed"
        except (clicks.CheckedClickError, TimeoutError) as exc:
            result["reason"] = getattr(exc, "reason", "production_inspection_timeout")
        try:
            run.leave()
        except (clicks.CheckedClickError, TimeoutError) as exc:
            result["return_error"] = getattr(exc, "reason", "return_timeout")
            result.update(status="failed", page_after=None, reason=result["reason"] or result["return_error"])
            return result
        if result["production_verified"]:
            result.update(success=True, status="completed")
        elif any(receipt["verified"] for receipt in result["receipts"]):
            result["status"] = "partial"
    return result
