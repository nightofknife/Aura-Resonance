"""Receipt checks for continuing desktop workflows after a task has drained."""

from __future__ import annotations

import copy
from typing import Any, Mapping

from packages.resonance_shared.battle_schedule import BATTLE_PROGRESS_SCHEMA
from .run_payload import extract_final_result, normalize_run_payload


BATTLE_RESULT_SCHEMA = "resonance_pc.battle_plan_result.v1"
STRUCTURAL_NATIVE_RESULT_SCHEMA = "resonance_pc.structural_native_result.v1"


def battle_continuation_detail(result: Mapping[str, Any]) -> tuple[str, str]:
    """Accept a battle's business stop only after its page handoff is confirmed.

    The caller must independently require a successful, fully drained framework
    task and reject user cancellation and GUI timeout cancellation.
    """
    if result.get("schema") != BATTLE_RESULT_SCHEMA or result.get("continue_workflow") is not True:
        raise ValueError(str(result.get("reason") or result.get("stop_reason") or "作战没有返回可接续的结果。"))
    cleanup = result.get("cleanup")
    counts = result.get("counts")
    if not isinstance(cleanup, Mapping) or not isinstance(counts, Mapping):
        raise ValueError("作战结果缺少收尾或执行次数。")
    for key in ("planned", "started", "won", "lost", "not_started"):
        if type(counts.get(key)) is not int or counts[key] < 0:
            raise ValueError("作战结果的执行次数不完整。")
    if counts["started"] != counts["won"] + counts["lost"]:
        raise ValueError("作战结果缺少已开战场次的明确结算。")
    swept = counts.get("swept", 0)
    if type(swept) is not int or swept < 0:
        raise ValueError("作战结果的扫荡次数不正确。")
    if counts["planned"] != counts["started"] + swept + counts["not_started"]:
        raise ValueError("作战结果的计划次数与实际执行次数不一致。")
    status, reason = result.get("status"), result.get("stop_reason")
    quota_unplayed = 0
    for job in result.get("job_results") or []:
        if isinstance(job, Mapping) and job.get("status") == "incomplete":
            pending = job.get("not_started")
            if (job.get("stop_reason") != "stage_attempts_exhausted" or type(pending) is not int or pending < 1
                    or any(type(job.get(k)) is not int or job[k] < 0 for k in ("requested", "started", "swept"))
                    or job["requested"] != job["started"] + job["swept"] + pending):
                raise ValueError("关卡未完成记录与挑战次数不一致。")
            quota_unplayed += pending
    if quota_unplayed > counts["not_started"]:
        raise ValueError("关卡未完成次数超过计划未执行次数。")
    structural = result.get("structural")
    if structural is not None:
        if not isinstance(structural, Mapping):
            raise ValueError("构析勘探结果格式错误。")
        observed = structural.get("observed")
        types = structural.get("configured_types")
        if (structural.get("schema") != STRUCTURAL_NATIVE_RESULT_SCHEMA
                or structural.get("mode") != "native_auto"
                or structural.get("statistics_complete") is not False
                or not isinstance(observed, Mapping)
                or any(type(observed.get(key)) is not int or observed[key] < 0 for key in ("won", "lost"))):
            raise ValueError("构析勘探结果缺少原生自动协议或观察统计。")
        known_types = {"disordered_roots", "hetero_branches", "echo_buoy", "birch_buoy"}
        if (not isinstance(types, list) or not types
                or any(not isinstance(value, str) or value not in known_types for value in types)
                or len(set(types)) != len(types)):
            raise ValueError("构析勘探结果缺少有效的目标优先级。")
        reasons = {"completed": "no_matching_targets", "defeat": "defeat",
                   "insufficient_stamina": "insufficient_stamina", "cancelled": "cancelled"}
        if (structural.get("outcome") not in reasons
                or structural.get("reason") != reasons.get(structural.get("outcome"))
                or structural.get("native_stopped") is not True
                or structural.get("ready_for_next") is not True or structural.get("page_after") != "world_scan"):
            raise ValueError("构析勘探结果没有确认原生自动已关闭和返回页面。")
        if ((structural["outcome"] == "defeat" and observed["lost"] < 1)
                or (structural["outcome"] in {"completed", "insufficient_stamina"} and observed["lost"] != 0)):
            raise ValueError("构析勘探结束原因与已观察到的战败不一致。")
        if counts["not_started"] != quota_unplayed or counts["lost"]:
            raise ValueError("普通作战未完成时不应执行构析勘探。")
    if status == "skipped":
        if (reason != "empty_plan" or counts["planned"] != 0
                or cleanup.get("required") is not False or cleanup.get("touched_game") is not False
                or cleanup.get("returned_to_main") is not False or structural is not None
                or result.get("results") != []):
            raise ValueError("作战跳过结果不符合空计划约定。")
        return "skipped", "今日未安排作战，继续后续流程。"
    if (cleanup.get("returned_to_main") is not True or cleanup.get("required") is not True
            or cleanup.get("touched_game") is not True):
        raise ValueError("作战结束后未确认返回主界面，无法接续后续任务。")
    if status == "completed":
        if (counts["not_started"] or counts["lost"] or reason is not None
                or (structural is not None and structural["outcome"] != "completed")):
            raise ValueError("作战仍有未执行或战败场次，不能报告全部完成。")
        return "success", "作战计划已完成，已返回主界面。"
    if status == "partial" and reason == "stage_attempts_exhausted":
        if (quota_unplayed == 0 or counts["not_started"] != quota_unplayed or counts["lost"]
                or (structural is not None and structural["outcome"] != "completed")):
            raise ValueError("作战计划还有无法归因于挑战次数用尽的场次。")
        return "skipped", f"挑战次数已用完，{quota_unplayed} 次未完成。其余关卡已处理，继续后续流程。"
    if status == "stopped" and reason in {"defeat", "insufficient_stamina"}:
        if structural is not None and structural["outcome"] != reason:
            raise ValueError("构析勘探结果与作战停止原因不一致。")
        if structural is None and ((reason == "defeat" and counts["lost"] != 1)
                                   or (reason == "insufficient_stamina" and counts["lost"] != 0)):
            raise ValueError("普通作战结果与停止原因不一致。")
        label = "战败" if reason == "defeat" else "体力不足"
        return "skipped", f"因{label}提前结束作战，已返回主界面；继续后续流程。"
    raise ValueError("作战返回了未约定的结束状态。")


def prison_continuation_detail(result: Mapping[str, Any]) -> tuple[str, str]:
    reason = str(result.get("reason") or "")
    if (result.get("continue_workflow") is not True or result.get("returned_to_start") is not True
            or result.get("page_after") != "main" or not isinstance(result.get("results"), list)):
        raise ValueError(reason or "整顿中心经营未确认可继续，或尚未返回列车主界面。")
    status = result.get("status")
    facts = {}
    for item in result["results"]:
        if not isinstance(item, Mapping) or not isinstance(item.get("result"), Mapping):
            continue
        operation, child = item.get("operation"), item["result"]
        if operation in {"collect_products", "resume_collection"} and type(child.get("collected_count")) is int:
            # A resumed collection already includes the confirmed earlier rooms.
            facts["collect_products"] = f"{child['collected_count']} 间车间领到成品"
        elif operation == "read_orders" and isinstance(child.get("orders"), list):
            facts[operation] = f"读取 {len(child['orders'])} 条普通订单记录"
        elif operation == "deliver_orders" and isinstance(child.get("delivered"), list):
            facts[operation] = f"已交付 {len(child['delivered'])} 单"
        elif operation == "inventory" and isinstance(child.get("goods"), list):
            facts[operation] = f"当前可见库存 {len(child['goods'])} 种"
    detail = "，".join(facts.values())
    if status == "completed" and result.get("success") is True:
        return "success", f"整顿中心经营已完成，已返回主界面。{detail}"
    if status == "partial" and result.get("success") is False:
        message = "成品仓容量不足" if reason == "warehouse_capacity_blocked" else reason
        summary = "。".join(part for part in (detail, message) if part)
        return "partial", f"整顿中心经营部分完成，已返回主界面。{summary}"
    raise ValueError(reason or "整顿中心经营结果无有效结束状态。")


REWARD_COMPONENT_LABELS = {
    "daily_mission": "每日奖励领取",
    "battle_pass": "通行证奖励领取",
    "commission_dispatch": "委托派遣",
}


def selected_reward_components(disabled: object, legacy: object) -> set[str]:
    """Read the opt-out setting, or migrate the two original opt-in components."""
    available = set(REWARD_COMPONENT_LABELS)
    value = disabled if disabled is not None else legacy
    if value is None:
        return available
    items = value if isinstance(value, (list, tuple)) else str(value).split(",")
    stored = {str(item).strip() for item in items}
    if disabled is not None:
        return available - stored
    return available - ({"daily_mission", "battle_pass"} - stored)


def reward_continuation_detail(result: Mapping[str, Any], inputs: Mapping[str, Any]) -> tuple[str, str]:
    summaries = []
    completed = False
    for component, label in REWARD_COMPONENT_LABELS.items():
        if not inputs.get(component):
            continue
        receipt = result.get(component)
        if (not isinstance(receipt, Mapping) or receipt.get("success") is not True
                or receipt.get("component") != component or receipt.get("returned_to_main") is not True):
            raise ValueError(f"未确认{label}完成并返回主界面。")
        status = receipt.get("status")
        if component == "commission_dispatch":
            if status == "dispatched":
                completed = True
                summaries.append("已领取委托奖励并按原配置续派")
            elif status == "skipped_no_claimable":
                summaries.append("委托无可领取奖励")
            else:
                raise ValueError("未确认委托队伍已按原配置续派。")
        elif status == "collected":
            completed = True
            summaries.append(f"{label}完成")
        elif status == "nothing_to_claim":
            summaries.append(f"{label}无可领取奖励")
        elif status == "skipped_no_reminder":
            summaries.append(f"{label}无红点，已跳过")
        else:
            raise ValueError(f"{label}返回了未知状态。")
    if not summaries:
        raise ValueError("请至少勾选一个奖励领取环节。")
    return ("success" if completed else "skipped"), "；".join(summaries)


def prison_business_result(payload: Mapping[str, Any], public: Mapping[str, Any]) -> dict[str, Any]:
    """Recover recorded visit evidence for display, independently of the continuation gate."""
    if isinstance(public.get("results"), list):
        return dict(public)
    data = normalize_run_payload(payload)
    for _ in range(6):
        framework = data.get("framework_data")
        if isinstance(framework, Mapping):
            partial = framework.get("prison_management_result")
            if isinstance(partial, Mapping) and isinstance(partial.get("results"), list):
                return dict(partial)
        run = data.get("run")
        nested = data.get("final_result")
        if not isinstance(nested, Mapping):
            nested = run.get("detail") if isinstance(run, Mapping) else data.get("detail")
        if not isinstance(nested, Mapping):
            break
        data = nested
    return {}


def prison_failure_detail(result: Mapping[str, Any], fallback: str) -> str:
    reason = result.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return fallback
    stage = result.get("stopped_at")
    return f"整顿中心经营在 {stage} 环节中止。{reason}" if stage else reason


def extract_battle_cleanup_evidence(
    payload: Mapping[str, Any] | None, *, expected_cid: str,
) -> dict[str, Any]:
    """Read public root output or its explicit progress snapshot for shutdown.

    A failed task's partial snapshot is evidence only. It must never replace
    extract_final_result in workflow continuation decisions.
    """
    public = extract_final_result(payload)
    if public.get("schema") == BATTLE_RESULT_SCHEMA:
        return public
    return extract_battle_progress_snapshot(payload, expected_cid=expected_cid).get("result", {})


def extract_battle_progress_snapshot(
    payload: Mapping[str, Any] | None, *, expected_cid: str,
) -> dict[str, Any]:
    """Find the dispatcher's own receipt, including on an interrupted task."""
    data: Any = normalize_run_payload(payload)
    for _ in range(6):
        if not isinstance(data, Mapping):
            return {}
        framework = data.get("framework_data")
        if isinstance(framework, Mapping):
            progress = framework.get("battle_plan_progress")
            if (isinstance(progress, Mapping) and expected_cid
                    and progress.get("schema") == BATTLE_PROGRESS_SCHEMA
                    and progress.get("cid") == expected_cid):
                partial = progress.get("result")
                if isinstance(partial, Mapping) and partial.get("schema") == BATTLE_RESULT_SCHEMA:
                    return dict(progress)
        if isinstance(data.get("final_result"), Mapping):
            data = data["final_result"]
            continue
        run = data.get("run")
        if isinstance(run, Mapping) and isinstance(run.get("detail"), Mapping):
            data = run["detail"]
            continue
        if isinstance(data.get("detail"), Mapping):
            data = data["detail"]
            continue
        return {}
    return {}


def _declared_deep_dive_result(payload: Mapping[str, Any], field: str) -> dict[str, Any]:
    result = extract_final_result(payload).get(field)
    return dict(result) if isinstance(result, Mapping) else {}


def extract_deep_dive_scan_result(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Read the declared scan return, independent of framework completion."""
    return _declared_deep_dive_result(payload, "deep_dive_scan")


def extract_deep_dive_plan_result(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Read the declared offline planning return."""
    return _declared_deep_dive_result(payload, "deep_dive_plan")


def extract_deep_dive_planned_run_result(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Read the declared in-level run return; live progress arrives as events."""
    return _declared_deep_dive_result(payload, "deep_dive_planned_run")


def validate_prison_products_refresh(result: Mapping[str, Any]) -> dict[str, Any]:
    """Require this run's visible-only stock observation before freight starts."""
    player = result.get("player_data")
    if not isinstance(player, Mapping):
        raise ValueError("监狱成品刷新未返回用户数据。")
    metadata = player.get("metadata")
    if (not isinstance(metadata, Mapping) or metadata.get("persisted") is not True
            or not isinstance(metadata.get("executed_stages"), list)
            or "prison_products" not in metadata["executed_stages"]):
        raise ValueError("监狱成品刷新未确认本次读取及保存。")
    stock = player.get("prison_products")
    if (not isinstance(stock, Mapping) or stock.get("success") is not True
            or stock.get("scope") != "visible" or stock.get("visible_complete") is not True
            or stock.get("returned_to_profile") is not True or stock.get("inventory_complete") is not False
            or stock.get("unresolved") != [] or not isinstance(stock.get("refreshed_at"), str)
            or not stock.get("refreshed_at") or not isinstance(stock.get("goods"), list)):
        raise ValueError("监狱成品可见信息读取不完整，或未确认返回头像菜单。")
    seen = set()
    for row in stock["goods"]:
        if (not isinstance(row, Mapping) or not isinstance(row.get("goods_id"), str)
                or not row["goods_id"] or row["goods_id"] in seen
                or not isinstance(row.get("goods"), str) or not row["goods"]
                or type(row.get("quantity")) is not int or row["quantity"] <= 0):
            raise ValueError("监狱成品商品或数量无效。")
        seen.add(row["goods_id"])
    return copy.deepcopy(dict(player))
