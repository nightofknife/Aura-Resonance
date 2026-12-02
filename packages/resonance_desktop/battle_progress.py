"""Group observed engine events by the battle dispatcher's current challenge."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from packages.resonance_shared.battle_schedule import BATTLE_PROGRESS_SCHEMA


_TASKS = {
    "auto_battle_enter_terminal_pc": "进入作战终端",
    "auto_battle_enter_category_pc": "打开作战分类",
    "auto_battle_ct_tie_an_run_one_pc": "执行铁安局任务",
    "auto_battle_ct_regional_ops_run_one_pc": "执行区域作战中心任务",
    "auto_battle_gp_action_summary_run_group_pc": "选择行动汇总关卡",
    "auto_battle_gp_action_summary_run_difficulty_pc": "执行关卡挑战",
    "auto_battle_combat_pc": "战斗执行",
}
_NODES = {
    "open_terminal": "打开作战终端", "select_main_category": "选择主分类",
    "select_sub_category": "选择玩法", "select_city": "选择城市",
    "click_mission_type": "选择任务类型", "click_expel_stage": "选择驱逐关卡",
    "select_threat_level": "选择威胁等级", "click_difficulty_text": "选择难度",
    "click_confirm_difficulty": "确认难度", "click_group_text": "选择行动分组",
    "select_stage_and_enter": "选择并进入关卡", "try_sweep": "尝试扫荡",
    "click_go_combat": "前往作战", "click_go_combat_with_difficulty": "前往驱逐作战",
    "click_go_combat_without_difficulty": "前往悬赏作战", "click_start_battle": "开始挑战",
    "prepare_formation": "准备编队", "click_start_entry": "确认出战",
    "detect_stamina_after_start": "检查体力", "resolve_battle_result": "等待战斗并结算",
    "require_resolution": "检查窗口分辨率", "log_combat_job": "记录本次战斗配置",
    "require_category_pair": "检查玩法分类", "settle_category": "等待分类页面",
    "settle_sub_category": "等待玩法页面", "wait_after_select_city": "等待城市切换",
    "wait_after_task_type": "等待任务类型切换", "click_change_difficulty": "打开难度设置",
    "wait_difficulty_menu": "等待难度菜单", "resolve_difficulty_text": "读取难度名称",
    "wait_after_confirm_difficulty": "等待难度确认", "wait_after_difficulty": "等待难度切换",
    "detect_stamina_after_go_combat_with_difficulty": "检查驱逐作战体力",
    "detect_stamina_after_go_combat_without_difficulty": "检查悬赏作战体力",
    "detect_stamina_after_go_combat": "检查作战体力", "detect_stamina_after_start_battle": "检查挑战体力",
    "run_combat_after_go_combat_with_difficulty": "执行驱逐作战",
    "run_combat_after_go_combat_without_difficulty": "执行悬赏作战",
    "run_combat_after_go_combat": "执行地区作战", "run_combat_after_start_battle": "执行关卡战斗",
    "assert_start_battle_clicked": "确认开始挑战", "assert_group_text_clicked": "确认行动分组",
    "wait_after_group_click": "等待分组切换", "run_group_jobs": "执行分组内挑战",
    "click_back_to_action_summary": "返回行动纲要", "wait_after_back_to_action_summary": "等待返回行动纲要",
    "assert_stage_entry_succeeded": "检查关卡进入结果",
    **{f"click_difficulty_{index}": f"选择难度 {index}" for index in range(1, 7)},
}

_MODE_TASKS = {"auto_battle_ct_tie_an_run_one_pc", "auto_battle_ct_regional_ops_run_one_pc",
               "auto_battle_gp_action_summary_run_difficulty_pc"}
_COMBAT_ENTRY_NODES = {"click_start_battle", "click_go_combat", "click_go_combat_with_difficulty",
                       "click_go_combat_without_difficulty"}


class BattleExecutionProgress:
    """Keep observed trees for this run. Live events only copy the current attempt."""

    def __init__(self, cid: str):
        self.cid = cid
        self.root_finished = False
        self.plan: dict[str, Any] = {}
        self.revision = 0
        self.completed_attempts: list[dict] = []
        self.current_attempt: dict | None = None
        self.current_key: tuple | None = None
        self.tasks: dict[str, dict] = {}
        self._history_version: tuple | None = None
        self._history_snapshot: dict = {}

    def accept_plan(self, payload: dict) -> bool:
        sequence = payload.get("sequence")
        if (not self.cid or payload.get("cid") != self.cid or payload.get("schema") != BATTLE_PROGRESS_SCHEMA
                or type(sequence) is not int or sequence <= self.plan.get("sequence", -1)):
            return False
        self.plan = payload
        self.revision = 0
        current = payload.get("current")
        if not isinstance(current, dict):
            return True
        phase = current.get("phase")
        job, run = current.get("job_index"), current.get("run_index")
        if phase == "structural" or (phase == "ordinary" and type(job) is int and type(run) is int):
            key = (phase, job, run)
            if key != self.current_key:
                if self.current_attempt and self.current_attempt["steps"]:
                    self.completed_attempts.append(self.current_attempt)
                self.current_key = key
                self.tasks.clear()
                self.current_attempt = {**current, "steps": []}
            else:
                self.current_attempt.update(current)
        return True

    def observe(self, name: str, payload: dict) -> bool:
        if self._apply_event(name, payload):
            self.revision += 1
            return True
        return False

    def _apply_event(self, name: str, payload: dict) -> bool:
        """Admit only descendants reached through a known parent of the active run."""
        cid, parent = payload.get("cid"), payload.get("parent_cid")
        if cid == self.cid:
            if name == "task.finished":
                self.root_finished = True
            return False
        if self.current_attempt is None or not isinstance(cid, str) or not cid:
            return False
        task = self.tasks.get(cid)
        if task is None:
            if parent != self.cid and parent not in self.tasks:
                return False
            task_key = payload.get("task_key") or payload.get("task_name")
            label = _TASKS.get(task_key) or task_key or "子任务"
            # A node also carries its task identity if a task.started event dropped.
            task = {"id": cid, "label": label, "state": "running", "children": []}
            if task_key in _MODE_TASKS:
                task["branch_point"] = "mode"
            self.tasks[cid] = task
            owner = self.tasks[parent]["children"] if parent in self.tasks else self.current_attempt["steps"]
            caller = payload.get("caller_node")
            if parent in self.tasks and caller:
                index = payload.get("parent_loop_index")
                # A looping YAML node emits its own start once. Each child
                # reports the caller's iteration separately.
                expected = [f"{parent}/{caller}/{index or 0}", f"{parent}/{caller}/0"]
                by_id = {child["id"]: child for child in owner}
                node = next((by_id[key] for key in expected if key in by_id), None)
                if node is None:
                    node = {"id": expected[-1], "label": _NODES.get(caller, caller), "state": "running"}
                    owner.append(node)
                owner = node.setdefault("children", [])
                if index is not None:
                    task["detail"] = f"第 {index + 1} 次迭代" if type(index) is int else f"迭代 {index}"
            owner.append(task)
        if name == "task.started":
            if payload.get("task_key") == "auto_battle_combat_pc" and self.current_attempt["phase"] == "ordinary":
                self.current_attempt["branch"] = "combat"
            return True
        if name == "task.finished":
            state = str(payload.get("final_status") or "").lower()
            if state in {"success", "failed", "cancelled", "skipped", "timeout", "error"}:
                task["state"] = "failed" if state in {"timeout", "error"} else state
                if state == "success" and task.get("branch_point") == "mode":
                    final = payload.get("final_result")
                    receipt = final.get("user_data") if isinstance(final, dict) else None
                    if isinstance(receipt, dict) and receipt.get("branch"):
                        self.current_attempt["branch_receipt"] = {
                            key: receipt[key] for key in ("outcome", "battle_started", "branch") if key in receipt}
                return True
            return False
        node_id = payload.get("node_id")
        if not node_id:
            return False
        identity = f"{cid}/{node_id}/{payload.get('loop_index', 0)}"
        children = task["children"]
        node = next((child for child in children if child["id"] == identity), None)
        label = (payload.get("step_note") or (node or {}).get("label") or _NODES.get(node_id)
                 or payload.get("node_name") or node_id)
        state = {"node.started": "running", "node.failed": "failed", "node.skipped": "skipped"}.get(
            name, payload.get("status", "") if name == "node.finished" else "")
        if state == "error":
            state = "failed"
        if state not in {"running", "failed", "success", "skipped", "cancelled"}:
            return False
        # node.started precedes evaluation of YAML's when condition. Only an
        # executed alternative, not a condition check or a sweep probe, selects combat.
        if (self.current_attempt["phase"] == "ordinary" and name == "node.finished" and state == "success"
                and payload.get("task_key") in _MODE_TASKS and node_id in _COMBAT_ENTRY_NODES):
            self.current_attempt["branch"] = "combat"
        if node is None:
            node = {"id": identity, "label": str(label)}
            children.append(node)
        elif node["state"] == state and not payload.get("exception_message"):
            return False
        node["state"] = state
        if node_id == "resolve_battle_result" and payload.get("task_key") == "auto_battle_combat_pc":
            node["branch_point"] = "settlement"
        if name == "node.failed" and payload.get("exception_message"):
            node["detail"] = str(payload["exception_message"])
        elif name == "node.skipped" and payload.get("reason") == "when_condition_is_false":
            node["detail"] = "未满足该步骤的执行条件"
        return True

    def snapshot(self, *, history: bool = False) -> dict:
        if not self.plan:
            return {}
        version = (self.plan["sequence"], self.revision)
        if history and self._history_version == version:
            return self._history_snapshot
        current = [deepcopy(self.current_attempt)] if self.current_attempt and self.current_attempt["steps"] else []
        rows = [*self.completed_attempts, *current] if history else current
        value = {**self.plan, "revision": self.revision, "executions": rows}
        if history:
            self._history_version = version
            self._history_snapshot = value
        return value
