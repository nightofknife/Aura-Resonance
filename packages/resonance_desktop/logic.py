"""GUI-neutral helpers and view models for the Resonance desktop console."""

from __future__ import annotations

PC_CONSCIOUSNESS_DEEP_DIVE_LOOP_TASK_REF = 'tasks:consciousness_deep_dive_loop_pc.yaml:consciousness_deep_dive_loop_pc'
DEEP_DIVE_LOOP_PROGRESS_EVENT = 'task.resonance_pc_deep_dive_loop_progress'
FREIGHT_NET_PROFIT_NOTE = "预计净收益已计入买入税与卖出利润税；游戏显示的税前利润不等于净收益。预计值不代表实际已确认收益。"
UNSUPPORTED_TRADE_CURRENCY_MESSAGE = "武林源等异币城市尚不支持统一货运收益计算，请移出线路或参与城市。"

import copy
import json
import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence
from packages.resonance_shared.carriage_parameters import normalize_carriage_pool
from packages.resonance_shared.battle_schedule import BATTLE_PROGRESS_SCHEMA
from packages.resonance_shared.freight_parameters import (
    DEFAULT_CAPE_ISLAND_ACTION, cape_island_phase, effective_freight_inputs,
)
from packages.resonance_shared.market_proxy import (
    normalize_market_proxy,
    validate_market_refresh_interval_minutes,
    validate_market_source,
)
from packages.resonance_shared.passenger_parameters import normalize_passenger_settings

PC_GAME_NAME = "resonance_pc"
PC_TRADE_TASK_REF = "tasks:auto_cycle_trade_pc.yaml:auto_cycle_trade_pc"
PC_TRADE_PREVIEW_TASK_REF = "tasks:preview_trade_plan_pc.yaml:preview_trade_plan_pc"
PC_BATTLE_TASK_REF = "tasks:auto_battle_dispatch_pc.yaml:auto_battle_dispatch_pc"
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


PC_PLAYER_DATA_REFRESH_TASK_REF = "tasks:player_data_pc.yaml:player_data_refresh"
PC_PLAYER_DATA_LATEST_TASK_REF = "tasks:player_data_pc.yaml:player_data_get_latest"
PC_TEAM_RECOMMENDATION_TASK_REF = (
    "tasks:team_recommendation_pc.yaml:team_recommendation_pc"
)
PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF = (
    "tasks:consciousness_deep_dive_scan_pc.yaml:consciousness_deep_dive_scan_pc"
)
PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF = (
    "tasks:consciousness_deep_dive_plan_pc.yaml:consciousness_deep_dive_plan_pc"
)
PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF = (
    "tasks:consciousness_deep_dive_planned_run_pc.yaml:consciousness_deep_dive_planned_run_pc"
)
TRADE_PROGRESS_EVENT = "task.resonance_pc_trade_progress"
TRADE_PROGRESS_SCHEMA = "resonance_pc.trade_progress.v1"
PC_ETERNAL_SCUFFLE_TASK_REF = "tasks:eternal_scuffle_pc.yaml:eternal_scuffle_pc"
ETERNAL_SCUFFLE_PROGRESS_EVENT = "task.resonance_pc_eternal_scuffle_progress"
ETERNAL_SCUFFLE_PROGRESS_SCHEMA = "resonance_pc.eternal_scuffle_progress.v1"
PC_CALCULATION_RECORDING_TASK_REF = "tasks:calculation_recording_pc.yaml:calculation_recording_pc"
CALCULATION_RECORDING_PROGRESS_EVENT = "task.resonance_pc_calculation_recording_progress"
CALCULATION_RECORDING_PROGRESS_SCHEMA = "resonance_pc.calculation_recording.v1"
CALCULATION_RECORDING_TARGETS = (20, 40, 60, 80, 100)
PC_AFFIX_REFRESH_TASK_REF = "tasks:affix_refresh_pc.yaml:affix_refresh_pc"
PC_AFFIX_REFRESH_READ_TASK_REF = "tasks:affix_refresh_pc.yaml:affix_refresh_read_pc"
PC_DAILY_MISSION_REWARDS_TASK_REF = "tasks:daily_rewards_pc.yaml:collect_daily_mission_rewards_pc"
PC_BATTLE_PASS_REWARDS_TASK_REF = "tasks:daily_rewards_pc.yaml:collect_battle_pass_rewards_pc"
PC_REWARD_COLLECTION_TASK_REF = "tasks:daily_rewards_pc.yaml:collect_rewards_pc"
PC_PRISON_MANAGEMENT_TASK_REF = "tasks:run_prison_management_pc.yaml:run_prison_management_pc"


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
AFFIX_REFRESH_PROGRESS_EVENT = "task.resonance_pc_affix_refresh_progress"
AFFIX_REFRESH_PROGRESS_SCHEMA = "resonance_pc.affix_refresh_progress.v1"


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

TERMINAL_STATUSES = {"success", "error", "failed", "timeout", "cancelled"}
STATUS_LABELS = {
    "queued": "排队中",
    "running": "运行中",
    "success": "成功",
    "failed": "失败",
    "error": "错误",
    "timeout": "超时",
    "cancelled": "已取消",
}

CAPE_ISLAND_PHASE_LABELS = {
    "investment": "蜃息岛投资",
    "cape_island_income": "蜃息岛领取收益",
    "cape_island_garbage": "收取海岛垃圾",
    "cape_island_visit": "蜃息岛到站操作",
}

TRADE_STAGE_LABELS = {
    "target": "准备目标",
    "city": "读取城市",
    "market": "刷新市场",
    "planning": "规划路线",
    "reposition": "前往线路起点",
    "passenger_startup": "识别客运信息",
    "passenger_planning": "安排附加客运",
    "passenger_recruit": "传单揽客",
    "passenger_settlement": "客运结算",
    "city_trade": "城市交易",
    "books": "使用进货书",
    "leg": "执行路线",
    "sell": "出售",
    "buy": "购买",
    "negotiation": "协商",
    "travel": "城市移动",
    "arrival": "等待到站",
    **CAPE_ISLAND_PHASE_LABELS,
    "trade_goods_investment": "交易品投资",
    "rubbish_recycling": "倒垃圾",
    "sparkling_water": "喝气泡水",
    "bento": "吃便当",
    "fatigue_medicine": "使用疲劳药",
    "final_sale": "终点清仓",
    "route": "执行路线",
    "task": "任务",
}

PASSENGER_REASON_LABELS = {
    "cabin_occupied": "客舱已有乘客，本趟跳过附加客运",
    "live_data_required": "正式运行时读取客舱和传单库存，再安排附加客运",
    "max_flyers_zero": "本趟传单上限为 0 张，已跳过附加客运",
    "no_recruitment_cities": "未选择揽客站点，已跳过附加客运",
    "max_flyers_reached": "本趟传单额度已用完",
    "passenger_max_flyers_exceeded": "本批预计净扣券量超出剩余额度，已跳过",
    "passenger_actual_flyers_exceeded": "实际扣券超过本趟上限，停止新的揽客",
    "passenger_max_flyers_unreadable": "无法确认本批最大派发量，已跳过",
    "passenger_revenue_below_minimum": "本批预计收益未达到单次下限，已跳过",
    "target_met": "传单目标已完成",
    "target_completed": "传单目标已完成",
    "route_exhausted": "货运行程已结束",
    "flyers_exhausted": "传单不足一次派发",
    "inventory_exhausted": "传单不足一次派发",
    "no_candidate": "剩余路线无可用客运区间",
    "no_eligible_interval": "剩余路线无可用客运区间",
    "no_eligible_trips": "剩余路线无可用客运区间",
    "cleanliness_too_low": "清洁度过低，无法揽客",
}

FREIGHT_PREPARATION_STAGES = {"target", "passenger_startup", "city", "market", "planning"}

FREIGHT_PHASE_LABELS = {
    "passenger_recruit": "传单揽客",
    "passenger_settlement": "客运结算",
    "arrival": "到达城市",
    "sell": "售出货物",
    "buy": "购买货物",
    **CAPE_ISLAND_PHASE_LABELS,
    "trade_goods_investment": "交易品投资",
    "rubbish_recycling": "倒垃圾",
    "travel": "前往下一城市",
    "final_sale": "终点清仓",
    "bento": "吃便当",
    "fatigue_medicine": "使用疲劳药",
    "sparkling_water": "喝气泡水",
    "city_trade": "城市交易",
    "books": "使用进货书",
    "negotiation": "协商",
}


def validate_trade_goods_investment_level(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= 20:
        raise ValueError("交易品投资目标等级必须为 1～20 的整数。")
    return value


def validate_pickup_click_interval(value: Any) -> float:
    if type(value) not in (int, float) or not 0.1 <= value <= 60.0 or not math.isfinite(value):
        raise ValueError("拣货点击间隔必须是 0.1～60 秒的有限数值。")
    return float(value)


def trade_goods_investment_detail(data: Mapping[str, Any], state: str) -> str:
    parts = ["交易品投资"]
    product_index = _optional_int(data.get("product_index"))
    if product_index is not None and product_index > 0:
        parts.append(f"第 {product_index} 项")
    current_level = _optional_int(data.get("current_level"))
    target_level = _optional_int(data.get("target_level"))
    if current_level is not None and target_level is not None:
        parts.append(f"等级 {current_level}/{target_level}")
    elif current_level is not None:
        parts.append(f"当前 {current_level} 级")
    elif target_level is not None:
        parts.append(f"目标 {target_level} 级")
    preview_level = _optional_int(data.get("preview_level"))
    if preview_level is not None:
        parts.append(f"预览 {preview_level} 级")
    status = {
        "started": "进入交易所", "working": "投资中", "running": "投资中",
        "completed": "已完成", "success": "已完成", "skipped": "已跳过",
        "failed": "失败", "error": "失败", "blocked": "已阻断",
    }.get(state, "")
    if status:
        parts.append(status)
    transaction_count = _optional_int(data.get("transaction_count"))
    if transaction_count is not None and state in {"completed", "skipped", "failed"}:
        parts.append(f"成交 {transaction_count} 次")
    reason = data.get("reason") or data.get("message")
    if reason:
        parts.append({
            "all_products_at_target": "商品已达到目标等级",
            "next_product_locked": "后续商品尚未解锁",
            "no_further_upgrade": "本次无法继续投资",
            "next_product_attempted": "已尝试下一项，结束本次投资",
            "investment_not_available": "本站交易品投资尚未开放，继续交易",
        }.get(str(reason), str(reason)))
    return " · ".join(parts)


class ProgressDisplayState:
    """Shared read-only display API; no timings or resources are inferred."""

    @property
    def current_operation_key(self) -> str:
        return str(self.current_operation.get("key") or "")

    @property
    def current_operation_name(self) -> str:
        return str(self.current_operation.get("label") or self.current_operation_key)

    @property
    def current_operation_detail(self) -> str:
        detail = self.current_operation.get("detail")
        if isinstance(detail, Mapping):
            message = detail.get("message") or detail.get("reason")
            return message if isinstance(message, str) else ""
        return detail if isinstance(detail, str) else ""

    @property
    def current_operation_state(self) -> str:
        return str(self.current_operation.get("state") or "")

    @property
    def history_revisions(self) -> list[dict[str, Any]]:
        """Completed/superseded route snapshots, oldest first, excluding current."""
        return copy.deepcopy(self.route_history)

    @property
    def state_label(self) -> str:
        if self.state in {"completed", "success"} and not self.task_succeeded:
            return "运行中"
        return {
            "blocked": "等待确认", "waiting_confirmation": "等待确认",
            "awaiting_confirmation": "等待确认", "stopping": "停止中",
            "cancelled": "已停止", "stopped": "已停止", "failed": "失败",
            "error": "失败", "timeout": "失败", "completed": "已完成",
            "success": "已完成", "running": "运行中", "started": "运行中",
            "progress": "运行中", "waiting": "等待开始", "idle": "等待开始",
        }.get(self.state, self.state)


def _progress_event_is_stale(state: Any, payload: Mapping[str, Any], expected_cid: str) -> bool:
    cid = str(payload.get("cid") or "")
    if (expected_cid and cid != str(expected_cid)) or (state.cid and cid != state.cid):
        return True
    sequence = payload.get("sequence")
    # bool, fractional numbers and numeric strings are not valid sequence counters.
    if type(sequence) is not int or sequence <= state.sequence:
        return True
    if state.task_succeeded or state.state in {"failed", "error", "timeout", "cancelled", "stopped"}:
        return True
    data = payload.get("data")
    if isinstance(data, Mapping) and "route_revision" in data:
        revision = data["route_revision"]
        if type(revision) is not int or revision < state.route_revision:
            return True
    if state.state == "stopping":
        event_state = str(payload.get("state") or "").lower()
        if event_state in {"completed", "success"}:
            if payload.get("stage") != "task":
                return True
        elif event_state not in {"stopping", "stopped", "cancelled", "failed", "error", "timeout"}:
            return True
    return False


def _update_progress_display(state: Any, payload: Mapping[str, Any], data: Mapping[str, Any]) -> None:
    timestamp = payload.get("timestamp")
    timestamp = timestamp if isinstance(timestamp, str) and timestamp.strip() else None
    stage = str(payload.get("stage") or "task")
    identity = (stage, payload.get("city_index"), payload.get("leg_index"), payload.get("trip_index"))
    if stage in {"sparkling_water", "bento", "fatigue_medicine"} and data.get("scope") and data.get("phase"):
        identity += (data["scope"], data["phase"])
    if identity != state._stage_identity:
        state.stage_started_at = timestamp
        state._stage_identity = identity
        state.current_operation = {}
        state.operation_started_at = None
    state.timestamp = timestamp
    operation = data.get("operation")
    if isinstance(operation, Mapping) and operation.get("key"):
        operation = copy.deepcopy(dict(operation))
        for key in ("key", "label", "state"):
            operation[key] = str(operation.get(key) or "")
        if state.current_operation_key != operation["key"]:
            state.operation_started_at = timestamp
        state.current_operation = operation
    else:
        state.current_operation = {}
        state.operation_started_at = None


def _archive_progress_route(state: Any, *, completed_through: int | None = None) -> None:
    if not state.route and not getattr(state, "cities", []):
        return
    start = _int_or(state.summary.get("visit_offset"), 0) if completed_through is not None else 0
    if completed_through is not None and completed_through <= start:
        return
    snapshot = {"route_revision": state.route_revision, "route": copy.deepcopy(state.route[start:completed_through]),
                "timestamp": state.timestamp, "state": state.state}
    if completed_through is not None:
        snapshot["completed_segment"] = True
    if hasattr(state, "cities"):
        end = completed_through + 1 if completed_through is not None else None
        snapshot["cities"] = copy.deepcopy(state.cities[start:end])
        if completed_through is None:
            snapshot["summary"] = copy.deepcopy(state.summary)
    state.route_history.append(snapshot)


def _operation_parent_state(event_state: str, data: Mapping[str, Any]) -> str:
    """A completed child operation cannot complete its containing business phase."""
    operation = data.get("operation")
    if isinstance(operation, Mapping):
        child_state = str(operation.get("state") or "").lower()
        if child_state in {"blocked", "failed", "error", "timeout", "cancelled", "stopping", "stopped"}:
            return child_state
        if event_state in {"completed", "success", "skipped"}:
            return "running"
    return event_state


@dataclass
class FreightBusinessPhase:
    """One user-meaningful business phase inside a freight city visit."""

    key: str
    label: str
    state: str = "waiting"
    detail: str = ""
    started_at: str | None = None
    recovery_checkpoint: tuple[str, str] | None = field(default=None, repr=False)


@dataclass
class FreightCityStage:
    """Presentation state for one occurrence of a city in the planned route."""

    index: int
    count: int
    name: str
    role: str
    phases: list[FreightBusinessPhase] = field(default_factory=list)
    city_id: str = ""

    @property
    def state(self) -> str:
        states = {phase.state for phase in self.phases}
        if "failed" in states:
            return "failed"
        for special in ("stopping", "blocked", "waiting_confirmation", "cancelled", "stopped"):
            if special in states:
                return special
        if "running" in states:
            return "running"
        if self.phases and states <= {"completed", "skipped"}:
            return "completed"
        return "waiting"


@dataclass
class WorkflowFreightProgressState(ProgressDisplayState):
    """City-oriented workflow progress reduced from additive trade events."""

    cid: str = ""
    sequence: int = -1
    state: str = "waiting"
    preparation_state: str = "waiting"
    preparation_detail: str = "等待读取目标与规划路线"
    route: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    market_source: str = ""
    market_fetched_at: str = ""
    market_stale_reason: str = ""
    market_fallback_blocked: bool = False
    cities: list[FreightCityStage] = field(default_factory=list)
    active_city_index: int | None = None
    active_phase: str = ""
    investment_enabled: bool = False
    cape_island_actions: list[str] = field(default_factory=lambda: [DEFAULT_CAPE_ISLAND_ACTION])
    rubbish_recycling_enabled: bool = True
    bento_enabled: bool = False
    goods_investment_enabled: bool = False
    explicit_phase_plan: bool = False
    reposition: dict[str, Any] = field(default_factory=dict)
    reposition_state: str = "waiting"
    reposition_detail: str = "前往线路起点"
    resources: dict[str, Any] = field(default_factory=dict)
    backend_completed_units: int | None = None
    backend_total_units: int | None = None
    timestamp: str | None = None
    stage_started_at: str | None = None
    operation_started_at: str | None = None
    current_operation: dict[str, Any] = field(default_factory=dict)
    route_revision: int = 0
    route_history: list[dict[str, Any]] = field(default_factory=list)
    task_succeeded: bool = False
    _stage_identity: tuple[Any, ...] = field(default_factory=tuple, repr=False)
    stage: str = ""

    @property
    def total_units(self) -> int:
        if self.backend_total_units is not None:
            return self.backend_total_units
        return 1 + int(bool(self.reposition.get("required"))) + sum(len(city.phases) for city in self.cities)

    @property
    def completed_units(self) -> int:
        if self.backend_completed_units is not None:
            return self.backend_completed_units
        completed = 1 if self.preparation_state in {"completed", "skipped"} else 0
        if self.reposition.get("required") and self.reposition_state in {"completed", "skipped"}:
            completed += 1
        return completed + sum(
            1
            for city in self.cities
            for phase in city.phases
            if phase.state in {"completed", "skipped"}
        )

    @property
    def percent(self) -> int | None:
        if self.task_succeeded:
            return 100
        if self.backend_total_units is None and not self.route and not self.cities:
            return None
        total = max(self.total_units, 1)
        return min(99, round(self.completed_units * 100 / total))

    @property
    def stage_label(self) -> str:
        return TRADE_STAGE_LABELS.get(self.stage, self.stage or "等待阶段信息")

    @property
    def current_label(self) -> str:
        if self.current_operation:
            return self.current_operation_detail or self.current_operation_name
        if self.active_phase == "reposition":
            return self.reposition_detail
        if self.active_city_index is not None and 0 <= self.active_city_index < len(self.cities):
            city = self.cities[self.active_city_index]
            for phase in city.phases:
                if phase.key == self.active_phase:
                    return f"{city.name} · {phase.detail or phase.label}"
            return city.name
        if self.stage and self.stage not in FREIGHT_PREPARATION_STAGES:
            return self.stage_label
        return self.preparation_detail


def reduce_workflow_freight_progress(
    current: WorkflowFreightProgressState | None,
    event: Mapping[str, Any] | None,
    *,
    expected_cid: str = "",
    investment_enabled: bool | None = None,
    rubbish_recycling_enabled: bool | None = None,
    bento_enabled: bool | None = None,
    goods_investment_enabled: bool | None = None,
) -> WorkflowFreightProgressState:
    """Reduce trade progress into route preparation and city business stages."""

    state = copy.deepcopy(current) if current is not None else WorkflowFreightProgressState()
    envelope = dict(event or {})
    if str(envelope.get("name") or "") != TRADE_PROGRESS_EVENT:
        return state
    payload = envelope.get("payload")
    if not isinstance(payload, Mapping):
        return state
    payload = dict(payload)
    if str(payload.get("schema") or "") != TRADE_PROGRESS_SCHEMA:
        return state
    if _progress_event_is_stale(state, payload, expected_cid):
        return state
    if investment_enabled is not None:
        state.investment_enabled = bool(investment_enabled)
    if rubbish_recycling_enabled is not None:
        state.rubbish_recycling_enabled = bool(rubbish_recycling_enabled)
    if bento_enabled is not None:
        state.bento_enabled = bool(bento_enabled)
    if goods_investment_enabled is not None:
        state.goods_investment_enabled = bool(goods_investment_enabled)
    state.cid = str(payload.get("cid") or state.cid)
    state.sequence = payload["sequence"]
    stage = str(payload.get("stage") or "task")
    state.stage = stage
    event_state = str(payload.get("state") or "running").lower()
    data = dict(payload.get("data") or {}) if isinstance(payload.get("data"), Mapping) else {}
    event_state = _operation_parent_state(event_state, data)
    if event_state in {"started", "progress", "running"}:
        state.state = "running"
    incoming_revision = data.get("route_revision", state.route_revision)
    new_route = [dict(item) for item in data.get("route", []) if isinstance(item, Mapping)] if isinstance(data.get("route"), list) else []
    replace_route = (stage == "planning" and event_state == "completed"
                     and (incoming_revision != state.route_revision or new_route != state.route or not state.cities
                          or ("visit_offset" in data and data["visit_offset"] != state.summary.get("visit_offset"))
                          or ("committed_segment" in data and data["committed_segment"] != state.summary.get("committed_segment"))))
    if replace_route:
        completed_through = data.get("visit_offset")
        _archive_progress_route(state, completed_through=completed_through
                                if type(completed_through) is int and isinstance(data.get("committed_segment"), Mapping)
                                else None)
    _update_progress_display(state, payload, data)
    state.route_revision = incoming_revision
    _reduce_market_metadata(state, data, stage, event_state)
    for key in ("trade_mode", "request_kind"):
        if key in payload:
            state.summary[key] = payload[key]
    if isinstance(data.get("resources"), Mapping):
        state.resources.update(copy.deepcopy(dict(data["resources"])))
    if isinstance(data.get("passenger"), Mapping):
        state.summary["passenger"] = copy.deepcopy(dict(data["passenger"]))
    _record_rubbish_recycling_progress(state.summary, stage, event_state, data)
    state.summary.update(freight_planned_water_fields(data))
    if stage == "passenger_planning":
        if event_state in {"blocked", "failed", "error", "timeout", "cancelled", "stopping", "stopped",
                           "waiting_confirmation", "awaiting_confirmation"}:
            state.state = _freight_view_state(event_state)
            if state.active_city_index is not None and 0 <= state.active_city_index < len(state.cities):
                phase = next((item for item in state.cities[state.active_city_index].phases
                              if item.key == state.active_phase), None)
                if phase is not None and phase.state not in {"completed", "skipped"}:
                    phase.state = state.state
        elif event_state == "completed":
            passenger = state.summary.get("passenger") or {}
            plan = passenger.get("plan") or data.get("plan") or {}
            _update_attached_passenger_phases(state, plan.get("trips") or passenger.get("planned_trips") or [])
        return state
    progress = data.get("progress")
    if isinstance(progress, Mapping):
        completed, total = progress.get("completed_units"), progress.get("total_units")
        if type(completed) is int and type(total) is int and total > 0 and 0 <= completed <= total:
            state.backend_completed_units, state.backend_total_units = completed, total

    if event_state in {"blocked", "failed", "error", "timeout"}:
        state.state = "blocked" if event_state == "blocked" else "failed"
    if event_state in {"stopping", "stopped", "cancelled", "waiting_confirmation", "awaiting_confirmation"}:
        state.state = event_state
        if state.active_city_index is not None and 0 <= state.active_city_index < len(state.cities):
            phase = next((item for item in state.cities[state.active_city_index].phases
                          if item.key == state.active_phase), None)
            if phase is not None and phase.state not in {"completed", "skipped"}:
                phase.state = event_state
        return state

    if stage == "reposition":
        state.reposition.update(copy.deepcopy(dict(data.get("reposition") or {})))
        state.reposition_state = _freight_view_state(event_state)
        state.reposition_detail = str(data.get("message") or data.get("reason") or "前往线路起点")
        state.active_city_index = None
        state.active_phase = "reposition"
        state.state = _freight_view_state(event_state) if event_state in {"blocked", "failed", "error", "timeout", "cancelled"} else "running"
        return state

    if stage in FREIGHT_PREPARATION_STAGES:
        state.active_city_index = None
        state.active_phase = ""
        preparation_failed = event_state in {"blocked", "failed", "error", "timeout", "cancelled"}
        state.state = _freight_view_state(event_state) if preparation_failed else "running"
        state.preparation_detail = TRADE_STAGE_LABELS.get(stage, "准备货运")
        if preparation_failed:
            state.preparation_detail = str(data.get("message") or data.get("reason") or state.preparation_detail)
        elif stage == "passenger_startup" and event_state == "skipped":
            reason = str((state.summary.get("passenger") or {}).get("stop_reason") or "")
            state.preparation_detail = PASSENGER_REASON_LABELS.get(reason, state.preparation_detail)
        state.preparation_state = _freight_view_state(event_state) if preparation_failed else "completed" if stage == "planning" and event_state == "completed" else "running"
        if stage == "market" and data.get("source"):
            state.market_source = str(data["source"])
        if stage == "planning" and event_state == "completed" and replace_route:
            previous_cities = state.cities
            state.route = new_route
            state.active_city_index = None
            state.active_phase = ""
            state.backend_completed_units = None
            state.backend_total_units = None
            if isinstance(progress, Mapping):
                completed, total = progress.get("completed_units"), progress.get("total_units")
                if type(completed) is int and type(total) is int and total > 0 and 0 <= completed <= total:
                    state.backend_completed_units, state.backend_total_units = completed, total
            if isinstance(data.get("summary"), Mapping):
                state.summary.update(copy.deepcopy(dict(data["summary"])))
            state.summary.update({key: copy.deepcopy(data[key]) for key in SEGMENT_PLAN_KEYS if key in data})
            visits = data.get("city_visits", state.summary.get("city_visits"))
            if isinstance(state.summary.get("committed_segment"), Mapping) and (
                not isinstance(visits, list) or len(visits) != len(new_route) + 1
            ):
                visits = None
            state.explicit_phase_plan = isinstance(visits, list)
            if state.explicit_phase_plan:
                state.cities = _freight_city_stages_from_visits(visits)
            else:
                state.cities = _build_freight_city_stages(new_route, state.investment_enabled,
                                                       state.rubbish_recycling_enabled, state.bento_enabled,
                                                       goods_investment_enabled=state.goods_investment_enabled,
                                                       cape_island_actions=state.cape_island_actions)
            offset = _int_or(data.get("visit_offset"), 0)
            if offset > 0:
                for previous, city in zip(previous_cities[:offset + 1], state.cities):
                    if previous.index != city.index or previous.name != city.name:
                        break
                    if city.index < offset:
                        city.phases = previous.phases
                    else:
                        confirmed = {phase.key: phase for phase in previous.phases if phase.state == "completed"}
                        city.phases = [confirmed.get(phase.key, phase) for phase in city.phases]
            reposition = data.get("reposition", state.summary.get("reposition"))
            if isinstance(reposition, Mapping):
                state.reposition = copy.deepcopy(dict(reposition))
        return state

    if stage == "task" and event_state in {"blocked", "failed", "error", "cancelled"}:
        state.state = event_state if event_state in {"blocked", "cancelled"} else "failed"
        _fail_active_freight_phase(state, str(data.get("message") or "货运执行失败"), state.state)
        return state
    if stage == "route" and event_state in {"blocked", "failed", "error"}:
        state.state = "blocked" if event_state == "blocked" else "failed"
        _fail_active_freight_phase(state, str(data.get("reason") or "路线执行失败"), state.state)
        return state
    if stage == "route" and event_state in {"completed", "success"}:
        # Arrival/route completion is not terminal sale or bento confirmation.
        state.state = "running"
        return state
    if stage == "task" and event_state in {"completed", "success"}:
        state.state = "completed"
        state.task_succeeded = True
        state.preparation_state = "completed"
        for city in state.cities:
            for phase in city.phases:
                if phase.state == "waiting" and not state.explicit_phase_plan:
                    phase.state = "skipped"
        state.active_city_index = len(state.cities) - 1 if state.cities else None
        state.active_phase = ""
        return state
    if not state.cities:
        if event_state in {"blocked", "failed", "error", "timeout"}:
            state.state = "blocked" if event_state == "blocked" else "failed"
        return state

    city_index = _freight_event_city_index(payload, stage, event_state, len(state.cities))
    phase_key = (
        "travel"
        if stage == "arrival" and event_state in {"blocked", "failed", "error"}
        else _freight_event_phase_key(payload, stage, city_index, len(state.cities))
    )
    if state.explicit_phase_plan and city_index is not None and 0 <= city_index < len(state.cities):
        if any(item.key == stage for item in state.cities[city_index].phases):
            phase_key = stage
    if city_index is None or phase_key is None or not 0 <= city_index < len(state.cities):
        return state
    city = state.cities[city_index]
    phase = next((item for item in city.phases if item.key == phase_key), None)
    if phase is None and not state.explicit_phase_plan and phase_key == "bento" and city_index == len(state.cities) - 1:
        phase = FreightBusinessPhase(key="bento", label=FREIGHT_PHASE_LABELS["bento"])
        city.phases.append(phase)
    if phase is None and phase_key in {"passenger_recruit", "passenger_settlement"}:
        phase = FreightBusinessPhase(key=phase_key, label=FREIGHT_PHASE_LABELS[phase_key])
        before_keys = {"travel"} if phase_key == "passenger_recruit" else CAPE_ISLAND_PHASE_LABELS.keys()
        position = next((i for i, item in enumerate(city.phases) if item.key in before_keys),
                        1 if phase_key == "passenger_settlement" and city.phases and city.phases[0].key == "arrival" else len(city.phases))
        city.phases.insert(position, phase)
    if phase is None:
        return state

    view_state = _freight_view_state(event_state)
    recovery_checkpoint = ((str(data["scope"]), str(data["phase"]))
                           if stage in {"sparkling_water", "bento"}
                           and data.get("scope") and data.get("phase") else None)
    new_recovery_check = (recovery_checkpoint is not None
                          and recovery_checkpoint != phase.recovery_checkpoint)
    passenger_reactivation = phase_key in {"passenger_recruit", "passenger_settlement"} and phase.state == "skipped"
    if phase.state in {"completed", "skipped"} and view_state == "running" and not new_recovery_check and not passenger_reactivation:
        # A later child heartbeat must not undo a confirmed parent completion.
        return copy.deepcopy(current) if current is not None else state
    if new_recovery_check:
        phase.recovery_checkpoint = recovery_checkpoint
        phase.started_at = state.stage_started_at
    elif phase.started_at is None:
        phase.started_at = state.stage_started_at
    if stage == "negotiation" and phase_key != "negotiation":
        operation = str(payload.get("operation") or "")
        phase.detail = "售出 · 抬价中" if operation == "raise" else "购买 · 砍价中"
        if view_state in {"failed", "blocked", "cancelled", "stopping", "stopped"}:
            phase.state = view_state
        elif phase.state not in {"completed", "skipped"}:
            phase.state = "running"
    elif stage == "trade_goods_investment":
        phase.state = view_state
        phase.detail = trade_goods_investment_detail(data, event_state)
    elif stage in {"passenger_recruit", "passenger_settlement"}:
        phase.state = view_state
        passenger = data.get("passenger") if isinstance(data.get("passenger"), Mapping) else {}
        destination = passenger.get("loaded_destination")
        if isinstance(destination, Mapping):
            destination = destination.get("city_name") or destination.get("to_city") or destination.get("name")
        reason = str(data.get("reason") or "")
        phase.detail = str(data.get("message") or PASSENGER_REASON_LABELS.get(reason, reason)
                           or (f"整批乘客前往 {destination}" if destination else phase.label))
    elif stage == "bento":
        result = data.get("result") if isinstance(data.get("result"), Mapping) else {}
        plan = data.get("plan") if isinstance(data.get("plan"), Mapping) else {}
        if view_state == "completed" and result.get("status") == "skipped":
            view_state = "skipped"
        phase.state = view_state
        phase.detail = "吃便当"
        if data.get("phase") == "fatigue_refresh":
            phase.detail += " · 读取疲劳"
        elif data.get("phase") == "planned" and isinstance(plan.get("meals"), list):
            phase.detail += f" · 计划 {len(plan['meals'])} 份"
        elif type(result.get("consumed_count")) is int:
            phase.detail += f" · 已确认 {result['consumed_count']} 份"
        elif view_state == "skipped":
            phase.detail += " · 无需使用"
    else:
        phase.detail = str(data.get("reason") or "") if view_state in {"skipped", "failed"} else ""
        phase.state = view_state

    if stage == "arrival" and event_state == "completed" and city_index > 0:
        previous_travel = next(
            (item for item in state.cities[city_index - 1].phases if item.key == "travel"), None
        )
        if previous_travel is not None:
            previous_travel.state = "completed"
    state.active_city_index = city_index
    state.active_phase = phase_key
    state.state = view_state if view_state in {"failed", "blocked", "cancelled", "stopping", "stopped"} else "running"
    return state


def _freight_city_stages_from_visits(visits: list[Any]) -> list[FreightCityStage]:
    """Consume the backend's per-visit phase plan without city-ID deduplication."""
    cities = []
    for index, visit in enumerate(visits):
        if not isinstance(visit, Mapping):
            continue
        phases = []
        for raw in visit.get("phases") or []:
            if not isinstance(raw, Mapping) or not raw.get("key"):
                continue
            key = str(raw["key"])
            status = str(raw.get("status", raw.get("state", "waiting")))
            view = "waiting" if status == "waiting" else _freight_view_state(status)
            phases.append(FreightBusinessPhase(key, FREIGHT_PHASE_LABELS.get(key, key), view, str(raw.get("reason") or "")))
        supplied_index = visit.get("city_index")
        cities.append(FreightCityStage(index=supplied_index if type(supplied_index) is int else index, count=len(visits),
                                     name=str(visit.get("city_name") or visit.get("city_id") or f"城市 {index + 1}"),
                                     role=str(visit.get("role") or "intermediate"), phases=phases,
                                     city_id=str(visit.get("city_id") or "")))
    return sorted(cities, key=lambda city: city.index)


def _build_freight_city_stages(
    route: list[dict[str, Any]],
    investment_enabled: bool,
    rubbish_recycling_enabled: bool = True,
    bento_enabled: bool = False,
    goods_investment_enabled: bool = False,
    cape_island_actions: list[str] | None = None,
) -> list[FreightCityStage]:
    if not route:
        return []
    names = [str(route[0].get("from_city") or "起点")]
    names.extend(str(leg.get("to_city") or f"城市 {index + 2}") for index, leg in enumerate(route))
    cities: list[FreightCityStage] = []
    city_count = len(names)
    island_phase = cape_island_phase(cape_island_actions) if investment_enabled else None
    rubbish_city_index = next(
        (
            leg_index + 1
            for leg_index, leg in enumerate(route)
            if rubbish_recycling_enabled and _is_rubbish_recycling_city(leg)
        ),
        None,
    )
    for index, name in enumerate(names):
        role = "initial" if index == 0 else ("terminal" if index == city_count - 1 else "intermediate")
        keys: list[str] = []
        if index > 0:
            keys.append("arrival")
        if index > 0 and island_phase and _is_cape_city(name, route[index - 1]):
            keys.append(island_phase)
        if index == rubbish_city_index:
            keys.append("rubbish_recycling")
        if index > 0 and goods_investment_enabled:
            keys.append("trade_goods_investment")
        keys.extend(["sell", "buy", "travel"] if index < city_count - 1 else ["final_sale"])
        if index == city_count - 1 and bento_enabled:
            keys.append("bento")
        phases = [FreightBusinessPhase(key=key, label=FREIGHT_PHASE_LABELS[key]) for key in keys]
        if index < len(route) and not list(route[index].get("buy_products") or []):
            for phase in phases:
                if phase.key == "buy":
                    phase.state = "skipped"
                    phase.detail = "本城无需购买"
        cities.append(FreightCityStage(index=index, count=city_count, name=name, role=role, phases=phases))
    return cities


def _is_cape_city(name: str, incoming_leg: Mapping[str, Any]) -> bool:
    return bool(
        str(name).strip() == "海角城"
        or str(incoming_leg.get("to_city_id") or "").strip() == "11"
        or str(incoming_leg.get("to_city_key") or "").strip().lower() == "cape_city"
    )


def _is_rubbish_recycling_city(incoming_leg: Mapping[str, Any]) -> bool:
    return bool(
        str(incoming_leg.get("to_city_id") or "").strip() in {"7", "14"}
        or str(incoming_leg.get("to_city_key") or "").strip().lower()
        in {"wilderness_station", "farstar_bridge"}
        or str(incoming_leg.get("to_city") or "").strip() in {"荒原站", "远星大桥"}
    )


def _freight_event_city_index(
    payload: Mapping[str, Any], stage: str, event_state: str, city_count: int
) -> int | None:
    explicit = _optional_int(payload.get("city_index"))
    if explicit is not None:
        return explicit
    leg_index = _optional_int(payload.get("leg_index"))
    if leg_index is None:
        return city_count - 1 if stage in {"final_sale", "bento"} else None
    if stage in CAPE_ISLAND_PHASE_LABELS:
        return leg_index + 1
    if stage in {"arrival", "trade_goods_investment", "rubbish_recycling"} and event_state not in {
        "blocked",
        "failed",
        "error",
    }:
        return leg_index + 1
    return min(leg_index, city_count - 1)


def _freight_event_phase_key(
    payload: Mapping[str, Any], stage: str, city_index: int | None, city_count: int
) -> str | None:
    if stage == "negotiation":
        return "sell" if str(payload.get("operation") or "") == "raise" else "buy"
    if stage == "sell" and city_index == city_count - 1:
        return "final_sale"
    return stage if stage in FREIGHT_PHASE_LABELS else None


def _freight_view_state(state: str) -> str:
    if state in {"completed", "success"}:
        return "completed"
    if state in {"skipped"}:
        return "skipped"
    if state in {"blocked", "cancelled", "stopping", "stopped", "waiting_confirmation", "awaiting_confirmation"}:
        return state
    if state in {"failed", "error", "timeout"}:
        return "failed"
    return "running"


def _fail_active_freight_phase(state: WorkflowFreightProgressState, detail: str, phase_state: str = "failed") -> None:
    if state.active_city_index is None or not 0 <= state.active_city_index < len(state.cities):
        return
    for phase in state.cities[state.active_city_index].phases:
        if phase.key == state.active_phase:
            phase.state = phase_state
            if phase.key == "bento":
                phase.detail = f"{phase.detail or phase.label} · {detail}"
            else:
                phase.detail = detail
            return


@dataclass
class TradeProgressState:
    """Reduced, presentation-ready state for one PC trade run."""

    cid: str = ""
    sequence: int = -1
    stage: str = "target"
    state: str = "idle"
    operation: str = ""
    leg_index: int | None = None
    leg_count: int = 0
    from_city: str = ""
    to_city: str = ""
    current_city: str = ""
    snapshot_id: str = ""
    market_source: str = ""
    market_fetched_at: str = ""
    market_stale_reason: str = ""
    market_fallback_blocked: bool = False
    route: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    last_data: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def stage_label(self) -> str:
        if self.stage == "negotiation":
            return "抬价" if self.operation == "raise" else "砍价"
        return TRADE_STAGE_LABELS.get(self.stage, self.stage or "待规划")


def reduce_trade_progress(
    current: TradeProgressState | None,
    event: Mapping[str, Any] | None,
    *,
    expected_cid: str = "",
) -> TradeProgressState:
    """Apply one structured progress event while rejecting stale or foreign data."""

    state = current or TradeProgressState(cid=str(expected_cid or ""))
    envelope = dict(event or {})
    if str(envelope.get("name") or "") != TRADE_PROGRESS_EVENT:
        return state
    payload = envelope.get("payload")
    if not isinstance(payload, Mapping):
        return state
    payload = dict(payload)
    if str(payload.get("schema") or "") != TRADE_PROGRESS_SCHEMA:
        return state
    cid = str(payload.get("cid") or "")
    if expected_cid and cid != str(expected_cid):
        return state
    try:
        sequence = int(payload.get("sequence", -1))
    except (TypeError, ValueError):
        return state
    if sequence <= state.sequence:
        return state

    next_state = TradeProgressState(
        cid=cid or state.cid,
        sequence=sequence,
        stage=str(payload.get("stage") or state.stage),
        state=str(payload.get("state") or state.state),
        operation=str(payload.get("operation") or ""),
        leg_index=_optional_int(payload.get("leg_index")),
        leg_count=_int_or(payload.get("leg_count"), state.leg_count),
        from_city=str(payload.get("from_city") or ""),
        to_city=str(payload.get("to_city") or ""),
        current_city=str(payload.get("current_city") or state.current_city),
        snapshot_id=str(payload.get("snapshot_id") or state.snapshot_id),
        market_source=state.market_source,
        market_fetched_at=state.market_fetched_at,
        market_stale_reason=state.market_stale_reason,
        market_fallback_blocked=state.market_fallback_blocked,
        route=list(state.route),
        summary=dict(state.summary),
        last_data=dict(payload.get("data") or {}) if isinstance(payload.get("data"), Mapping) else {},
        events=[*state.events, envelope],
    )
    data = next_state.last_data
    _reduce_market_metadata(next_state, data, next_state.stage, next_state.state)
    if isinstance(data.get("route"), list):
        next_state.route = [dict(item) for item in data["route"] if isinstance(item, Mapping)]
    if isinstance(data.get("summary"), Mapping):
        next_state.summary = dict(data["summary"])
    next_state.summary.update({key: copy.deepcopy(data[key]) for key in SEGMENT_PLAN_KEYS if key in data})
    if isinstance(data.get("passenger"), Mapping):
        next_state.summary["passenger"] = copy.deepcopy(dict(data["passenger"]))
    _record_rubbish_recycling_progress(next_state.summary, next_state.stage, next_state.state, data)
    next_state.summary.update(freight_planned_water_fields(data))
    return next_state


def extract_final_result(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """Unwrap runner/history payload variants into the task's public result."""

    data: Any = normalize_run_payload(payload)
    for _ in range(6):
        if not isinstance(data, Mapping):
            return {}
        if isinstance(data.get("user_data"), Mapping):
            return dict(data["user_data"])
        if isinstance(data.get("final_result"), Mapping):
            data = data["final_result"]
            continue
        run = data.get("run")
        if isinstance(run, Mapping):
            detail = run.get("detail")
            if isinstance(detail, Mapping):
                data = detail
                continue
        detail = data.get("detail")
        if isinstance(detail, Mapping):
            data = detail
            continue
        return dict(data)
    return dict(data) if isinstance(data, Mapping) else {}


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


def validate_recovery_refresh(
    result: Mapping[str, Any], expected_sections: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Require fatigue and recovery resources from this refresh, never cached data."""
    player = result.get("player_data")
    if not isinstance(player, Mapping):
        raise ValueError("恢复资源刷新未返回用户数据。")
    metadata = player.get("metadata")
    if not isinstance(metadata, Mapping) or metadata.get("persisted") is not True:
        raise ValueError("恢复资源刷新未确认数据已保存。")
    status = player.get("status")
    fatigue = status.get("fatigue") if isinstance(status, Mapping) else None
    if not isinstance(fatigue, Mapping):
        raise ValueError("恢复资源刷新缺少当前疲劳结果。")
    current = fatigue.get("current")
    maximum = fatigue.get("max")
    if type(current) is not int or type(maximum) is not int or current < 0 or maximum <= 0:
        raise ValueError("当前疲劳或疲劳上限无效。")
    recovery = player.get("recovery")
    selected = metadata.get("executed_profile_sections")
    if not isinstance(selected, list):
        selected = list(recovery) if isinstance(recovery, Mapping) else []
    if expected_sections is not None and not set(expected_sections).issubset(selected):
        raise ValueError("恢复资源刷新未执行本次勾选的全部项目。")
    selected = list(expected_sections) if expected_sections is not None else selected
    if any(section in selected for section in ("sparkling_water", "bento_count")) and not isinstance(recovery, Mapping):
        raise ValueError("恢复资源刷新缺少恢复资源结果。")
    if "sparkling_water" in selected:
        water = recovery.get("sparkling_water")
        if not isinstance(water, Mapping):
            raise ValueError("恢复资源刷新缺少气泡水结果。")
        remaining, limit = water.get("remaining_free_uses"), water.get("daily_free_limit")
        if (type(remaining) is not int or type(limit) is not int
                or not 1 <= limit <= 6 or not 0 <= remaining <= limit
                or water.get("requires_refresh") is True):
            raise ValueError("气泡水剩余次数或每日上限无效。")
    if "bento_count" in selected:
        bento = recovery.get("bento_count")
        if (not isinstance(bento, Mapping) or type(bento.get("count")) is not int
                or not 0 <= bento["count"] <= 12 or bento.get("requires_refresh") is True):
            raise ValueError("便当总数无效，应为 0–12 份。")
    return copy.deepcopy({key: value for key, value in player.items() if key != "prison_products"})


def recovery_snapshot_task_input(player: Mapping[str, Any]) -> dict[str, Any]:
    """Project snapshot fields without weakening the runner's value validation."""
    fatigue = player["status"]["fatigue"]
    recovery = player.get("recovery") or {}
    metadata = player["metadata"]
    projected = {
        "status": {"fatigue": {"current": fatigue["current"], "max": fatigue["max"]}},
        "recovery": {},
        "metadata": {"persisted": metadata["persisted"]},
    }
    profile_times = metadata.get("profile_section_updated_at") or {}
    window = metadata.get("fatigue_window")
    observed_at = profile_times.get("fatigue") if isinstance(profile_times, Mapping) else None
    if isinstance(window, str) and window and isinstance(observed_at, str) and observed_at:
        projected["metadata"].update(fatigue_window=window, fatigue_observed_at=observed_at)
    if "sparkling_water" in recovery:
        water = recovery["sparkling_water"]
        projected["recovery"]["sparkling_water"] = {
            "remaining_free_uses": water["remaining_free_uses"],
            "daily_free_limit": water["daily_free_limit"],
            "requires_refresh": water.get("requires_refresh", False),
        }
    if "bento_count" in recovery:
        projected["recovery"]["bento_count"] = {"count": recovery["bento_count"]["count"]}
    return projected


def extract_trade_route(payload: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    result = extract_final_result(payload)
    return [dict(item) for item in (result.get("route") or []) if isinstance(item, Mapping)]


SEGMENT_PLAN_KEYS = ("committed_segment", "provisional_route", "visit_offset")


def freight_leg_scope(index: int, summary: Mapping[str, Any]) -> str:
    """Describe an occurrence within the latest rolling route revision."""
    offset = _int_or(summary.get("visit_offset"), 0)
    if index < offset:
        return "已完成"
    segment = summary.get("committed_segment")
    if not isinstance(segment, Mapping):
        return ""
    if index < offset + _int_or(segment.get("leg_count"), 0):
        return "首段试算" if summary.get("preview") or summary.get("request_kind") == "preview" else "本段"
    return "后续预览"


def freight_formation_text(summary: Mapping[str, Any]) -> str:
    segment = summary.get("committed_segment")
    mounted = segment.get("mounted") if isinstance(segment, Mapping) else None
    if not isinstance(mounted, Mapping):
        return ""
    cars = "、".join(f"{name} × {count}" for name, count in mounted.items() if count)
    return f"本段编组 · {cars}" if cars else ""


def cape_island_collection_text(summary: Mapping[str, Any]) -> str:
    parts = []
    garbage = summary.get("cape_island_garbage_collected_count")
    if type(garbage) is int and garbage > 0:
        parts.append(f"蜃息岛收取垃圾 {garbage:,} 块")
    amount = summary.get("cape_island_collected_amount")
    if type(amount) is int and amount > 0:
        parts.append(f"蜃息岛实际领取 {amount:,} 铁盟币")
    return " · ".join(parts)


def trade_result_summary(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    result = extract_final_result(payload)
    route = extract_trade_route(result)
    execution = result.get("execution") if isinstance(result.get("execution"), Mapping) else {}
    initial_city = result.get("initial_city") if isinstance(result.get("initial_city"), Mapping) else {}
    final_city = ""
    if route:
        final_city = str(route[-1].get("to_city") or "")
    warnings = list(result.get("warnings") or [])
    if str(result.get("market_source") or "") == "fallback_cache":
        message = market_fallback_notice(result)
        if message not in warnings:
            warnings.insert(0, message)
    return {
        "status": str(result.get("status") or extract_status(payload) or ""),
        "reason": result.get("reason") or execution.get("reason"),
        "city_path": list(result.get("city_path") or []),
        "route": route,
        "snapshot_id": str(result.get("snapshot_id") or ""),
        "expected_profit": result.get("expected_profit"),
        "fatigue_budget": result.get("fatigue_budget"),
        "expected_fatigue_used": result.get("expected_fatigue_used"),
        "remaining_expected_fatigue": result.get("remaining_expected_fatigue"),
        "books_used": result.get("books_used"),
        "books_budget": result.get("books_budget"),
        "auto_book": bool(result.get("auto_book", False)),
        "book_budget_ignored": bool(result.get("book_budget_ignored", False)),
        "book_profit_threshold": result.get("book_profit_threshold"),
        "book_waste_limit": result.get("book_waste_limit"),
        "book_incremental_profit": result.get("book_incremental_profit"),
        "book_incremental_profit_exact": result.get("book_incremental_profit_exact"),
        "average_book_profit": result.get("average_book_profit"),
        "average_book_profit_exact": result.get("average_book_profit_exact"),
        "remaining_books": result.get("remaining_books"),
        "full_bargain_count": result.get("full_bargain_count"),
        "full_raise_count": result.get("full_raise_count"),
        "fatigue_medicine_used": list(result.get("fatigue_medicine_used") or []),
        "fatigue_medicine_use_count": result.get("fatigue_medicine_use_count"),
        "rubbish_recycling_status": execution.get("rubbish_recycling_status"),
        "cape_island_collected_amount": execution.get("cape_island_collected_amount"),
        "cape_island_garbage_collected_count": execution.get("cape_island_garbage_collected_count"),
        "trade_goods_investment": result.get(
            "trade_goods_investment", execution.get("trade_goods_investment")
        ),
        "warnings": warnings,
        "initial_city": str(initial_city.get("city_name") or ""),
        "final_city": final_city,
        "page_state": str(result.get("page_state") or ""),
        "blocked_at": result.get("blocked_at"),
        "preview": bool(result.get("preview")),
        "market_refreshed": bool(result.get("market_refreshed")),
        "market_source": str(result.get("market_source") or ""),
        "market_stale_reason": str(result.get("market_stale_reason") or ""),
        "market_fallback_blocked": bool(result.get("market_fallback_blocked")),
        "market_fetched_at": str(result.get("market_fetched_at") or ""),
        **{key: copy.deepcopy(result.get(key)) for key in (
            *SEGMENT_PLAN_KEYS,
            "trade_mode", "request_kind", "input_snapshot", "planning_status", "success", "error", "passenger",
            "expected_passenger_revenue", "expected_combined_profit", "expected_combined_profit_exact",
            "book_budget", "book_limit_per_stop", "book_policy", "negotiation_policy", "expected_profit_exact",
            "expected_fatigue_used_exact", "remaining_expected_fatigue_exact", "city_visits",
            "reposition", "reposition_route", "reposition_expected_fatigue", "reposition_expected_fatigue_exact",
            "route_expected_fatigue", "route_expected_fatigue_exact", "actual_profit", "actual_profit_exact",
            "actual_fatigue", "actual_fatigue_used", "target_profit", "target_reached", "target_gap",
            "maximum_reachable_profit", "arrival_requirements", "rubbish_recycling_plan",
            "completed_circuits", "partial_circuit_legs",
            "partial_circuit_city_path_ids", "termination_route_position", "termination_city_id", "stop_reason",
            "execution", "final_sale", "blocked_leg", "sparkling_water_plan", "sparkling_water", "bento_consumption",
        )},
        **{key: copy.deepcopy(result[key]) for key in (
            "city_path_ids", "city_path", "selected_end_city_id", "selected_end_city_name", "visit_offset",
            "negotiation_budget", "full_negotiation_used",
            "expected_profit_estimate_status", "expected_profit_estimate_assumption", "unpriced_freight_sale_count",
            "expected_passenger_revenue_exact", "target_gap_exact",
            "total_expected_fatigue", "total_expected_fatigue_exact",
            "consumed_fatigue_budget", "consumed_fatigue_budget_exact",
            "remaining_fatigue_budget", "remaining_fatigue_budget_exact",
        ) if key in result},
    }


def _record_rubbish_recycling_progress(
    summary: dict[str, Any], stage: str, state: str, data: Mapping[str, Any],
) -> None:
    if stage != "rubbish_recycling" or isinstance(data.get("operation"), Mapping):
        return
    outcome = data.get("rubbish_recycling")
    if isinstance(outcome, Mapping) and outcome.get("status") in ("sold", "empty"):
        summary["rubbish_recycling_status"] = outcome["status"]
    elif state in {"blocked", "failed", "error", "timeout", "cancelled"}:
        summary["rubbish_recycling_status"] = "not_triggered"


def freight_rubbish_recycling_result(
    result: Mapping[str, Any], progress: Mapping[str, Any],
) -> dict[str, Any]:
    plan = result.get("rubbish_recycling_plan") or progress.get("rubbish_recycling_plan")
    if not isinstance(plan, Mapping):
        return {}
    status = result.get("rubbish_recycling_status")
    if status not in ("sold", "empty"):
        status = progress.get("rubbish_recycling_status") or "not_triggered"
    return {"rubbish_recycling_plan": plan, "rubbish_recycling_status": status}


def freight_rubbish_recycling_text(summary: Mapping[str, Any]) -> str:
    plan = summary.get("rubbish_recycling_plan")
    if not isinstance(plan, Mapping) or not plan.get("city_name"):
        return ""
    city = plan["city_name"]
    status = summary.get("rubbish_recycling_status")
    if not status:
        return f"计划回收站 · {city}"
    label = {"sold": "已回收", "empty": "站内无垃圾"}.get(status, "未完成")
    return f"垃圾回收 · {label}（{city}）"


def market_price_status_text(source: object) -> str:
    return {
        "refresh": "商品价格已更新",
        "fresh_cache": "已复用刷新间隔内的商品价格",
        "fallback_cache": "行情刷新失败，已使用历史快照",
        "mirror": "已使用蜜瓜转接行情",
        "mirror_fallback": "已使用蜜瓜转接行情",
    }.get(str(source or ""), "商品价格已就绪")


def freight_planned_water_fields(data: Mapping[str, Any]) -> dict[str, Any]:
    plan = data.get("sparkling_water_plan")
    if not isinstance(plan, Mapping) or not isinstance(plan.get("route_plan"), Mapping):
        return {}
    return {key: copy.deepcopy(data[key]) for key in ("sparkling_water_plan", "sparkling_water")
            if isinstance(data.get(key), Mapping)}


def freight_planned_water_text(summary: Mapping[str, Any]) -> str:
    water_plan = summary.get("sparkling_water_plan")
    plan = water_plan.get("route_plan") if isinstance(water_plan, Mapping) else None
    if not isinstance(plan, Mapping) or not plan or plan.get("enabled") is False:
        return ""
    city, cups = plan.get("city_name"), plan.get("drink_count")
    if plan.get("planned") and city and type(cups) is int and cups > 0:
        index = plan.get("city_index")
        station = f"第 {index + 1} 站（{city}）" if type(index) is int and index >= 0 else city
        text = f"预计在{station}喝 {cups} 杯"
    else:
        text = {
            "no_route": "没有可执行的货运路线",
            "no_remaining_free_uses": "免费次数已用尽",
            "no_eligible_rest_stop": "路线内没有可喝水的休息区",
            "insufficient_fatigue": "休息站的预计疲劳均不足 51",
            "fatigue_unavailable": "缺少疲劳读数，暂无法选站",
            "free_uses_unavailable": "缺少剩余免费次数，暂无法选站",
            "route_fatigue_unavailable": "缺少路段疲劳数据，暂无法选站",
        }.get(plan.get("reason"), "本趟未安排喝水")
    actual = summary.get("sparkling_water")
    count = actual.get("completed_count") if isinstance(actual, Mapping) else None
    if type(count) is int and count >= 0:
        text += f"，实际已喝 {count} 杯"
        cities = dict.fromkeys(visit["city_name"] for visit in (actual.get("visits") or [])
                               if isinstance(visit, Mapping) and isinstance(visit.get("city_name"), str)
                               and type(visit.get("completed_count")) is int and visit["completed_count"] > 0)
        if cities and list(cities) != [city]:
            text += f"（{'、'.join(cities)}）"
    return text


def market_fallback_notice(values: Mapping[str, Any]) -> str:
    source = values.get("market_source")
    if source in {"mirror", "mirror_fallback"}:
        headline = "科伦巴行情更新失败，已使用蜜瓜转接。" if source == "mirror_fallback" else "已使用蜜瓜转接行情。"
        return f"{headline}\nVPS 抓取时间：{values.get('market_fetched_at') or '未知'}"
    if source != "fallback_cache":
        return ""
    headline = ("行情刷新失败，已停止货运；未使用历史行情继续操作。"
                if values.get("market_fallback_blocked")
                else "行情刷新失败，本次使用历史行情；价格可能已过期，实际收益可能偏离计划。")
    timestamp = str(values.get("market_fetched_at") or "未知")
    reason = str(values.get("market_stale_reason") or "未提供").replace("\n", " ")
    return f"{headline}\n快照时间：{timestamp}；失败原因：{reason[:180]}"


def _reduce_market_metadata(state: Any, data: Mapping[str, Any], stage: str, event_state: str) -> None:
    values = data.get("summary") if isinstance(data.get("summary"), Mapping) else data
    source = data.get("source") if stage == "market" else values.get("market_source")
    if not source:
        return
    state.market_source = str(source)
    state.market_fetched_at = str((data.get("fetched_at") if stage == "market" else values.get("market_fetched_at")) or "")
    state.market_stale_reason = str((data.get("stale_reason") if stage == "market" else values.get("market_stale_reason")) or "")
    state.market_fallback_blocked = (event_state in {"blocked", "failed", "error"} if stage == "market"
                                     else bool(values.get("market_fallback_blocked")))


def validate_allow_stale_market(value: Any) -> bool:
    if type(value) is not bool:
        raise ValueError("允许历史行情必须为布尔值。")
    return value


def freight_currency_error(values: Mapping[str, Any]) -> str:
    """Only inspect fields applicable to the selected mode; keep inactive drafts."""
    cities = ([*(values.get("fixed_route_city_ids") or [])] if values.get("trade_mode") == "fixed"
              else [*(values.get("available_city_ids") or []), *(values.get("required_end_city_ids") or [])])
    if str(values.get("start_city_id") or "") == "21" or any(str(city) == "21" for city in cities):
        return UNSUPPORTED_TRADE_CURRENCY_MESSAGE
    return ""


def validate_city_tax_rates_bps(value: Any) -> dict[str, int]:
    """Actual city tax rates, not extra prestige discounts; never coerce values."""
    if not isinstance(value, dict) or any(not isinstance(key, str) or not key.strip() for key in value):
        raise ValueError("城市实际税率必须为城市 ID 到整数 bps 的字典。")
    if any(type(rate) is not int or not 0 <= rate <= 10000 for rate in value.values()):
        raise ValueError("城市实际税率必须为 0～10000 的整数 bps（7.5% = 750），不能使用布尔或小数。")
    return dict(value)


def validate_trailer_options(values: Mapping[str, Any]) -> dict[str, Any]:
    """Validate execution-only trailer choices without imposing a game quota."""
    enabled = values.get("auto_trailer", False)
    count = values.get("trailer_daily_first_n", 1)
    payment = values.get("trailer_payment", "gold")
    if type(enabled) is not bool:
        raise ValueError("自动拖车必须为布尔值。")
    if type(count) is not int or count <= 0:
        raise ValueError("拖车当天前 X 次必须为正整数。")
    if not isinstance(payment, str) or payment not in ("gold", "mileage"):
        raise ValueError("拖车支付方式必须为铁盟币或里程点。")
    return {"auto_trailer": enabled, "trailer_daily_first_n": count, "trailer_payment": payment}


def normalize_trade_task_inputs(inputs: Mapping[str, Any] | None) -> dict[str, Any]:
    """Project UI state onto the two-mode freight task contract."""
    normalized = copy.deepcopy(dict(inputs or {}))
    normalized.pop("prison_product_goods", None)
    normalized.pop("prison_products", None)
    # A legacy input must still go through the fresh-run preflight.
    normalized.pop("freight_resume_run_id", None)
    if "carriage_pool" in normalized:
        normalized["carriage_pool"] = normalize_carriage_pool(normalized["carriage_pool"])
    if "auto_passenger" in normalized or "passenger_options" in normalized:
        enabled = normalized.get("auto_passenger", False)
        if type(enabled) is not bool:
            raise ValueError("附加客运开关必须为布尔值。")
        if enabled and normalized.get("trade_mode", "free") != "free":
            raise ValueError("固定线路暂不支持附加客运。")
        normalized["auto_passenger"] = enabled
        normalized["passenger_options"] = normalize_passenger_settings(normalized.get("passenger_options"))
    if "allow_stale_market" in normalized:
        normalized["allow_stale_market"] = validate_allow_stale_market(normalized["allow_stale_market"])
    if "market_source_mode" in normalized:
        normalized["market_source_mode"] = validate_market_source(normalized["market_source_mode"])
    if "market_refresh_interval_minutes" in normalized:
        normalized["market_refresh_interval_minutes"] = validate_market_refresh_interval_minutes(
            normalized["market_refresh_interval_minutes"]
        )
    if "market_proxy_mode" in normalized or "market_proxy_port" in normalized:
        normalized.update(normalize_market_proxy(
            normalized.get("market_proxy_mode", "automatic"),
            normalized.get("market_proxy_port"),
        ))
    currency_error = freight_currency_error(normalized)
    if currency_error:
        raise ValueError(currency_error)
    if "city_tax_rates_bps" in normalized:
        normalized["city_tax_rates_bps"] = validate_city_tax_rates_bps(normalized["city_tax_rates_bps"])
    if any(key in normalized for key in ("auto_trailer", "trailer_daily_first_n", "trailer_payment")):
        normalized.update(validate_trailer_options(normalized))
    if "auto_pickup_interval_sec" in normalized:
        normalized["auto_pickup_interval_sec"] = validate_pickup_click_interval(normalized["auto_pickup_interval_sec"])
    # Execution-only extras share one snapshot across all freight modes.
    from .black_moon_catalog import EXECUTION_KEYS, normalize_black_moon_settings
    if any(key in normalized for key in EXECUTION_KEYS):
        normalized.update(normalize_black_moon_settings(normalized, require_catalog=True))
    normalized.pop("black_moon_local_purchase_items", None)
    if "auto_trade_goods_investment" in normalized:
        normalized["auto_trade_goods_investment"] = bool(normalized["auto_trade_goods_investment"])
    investment_mode = validate_trade_goods_investment_level(normalized.get("trade_goods_investment_mode", 10))
    if "trade_goods_investment_mode" in normalized:
        normalized["trade_goods_investment_mode"] = investment_mode
    for key in ("auto_book", "book_budget_ignored", "negotiation_budget",
                "negotiation_budget_ignored", "fixed_route_repeat_count", "trade_level",
                "active_events", "books_enabled", "books_unlimited", "finite_book_budget"):
        normalized.pop(key, None)
    return effective_freight_inputs(normalized)


def average_book_profit_text(summary: Mapping[str, Any]) -> str | None:
    """Old history and invalid or unused averages have no display value."""
    try:
        if int(summary.get("books_used") or 0) <= 0:
            return None
        value = summary.get("average_book_profit")
        if isinstance(value, bool):
            return None
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return f"{number:,.2f}".rstrip("0").rstrip(".")


def expected_profit_per_fatigue(summary: Mapping[str, Any] | None) -> float | None:
    data = dict(summary or {})
    try:
        profit = float(data["expected_combined_profit"] if data.get("expected_combined_profit") is not None
                       else data.get("expected_profit"))
        fatigue = float(data.get("expected_fatigue_used"))
    except (TypeError, ValueError):
        return None
    if fatigue <= 0:
        return None
    return profit / fatigue


def freight_book_stop_note(leg: Mapping[str, Any], book_limit_per_stop: int | None) -> str:
    if leg.get("is_full_load") is not False or not leg.get("buy_products"):
        return ""
    reason = str(leg.get("book_stop_reason") or "")
    if reason == "per_stop_book_limit":
        if book_limit_per_stop is not None and leg.get("books_used") == book_limit_per_stop:
            return "已达单站用书上限，本段未满仓。"
        return ""
    return {
        "total_book_budget": "整趟用书额度不足，本段未满仓。",
        "book_waste_limit": "再用一本会超过浪费上限，本段未满仓。",
        "global_book_allocation": "用书按整趟总额度分配，本段未满仓。",
    }.get(reason, "")


def freight_settlement_lines(leg: Mapping[str, Any]) -> list[str]:
    """Display solver settlement verbatim; never derive net profit from screen profit."""
    settlement = leg.get("settlement")
    if not isinstance(settlement, Mapping) or not settlement:
        return []

    def amount(key: str) -> str:
        value = settlement.get(key)
        return f"{value:,}" if type(value) is int else "未提供"

    return [
        "预计结算（未实测）",
        f"买入支出 {amount('buy_total')}（含买入税 {amount('buy_tax')}）",
        f"卖出到账 {amount('sell_total')}（扣卖出利润税 {amount('sell_tax')}）",
        f"计税利润 {amount('taxable_profit')}（未扣买入税，不等于净收益）",
        f"预计净收益 {amount('net_profit')}",
    ]


def route_product_lines(leg: Mapping[str, Any]) -> list[str]:
    buys = leg.get("buys")
    lines: list[str] = []
    if isinstance(buys, list):
        for item in buys:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("product_name") or item.get("name") or item.get("product_id") or "").strip()
            quantity = item.get("quantity")
            if name:
                lines.append(f"{name} x{quantity}" if quantity not in (None, "") else name)
    if lines:
        return lines
    return [str(item) for item in (leg.get("buy_products") or []) if str(item).strip()]


def _optional_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _int_or(value: Any, default: int) -> int:
    parsed = _optional_int(value)
    return default if parsed is None else parsed


def parse_inputs_json(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    if not raw:
        return {}
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("任务参数必须是 JSON object。")
    return payload


def pretty_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False)


def normalize_run_payload(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    data = dict(payload or {})
    if "final_result_json" in data and "final_result" not in data:
        try:
            data["final_result"] = json.loads(str(data.get("final_result_json") or "null"))
        except Exception:
            data["final_result"] = {"raw": data.get("final_result_json")}
    if "plan_name" in data and "game_name" not in data:
        data["game_name"] = data.get("plan_name")
    return data


def extract_run_id(payload: Mapping[str, Any] | None) -> str:
    data = dict(payload or {})
    for key in ("cid", "run_id", "id"):
        value = data.get(key)
        if value:
            return str(value)
    dispatch = data.get("dispatch")
    if isinstance(dispatch, Mapping):
        return extract_run_id(dispatch)
    summary = data.get("summary")
    if isinstance(summary, Mapping):
        return extract_run_id(summary)
    return ""


def extract_status(payload: Mapping[str, Any] | None) -> str:
    data = dict(payload or {})
    for key in ("status", "state"):
        value = data.get(key)
        if value:
            return str(value).lower()
    run = data.get("run")
    if isinstance(run, Mapping):
        summary = run.get("summary")
        if isinstance(summary, Mapping):
            return extract_status(summary)
    summary = data.get("summary")
    if isinstance(summary, Mapping):
        return extract_status(summary)
    return ""


def render_result_text(payload: Mapping[str, Any] | None) -> str:
    data = normalize_run_payload(payload)
    if not data:
        return ""
    run_id = extract_run_id(data)
    status = extract_status(data)
    lines: list[str] = []
    if run_id:
        lines.append(f"Run: {run_id}")
    if status:
        lines.append(f"Status: {STATUS_LABELS.get(status, status)}")

    run = data.get("run")
    if isinstance(run, Mapping):
        detail = run.get("detail")
        if isinstance(detail, Mapping):
            final_result = detail.get("final_result")
            if final_result is not None:
                lines.append("")
                lines.append(pretty_json(final_result))
                return "\n".join(lines)

    final_result = data.get("final_result")
    if final_result is not None:
        lines.append("")
        lines.append(pretty_json(final_result))
        return "\n".join(lines)

    lines.append("")
    lines.append(pretty_json(data))
    return "\n".join(lines)


def freight_passenger_summary_text(passenger: Any, summary: Mapping[str, Any] | None = None) -> str:
    """Show the original joint estimate separately from later passenger receipts."""
    if not isinstance(passenger, Mapping) or passenger.get("enabled") is False:
        return ""

    def number(value):
        if type(value) is int:
            return f"{value:,}"
        return f"{value:,.2f}".rstrip("0").rstrip(".") if type(value) is float else "未知"

    maximum = passenger.get("max_flyers")
    minimum_revenue = passenger.get("min_trip_revenue")
    consumed = passenger.get("consumed", passenger.get("flyers_used"))
    inventory = passenger.get("inventory", passenger.get("inventory_remaining"))
    remaining = passenger.get("remaining_target")
    lines = ["附加客运"]
    if summary is not None and summary.get("expected_combined_profit") is not None:
        lines.append(f"预计货运净收益 {number(summary.get('expected_profit'))}  ·  "
                     f"预计客运收入 {number(summary.get('expected_passenger_revenue'))}  ·  "
                     f"预计合计 {number(summary['expected_combined_profit'])}")
    startup = passenger.get("startup")
    if isinstance(startup, Mapping):
        occupied = startup.get("occupied_seats")
        capacity = startup.get("seat_capacity")
        if occupied is not None and capacity is not None:
            lines.append(f"开局客舱 {number(occupied)} / {number(capacity)} 座已占用")
        if inventory is None:
            inventory = startup.get("flyers_remaining")
    if "max_flyers" in passenger:
        limits = ("本趟传单上限按客运等级自动计算" if maximum is None
                  else f"本趟传单上限 {number(maximum)} 张")
        if minimum_revenue is not None:
            limits += f"，单次收益下限 {number(minimum_revenue)}"
        lines.append(limits)
        if remaining is None and type(consumed) is int and type(maximum) is int:
            remaining = max(0, maximum - consumed)
        if consumed is not None:
            lines.append(f"传单已用 {number(consumed)} 张，剩余额度 {number(remaining)} 张，库存 {number(inventory)} 张")
        elif inventory is not None:
            lines.append(f"传单库存 {number(inventory)} 张")
    else:
        target = passenger.get("target", passenger.get("flyer_target"))
        if consumed is not None:
            lines.append(f"传单实际消耗 {number(consumed)} / 目标 {number(target)}；剩余目标 {number(remaining)}；库存 {number(inventory)}")
        elif passenger.get("expected_flyers_used") is not None:
            lines.append(f"传单预计消耗 {number(passenger.get('expected_flyers_used'))} / 目标 {number(target)}；库存按目标量假设")
    expected = passenger.get("expected_revenue")
    if expected is not None and (summary is None or summary.get("expected_passenger_revenue") != expected):
        lines.append(f"客运预计收入 {number(expected)}")
    if (passenger.get("revenue_reading_enabled") is not False
            and any(key in passenger for key in ("ticket_revenue", "extra_revenue", "total_revenue"))):
        lines.append(f"已结算票款 {number(passenger.get('ticket_revenue'))}；额外收入 {number(passenger.get('extra_revenue'))}；合计 {number(passenger.get('total_revenue'))}")
    destination = passenger.get("loaded_destination")
    if isinstance(destination, Mapping):
        destination = destination.get("city_name") or destination.get("to_city") or destination.get("name") or destination.get("city_id")
    if destination:
        lines.append(f"整批乘客前往 {destination}，中途不补客、不分批下客")
    attention = freight_passenger_attention(passenger)
    if attention:
        lines.append(attention)
    reason = passenger.get("stop_reason")
    if reason:
        lines.append(PASSENGER_REASON_LABELS.get(str(reason), str(reason)))
    trips = passenger.get("trips") or passenger.get("planned_trips") or []
    if isinstance(trips, list):
        for trip in trips:
            if not isinstance(trip, Mapping):
                continue
            source, end = trip.get("from_city") or trip.get("from_city_id"), trip.get("to_city") or trip.get("to_city_id")
            if source or end:
                lines.append(f"{source or '?'} → {end or '?'}：预计消耗 {number(trip.get('expected_flyers_used'))} 张，预计收入 {number(trip.get('expected_revenue'))}")
    return "\n".join(lines)


def _update_attached_passenger_phases(state: WorkflowFreightProgressState, trips: list) -> None:
    """Revise only future passenger phases; freight history/revision is unchanged."""
    keys = {"passenger_recruit", "passenger_settlement"}
    for city in state.cities:
        for phase in city.phases:
            if phase.key in keys and phase.state == "waiting":
                phase.state, phase.detail = "skipped", "客运安排已更新"
    for trip in trips:
        if not isinstance(trip, Mapping):
            continue
        for key, index_key in (("passenger_recruit", "from_index"), ("passenger_settlement", "to_index")):
            index = trip.get(index_key)
            if type(index) is not int or not 0 <= index < len(state.cities):
                continue
            city = state.cities[index]
            phase = next((item for item in city.phases if item.key == key), None)
            if phase is None:
                phase = FreightBusinessPhase(key=key, label=FREIGHT_PHASE_LABELS[key])
                position = next((i for i, item in enumerate(city.phases) if item.key == "travel"), len(city.phases)) if key == "passenger_recruit" else (1 if city.phases and city.phases[0].key == "arrival" else 0)
                city.phases.insert(position, phase)
            if phase.state in {"waiting", "skipped"}:
                phase.state = "waiting"
                phase.detail = f"{trip.get('from_city') or trip.get('from_city_id') or '?'} → {trip.get('to_city') or trip.get('to_city_id') or '?'}"


def freight_passenger_attention(passenger: Any, *, cancelled: bool = False) -> str:
    if not isinstance(passenger, Mapping):
        return ""
    loaded = passenger.get("loaded_destination")
    if not loaded or not (cancelled or passenger.get("requires_manual_completion")):
        return ""
    if isinstance(loaded, Mapping):
        name = loaded.get("city_name") or loaded.get("to_city") or loaded.get("city_id") or "原定目的地"
        uncertain = loaded.get("state") == "submitted_unknown"
    else:
        name, uncertain = str(loaded), False
    state = "派发已提交，可能已载客" if uncertain else "当前仍有未结清乘客"
    return f"{state}；目的地 {name}，需要人工确认并完成当前客运，勿重复揽客。"


def extract_freight_passenger_cleanup_evidence(payload: Mapping[str, Any] | None, *, expected_cid: str = "") -> dict[str, Any]:
    """Cancellation receipts are UI evidence, never workflow continuation success."""
    cid = extract_run_id(payload)
    if expected_cid and cid and cid != expected_cid:
        return {}
    public = extract_final_result(payload)
    if isinstance(public.get("passenger"), Mapping):
        return copy.deepcopy(dict(public["passenger"]))
    data = payload
    for _ in range(6):
        if not isinstance(data, Mapping):
            break
        framework = data.get("framework_data")
        if isinstance(framework, Mapping) and isinstance(framework.get("freight_passenger"), Mapping):
            return copy.deepcopy(dict(framework["freight_passenger"]))
        if isinstance(data.get("final_result"), Mapping):
            data = data["final_result"]
        elif isinstance(data.get("run"), Mapping) and isinstance(data["run"].get("detail"), Mapping):
            data = data["run"]["detail"]
        elif isinstance(data.get("detail"), Mapping):
            data = data["detail"]
        else:
            break
    return {}
