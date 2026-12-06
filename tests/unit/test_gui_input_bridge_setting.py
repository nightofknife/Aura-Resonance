"""GUI input bridge opt-in without starting a game or worker process."""

import hashlib
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from packages.aura_game import EmbeddedGameRunner, SubprocessGameRunner
from packages.aura_game import runner as game_runner
from packages.resonance_desktop_host.bridge import RunnerBridge
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.resonance_pc.src.services import input_bridge_service
from plans.resonance_pc.src.services.input_bridge_service import ResonancePcInputBridgeService


@pytest.mark.parametrize("reply,expected", [
    ({"host_state": "loaded", "host_hash": "a" * 64}, "loaded"),
    ({"host_state": "unloaded"}, "unloaded"),
    ({"host_state": "loading"}, "transition"),
    ({"state": "ready"}, "legacy"),
    ({"host_state": "loaded", "host_hash": "invalid"}, "unknown"),
    (TargetRuntimeError("input_bridge_unavailable", "No pipe"), "unavailable"),
])
def test_version_probe_only_queries_existing_host(monkeypatch, tmp_path, reply, expected):
    service = ResonancePcInputBridgeService(config={})
    service._assets = tmp_path
    dll = b"test bundled bridge"
    (tmp_path / input_bridge_service.HOST_DLL).write_bytes(dll)
    client = Mock()
    if isinstance(reply, Exception):
        client.request.side_effect = reply
    else:
        client.request.return_value = {"result": reply}
    new_client = Mock(return_value=client)
    monkeypatch.setattr(input_bridge_service, "BridgeClient", new_client)
    result = service.loaded_version(42)
    assert result["state"] == expected
    new_client.assert_called_once_with(42, record_requests=False)
    client.request.assert_called_once_with("status", timeout=0.5)
    assert service._client is None and service._last_host is None
    if expected == "loaded":
        assert result["host_hash"] == "A" * 64
        assert result["bundled_hash"] == hashlib.sha256(dll).hexdigest().upper()


@pytest.mark.parametrize("bootstrap_abi,expected", [(1, "ready"), (2, "update_available")])
def test_installation_status_does_not_record_or_open_a_task_session(monkeypatch, tmp_path, bootstrap_abi, expected):
    service = ResonancePcInputBridgeService(config={})
    service._assets = tmp_path
    dll = b"test bundled bridge"
    (tmp_path / input_bridge_service.HOST_DLL).write_bytes(dll)
    bundled = hashlib.sha256(dll).hexdigest().upper()
    loaded = "A" * 64 if bootstrap_abi == 2 else bundled
    trust = {"host_abi": 1} if bootstrap_abi == 2 else {"trusted_host_hash": bundled}
    monkeypatch.setattr(service, "_find_bridge_target", lambda: (42, 123))
    client = Mock()
    client.request.return_value = {"result": {
        **trust,
        "bootstrap_abi": bootstrap_abi,
        "host_state": "loaded",
        "state": "ready",
        "host_hash": loaded,
        "capabilities": {"frame_stream": True},
    }}
    new_client = Mock(return_value=client)
    monkeypatch.setattr(input_bridge_service, "BridgeClient", new_client)

    assert service.installation_status() == {
        "state": expected,
        "host_hash": loaded,
        "bundled_hash": bundled,
    }
    new_client.assert_called_once_with(42, record_requests=False)
    client.request.assert_called_once_with("status", timeout=0.5)
    assert service._client is None and service._last_host is None


def test_reinstall_swaps_the_host_and_flushes_its_log_without_acquiring_input(monkeypatch, tmp_path):
    service = ResonancePcInputBridgeService(config={})
    monkeypatch.setattr(service, "_find_bridge_target", lambda: (42, 123))
    monkeypatch.setattr(input_bridge_service, "stage_host", lambda _assets, _cache, *, approved_hash: approved_hash)
    client = Mock()
    base_status = {
        "bootstrap_abi": 1,
        "trusted_host_hash": "B" * 64,
        "cache_root": str(tmp_path),
        "state": "ready",
        "capabilities": {"frame_stream": True},
    }
    client.request.side_effect = [
        {"result": {**base_status, "host_state": "loaded", "host_instance": 1, "host_hash": "B" * 64}},
        {"result": {}},
        {"result": {**base_status, "host_state": "unloaded"}},
        {"result": {"host_instance": 2}},
        {"result": {**base_status, "host_state": "loaded", "host_instance": 2, "host_hash": "B" * 64}},
    ]
    new_client = Mock(return_value=client)
    monkeypatch.setattr(input_bridge_service, "BridgeClient", new_client)

    assert service.reinstall() == {"state": "ready", "host_hash": "B" * 64, "bundled_hash": "B" * 64}
    new_client.assert_called_once_with(42)
    assert [args.args for args in client.request.call_args_list] == [
        ("status",), ("unload_host", {"host_instance": 1}), ("status",),
        ("prepare_host", {"host_hash": "B" * 64}), ("status",),
    ]
    client.flush_request_log.assert_called_once_with()
    assert service._client is None and service._last_host is None


def test_target_status_and_input_bridge_status_use_separate_services(monkeypatch):
    target = {"pid": 42}
    version = {"state": "ready", "host_hash": "A" * 64, "bundled_hash": "B" * 64}
    runtime = SimpleNamespace(target_summary=lambda: target, self_check=lambda: {})
    bridge = SimpleNamespace(installation_status=Mock(return_value=version))
    lookup = Mock(side_effect={
        "target_runtime": runtime,
        "plans/resonance_pc/resonance_pc_input_bridge": bridge,
    }.__getitem__)
    runner = EmbeddedGameRunner()
    monkeypatch.setattr(runner, "_ensure_running_runtime", Mock())
    monkeypatch.setattr(game_runner.service_registry, "get_service_instance", lookup)

    payload = runner.target_status(game_name="resonance_pc")
    assert payload["target"] == target
    assert "input_bridge" not in payload
    lookup.assert_called_once_with("target_runtime")
    bridge.installation_status.assert_not_called()

    assert runner.input_bridge_status() == version
    lookup.assert_called_with("plans/resonance_pc/resonance_pc_input_bridge")
    bridge.installation_status.assert_called_once_with()


def test_runner_explicit_opt_in_rebuilds_only_between_tasks():
    bridge = RunnerBridge(runner_factory=lambda: SubprocessGameRunner(env_overrides={"AURA_GUI_INPUT_BRIDGE": "1"}))
    first = bridge._runner_instance()
    assert first.env_overrides["AURA_GUI_INPUT_BRIDGE"] == "0"
    first.close = Mock()
    bridge.set_input_bridge_enabled(True)
    assert bridge._runner_instance() is first
    first.close.assert_not_called()
    second = bridge._task_runner_instance()
    first.close.assert_called_once()
    assert second is not first
    assert second.env_overrides["AURA_GUI_INPUT_BRIDGE"] == "1"
    assert bridge._task_runner_instance() is second
    second.close = Mock()
    bridge.set_input_bridge_enabled(False)
    third = bridge._task_runner_instance()
    second.close.assert_called_once()
    assert third.env_overrides["AURA_GUI_INPUT_BRIDGE"] == "0"
    third.close()


def test_target_refresh_keeps_the_active_worker_and_applies_the_saved_path_when_idle():
    first = SubprocessGameRunner()
    second = SubprocessGameRunner()
    first.close = Mock()
    first.target_status = Mock(return_value={"ok": True, "target": {"pid": 10}})
    second.target_status = Mock(side_effect=RuntimeError("指定窗口未启动"))
    bridge = RunnerBridge(runner_factory=Mock(side_effect=[first, second]))
    statuses = []
    bridge.on("targetStatusChanged", statuses.append)
    selected = r"D:\Games\自动化\雷索纳斯.exe"
    assert bridge._runner_instance().env_overrides["AURA_GUI_TARGET_EXE"] == ""

    bridge._set_busy(True)
    bridge.set_target_executable_path(selected)
    bridge.refresh_target()
    assert statuses[-1]["target_executable_path"] == ""
    assert statuses[-1]["target"]["pid"] == 10
    first.close.assert_not_called()

    bridge._set_busy(False)
    bridge.refresh_target()
    first.close.assert_called_once()
    assert second.env_overrides["AURA_GUI_TARGET_EXE"] == selected
    assert not statuses[-1]["ok"]
    assert statuses[-1]["target_executable_path"] == selected
    second.close()


@pytest.mark.parametrize("config,override,expected", [
    ("system", None, False), ("bridge", None, True),
    ("bridge", "0", False), ("system", "1", True),
    ("bridge", "invalid", False),
])
def test_service_gui_override_wins_over_plan_config(monkeypatch, config, override, expected):
    if override is None:
        monkeypatch.delenv("AURA_GUI_INPUT_BRIDGE", raising=False)
    else:
        monkeypatch.setenv("AURA_GUI_INPUT_BRIDGE", override)
    screen = SimpleNamespace(target_runtime=SimpleNamespace(config={"resonance_pc.input.mode": config}))
    service = ResonancePcInputBridgeService(screen)
    assert service.enabled is expected
