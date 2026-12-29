"""Execution requests and result presentation for desktop workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite
from typing import Any

from packages.aura_game.executable_locator import validate_executable_path
from packages.resonance_desktop import logic
from packages.resonance_desktop.affix_catalog import decimal_value, eligible_affixes, normalize_affix_inputs
from packages.resonance_desktop.battle_plan import normalize_battle_editor_inputs
from packages.resonance_desktop.config_repository import (
    PC_TRADE_CITY_OPTIONS, TRADE_PREVIEW_REQUEST_KEYS, normalize_prison_product_goods,
    normalize_target_executable_path,
)
from packages.resonance_desktop.run_failure import present_run_failure
from packages.resonance_desktop.workflow_results import (
    auto_prison_continuation_detail, auto_prison_failure_detail, auto_prison_report,
)
from packages.resonance_shared.freight_parameters import (
    jiaozi_planning_cities, validate_fixed_end_city, validate_freight_recovery_thresholds,
)
from packages.resonance_shared.freight_startup import startup_profile_sections
from packages.resonance_shared.scuffle_priorities import PRIORITY_LABELS, normalize_priority_ids
from packages.resonance_shared.witches_strategy import normalize_witches_strategy, validate_witches_run_count

from .settings import (
    GAME_EXECUTABLE, GAME_INTEGER_RANGES, WORKFLOW_LABELS, Settings, bstower_options, csv_ids, integer, object_value,
)


@dataclass
class RunRequest:
    task_ref: str
    label: str
    inputs: dict[str, Any] = field(default_factory=dict)
    timeout_sec: float = 0.0
    kind: str = "workflow_task"
    step: str = ""
    parent: str = ""
    task_id: str = ""
    mode: str = ""


@dataclass(frozen=True)
class ProgressStream:
    event: str
    schema: str
    signal: str
    initial_sequence: int = -1


RECORDING_PROGRESS = ProgressStream(
    logic.CALCULATION_RECORDING_PROGRESS_EVENT, logic.CALCULATION_RECORDING_PROGRESS_SCHEMA,
    "calculationRecordingProgress",
)
WITCHES_PROGRESS = ProgressStream(
    logic.WITCHES_PROGRESS_EVENT, logic.WITCHES_PROGRESS_SCHEMA, "witchesProgress", initial_sequence=0,
)
BSTOWER_PROGRESS = ProgressStream(
    logic.BSTOWER_PROGRESS_EVENT, logic.BSTOWER_PROGRESS_SCHEMA, "bstowerProgress", initial_sequence=0,
)
SCUFFLE_PROGRESS = ProgressStream(
    logic.ETERNAL_SCUFFLE_PROGRESS_EVENT, logic.ETERNAL_SCUFFLE_PROGRESS_SCHEMA, "eternalScuffleProgress",
)
AFFIX_PROGRESS = ProgressStream(
    logic.AFFIX_REFRESH_PROGRESS_EVENT, logic.AFFIX_REFRESH_PROGRESS_SCHEMA, "affixRefreshProgress",
)
AUTO_PRISON_PROGRESS = ProgressStream(
    "task.resonance_pc_auto_prison_management_progress", "resonance_pc.auto_prison_management_progress.v1",
    "autoPrisonProgress",
)


@dataclass(frozen=True)
class Tool:
    task_id: str
    mode: str
    task_ref: str
    label: str
    use_generic_timeout: bool = False
    result_key: str = ""
    progress: ProgressStream | None = None
    requires_completed: bool = False


TOOLS = (
    Tool("prison_management", "run", logic.PC_PRISON_MANAGEMENT_TASK_REF, "整顿中心经营"),
    Tool("island_decoration", "restock", "tasks:island_decoration_pc.yaml:restock_island_decoration_pc", "蜃息岛补货并铺设"),
    Tool("island_decoration", "recycle", "tasks:island_decoration_pc.yaml:recycle_island_decoration_pc", "蜃息岛一键回收"),
    Tool("player_data_refresh", "refresh", logic.PC_PLAYER_DATA_REFRESH_TASK_REF, "刷新用户数据", True, "player_data"),
    Tool("player_data_refresh", "cache", logic.PC_PLAYER_DATA_LATEST_TASK_REF, "读取用户数据缓存", True, "player_data"),
    Tool("recruit_history", "run", "tasks:recruit_history_pc.yaml:recruit_history", "抽卡数据统计",
         result_key="recruit_receipt"),
    Tool("trade_preview", "preview", logic.PC_TRADE_PREVIEW_TASK_REF, "计算跑商方案"),
    Tool("read_train_carriage_counts", "read", "tasks:read_train_carriage_counts_pc.yaml:read_train_carriage_counts_pc",
         "盘点列车车厢", True),
    Tool("team_recommendation", "run", logic.PC_TEAM_RECOMMENDATION_TASK_REF, "配队推荐", True, "team_recommendations"),
    Tool("consciousness_deep_dive", "loop", logic.PC_CONSCIOUSNESS_DEEP_DIVE_LOOP_TASK_REF, "识海深潜循环", result_key="deep_dive_loop"),
    Tool("consciousness_deep_dive", "planned_run", logic.PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF,
         "识海深潜关卡内自动运行", result_key="deep_dive_planned_run"),
    Tool("consciousness_deep_dive", "scan", logic.PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF,
         "识海深潜布局扫描", result_key="deep_dive_scan"),
    Tool("consciousness_deep_dive", "plan", logic.PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF,
         "识海深潜移动规划", result_key="deep_dive_plan"),
    Tool("calculation_recording", "run", logic.PC_CALCULATION_RECORDING_TASK_REF, "虚演刻录",
         result_key="calculation_recording", progress=RECORDING_PROGRESS, requires_completed=True),
    Tool("witches", "inspect", logic.PC_WITCHES_TASK_REF, "书林迷津 · 只读查看",
         result_key="witches", progress=WITCHES_PROGRESS, requires_completed=True),
    Tool("witches", "run", logic.PC_WITCHES_TASK_REF, "书林迷津 · 奇妙巡游",
         result_key="witches", progress=WITCHES_PROGRESS, requires_completed=True),
    Tool("bstower", "run", logic.PC_BSTOWER_TASK_REF, "冬之塔",
         result_key="bstower", progress=BSTOWER_PROGRESS, requires_completed=True),
    Tool("eternal_scuffle", "run", logic.PC_ETERNAL_SCUFFLE_TASK_REF, "无垠乱斗", True,
         result_key="eternal_scuffle", progress=SCUFFLE_PROGRESS, requires_completed=True),
    Tool("affix_refresh", "run", logic.PC_AFFIX_REFRESH_TASK_REF, "刷新词缀",
         result_key="affix_refresh", progress=AFFIX_PROGRESS),
    Tool("affix_refresh", "read", logic.PC_AFFIX_REFRESH_READ_TASK_REF, "读取词缀替换界面",
         result_key="affix_refresh", progress=AFFIX_PROGRESS),
    Tool("daily_rewards", "daily_mission", logic.PC_DAILY_MISSION_REWARDS_TASK_REF, "每日任务奖励"),
    Tool("daily_rewards", "battle_pass", logic.PC_BATTLE_PASS_REWARDS_TASK_REF, "通行证奖励"),
)
TOOLS_BY_REF = {}
TOOLS_BY_MODE = {(tool.task_id, tool.mode): tool for tool in TOOLS}
TOOL_PROGRESS_SIGNALS = tuple(dict.fromkeys(tool.progress.signal for tool in TOOLS if tool.progress))
DEFAULT_TOOLS = {}
for _tool in TOOLS:
    TOOLS_BY_REF.setdefault(_tool.task_ref, _tool)
    DEFAULT_TOOLS.setdefault(_tool.task_id, _tool)


def nonnegative_timeout(value: Any) -> float:
    if type(value) not in (int, float) or not 0 <= value or not isfinite(value):
        raise ValueError("任务超时必须是有限的非负数字。")
    return float(value)


def _with_saved(settings: Settings, key: str, patch: dict[str, Any], task_id: str = "") -> dict[str, Any]:
    return {**settings.get(key, task_id), **patch}


def freight_inputs(settings: Settings, supplied: dict[str, Any], *, preview: bool = False) -> dict[str, Any]:
    section = "trade_preview" if preview else "trade"
    # A collected task snapshot omits inactive fields on purpose. Only load the
    # saved form when the caller sends defaults or a partial set of overrides.
    full_snapshot = {"trade_mode", "fatigue_budget", "cargo_capacity", "book_budget"} <= supplied.keys()
    values = dict(supplied) if full_snapshot else _with_saved(settings, section, supplied)
    if "cape_island_action" in supplied and "cape_island_actions" not in supplied:
        values.pop("cape_island_actions", None)
    market = settings.get("market_proxy")
    values.update({key: supplied.get(key, default) for key, default in market.items()})
    mode = values["trade_mode"]
    if mode == "fixed":
        # The saved free-route preference may still be present in a partial form.
        if "profit_objective" not in supplied:
            values.pop("profit_objective", None)
        cities = values["fixed_route_city_ids"]
        if not isinstance(cities, list) or len(cities) < 2:
            raise ValueError("固定线路至少需要两个城市。")
        if any(a == b for a, b in zip(cities, cities[1:])):
            raise ValueError("固定线路不能连续选择相同城市。")
        validate_fixed_end_city(values.get("fixed_end_city_id"), cities)
        values["auto_passenger"] = False
    else:
        cities = values["available_city_ids"]
        jiaozi = values.get("profit_objective") == "jiaozi"
        if jiaozi:
            cities = jiaozi_planning_cities(cities)
            values["available_city_ids"] = cities
        if not isinstance(cities, list) or len(cities) < 2:
            raise ValueError("参与规划城市至少需要两个。")
        required = values.get("required_arrivals", {})
        if not isinstance(required, dict) or any(type(count) is not int or count < 1 for count in required.values()):
            raise ValueError("指定到达次数必须使用有效城市和正整数。")
        if not values.get("ignore_unmet_arrivals"):
            missing = [dict(PC_TRADE_CITY_OPTIONS).get(city, city) for city in required if city not in cities]
            if missing:
                raise ValueError(f"{'、'.join(missing)}有最低到达次数要求，但未参与规划。请修正次数或启用普通跑商回退。")
        ends = values.get("required_end_city_ids")
        if ends is not None and (not isinstance(ends, list) or not ends or any(city not in cities for city in ends)):
            raise ValueError("请从参与规划城市中指定至少一个终点，或选择自动终点。")
        if "target_profit" in supplied and "target_profit_enabled" not in supplied:
            values["target_profit_enabled"] = supplied["target_profit"] is not None
        target = values.get("target_profit")
        if not jiaozi and values.get("target_profit_enabled") and (type(target) is not int or target <= 0):
            raise ValueError("请填写正的预计收益目标。")
    if "book_budget" not in supplied and "books_enabled" in supplied:
        values["book_budget"] = (None if values["books_unlimited"] else values["finite_book_budget"]) if values["books_enabled"] else 0
    if preview:
        start = values.get("start_city_id")
        if not start:
            raise ValueError("请选择起始城市。")
        if mode != "fixed" and start not in cities:
            raise ValueError("起始城市必须属于参与规划城市。")
        values = {key: values[key] for key in TRADE_PREVIEW_REQUEST_KEYS if key in values}
    else:
        values.pop("start_city_id", None)
        values.pop("recovery_snapshot", None)
        if values.get("auto_bento") and not values.get("bento_priority"):
            raise ValueError("自动吃便当开启时，便当类型至少选择一种。")
        validate_freight_recovery_thresholds(values)
    return logic.normalize_trade_task_inputs(values)


def _lifecycle_inputs(
    base: dict[str, Any], patch: dict[str, Any], *, target_executable_path: str = "",
) -> dict[str, Any]:
    result = {key: patch.get(key, value) for key, value in base.items()}
    for key, value in result.items():
        if key in GAME_INTEGER_RANGES:
            integer(value, *GAME_INTEGER_RANGES[key], key)
        elif isinstance(base[key], bool) and type(value) is not bool:
            raise ValueError(f"{key}必须为布尔值。")
    if target_executable_path:
        result["executable_path"] = normalize_target_executable_path(target_executable_path)
    elif result.get("launch_if_not_running"):
        path = str(result.get("executable_path") or "").strip()
        if not path:
            raise ValueError("游戏路径为空，请到设置中填写或点击检测。")
        if (resolved := validate_executable_path(path, executable_name=GAME_EXECUTABLE)) is None:
            raise ValueError("游戏路径无效，请选择雷索纳斯.exe。")
        result["executable_path"] = str(resolved)
    return result


def require_auto_prison(settings: Settings, inputs: dict[str, Any]) -> None:
    if inputs:
        raise ValueError("自动经营不接受任务参数。请在独立工具中运行日常目标或自定义环节。")
    settings.require_auto_prison()


def prepare_workflow(
    settings: Settings, rows: Any, options: dict[str, Any], *, target_executable_path: str = "",
) -> tuple[list[RunRequest], bool]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("请至少启用一个任务。")
    workflow = settings.get("workflow")
    close_on_failure = options.get("close_on_failure", workflow["close_on_failure"])
    if type(close_on_failure) is not bool:
        raise ValueError("失败后关闭游戏必须为布尔值。")
    timeout = nonnegative_timeout(options.get("timeout_sec", settings.preferences().timeout_sec))
    requests: list[RunRequest] = []
    seen: set[str] = set()
    for raw in rows:
        item = object_value(raw, "流程步骤")
        step = item.get("id")
        if not isinstance(step, str) or step not in WORKFLOW_LABELS or step in seen:
            raise ValueError(f"未知或重复的流程步骤：{step}")
        seen.add(step)
        label = WORKFLOW_LABELS[step]
        try:
            inputs = object_value(item.get("inputs", {}), label)
            if step in {"startup", "close"}:
                task_name = "enter_main" if step == "startup" else "close_game"
                lifecycle = _lifecycle_inputs(
                    workflow[step], inputs, target_executable_path=target_executable_path if step == "startup" else "",
                )
                requests.append(RunRequest(f"tasks:game_startup_pc.yaml:{task_name}", label, lifecycle,
                                           timeout, step=step))
            elif step == "trade":
                trade = freight_inputs(settings, inputs)
                profile_sections = startup_profile_sections(trade)
                if profile_sections:
                    requests.append(RunRequest(logic.PC_PLAYER_DATA_REFRESH_TASK_REF, "货运前数据刷新",
                                                {"stages": ["profile"], "profile_sections": profile_sections},
                                               timeout, step="refresh_recovery", parent="trade"))
                requests.append(RunRequest(logic.PC_TRADE_TASK_REF, label, trade, timeout, "trade_run", step))
            elif step == "battle":
                requests.append(RunRequest(logic.PC_BATTLE_TASK_REF, label,
                                           normalize_battle_editor_inputs(inputs or settings.get("battle")),
                                           kind="battle_run", step=step))
            elif step == "rewards":
                selected = csv_ids(workflow["reward_components"])
                rewards = {key: inputs.get(key, key in selected) for key in logic.REWARD_COMPONENT_LABELS}
                if any(type(value) is not bool for value in rewards.values()):
                    raise ValueError("奖励组件必须为布尔值。")
                if not any(rewards.values()):
                    raise ValueError("请至少勾选一个奖励领取环节。")
                requests.append(RunRequest(logic.PC_REWARD_COLLECTION_TASK_REF, label, rewards, step=step))
            elif step == "prison_management":
                if item.keys() - {"id", "inputs"}:
                    raise ValueError("自动经营不接受其他步骤选项。")
                require_auto_prison(settings, inputs)
                requests.append(RunRequest(logic.PC_AUTO_PRISON_MANAGEMENT_TASK_REF, label, step=step))
        except (ValueError, OSError) as exc:
            raise ValueError(f"{label}：{exc}") from exc
    return requests, close_on_failure


def _affix_config(inputs: dict[str, Any]) -> dict[str, Any]:
    inputs = normalize_affix_inputs(inputs)
    target = next((row for row in eligible_affixes() if row.get("id") == inputs["target_affix_id"]), None)
    if not target:
        raise ValueError("请从词缀目录中选择目标。")
    if inputs["comparison"] in {"gte", "eq"}:
        minimum = decimal_value(str(target["min_value"]))
        maximum = decimal_value(str(target["max_value"]))
        step = decimal_value(str(target["step"]))
        value = decimal_value(inputs["threshold"])
        if not minimum <= value <= maximum:
            raise ValueError("要求数值超出目录中的词缀范围。")
        if inputs["comparison"] == "eq" and step > 0 and (value - minimum) % step:
            raise ValueError("要求数值不在词缀的数值档位中。")
    return {"config": inputs}


def prepare_tool(settings: Settings, task_ref: str, mode: str, supplied: dict[str, Any]) -> RunRequest:
    mode = {"planned": "planned_run", "latest": "cache"}.get(mode, mode)
    # Both Witches modes share one task. Only an explicit run route may start a game.
    if task_ref == logic.PC_WITCHES_TASK_REF:
        task_ref = "witches"
    tool = TOOLS_BY_REF.get(task_ref)
    if tool is None:
        tool = TOOLS_BY_MODE.get((task_ref, mode)) if mode else DEFAULT_TOOLS.get(task_ref)
    if tool is None:
        raise ValueError(f"未知独立任务：{task_ref}")
    if tool.task_id == "consciousness_deep_dive" and not settings.input_bridge_enabled():
        raise ValueError("请先在「设置 → 游戏与启动」中开启「使用桥接输入器」，再启动识海深潜任务。")
    if tool.task_id == "recruit_history":
        if not settings.input_bridge_enabled():
            raise ValueError("同步抽卡数据需要在「设置 → 游戏与启动」中开启「使用桥接输入器」。")
        if supplied:
            raise ValueError("抽卡数据同步只读取当前登录账号，不接受其他参数。")
    if tool.task_id == "island_decoration":
        if not settings.input_bridge_enabled():
            raise ValueError("请先在「设置 → 游戏与启动」中开启「使用桥接输入器」。")
        if tool.mode == "recycle" and supplied.get("recycle_enabled") is not True:
            raise ValueError("请先开启一键回收。")
    kind = "workflow_task"
    timeout = nonnegative_timeout(settings.preferences().timeout_sec) if tool.use_generic_timeout else 0.0
    inputs = dict(supplied)
    if tool.task_id == "witches":
        if not settings.input_bridge_enabled():
            raise ValueError("书林迷津需要在「设置 → 游戏与启动」中开启「使用桥接输入器」。")
        if inputs.pop("mode", tool.mode) != tool.mode:
            raise ValueError("书林迷津操作与所选模式不一致，请重新选择。")
        if tool.mode == "inspect":
            if inputs:
                raise ValueError("只读查看不接受巡游局数或策略。")
            inputs = {"mode": "inspect"}
        else:
            # An explicit run may provide the editor's flat snapshot or the
            # workflow's nested form. Neither form can change the selected mode.
            saved = settings.get("tools", "witches")
            saved_count = saved.pop("run_count", 1)
            run_count = validate_witches_run_count(inputs.pop("run_count", saved_count))
            if inputs.keys() == {"strategy"}:
                inputs = object_value(inputs["strategy"], "书林迷津策略")
            strategy = normalize_witches_strategy(inputs, saved=saved)
            inputs = {"mode": "run", "run_count": run_count, "strategy": strategy}
    elif tool.task_id == "bstower":
        if mode and mode != tool.mode:
            raise ValueError("冬之塔只支持自动爬塔。")
        if not settings.input_bridge_enabled():
            raise ValueError("冬之塔需要在「设置 → 游戏与启动」中开启「使用桥接输入器」。")
        inputs = bstower_options(_with_saved(settings, "tools", inputs, tool.task_id))
    elif tool.task_id == "trade_preview":
        inputs = freight_inputs(settings, supplied, preview=True)
        kind = "trade_preview"
        timeout = nonnegative_timeout(settings.preferences().timeout_sec)
    elif tool.task_ref == logic.PC_PLAYER_DATA_REFRESH_TASK_REF:
        inputs = _with_saved(settings, "tools", inputs, "player_data")
        stages = inputs["stages"]
        if not isinstance(stages, list) or not stages:
            raise ValueError("用户数据更新至少需要选择一个读取阶段。")
        if "inventory" in stages and not inputs["inventory_categories"]:
            raise ValueError("仓库阶段至少需要选择道具、材料或装备中的一项。")
        if "profile" in stages and not inputs["profile_sections"]:
            raise ValueError("用户信息至少需要选择一个子项。")
        if "prison_products" in stages or "prison_product_goods" in inputs:
            inputs["prison_product_goods"] = normalize_prison_product_goods(inputs.get("prison_product_goods"))
    elif tool.task_id == "affix_refresh":
        inputs = ({"config": {}} if tool.mode == "read" else _affix_config(_with_saved(
            settings, "tools", object_value(inputs.get("config", inputs), "词缀参数"), "affix_refresh")))
    elif tool.task_id in {"calculation_recording", "eternal_scuffle"}:
        inputs = _with_saved(settings, "tools", inputs, tool.task_id)
        if tool.task_id == "eternal_scuffle":
            integer(inputs["coins_per_run"], 1, 5, "每局投入")
            integer(inputs["run_count"], 1, 9999, "运行次数")
            for key, label in PRIORITY_LABELS.items():
                if key in inputs:
                    inputs[key] = normalize_priority_ids(inputs[key], label)
        elif type(inputs.get("target_progress")) is not int or inputs["target_progress"] not in logic.CALCULATION_RECORDING_TARGETS:
            raise ValueError("虚演刻录目标进度必须为 20、40、60、80 或 100。")
    elif tool.task_id == "consciousness_deep_dive" and tool.mode in {"planned_run", "loop"}:
        inputs = _with_saved(settings, "tools", inputs, "deep_dive")
        if tool.mode == "planned_run":
            inputs.pop("count_failed_runs", None)
    return RunRequest(tool.task_ref, tool.label, inputs, timeout, kind, task_id=tool.task_id, mode=tool.mode)


def successful_result(payload: dict[str, Any], result: dict[str, Any]) -> bool:
    return (
        logic.extract_status(payload) == "success"
        and not payload.get("gui_timeout_cancelled")
        and not payload.get("gui_soft_stop_requested")
        and result.get("success") is not False
        and str(result.get("status") or "").lower() not in {"blocked", "error", "failed", "timeout", "cancelled"}
    )


def failure_fields(payload: dict[str, Any], label: str = "") -> dict[str, Any]:
    failure = present_run_failure(payload, task_label=label)
    if failure is None:
        return {}
    return {"failure_text": failure.text, "failure": {"task": failure.task, "step": failure.step,
                                                       "message": failure.message, "text": failure.text,
                                                       "next_step": failure.next_step}}


def present_auto_prison(data: dict[str, Any], public: dict[str, Any]) -> None:
    """Present partial work as such. Internal diagnostics never authorize handoff."""
    receipt = logic.prison_business_result(data, public)
    data["business"] = receipt
    status = logic.extract_status(data)
    if data.get("gui_timeout_cancelled"):
        message = "整顿中心经营已超时，已停止后续步骤。"
    elif status == "cancelled" or data.get("gui_soft_stop_requested"):
        message = "整顿中心经营已取消。"
        data["prison_state"] = "cancelled"
    elif data.get("execution_pending"):
        message = "整顿中心仍在收尾，尚未确认经营结果。"
    elif status != "success":
        message = auto_prison_failure_detail(receipt, data.get("failure_text") or "未取得经营回执。")
    else:
        try:
            state, detail = auto_prison_continuation_detail(public)
        except ValueError as exc:
            message = auto_prison_failure_detail(receipt, str(exc))
        else:
            # The generic presenter classifies success=false as failure, but a
            # safe partial receipt is an expected outcome of this workflow.
            data.pop("failure", None)
            data.pop("failure_text", None)
            data.update(prison_state=state, prison_summary=detail, result_text=auto_prison_report(receipt, detail))
            return
    if receipt.get("pending_action") is not None and "核对" not in message:
        message += "有未确认的操作，请先核对回执。"
    if data.get("prison_state") == "cancelled" and receipt.get("pending_action") is None:
        data.pop("failure", None)
        data.pop("failure_text", None)
        data.update(prison_summary=message, result_text=auto_prison_report(receipt, message))
        return
    data.update(failure_text=message, prison_summary=message, result_text=auto_prison_report(receipt, message))


def history_row(raw: dict[str, Any]) -> dict[str, Any]:
    row = logic.normalize_run_payload(raw)
    identity = " ".join(str(row.get(key) or "") for key in ("task_name", "task_ref", "task_id")).lower()
    kinds = (("preview_trade_plan_pc", "trade_preview"), ("passenger", "passenger"),
             ("battle", "battle"), ("auto_cycle_trade", "trade"), ("combined_commerce", "combined_commerce"))
    kind = next((kind for key, kind in kinds if key in identity), "task")
    failure = failure_fields(row)
    result = {**row, **failure, "history_kind": kind, "cid": logic.extract_run_id(row),
              "result_text": failure.get("failure_text") or logic.render_result_text(row)}
    if kind in {"trade", "trade_preview"}:
        result["trade_summary"] = logic.trade_result_summary(row)
    run = row.get("run")
    identities = (row, row.get("gui_item"), row.get("summary"), run.get("summary") if isinstance(run, dict) else None)
    if logic.extract_status(row) in logic.TERMINAL_STATUSES and any(
        "auto_prison_management_pc" in str(source.get(key) or "")
        for source in identities if isinstance(source, dict) for key in ("task_name", "task_ref", "task_id")
    ):
        present_auto_prison(result, logic.extract_final_result(row))
    return result
