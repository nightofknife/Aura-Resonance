import json
import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pywintypes
import winerror
import win32file
import win32pipe

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.resonance_pc.src.bridge.client import BridgeClient, NamedPipeTransport
from plans.resonance_pc.src.bridge.native_bundle import BOOTSTRAP_DLL, HOST_DLL, stage_bootstrap, stage_host
from plans.resonance_pc.src.services import input_bridge_service


def test_native_assets_stage_by_content(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    profiles = assets / "profiles"
    profiles.mkdir(parents=True)
    (assets / BOOTSTRAP_DLL).write_bytes(b"bootstrap")
    profile = profiles / "profile.json"
    profile.write_text("{}", encoding="utf-8")
    host = assets / HOST_DLL
    host.write_bytes(b"version A")
    cache = tmp_path / "cache"
    monkeypatch.setenv("AURA_INPUT_BRIDGE_CACHE", str(cache))

    bootstrap = stage_bootstrap(assets)
    assert bootstrap.read_bytes() == b"bootstrap"
    assert (bootstrap.parent / "profiles" / profile.name).read_text(encoding="utf-8") == "{}"
    profile.write_text('{"version": 2}', encoding="utf-8")
    assert stage_bootstrap(assets).parent != bootstrap.parent
    a = stage_host(assets, str(cache))
    host.write_bytes(b"version B")
    b = stage_host(assets, str(cache))
    host.write_bytes(b"version A")
    assert stage_host(assets, str(cache)) == a
    assert a != b
    assert (cache / "host" / a / HOST_DLL).read_bytes() == b"version A"
    assert (cache / "host" / b / HOST_DLL).read_bytes() == b"version B"
    rejected_cache = tmp_path / "rejected"
    with pytest.raises(TargetRuntimeError) as rejected:
        stage_host(assets, str(rejected_cache), approved_hash=b)
    assert rejected.value.code == "bridge_restart_required"
    assert not rejected_cache.exists()


@pytest.mark.parametrize("trusted", [None, "0" * 64])
def test_previous_or_mixed_bundle_requires_restart_before_staging_or_unload(tmp_path, trusted):
    service = input_bridge_service.ResonancePcInputBridgeService(config={})
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / HOST_DLL).write_bytes(b"this release")
    service._assets = assets
    cache = tmp_path / "cache"
    calls = []

    def request(operation, **kwargs):
        calls.append(operation)
        return {"result": {"bootstrap_abi": 1, "trusted_host_hash": trusted, "state": "ready",
                           "host_state": "loaded", "host_hash": trusted, "cache_root": str(cache)}}

    with pytest.raises(TargetRuntimeError) as rejected:
        service._connect_bridge(SimpleNamespace(request=request), reinstall=True)
    assert rejected.value.code == "bridge_restart_required"
    assert calls == ["status"] and not cache.exists()


@pytest.mark.parametrize("bootstrap_abi", [1, 2])
def test_bridge_waits_for_host_swap_before_hello(monkeypatch, tmp_path, bootstrap_abi):
    service = input_bridge_service.ResonancePcInputBridgeService(config={})
    monkeypatch.setattr(service, "_bridge_target", lambda: (222, 333))
    monkeypatch.setattr(input_bridge_service.win32gui, "IsIconic", lambda _: False)
    (tmp_path / HOST_DLL).write_bytes(b"version B")
    service._assets = tmp_path
    destination = tmp_path / "cache"
    new_hash = input_bridge_service.bundled_host_hash(tmp_path)
    old_hash = "A" * 64 if bootstrap_abi == 2 else new_hash
    trust = {"host_abi": 1} if bootstrap_abi == 2 else {"trusted_host_hash": new_hash}
    monkeypatch.setattr(input_bridge_service.time, "sleep", lambda _: None)
    calls = []
    installed = False
    client = SimpleNamespace(pid=222, uncertain=False, host_instance=None, flush_request_log=lambda: None)

    def request(op, args=None, **_):
        nonlocal installed
        calls.append(op)
        if op == "status":
            return {"result": {**trust, "bootstrap_abi": bootstrap_abi, "host_state": "loaded", "state": "ready",
                               "cache_root": str(destination), "host_hash": new_hash if installed else old_hash,
                               "host_instance": 2 if installed else 1,
                               "capabilities": {"frame_stream": True}}}
        if op == "prepare_host":
            assert args == {"host_hash": new_hash}
            assert (destination / "host" / new_hash / HOST_DLL).read_bytes() == b"version B"
            if calls.count(op) == 1:
                raise TargetRuntimeError("bridge_transition", "unloading")
            installed = True
            return {"result": {"host_instance": 2}}
        if op == "hello":
            assert client.host_instance == 2
            return {"result": {"capabilities": {"frame_stream": True}}}
        if op == "unload_host":
            assert args == {"host_instance": 2}
        return {"result": {}}

    client.request = request
    monkeypatch.setattr(input_bridge_service, "BridgeClient", lambda _: client)
    assert service.ensure_ready() == {"frame_stream": True}
    assert calls == ["status", "prepare_host", "status", "prepare_host", "status", "hello"]
    service.close()
    assert calls[-1] == "close"
    service.close(unload=True)
    assert calls[-1] == "unload_host"


def test_deep_dive_choice_collects_requested_diagnostics_without_changing_choice(monkeypatch):
    monkeypatch.setenv("AURA_DEEP_DIVE_EVENT_TRACE", "1")
    monkeypatch.delenv("AURA_GUI_INPUT_BRIDGE", raising=False)
    service = input_bridge_service.ResonancePcInputBridgeService(config={"resonance_pc.input.mode": "bridge"})
    monkeypatch.setattr(service, "_ready", lambda: None)
    service._capabilities = {"deep_dive_choices": True}
    choice = {"schema": "resonance_pc.deep_dive_choice.v1", "kind": "none", "status": "waiting",
              "wait_reason": "network_busy"}
    snapshot = {"status": "active", "option_panel_visible": False, "role_moving": False}
    protocols = [{"stage": "response_received", "protocol": "cube.event", "response_code": "undisplay"}]
    frames = iter([dict(snapshot, records=protocols), snapshot, snapshot])
    calls = []

    def request(op, args=None, **_):
        calls.append((op, args))
        if args == {"command": "read", "include_screen": False, "event_trace": "sample"}:
            return {"result": {"choice": dict(choice, event_trace=deepcopy(next(frames)))}}
        return {"result": {}}

    service._client = SimpleNamespace(request=request)
    logs = []
    monkeypatch.setattr(input_bridge_service, "log_event", lambda event, **data: logs.append((event, data)))
    assert service.read_deep_dive_choice() == choice
    assert service.read_deep_dive_choice() == choice
    choice["wait_reason"] = "client_transition"
    assert service.read_deep_dive_choice() == choice
    traces = [data for event, data in logs if event == "deep_dive.event_trace"]
    assert len(traces) == 2
    assert all(data["detail"] is True for data in traces)
    assert traces[0]["records"] == protocols
    assert traces[1]["snapshot"]["choice_wait_reason"] == "client_transition"
    service.close()
    assert calls[-2:] == [("deep_dive_choice", {"command": "read", "event_trace": "stop"}),
                          ("close", None)]


def test_deep_dive_default_preserves_event_observation_without_logging_protocols(monkeypatch):
    monkeypatch.delenv("AURA_DEEP_DIVE_EVENT_TRACE", raising=False)
    monkeypatch.delenv("AURA_GUI_INPUT_BRIDGE", raising=False)
    service = input_bridge_service.ResonancePcInputBridgeService(config={"resonance_pc.input.mode": "bridge"})
    monkeypatch.setattr(service, "_ready", lambda: None)
    service._capabilities = {"deep_dive_choices": True, "deep_dive_screen": True}
    events = []
    monkeypatch.setattr(input_bridge_service, "log_event", lambda event, **data: events.append((event, data)))
    calls = []
    trace = {"status": "active", "records": [{"protocol": "cube.move", "stage": "callback_returned"}]}

    def request(op, args=None, **_):
        calls.append((op, args))
        choice = {"schema": "resonance_pc.deep_dive_choice.v1", "kind": "none", "status": "absent", "scene": "board"}
        if args and args.get("event_trace") == "sample":
            choice["event_trace"] = trace
        return {"result": {"choice": choice}}

    service._client = SimpleNamespace(request=request)
    assert "event_trace" not in service.read_deep_dive_screen()
    assert "event_trace" not in calls[-1][1]
    assert service.read_deep_dive_screen(observe_event=True)["event_trace"] == trace
    traces = [data for event, data in events if event == "deep_dive.event_trace"]
    assert len(traces) == 1 and traces[0]["detail"] is True and traces[0]["records"] == trace["records"]
    service.close()
    assert calls[-2:] == [("deep_dive_choice", {"command": "read", "event_trace": "stop"}),
                          ("close", None)]


def test_old_host_instance_rejection_does_not_mark_input_uncertain():
    requests = []

    def exchange(pipe, request, timeout):
        requests.append(request)
        return {"version": 1, "sequence": request["sequence"], "session": request["session"],
                "pid": 222, "process_created": "100", "status": "rejected",
                "error": {"code": "session_invalid", "message": "The bridge instance changed"}}

    # Keep this simulated drag out of the next test's buffered session log.
    client = BridgeClient(222, transport=SimpleNamespace(exchange=exchange), record_requests=False)
    client.host_instance = 1
    with pytest.raises(TargetRuntimeError, match="bridge instance changed"):
        client.request("drag")
    assert requests[0]["host_instance"] == 1
    assert not client.uncertain


def test_pipe_reads_large_board_reply_before_bootstrap_disconnects():
    pipe = rf"\\.\pipe\aura-board-test-{uuid4().hex}"
    expected = {"board": {"cells": [{"type": "elite_battle", "event_template_id": 86100140}] * 150}}
    response = json.dumps(expected).encode() + b"\n"
    assert 4096 < len(response) < NamedPipeTransport.MAX_MESSAGE
    server = win32pipe.CreateNamedPipe(
        pipe, win32pipe.PIPE_ACCESS_DUPLEX, win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_WAIT,
        1, 65536, 65536, 2000, None,
    )

    def reply():
        try:
            win32pipe.ConnectNamedPipe(server, None)
        except pywintypes.error as exc:
            if exc.winerror != winerror.ERROR_PIPE_CONNECTED:
                raise
        _, request = win32file.ReadFile(server, 1024)
        assert json.loads(request)["op"] == "deep_dive_board"
        win32file.WriteFile(server, response)
        win32pipe.DisconnectNamedPipe(server)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(reply)
            actual = NamedPipeTransport(os.getpid()).exchange(pipe, {"sequence": 1, "op": "deep_dive_board"}, 2)
            work.result(timeout=2)
    finally:
        server.Close()
    assert actual == expected


def test_pipe_cancels_pending_read_when_reply_times_out():
    pipe = rf"\\.\pipe\aura-board-timeout-{uuid4().hex}"
    server = win32pipe.CreateNamedPipe(
        pipe, win32pipe.PIPE_ACCESS_DUPLEX, win32pipe.PIPE_TYPE_BYTE | win32pipe.PIPE_WAIT,
        1, 65536, 65536, 2000, None,
    )
    timed_out = Event()

    def hold_reply():
        try:
            win32pipe.ConnectNamedPipe(server, None)
        except pywintypes.error as exc:
            if exc.winerror != winerror.ERROR_PIPE_CONNECTED:
                raise
        win32file.ReadFile(server, 1024)
        assert timed_out.wait(3)
        win32pipe.DisconnectNamedPipe(server)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            work = pool.submit(hold_reply)
            try:
                with pytest.raises(TargetRuntimeError, match="Bridge response deadline expired") as error:
                    NamedPipeTransport(os.getpid()).exchange(pipe, {"sequence": 1, "op": "deep_dive_board"}, .25)
                assert error.value.code == "input_result_unknown"
            finally:
                timed_out.set()
            work.result(timeout=2)
    finally:
        server.Close()
