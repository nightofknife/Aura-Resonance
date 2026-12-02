"""Replay battle events through the real runner bridge and desktop host, without game input."""
from copy import deepcopy

from packages.resonance_desktop_host.host import DesktopHost
from packages.resonance_desktop_host.tasks import RunRequest
from packages.resonance_desktop.battle_progress import BattleExecutionProgress
from packages.resonance_desktop.logic import PC_BATTLE_TASK_REF
from packages.resonance_shared.battle_schedule import BATTLE_PROGRESS_EVENT, BATTLE_PROGRESS_SCHEMA


def test_nested_battle_steps_survive_failure_and_reject_unrelated_runs(tmp_path):
    # The bridge emits ordinary Qt signals synchronously in the host's thread.
    messages = []
    host = DesktopHost(tmp_path, lambda message: messages.append(deepcopy(message)))
    request = RunRequest(PC_BATTLE_TASK_REF, "自动战斗", kind="battle_run", step="battle")
    host._workflow_active = True
    host._workflow_id = "workflow-a"
    host._set_active(request)
    host._cid = "battle-a"
    bridge = host._bridge
    bridge._current_cid = host._cid
    bridge._current_item = {"task_ref": PC_BATTLE_TASK_REF}

    plan = {"cid": host._cid, "schema": BATTLE_PROGRESS_SCHEMA, "sequence": 3, "stage": "ordinary_challenge",
            "current": {"phase": "ordinary", "job_index": 0, "run_index": 1},
            "job_results": [{"job_index": 0, "requested": 3, "route_id": "r"}]}
    parent = {"cid": "group", "parent_cid": host._cid, "task_key": "auto_battle_gp_action_summary_run_group_pc"}
    child = {"cid": "fight", "parent_cid": "group", "caller_node": "run_group_jobs", "parent_loop_index": 2,
             "task_key": "auto_battle_combat_pc"}
    node = {**child, "node_id": "prepare_formation", "loop_index": 0}
    bridge._consume_events([
        {"name": BATTLE_PROGRESS_EVENT, "payload": plan},
        {"name": "task.started", "payload": parent},
        {"name": "node.started", "payload": {**parent, "node_id": "run_group_jobs", "step_note": "执行关卡"}},
        {"name": "task.started", "payload": child},
        {"name": "node.started", "payload": node},
        {"name": "node.failed", "payload": {**node, "exception_message": "编队界面识别超时"}},
        {"name": "node.finished", "payload": {**node, "status": "failed"}},
        {"name": "task.finished", "payload": {**child, "final_status": "FAILED"}},
        {"name": "task.finished", "payload": {**parent, "final_status": "FAILED"}},
        {"name": "task.started", "payload": {**parent, "cid": "foreign", "parent_cid": "different"}},
        {"name": BATTLE_PROGRESS_EVENT, "payload": {**plan, "sequence": 2}},
    ])
    current = messages[-1]["data"]
    assert current["step"] == "battle" and current["workflow_id"] == "workflow-a"
    execution, = current["battle_progress"]["executions"]
    assert (execution["job_index"], execution["run_index"]) == (0, 1)
    group, = execution["steps"]
    caller, = group["children"]
    assert caller["label"] == "执行关卡"
    challenge, = caller["children"]
    formation, = challenge["children"]
    assert challenge["state"] == formation["state"] == "failed"
    assert formation["label"] == "准备编队"
    assert formation["detail"] == "编队界面识别超时"

    root_receipt = {"schema": "resonance_pc.battle_plan_result.v1", "status": "failed",
                    "job_results": plan["job_results"], "counts": {}, "results": []}
    host._result({"cid": host._cid, "status": "failed", "gui_item": bridge._current_item,
                  "detail": {"framework_data": {"battle_plan_progress": {
                      **plan, "sequence": 4, "stage": "failed", "result": root_receipt}}}})
    saved = host._workflow_results["battle"]["battle_progress"]
    assert saved["stage"] == "failed" and saved["executions"] == [execution]


def test_full_snapshot_retains_earlier_rounds_while_live_updates_stay_local():
    progress = BattleExecutionProgress("battle")
    for index in range(83):
        assert progress.accept_plan({"cid": "battle", "schema": BATTLE_PROGRESS_SCHEMA, "sequence": index + 1,
                                     "current": {"phase": "ordinary", "job_index": 0, "run_index": index}})
        assert progress.observe("task.started", {"cid": f"round-{index}", "parent_cid": "battle",
                                                  "task_key": "auto_battle_combat_pc"})
        assert len(progress.snapshot()["executions"]) == 1
    history = progress.snapshot(history=True)["executions"]
    assert [row["run_index"] for row in history] == list(range(83))
    assert history[0]["steps"][0]["id"] == "round-0"


def test_battle_branch_selection_requires_an_executed_alternative():
    progress = BattleExecutionProgress("battle")
    plan = {"cid": "battle", "schema": BATTLE_PROGRESS_SCHEMA, "stage": "ordinary_challenge",
            "current": {"phase": "ordinary", "job_index": 0, "run_index": 0}, "sequence": 1}
    progress.accept_plan(plan)
    source = {"cid": "difficulty", "parent_cid": "battle", "task_key": "auto_battle_gp_action_summary_run_difficulty_pc"}
    progress.observe("task.started", source)
    probe = {**source, "node_id": "try_sweep"}
    progress.observe("node.finished", {**probe, "status": "success"})
    condition = {**source, "node_id": "click_start_battle"}
    progress.observe("node.started", condition)
    progress.observe("node.skipped", {**condition, "reason": "when_condition_is_false"})
    attempt, = progress.snapshot()["executions"]
    assert "branch" not in attempt and "branch_receipt" not in attempt
    assert attempt["steps"][0]["branch_point"] == "mode"
    receipt = {"outcome": "swept", "branch": "sweep", "battle_started": False, "extra": "unrelated"}
    progress.observe("task.finished", {**source, "final_status": "SUCCESS", "final_result": {"user_data": receipt}})
    assert progress.snapshot()["executions"][0]["branch_receipt"] == {
        "outcome": "swept", "branch": "sweep", "battle_started": False}

    progress.accept_plan({**plan, "sequence": 2, "current": {**plan["current"], "run_index": 1}})
    source = {**source, "cid": "next"}
    progress.observe("task.started", source)
    progress.observe("node.finished", {**source, "node_id": "click_start_battle", "status": "success"})
    assert progress.snapshot()["executions"][0]["branch"] == "combat"
    fight = {"cid": "fight", "parent_cid": "next", "task_key": "auto_battle_combat_pc"}
    progress.observe("task.started", fight)
    progress.observe("node.started", {**fight, "node_id": "resolve_battle_result"})
    history = progress.snapshot(history=True)["executions"]
    assert history[0]["branch_receipt"]["branch"] == "sweep"
    assert history[1]["steps"][0]["children"][-1]["children"][0]["branch_point"] == "settlement"
