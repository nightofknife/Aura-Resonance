"""Receive one raw workshop's visible output using its own claim control."""
from packages.aura_core.api import action_info, requires_services
from packages.aura_core.scheduler.operation_scope import OperationScope, current_operation_scope

from . import _raw_workshop_ui as raw
from . import _product_collection_ui as collection
from ._reforming_order_vision import reward_exit
from . import _prison_management_visual as visual
from . import _reforming_center_clicks as clicks
from .prison_warehouse_pc_actions import _check_cancelled


def _claim_control(frame, ocr):
    hit = visual.control(frame, "raw_claim_live") or visual.control(frame, "raw_claim")
    return hit["center"] if hit else visual.label(frame, ocr, (204, 238, 151, 77), {"可领取"})


def _claim_point(frame, room, ocr):
    return _claim_control(frame, ocr) if raw.room_ready(frame, room) else None


def _outcome(frame):
    if collection.control(frame, "capacity_warning"):
        return "capacity"
    if collection.control(frame, "complete"):
        return "reward"
    return None


def _output(frame, ocr):
    parts = visual.number(frame, ocr, (205, 316, 162, 59), r"(\d+)(?:\+(\d+))?")
    return sum(parts) if parts else None


@action_info(name="resonance_pc.collect_prison_raw", public=True, read_only=False,
             description="从已确认原料车间领取一次可见产物，仓满取消并返回总览。")
@requires_services(app="plans/aura_base/app", interaction="plans/aura_base/interaction", ocr="plans/aura_base/ocr")
def collect_prison_raw(room_name: str, navigation: dict, app=None, interaction=None, ocr=None):
    result = {"room_name": room_name, "success": False, "status": "failed", "reason": "",
              "claim_attempted": False, "collected": False, "returned_to_overview": False, "page_after": "unknown"}
    if not (navigation.get("room_name") == room_name and navigation.get("success") is True
            and navigation.get("room_entered") is True):
        return {**result, "reason": "raw_room_not_entered"}
    scope = OperationScope(45, parent=current_operation_scope(), target=getattr(app, "target_runtime", None),
                           cancel_check=_check_cancelled)
    with clicks.interaction_context(interaction, scope):
        def state(frame):
            if not raw.room_ready(frame, room_name):
                return None
            # The badge pulses in both position and size. Confirm the business
            # state across frames and locate the actionable button on a fresh one.
            if _claim_control(frame, ocr):
                return "claim"
            return "no_claim" if _output(frame, ocr) == 0 else None

        try:
            action = clicks.wait_confirmed(app, state)
            status = "no_collectable"
            if action == "claim":
                source = clicks.read_frame(app)
                point = _claim_point(source, room_name, ocr)
                if not point:
                    raise clicks.CheckedClickError("raw_claim_source_changed")
                before = _output(source, ocr)
                capacity = visual.number(source, ocr, (966, 14, 80, 36), r"(\d+)/(\d+)")
                result.update(claimable_quantity=before, raw_capacity=capacity)
                reason = ""
                if before is None or before <= 0 or not capacity or not 0 <= capacity[0] <= capacity[1] or capacity[1] == 0:
                    reason = "raw_quantity_or_capacity_unconfirmed"
                elif before > capacity[1] - capacity[0]:
                    reason = "warehouse_capacity_blocked"
                if reason:
                    result.update(status="blocked", reason=reason)
                    result.update(visual.return_from_room(app, room_name, lambda f: raw.room_ready(f, room_name),
                                                          visual.back_point))
                    return result
                result["claim_attempted"] = True
                after = clicks.checked_click(app, point, _outcome)["ready_evidence"]
                frame = clicks.read_frame(app)
                if _outcome(frame) != after:
                    raise clicks.CheckedClickError("raw_claim_result_changed")
                key = "capacity_cancel" if after == "capacity" else "exit_hint"
                control = collection.control(frame, key)
                if not control:
                    raise clicks.CheckedClickError("raw_claim_close_missing")
                def restored(f):
                    if after == "reward" and reward_exit(f):
                        return "bonus_reward"
                    if not _outcome(f) and raw.room_ready(f, room_name):
                        return "room"
                    return None
                if after == "reward":
                    result["reward_seen"] = True
                next_page = clicks.checked_click(app, control["center"], restored)["ready_evidence"]
                if next_page == "bonus_reward":
                    bonus_close = reward_exit(clicks.read_frame(app))
                    if not bonus_close:
                        raise clicks.CheckedClickError("raw_bonus_reward_changed")
                    clicks.checked_click(app, bonus_close, lambda f: not reward_exit(f) and restored(f) == "room")
                if after == "reward":
                    def received(f):
                        if not raw.room_ready(f, room_name) or _outcome(f) or reward_exit(f):
                            return None
                        quantity = _output(f, ocr)
                        if before is not None and quantity is not None:
                            return True if before > quantity else None
                        return True if not _claim_point(f, room_name, ocr) else None
                    clicks.wait_confirmed(app, received)
                    result["collected"] = True
                status = "collected" if result["collected"] else "blocked"
            result.update(visual.return_from_room(app, room_name, lambda f: raw.room_ready(f, room_name),
                                                   visual.back_point))
            result.update(success=status != "blocked", status=status,
                          reason="warehouse_capacity_blocked" if status == "blocked" else "")
        except clicks.CheckedClickError as exc:
            result["reason"] = exc.reason
    return result
