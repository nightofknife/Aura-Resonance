"""Offline desktop polling through the real query service and an isolated run store."""

import asyncio
from types import SimpleNamespace

import pytest

from packages.aura_core.observability import runtime_trace as trace
from packages.aura_core.observability import service
from packages.aura_core.scheduler import Scheduler, cancellation
from packages.aura_core.scheduler.run_control import RunControl
from packages.aura_core.scheduler.run_query import RunQueryService
from packages.aura_game.runner import EmbeddedGameRunner, SubprocessGameRunner
from packages.resonance_desktop_host.bridge import RunnerBridge


@pytest.fixture
def polling(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "get_config_value", lambda _key, default=None: default)
    monkeypatch.setattr(service.ObservabilityService, "start_history_retention", lambda self: None)
    observer = service.ObservabilityService(None, tmp_path)
    # Use only the scheduler's read API. No plan, worker or game is started.
    scheduler = object.__new__(Scheduler)
    scheduler.observability = observer
    scheduler.query_service = RunQueryService(scheduler)
    runner = EmbeddedGameRunner(startup_timeout_sec=30)
    monkeypatch.setattr(runner, "_ensure_runtime", lambda: scheduler)
    try:
        yield runner, observer
    finally:
        observer.run_store.close()


def test_active_poll_skips_node_query_and_keeps_explicit_detail(polling):
    runner, observer = polling
    store = observer.run_store
    cid = "poll-db"
    task = {"cid": cid, "plan_name": "offline", "task_name": "example"}
    store.apply_event("queue.enqueued", task, 100)
    queued = runner.get_run_for_poll(cid)
    assert queued["status"] == "queued" and "nodes" not in queued
    store.apply_event("task.started", task, 101)
    before = runner.get_run_for_poll(cid)
    store.apply_event("node.finished", {**task, "node_id": "step", "loop_item": {"item": 1}}, 102)
    statements = []
    store._conn.set_trace_callback(statements.append)
    snapshot = runner.get_run_for_poll(cid)
    assert snapshot == before
    assert snapshot["status"] == "running" and snapshot["game_name"] == "offline"
    assert "nodes" not in snapshot and "pending_activities" not in snapshot
    assert not any("node_terminal_events" in statement for statement in statements)
    detail = runner.get_run(cid)
    assert any("node_terminal_events" in statement for statement in statements)
    assert detail["nodes"][0]["loop_item"] == {"item": 1}
    assert detail["pending_activities"] == []


@pytest.mark.parametrize("status", ["success", "cancelled", "error", "failed", "timeout"])
def test_terminal_poll_keeps_receipt_and_tracks_worker_drain(polling, status):
    runner, observer = polling
    cid = "poll-terminal"
    store = observer.run_store
    store.apply_event("task.started", {"cid": cid}, 100)
    store.apply_event("node.finished", {"cid": cid, "node_id": "step"}, 101)
    result = {"user_data": {"status": status}}
    store.apply_event("task.finished", {"cid": cid, "final_status": status, "final_result": result}, 102)
    with trace.activity("worker", "drain", cid=cid):
        snapshot = runner.get_run_for_poll(cid)
        assert snapshot["execution_pending"] is True
        assert snapshot["pending_activities"][0]["name"] == "drain"
        assert snapshot["status"] == status and snapshot["final_result"] == result
        assert snapshot["nodes"][0]["node_id"] == "step"
    assert runner.get_run_for_poll(cid) == runner.get_run(cid)
    assert runner.get_run_for_poll(cid)["execution_pending"] is False


def test_active_poll_checks_child_and_sync_work_without_building_diagnostics(polling, monkeypatch):
    runner, observer = polling
    cid = "poll-parent"
    observer.run_store.apply_event("task.started", {"cid": cid}, 100)
    monkeypatch.setattr(trace, "pending_activities", lambda _: pytest.fail("constructed activity details"))
    with trace.activity("task", "parent", cid=cid):
        child = trace.start_activity("worker", "child", cid="poll-child")
    try:
        assert trace.has_pending_activities("poll-child")
        assert not trace.has_pending_activities("unrelated")
        assert runner.get_run_for_poll(cid)["execution_pending"] is True
    finally:
        trace.end_activity(child)
    assert not trace.has_pending_activities(cid)
    cancellation.begin_sync_action(cid)
    try:
        assert runner.get_run_for_poll(cid)["execution_pending"] is True
    finally:
        cancellation.end_sync_action(cid)
    assert runner.get_run_for_poll(cid)["execution_pending"] is False


def test_in_memory_poll_preserves_pause_and_full_history(polling):
    runner, observer = polling
    cid = "poll-memory"
    nodes = [{"node_id": "step"}]
    observer._obs_runs[cid] = {"cid": cid, "status": "running", "nodes": nodes}

    async def scenario():
        now = 10
        control = RunControl(cid, monotonic=lambda: now)
        with control.bind():
            assert control.pause("reconnecting")
            now += 12
            snapshot = runner.get_run_for_poll(cid)
            assert "nodes" not in snapshot
            assert snapshot["pause"] == {"cid": cid, "state": "reconnecting", "sequence": 1, "paused_seconds": 12}
            control.resume()
            assert runner.get_run_for_poll(cid)["pause"]["state"] == "running"

    asyncio.run(scenario())
    assert runner.get_run(cid)["nodes"] == nodes
    observer._obs_completed[cid] = {**observer._obs_runs.pop(cid), "status": "success"}
    assert runner.get_run_for_poll(cid)["nodes"] == nodes


def test_bridge_polls_through_dedicated_worker_request(monkeypatch):
    runner = SubprocessGameRunner(startup_timeout_sec=30)
    calls = []

    def request(method, **params):
        calls.append((method, params))
        return {"cid": params["cid"], "status": "running"}

    monkeypatch.setattr(runner, "_request", request)
    monkeypatch.setattr(runner, "poll_events", lambda **_: [])
    bridge = RunnerBridge(lambda: runner)
    bridge._current_item = {"task_ref": "offline/example"}
    bridge._busy, bridge._current_cid = True, "poll-bridge"
    updates = []
    bridge.on("runUpdated", updates.append)
    try:
        bridge.poll_current()
        assert calls == [("get_run_for_poll", {"cid": "poll-bridge"})]
        assert updates == [{"cid": "poll-bridge", "status": "running"}]
    finally:
        bridge.close()


def test_poll_falls_back_to_legacy_runtime_detail(monkeypatch):
    runner = EmbeddedGameRunner(startup_timeout_sec=30)
    runtime = SimpleNamespace(get_run_detail=lambda cid: {"cid": cid, "status": "SUCCESS", "nodes": []})
    monkeypatch.setattr(runner, "_ensure_runtime", lambda: runtime)
    assert runner.get_run_for_poll("legacy") == runner.get_run("legacy")
