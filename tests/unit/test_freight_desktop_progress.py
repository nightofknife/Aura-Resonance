"""Exercise freight progress through the runner bridge and desktop host."""
import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from packages.aura_core.context.execution import ExecutionContext
from packages.resonance_desktop_host.host import DesktopHost
from packages.resonance_desktop_host.tasks import RunRequest
from packages.resonance_desktop.logic import PC_TRADE_TASK_REF, TRADE_PROGRESS_EVENT
from plans.resonance_pc.src.actions import _freight_segment_executor as segments
from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as flow
from tests.unit.freight_desktop_game_replay import replay_game
from tests.unit.test_freight_passenger_integration import attached, run_attached
from tests.unit.test_resonance_pc_sparkling_water_trade import harness, snapshot


class RunnerEvents:
    """In-memory runner transport. The action publishes its own Event objects."""

    def __init__(self, bridge, cid):
        self.bridge = bridge
        self.cid = cid
        self.sequences = []
        self.pending = []
        self.inputs = None
        self.run = {"cid": cid, "status": "running"}

    def run_task(self, *, task_ref, inputs, **kwargs):
        assert task_ref == PC_TRADE_TASK_REF and self.inputs is None
        self.inputs = inputs
        return {"cid": self.cid, "status": "queued"}

    def get_run(self, cid):
        assert cid == self.cid
        return self.run

    def poll_events(self, *, limit, timeout_sec):
        batch, self.pending = self.pending[:limit], self.pending[limit:]
        return batch

    def close_task_input(self, cid):
        return cid == self.cid

    async def publish(self, event):
        packet = event.to_dict()
        if packet["name"] == TRADE_PROGRESS_EVENT:
            self.sequences.append(packet["payload"]["sequence"])
        self.pending.append(packet)
        self.bridge.poll_current()


def playback_checkpoints(messages):
    """Event-derived waypoints, external to the unmodified JSONL protocol."""
    checkpoints = {}
    for line, msg in enumerate(messages, 1):
        if msg["event"] != "progress" or msg["data"].get("phase") != "event":
            continue
        p = msg["data"]["payload"]
        stage, state, city = p["stage"], p["state"], p.get("city_index")
        op = p["data"].get("operation") or {}
        if stage == "passenger_recruit" and city == 0 and state in {"started", "submitted", "completed"}:
            key = "recruit_" + state
        elif stage == "travel" and city == 0 and op.get("key") == "travel.departure_confirming" and op["state"] == "progress":
            key = "departure_gate"
        elif stage == "travel" and city == 0 and op.get("key") == "travel.road_visible":
            key = "departure_confirmed"
        elif stage == "travel" and city == 0 and op.get("key") == "travel.wait_arrival" and op["state"] == "completed":
            key = "arrival_observed"
        elif stage == "arrival" and city == 1 and state == "completed":
            key = "arrived"
        elif stage == "passenger_settlement" and city == 1 and state in {"started", "completed"}:
            key = "settlement_" + state
        elif stage == "sparkling_water" and city == 1 and op.get("key") == "sparkling_water.consume":
            key = "cup_" + str(op["detail"]["number"])
        elif stage == "sparkling_water" and city == 1 and state in {"started", "completed", "failed"}:
            key = "water_" + state
        elif stage == "task" and state in {"completed", "failed"}:
            key = "task_" + state
        else:
            continue
        assert key not in checkpoints, f"Duplicate milestone {key}"
        checkpoints[key] = {"line": line, "sequence": p["sequence"]}
    return checkpoints


@pytest.mark.parametrize("water_fails", [False, True], ids=["confirmed", "failed-water"])
def test_freight_progress_reaches_desktop_host(attached, tmp_path, water_fails, monkeypatch):
    _, game = attached
    cid = "offline-freight-water-failure" if water_fails else "offline-freight-recovery"
    game.update(context=ExecutionContext(cid=cid))
    inputs, water_screens, store = replay_game(monkeypatch, tmp_path, game, water_fails)
    messages = []
    host = DesktopHost(tmp_path, lambda packet: messages.append(deepcopy(packet)))
    request = RunRequest(PC_TRADE_TASK_REF, "货运", kind="trade_run", step="trade", inputs={
        "auto_passenger": True, "passenger_options": {"max_flyers": 70}, "auto_sparkling_water": True,
        "sparkling_water_start_threshold": 250, "sparkling_water_stop_threshold": 200,
    })
    bridge = host._bridge
    bus = RunnerEvents(bridge, cid)
    monkeypatch.setattr(bridge, "_runner_factory", lambda: bus)
    monkeypatch.setattr(bridge, "_start_polling", lambda: None)  # Each publish drives one synchronous Qt poll.
    monkeypatch.setattr(bridge, "refresh_history", lambda: None)
    monkeypatch.setattr(bridge, "refresh_target", lambda: None)
    # Start after the workflow's player-data preflight, then let the host dispatch its queued step.
    host._workflow_active = True
    host._workflow_id = "workflow-" + cid
    host._recovery_snapshot = snapshot(current=250)
    host._pending.append(request)
    host._mark("workflow", "running", "开始执行工作流程。")
    host._mark("trade", "waiting", "等待执行", request=request)
    host._publish_state()
    host._advance()
    assert bridge._current_cid == cid and bus.inputs is not None

    # At the first station fatigue equals the start threshold. The next leg adds
    # 100 fatigue, so the action orders exactly three cups at the second station.
    result = run_attached(event_bus=bus, **bus.inputs, **inputs)
    final = asyncio.run(flow.resonance_pc_finish_auto_cycle_trade(result))
    # As in the YAML finish node, returning failed business evidence is a normal action return.
    bus.run = {"cid": cid, "status": "success", "final_result": {"user_data": final}}
    bridge.poll_current()
    # Offline playback has no Qt event loop to run the host's queued drain callback.
    host._drained()

    events = [m["data"] for m in messages if m["event"] == "progress"
              and m["data"].get("phase") == "event"]
    assert events and all(e["cid"] == e["payload"]["cid"] == cid and e["kind"] == "trade_run"
                          and e["step"] == "trade" and e["task_ref"] == PC_TRADE_TASK_REF for e in events)
    payloads = [e["payload"] for e in events]
    assert [p["sequence"] for p in payloads] == bus.sequences == list(range(1, len(payloads) + 1))

    def stage_data(stage, state):
        return next(p["data"] for p in payloads if p["stage"] == stage and p["state"] == state)

    recruit = stage_data("passenger_recruit", "completed")["recruitment"]
    assert recruit["success_marker_confirmed"] is True and recruit["submission_state"] == "result_confirmed"
    assert (recruit["flyers_before"], recruit["flyers_remaining"], recruit["flyers_used"]) == (70, 0, 70)
    assert recruit["recruited_passengers"] is None
    settled = stage_data("passenger_settlement", "completed")["settlement"]
    assert settled["success"] is True and settled["revenue_reading_enabled"] is False
    assert all(settled[k] is None for k in ("ticket_revenue", "extra_revenue", "total_revenue"))
    skipped = stage_data("sparkling_water", "skipped")
    assert skipped["reason"] == "below_start_threshold"
    stage_data("sparkling_water", "started")
    ledger = store.read("user-info.json")["recovery"]["sparkling_water"]
    assert water_screens.completed == (1 if water_fails else 3)
    assert ledger["remaining_free_uses"] == 6 - water_screens.completed
    if water_fails:
        partial = stage_data("sparkling_water", "failed")["result"]["sparkling_water"]
        assert partial["reason"] == "sparkling_water_capture_failed" and partial["completed_count"] == 1
        assert ledger["requires_refresh"] is True
        assert not any(p["stage"] == "sparkling_water" and p["state"] == "completed" for p in payloads)
    else:
        water = stage_data("sparkling_water", "completed")["result"]
        assert water["completed_count"] == 3 and water["final_fatigue"] == 200
    terminal = "failed" if water_fails else "completed"
    assert (payloads[-1]["stage"], payloads[-1]["state"]) == ("task", terminal)
    assert result["success"] is (not water_fails)
    report, = (m["data"] for m in messages if m["event"] == "result")
    assert report["business"]["success"] is (not water_fails)
    assert messages[-1]["event"] == "state"
    assert messages[-1]["data"]["busy"] is False and messages[-1]["data"]["workflow_active"] is False
    assert host._workflow_steps["trade"]["state"] == ("failed" if water_fails else "success")
    assert host._workflow_steps["workflow"]["state"] == ("failed" if water_fails else "success")
    marks = playback_checkpoints(messages)
    expected = ["recruit_started", "recruit_submitted", "recruit_completed", "departure_gate", "departure_confirmed",
                "arrival_observed", "arrived", "settlement_started", "settlement_completed", "water_started", "cup_1", "cup_2"]
    expected += ["water_failed", "task_failed"] if water_fails else ["cup_3", "water_completed", "task_completed"]
    assert list(marks) == expected
    def detail(key):
        return messages[marks[key]["line"]-1]["data"]["payload"]["data"]
    assert detail("departure_gate")["operation"]["detail"]["confirmed"] is False
    assert detail("departure_confirmed")["operation"]["detail"]["horn_observed"] is True
    assert detail("arrival_observed")["operation"]["detail"]["arrival_confirmed"] is True
    assert detail("recruit_submitted")["passenger"]["batches"][-1]["flyers_used"] is None
    for number in range(1, 3 if water_fails else 4):
        op = detail(f"cup_{number}")["operation"]
        assert op["state"] == "started" and op["detail"] == {"number": number, "requested": 3}
    name = "failure" if water_fails else "runner"
    (tmp_path / (name + ".jsonl")).write_text(
        "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages), encoding="utf-8")
    (tmp_path / (name + ".checkpoints.json")).write_text(json.dumps(marks, indent=2), encoding="utf-8")


def test_segment_exit_requires_a_known_shop_and_preserves_event_order(monkeypatch):
    operations = []

    async def emit(stage, state, **fields):
        op = fields["data"]["operation"]
        assert (stage, state, fields["city_index"], op["detail"]["source_page"]) == ("city_trade", "progress", 2, "shop_page")
        operations.append(op["state"])

    async def perform(*_args, **_kwargs):
        operations.append("input")
        return {"success": True, "page_state": "city_main"}

    monkeypatch.setattr(flow, "tracked_to_thread", perform)
    fields = {"city_index": 2, "current_city": "第二次到站"}
    options = {"app": None, "vision": None}
    token = flow._ACTIVE_PROGRESS_REPORTER.set(SimpleNamespace(emit=emit))
    try:
        asyncio.run(segments._main("shop_page", options, fields))
        asyncio.run(segments._main("city_panel", options, fields))
        asyncio.run(segments._main("unknown", options))
    finally:
        flow._ACTIVE_PROGRESS_REPORTER.reset(token)
    assert operations == ["started", "input", "completed", "input", "input"]
