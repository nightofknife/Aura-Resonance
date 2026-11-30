"""Present confirmed Eternal Scuffle progress from the runner and final result."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


STAGES = {
    "preflight": "检查起始页面", "coin": "投币", "choose_role": "选择角色",
    "choose_equipment": "选择装备", "captain": "确认默认队长", "stage": "开始关卡",
    "battle": "等待战斗", "loot": "选择战利品", "assign": "分配装备",
    "abandon": "放弃本局", "settlement": "领取奖励", "return_home": "返回活动首页",
    "completed": "全部完成", "failed": "执行失败", "cancelled": "已取消",
}
SLOTS = {"attack": "攻击", "defense": "防御", "support": "辅助"}


def scuffle_view(payload: Mapping[str, Any], *, state: str) -> dict[str, Any]:
    if state == "idle":
        rows = [("计划局数", f"{payload['run_count']} 局")] if payload.get("run_count") else []
        return {"headline": "等待从乱斗活动首页开始", "rows": rows}

    stage = str(payload.get("stage") or "")
    operation = STAGES.get(stage, stage)
    index = payload.get("run_index")
    round_label = f"第 {index} 局" if index else "本局"
    count = payload.get("run_count")
    completed = payload.get("completed_runs")
    progress = payload.get("round_progress")
    if not isinstance(progress, Mapping):
        progress = {}
    cleared = progress.get("cleared_stages")
    success = state in {"success", "completed"}
    interrupted = state in {"failed", "cancelled"}
    groups: list[dict[str, Any]] = []
    rows: list[tuple[str, str]] = []
    view: dict[str, Any] = {"rows": rows, "groups": groups}

    if success:
        view["headline"] = "全部结算，已返回活动首页"
    elif interrupted:
        view["headline"] = "无垠乱斗已取消" if state == "cancelled" else "无垠乱斗执行失败"
    else:
        view["headline"] = f"{round_label} · 无垠乱斗" if index else "准备无垠乱斗"

    if type(count) is int and type(completed) is int and 0 <= completed <= count and count > 0:
        view["meter"] = ["整批已结算", completed, count, "局"]

    wins, abandoned = payload.get("cleared_runs"), payload.get("abandoned_runs")
    if success:
        if wins is not None and abandoned is not None:
            view["focus"] = ["整批战绩", f"通关 {wins} 局", f"放弃后结算 {abandoned} 局"]
        if cleared is not None:
            rows.append((f"{round_label}已通过", f"{cleared} 关"))
    else:
        action = operation if stage not in {"failed", "cancelled", "completed"} else ""
        if cleared is not None:
            view["focus"] = [f"{round_label}闯关", f"已通过 {cleared} 关", action]
        elif action:
            view["focus"] = ["中断阶段" if interrupted else "当前阶段", action, round_label if index else ""]
        if interrupted:
            reason = payload.get("error") or payload.get("reason") or payload.get("message")
            if reason:
                view["note"] = str(reason)

    roster = []
    equipment = []
    for member in progress.get("team") or []:
        if not isinstance(member, Mapping):
            continue
        name = str(member.get("name") or "已选队员")
        roster.append(name)
        gear = [
            " · ".join(filter(None, (SLOTS.get(item.get("slot")), str(item.get("name") or ""))))
            for item in member.get("initial_equipment") or [] if isinstance(item, Mapping)
        ]
        equipment.append((name, "、".join(gear) or "未记录"))
    pending = progress.get("pending_role")
    if pending:
        roster.append(str(pending))
        equipment.append((str(pending), "待选择初装"))
    if roster:
        label = "末局队伍" if success else "当前队伍"
        rows.append((label, "、".join(roster)))
        groups.append({"title": "队员初始装备", "rows": equipment})
    elif not success and index and "team" in progress:
        rows.append(("当前队伍", "尚未选定队员"))

    assignment = progress.get("last_assignment")
    if isinstance(assignment, Mapping) and assignment.get("position"):
        groups.append({"title": "最近一次战利品分配", "rows": [
            ("装备", str(assignment.get("name") or "未记录")), ("位置", f"分配页第 {assignment['position']} 位"),
        ]})
    if success and isinstance(payload.get("rounds"), list):
        results = []
        for item in payload["rounds"][-3:]:
            if not isinstance(item, Mapping) or not item.get("run_index"):
                continue
            outcome = {"cleared": "通关", "abandoned": "放弃后结算"}.get(item.get("outcome"))
            if outcome:
                detail = [outcome]
                if item.get("cleared_stages") is not None:
                    detail.append(f"通过 {item['cleared_stages']} 关")
                if type(item.get("elapsed_ms")) is int and item["elapsed_ms"] >= 0:
                    minutes, seconds = divmod(item["elapsed_ms"] // 1000, 60)
                    detail.append(f"{minutes:02d}:{seconds:02d}")
                results.append((f"第 {item['run_index']} 局", " · ".join(detail)))
        if results:
            groups.append({"title": "最近三局" if len(payload["rounds"]) > 3 else "逐局结果", "rows": results})
    return view
