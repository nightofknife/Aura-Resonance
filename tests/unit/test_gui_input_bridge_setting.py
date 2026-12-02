"""GUI input bridge opt-in without starting a game or worker process."""

import hashlib
import os
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from packages.aura_game import EmbeddedGameRunner, SubprocessGameRunner
from packages.aura_game import runner as game_runner
from packages.resonance_gui.bridge import RunnerBridge
from packages.resonance_gui.config_repository import ResonanceConfigRepository
from packages.resonance_gui.main_window import ResonanceMainWindow
from packages.resonance_gui.widgets.settings_hub_page import SettingsHubPage
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.resonance_pc.src.services import input_bridge_service
from plans.resonance_pc.src.services.input_bridge_service import ResonancePcInputBridgeService


@pytest.fixture
def repository(tmp_path):
    app = QApplication.instance() or QApplication(["input-bridge-setting-test"])
    yield ResonanceConfigRepository(QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat))
    app.processEvents()


def test_checkbox_defaults_warning_and_persistence(repository, monkeypatch):
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)
    page = SettingsHubPage(repository)
    changes = []
    page.inputBridgeEnabledChanged.connect(changes.append)
    assert not page.use_input_bridge.isChecked()
    assert page.use_input_bridge.text() == "使用桥接输入器"
    page.use_input_bridge.click()
    warning.assert_called_once_with(
        page,
        "风险提示",
        "有违规风险，自行使用。\n\n"
        "切换后立即保存，下一次桥接任务会自动加载输入器。"
        "如果游戏中仍加载着不支持热更新的旧版桥接器，需要重启游戏一次。",
    )
    assert repository.value("game/use_input_bridge", False) is True
    assert changes == [True]
    restored = SettingsHubPage(repository)
    assert restored.use_input_bridge.isChecked()

    page.use_input_bridge.click()
    page.discard_draft()
    assert repository.value("game/use_input_bridge", True) is False
    assert changes == [True, False]
    assert not page.use_input_bridge.isChecked()
    assert warning.call_count == 1


def test_bridge_toggle_keeps_saved_value_when_immediate_save_fails(repository, monkeypatch):
    page = SettingsHubPage(repository)
    changes = []
    page.inputBridgeEnabledChanged.connect(changes.append)
    monkeypatch.setattr(QMessageBox, "warning", Mock())
    monkeypatch.setattr(repository, "sync_checked", Mock(side_effect=OSError("不可写")))

    page.use_input_bridge.click()

    assert not page.use_input_bridge.isChecked()
    assert repository.value("game/use_input_bridge", True) is False
    assert changes == []
    assert "输入桥接设置保存失败" in page.bridge_feedback.text()


def test_status_box_displays_game_version_and_compares_the_bundle(repository):
    page = SettingsHubPage(repository)
    host, bundle = "A" * 64, "B" * 64
    page.show_input_bridge_status({"state": "ready", "host_hash": host, "bundled_hash": bundle})
    assert page.bridge_status.text() == "桥接器已加载，可用"
    assert page.bridge_loaded_version.text() == "AAAAAAAAAAAA（与本包不同）"
    assert page.bridge_loaded_version.property("status") == "warning"
    assert page.bridge_loaded_version.toolTip() == host
    assert page.bridge_bundled_version.toolTip() == bundle

    page.show_input_bridge_status({"state": "ready", "host_hash": bundle, "bundled_hash": bundle})
    assert page.bridge_loaded_version.text() == "BBBBBBBBBBBB（与本包一致）"
    assert page.bridge_loaded_version.property("status") != "warning"

    page.show_input_bridge_status({"state": "restart_required"})
    assert "请重启游戏" in page.bridge_status.text()
    assert page.bridge_loaded_version.text() == "—"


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


def test_installation_status_does_not_record_or_open_a_task_session(monkeypatch, tmp_path):
    service = ResonancePcInputBridgeService(config={})
    service._assets = tmp_path
    dll = b"test bundled bridge"
    (tmp_path / input_bridge_service.HOST_DLL).write_bytes(dll)
    monkeypatch.setattr(service, "_find_bridge_target", lambda: (42, 123))
    client = Mock()
    client.request.return_value = {"result": {
        "bootstrap_abi": 1,
        "host_state": "loaded",
        "state": "ready",
        "host_hash": "a" * 64,
        "capabilities": {"frame_stream": True},
    }}
    new_client = Mock(return_value=client)
    monkeypatch.setattr(input_bridge_service, "BridgeClient", new_client)

    assert service.installation_status() == {
        "state": "ready",
        "host_hash": "A" * 64,
        "bundled_hash": hashlib.sha256(dll).hexdigest().upper(),
    }
    new_client.assert_called_once_with(42, record_requests=False)
    client.request.assert_called_once_with("status", timeout=0.5)
    assert service._client is None and service._last_host is None


def test_reinstall_swaps_the_host_and_flushes_its_log_without_acquiring_input(monkeypatch, tmp_path):
    service = ResonancePcInputBridgeService(config={})
    monkeypatch.setattr(service, "_find_bridge_target", lambda: (42, 123))
    monkeypatch.setattr(input_bridge_service, "stage_host", lambda _assets, _cache: "B" * 64)
    client = Mock()
    base_status = {
        "bootstrap_abi": 1,
        "cache_root": str(tmp_path),
        "state": "ready",
        "capabilities": {"frame_stream": True},
    }
    client.request.side_effect = [
        {"result": {**base_status, "host_state": "loaded", "host_instance": 1, "host_hash": "A" * 64}},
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


def test_settings_polls_bridge_while_visible_and_reports_reinstall(repository):
    version = {"state": "ready", "host_hash": "A" * 64, "bundled_hash": "A" * 64}
    runner = SimpleNamespace(
        input_bridge_status=Mock(return_value=version),
        reinstall_input_bridge=Mock(return_value=version),
        target_status=Mock(),
    )
    worker = RunnerBridge(runner_factory=lambda: runner)
    page = SettingsHubPage(repository)
    page.inputBridgeStatusRequested.connect(worker.refresh_input_bridge)
    page.inputBridgeReinstallRequested.connect(worker.reinstall_input_bridge)
    worker.inputBridgeStatusChanged.connect(page.show_input_bridge_status)
    worker.inputBridgeReinstallFinished.connect(page.finish_input_bridge_reinstall)
    try:
        page.show()
        QApplication.processEvents()
        runner.input_bridge_status.assert_called_once_with()
        assert page._bridge_refresh_timer.isActive()
        assert page.bridge_loaded_version.text() == "AAAAAAAAAAAA（与本包一致）"

        worker._busy = True
        page.bridge_reinstall_button.click()
        runner.reinstall_input_bridge.assert_not_called()
        assert "请先停止" in page.bridge_feedback.text()

        worker._busy = False
        page.bridge_reinstall_button.click()
        runner.reinstall_input_bridge.assert_called_once_with()
        assert "已加载本包" in page.bridge_feedback.text()
        assert page.bridge_refresh_button.isEnabled()
        runner.target_status.assert_not_called()

        page.hide()
        assert not page._bridge_refresh_timer.isActive()
        page._refresh_input_bridge()
        runner.input_bridge_status.assert_called_once_with()
    finally:
        page.close()
        page.deleteLater()
        QCoreApplication.sendPostedEvents(page, QEvent.Type.DeferredDelete)
        worker.deleteLater()
        QCoreApplication.sendPostedEvents(worker, QEvent.Type.DeferredDelete)


def test_main_window_sync_locks_during_work(repository, monkeypatch):
    monkeypatch.setattr(ResonanceMainWindow, "_wire_bridge", lambda self: None)
    window = ResonanceMainWindow(settings=repository, initialize_on_startup=False, update_checker=lambda: "")
    try:
        received = []
        window.requestInputBridgeEnabled.connect(received.append)
        window._sync_input_bridge_setting()
        assert received == [False]
        repository.set_value("game/use_input_bridge", "true")
        window._sync_input_bridge_setting()
        assert received[-1] is True
        for flag in ("_busy", "_workflow_active"):
            setattr(window, flag, True)
            count = len(received)
            window._sync_input_bridge_setting()
            assert not window.settings_page.use_input_bridge.isEnabled()
            assert len(received) == count
            setattr(window, flag, False)
            window._sync_input_bridge_setting()
            assert window.settings_page.use_input_bridge.isEnabled()
    finally:
        window._close_ready = True
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)


def test_runner_explicit_opt_in_rebuilds_only_between_tasks(repository):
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


def test_target_refresh_keeps_the_active_worker_and_applies_the_saved_path_when_idle(repository):
    first = SubprocessGameRunner()
    second = SubprocessGameRunner()
    first.close = Mock()
    first.target_status = Mock(return_value={"ok": True, "target": {"pid": 10}})
    second.target_status = Mock(side_effect=RuntimeError("指定窗口未启动"))
    bridge = RunnerBridge(runner_factory=Mock(side_effect=[first, second]))
    statuses = []
    bridge.targetStatusChanged.connect(statuses.append)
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
