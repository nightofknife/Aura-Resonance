"""Budgeted prisoner capture through visible battle terminal and sweep screens."""
from __future__ import annotations

from packages.aura_core.api import action_info, requires_services
from ._battle_dispatch_runtime import _enter_route, _return_to_main
from ._battle_sweep_runtime import BattleSweepRuntime, PLAN
from ._battle_ui import BattleUi
from .battle_dispatch_pc_actions import _ACTION_SUMMARY_GROUP_TEXT, _ACTION_SUMMARY_STAGE_TEXT, _load_catalog
from .station_main_navigation_pc_actions import BATTLE_TERMINAL_ENTRY


DETAIL_TASK = "tasks:capture_prisoners_visual_pc.yaml:capture_prisoners_at_stage_visual_pc"


def _request(route_id, max_sweeps, warrant_budget, warrants_per_sweep):
    for value, minimum in ((max_sweeps, 0), (warrant_budget, 0), (warrants_per_sweep, 1)):
        if type(value) is not int or value < minimum:
            raise ValueError("抓捕的次数和预算必须为非负整数，每次至少选择一张逮捕令")
    record = {"success": True, "status": "skipped", "reason": "disabled", "route_id": route_id,
              "sweeps_completed": 0, "warrants_submitted": 0, "confirmed_captured": 0,
              "capture_count_complete": True, "page_after": "unchanged", "returned_to_main": False,
              "runs": []}
    if not max_sweeps or not warrant_budget:
        return record, None
    if not isinstance(route_id, str) or route_id not in _load_catalog()["route_index"]:
        raise ValueError("请选择行动汇总中已收录的抓捕关卡")
    parts = route_id.split(".")
    if len(parts) != 4 or parts[:2] != ["gp", "action_summary"]:
        raise ValueError("抓捕扫荡仅支持行动汇总关卡")
    group, stage = _ACTION_SUMMARY_GROUP_TEXT[parts[2]], _ACTION_SUMMARY_STAGE_TEXT[parts[3]]
    record.update(success=False, status="blocked", reason="", page_after="unknown",
                  stage_name=stage)
    return record, group


async def _require_train_main(ui):
    profile = BATTLE_TERMINAL_ENTRY
    for attempt in range(2):
        if attempt:
            await ui.sleep(.15)
        frame = await ui.capture()
        hit = ui.interaction.observation.match_template(
            frame, PLAN / profile.path, scope=ui.operation(), roi=profile.roi,
            mask=PLAN / profile.mask, **profile.match_kwargs(),
        )
        if hit.state != "present":
            return False
    return True


@action_info(name="resonance_pc.capture_prisoners_at_stage_visual", public=True, read_only=False,
             description="在已打开的指定关卡详情内，按可见扫荡与逮捕反馈执行有限次抓捕。")
@requires_services(app="plans/aura_base/app", ocr="plans/aura_base/ocr", interaction="plans/aura_base/interaction")
async def capture_prisoners_at_stage_visual(route_id: str = "", max_sweeps: int = 0, warrant_budget: int = 0,
                                           warrants_per_sweep: int = 1, app=None, ocr=None, interaction=None):
    result, group = _request(route_id, max_sweeps, warrant_budget, warrants_per_sweep)
    if group is None:
        return result
    ui = BattleUi(app, ocr, interaction=interaction)
    for _ in range(max_sweeps):
        remaining = warrant_budget - result["warrants_submitted"]
        if not remaining:
            break
        sweep = BattleSweepRuntime(ui, capture_count=min(remaining, warrants_per_sweep), route_id=route_id,
                                   expected_stage_name=result["stage_name"])
        result["page_after"] = "unknown"
        try:
            run = await sweep.run()
        except Exception as error:
            partial = getattr(error, "sweep_partial_result", {})
            result["warrants_submitted"] += partial.get("capture", {}).get("submitted_count", 0)
            captured = partial.get("capture", {}).get("captured")
            if captured is not None:
                result["confirmed_captured"] += captured
            elif partial.get("capture", {}).get("submitted_count"):
                result["capture_count_complete"] = False
            result["runs"].append({"outcome": "failed", "error": str(error), **partial})
            result.update(status="failed", reason=getattr(error, "code", "capture_sweep_failed"))
            return result
        result["runs"].append(run)
        capture = run["capture"]
        result["warrants_submitted"] += capture["submitted_count"]
        if run["ready_for_next"]:
            result["page_after"] = run["page_after"]
        if run["outcome"] != "swept":
            result.update(reason=run["outcome"], status="partial" if result["sweeps_completed"] else "blocked")
            return result
        result["sweeps_completed"] += 1
        if not capture["submitted_count"]:
            result.update(reason=capture.get("reason") or "capture_unavailable", status="partial")
            return result
        if capture["captured"] is None:
            result.update(reason="capture_result_unconfirmed", status="partial", capture_count_complete=False)
            return result
        result["confirmed_captured"] += capture["captured"]
    result.update(success=True, status="completed",
                  reason="warrant_budget_reached" if result["warrants_submitted"] == warrant_budget else "sweep_limit_reached")
    return result


@action_info(name="resonance_pc.capture_prisoners_visual", public=True, read_only=False,
             description="从列车主界面打开行动汇总指定关卡，限额扫荡抓捕，再返回列车主界面。")
@requires_services(app="plans/aura_base/app", ocr="plans/aura_base/ocr", interaction="plans/aura_base/interaction")
async def capture_prisoners_visual(route_id: str = "", max_sweeps: int = 0, warrant_budget: int = 0,
                                   warrants_per_sweep: int = 1, app=None, ocr=None, interaction=None,
                                   engine=None, context=None):
    result, group = _request(route_id, max_sweeps, warrant_budget, warrants_per_sweep)
    if group is None:
        return result
    execution = engine.bind_execution(context)
    if not await _require_train_main(BattleUi(app, ocr, interaction=interaction)):
        result["reason"] = "train_main_required"
        return result
    try:
        await _enter_route(execution, "gp", "action_summary")
        selected = await execution.call_action("plans/aura_base/find_text_and_click", {
            "text_to_find": group, "region": [130, 100, 140, 250], "match_mode": "contains",
            "min_confidence": .75, "timeout": 6., "required": True,
        })
        if not selected:
            result["reason"] = "capture_group_unconfirmed"
            return result
        entry = await execution.call_action("resonance_pc.try_select_action_summary_stage", {
            "route_id": route_id, "region": [450, 400, 750, 50], "transition_region": [790, 460, 430, 100],
            "drag_forward": [1100, 400, 700, 400], "drag_backward": [700, 400, 1100, 400],
        })
        if entry["success"]:
            result = await execution.run_task(DETAIL_TASK, {
                "route_id": route_id, "max_sweeps": max_sweeps, "warrant_budget": warrant_budget,
                "warrants_per_sweep": warrants_per_sweep,
            })
            if result["page_after"] != "battle_preparation":
                return result
        elif entry.get("error_code") == "stage_attempts_exhausted":
            result.update(reason="stage_attempts_exhausted", page_after="action_summary")
        else:
            result.update(reason=entry.get("error_code") or "capture_stage_entry_unconfirmed")
            return result
        await _return_to_main(execution)
    except Exception as error:
        result.update(success=False, status="failed", reason="capture_navigation_failed",
                      error=str(error), page_after="unknown")
        return result
    result.update(returned_to_main=True, page_after="main")
    return result
