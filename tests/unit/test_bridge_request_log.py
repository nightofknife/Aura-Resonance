"""Exercise the real client and session writer against offline bridge replies."""
from copy import deepcopy
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from packages.aura_core.observability import runtime_trace
from packages.aura_core.observability.logging import coordinator
from packages.aura_core.observability.logging.core_logger import set_cid, reset_cid
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.resonance_pc.src.bridge.client import BridgeClient
from tools.log_analyzer import parse_log_file, replay_bridge_calls


@pytest.fixture
def records(tmp_path):
    coordinator.close_session()
    descriptor = coordinator.start_session(tmp_path, descriptor={})
    def read():
        assert coordinator.flush()
        lines = Path(descriptor["log_path"]).read_text(encoding="utf-8").splitlines()
        return [json.loads(line.split("[BridgeRPC] ", 1)[1]) for line in lines if "[BridgeRPC] " in line]
    yield read
    coordinator.close_session()


def client_with(respond):
    def exchange(pipe, request, timeout):
        return {"pid": 123, "version": 1, "sequence": request["sequence"], "session": request["session"],
                "process_created": "42", "status": "completed", **respond(request)}
    return BridgeClient(123, SimpleNamespace(exchange=exchange))


def test_read_run_preserves_each_sequence_and_changed_decision_data(records):
    choice = {"status": "ready", "scene": "shop", "rows": [{"id": 17, "price": 40}], "obsolete": True}
    def respond(request):
        if request["op"] == "deep_dive_choice":
            return {"result": {"choice": deepcopy(choice), "frame": request["sequence"] * 3}}
        return {"result": {"position": [15, 30]}}
    client = client_with(respond)
    client.process_created = "42"
    def poll():
        with runtime_trace.activity("data", "bridge.choice", log_lifecycle=False):
            answer = client.request("deep_dive_choice", {"command": "read"})
            answer["result"]["choice"].pop("rows")
    for _ in range(12):
        poll()
    choice["rows"][0]["price"] = 42
    del choice["obsolete"]
    poll()
    poll()
    client.request("click", {"x": 15, "y": 30})
    rows = records()
    assert [r["phase"] for r in rows] == ["read", "repeat", "read", "repeat", "send", "reply"]
    first, repeats, changed, tail, sent, reply = rows
    assert first["seq"] == repeats["same_as"] == changed["base_seq"] == 1
    assert first["result"]["choice"]["rows"][0]["price"] == 40
    assert (repeats["first_seq"], repeats["last_seq"], repeats["count"]) == (2, 12, 11)
    assert [frame["frame"] for _, _, _, frame in repeats["samples"]] == list(range(6, 37, 3))
    assert len({sample[2] for sample in repeats["samples"]}) == 11
    assert sorted(changed["changes"]) == [[["choice", "obsolete"]], [["choice", "rows", 0, "price"], 42]]
    assert changed["seq"] == tail["same_as"] == 13
    assert tail["first_seq"] == tail["last_seq"] == 14
    assert sent["seq"] == reply["seq"] == 15 and reply["result"]["position"] == [15, 30]
    assert sent["args"] == {"x": 15, "y": 30}
    assert len({r["connection"] for r in rows}) == 1 and client.session not in str(rows)
    entries, _ = parse_log_file(Path(coordinator.get_current_log_path()))
    calls, warnings = replay_bridge_calls(entries)
    assert not warnings and all(not call["issues"] for call in calls)
    assert [call["seq"] for call in calls] == list(range(1, 16))
    assert [call["result"]["choice"]["rows"][0]["price"] for call in calls[:-1]] == [40] * 12 + [42] * 2
    assert [call["frames"]["frame"] for call in calls[:-1]] == [seq * 3 for seq in range(1, 15)]
    assert all(call["process_created"] == "42" for call in calls)


def test_new_cid_starts_with_readable_snapshot_and_each_failure_is_immediate(records):
    def respond(request):
        if request["op"] == "status":
            return {"result": {"state": "ready"}}
        return {"status": "unknown", "error": {"code": "input_result_unknown", "message": "ack timed out"}}
    client = client_with(respond)
    for cid in ("parent", "child"):
        token = set_cid(cid)
        try:
            client.request("status")
        finally:
            reset_cid(token)
    for _ in range(2):
        with pytest.raises(TargetRuntimeError, match="ack timed out"):
            client.request("drag", {"x": 1})
    rows = records()
    assert [r["result"]["state"] for r in rows if r["phase"] == "read"] == ["ready", "ready"]
    failures = [r for r in rows if r.get("status") == "error"]
    assert [r["seq"] for r in failures] == [3, 4]
    assert all(r["wire_status"] == "unknown" and r["code"] == "input_result_unknown" for r in failures)
    assert client.uncertain


def test_long_poll_flushes_while_active_and_preserves_large_valid_arguments(records):
    client = client_with(lambda _: {"result": {"combat": {"status": "waiting"}}})
    client.process_created = "42"
    args = {"rule_card_ids": list(range(150)), "token": "private-test-token"}
    for _ in range(34):
        client.request("combat_snapshot", args)
    rows = records()
    assert len(rows) == 2 and rows[1]["last_seq"] == 33
    assert rows[0]["args"]["rule_card_ids"] == args["rule_card_ids"]
    assert rows[0]["args"]["token"] == "<redacted>" and "private-test-token" not in str(rows)
    client.flush_request_log()
    assert records()[-1]["last_seq"] == 34


def test_inflight_gesture_can_be_correlated_with_concurrent_cancel(records):
    started, release = threading.Event(), threading.Event()
    def respond(request):
        if request["op"] == "click":
            started.set()
            assert release.wait(5)
        return {"result": {}}
    client = client_with(respond)
    worker = threading.Thread(target=lambda: client.request("click", {"x": 17, "y": 8}))
    worker.start()
    try:
        assert started.wait(5)
        assert [(r["op"], r["phase"]) for r in records()] == [("click", "send")]
        client.request("cancel")
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert [(r["seq"], r["phase"]) for r in records()] == [
        (1, "send"), (2, "send"), (2, "reply"), (1, "reply")]


def test_prison_logs_keep_status_without_ids_or_inventory(records):
    def respond(request):
        return {"result": {"prison": {"status": "blocked" if request["op"] == "prison_action" else "ready",
                                      "reason": "patient_changed", "account_id": "998812345",
                                      "people": [{"uid": "character-42"}], "coins": 2500000}}}
    client = client_with(respond)
    client.process_created = "42"
    client.request("prison_snapshot", {"section": "people"})
    client.request("prison_action", {"command": "medical", "panel": "UI/Prison/test", "uids": ["character-42"],
                                      "request_id": "a"*32, "confirm_token": "b"*32})
    read, send, reply = records()
    assert read["result"]["prison"]["status"] == "ready"
    assert send["args"] == {"command": "medical", "panel": "UI/Prison/test"}
    assert reply["result"]["prison"] == {"status": "blocked", "reason": "patient_changed"}
    for value in ("998812345", "character-42", "2500000", "a"*32, "b"*32):
        assert value not in json.dumps([read, send, reply])
