"""The simplified GUI uses PC tasks, one workflow and explicit lazy diagnostics."""
from types import SimpleNamespace

import pytest

from packages.resonance_desktop_host.bridge import RunnerBridge
from packages.resonance_desktop.logic import (
    PC_GAME_NAME,
    PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF,
    PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF,
    extract_deep_dive_scan_result,
    extract_deep_dive_plan_result,
    extract_deep_dive_planned_run_result,
)

DEVELOPER_ROWS = [{"role": "developer", "task_ref": ref} for ref in (
    PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF, PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF,
)]


def test_bridge_has_no_android_or_queue_and_waits_for_worker_exit(monkeypatch):
    bridge = RunnerBridge()
    assert not hasattr(bridge, "enqueue_task")
    assert not hasattr(bridge, "run_task_now")
    assert not hasattr(bridge, "_queue")
    calls, finished = [], []
    state = {"pending": True}
    runner = SimpleNamespace(
        list_tasks=lambda name: calls.append(name) or [],
        run_task=lambda **kwargs: {"status": "queued", "cid": "run"},
        poll_events=lambda **kwargs: [],
        get_run=lambda cid: {"status": "cancelled", "execution_pending": state["pending"]},
    )
    bridge._runner = runner
    bridge.refresh_tasks()
    assert calls == [PC_GAME_NAME]
    monkeypatch.setattr(bridge, "refresh_history", lambda: None)
    monkeypatch.setattr(bridge, "refresh_target", lambda: None)
    bridge.on("taskFinished", finished.append)
    bridge.run_pc_task("tasks:example.yaml:example", {}, "example", 0)
    bridge.poll_current()
    assert bridge.busy and not finished
    state["pending"] = False
    bridge.poll_current()
    assert not bridge.busy and len(finished) == 1


@pytest.mark.parametrize("extractor,field", [
    (extract_deep_dive_scan_result, "deep_dive_scan"),
    (extract_deep_dive_plan_result, "deep_dive_plan"),
    (extract_deep_dive_planned_run_result, "deep_dive_planned_run"),
])
def test_business_results_require_declared_returns(extractor, field):
    business = {"success": True, "status": "completed", "terminal_reached": True}
    assert extractor({"status": "success", "final_result": {
        "framework_data": {"nodes": {"private_implementation": {"output": business}}},
    }}) == {}
    assert extractor({"final_result": {"user_data": {field: business}}}) == business
