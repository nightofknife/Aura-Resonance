"""Keep a configured PC client separate from other running game instances."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from packages.aura_core.context.plan import current_plan_name
from packages.aura_core.utils.exceptions import StopTaskException
from packages.aura_game.executable_locator import windows_executable_paths_match
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.aura_base.src.platform.runtime_config import resolve_runtime_config
from plans.aura_base.src.platform.windows import window_selector as windows
from plans.aura_base.src.services.process_manager_service import ProcessManagerService
from plans.resonance_pc.src.actions import game_startup_pc_actions as lifecycle


SELECTED_EXE = r"C:\Games\Script\Resonance Alt.exe"
MANUAL_EXE = r"C:\Games\Manual\雷索纳斯.exe"
WINDOW_FILTERS = {
    "process_name": "雷索纳斯.exe",
    "title": "雷索纳斯",
    "title_exact": True,
    "class_name": "UnityWndClass",
    "class_exact": True,
    "prefer_largest_client_area": True,
    "prefer_newest_process": True,
}
CONFIG = {"runtime": {"provider": "windows", "target": WINDOW_FILTERS}}


@pytest.fixture
def selected_path(monkeypatch):
    monkeypatch.setenv("AURA_GUI_TARGET_EXE", "C:/Games/Sandbox/../SCRIPT/Resonance Alt.exe")
    token = current_plan_name.set("resonance_pc")
    try:
        yield r"C:\Games\SCRIPT\Resonance Alt.exe"
    finally:
        current_plan_name.reset(token)


def game_window(pid, executable, process_name, *, foreground=False):
    return windows.WindowCandidate(
        hwnd=100 + pid,
        pid=pid,
        process_name=process_name,
        exe_path=executable,
        title="雷索纳斯",
        class_name="UnityWndClass",
        visible=True,
        enabled=True,
        is_child=False,
        parent_hwnd=None,
        foreground=foreground,
        client_rect=(0, 0, 1280, 720),
        client_rect_screen=None,
        window_rect_screen=None,
        monitor_index=None,
        process_create_time=float(pid),
    )


def test_explicit_executable_wins_against_foreground_and_keeps_game_filters(selected_path, monkeypatch):
    selected = game_window(1, SELECTED_EXE, "Resonance Alt.exe")
    manual = game_window(2, MANUAL_EXE, "雷索纳斯.exe", foreground=True)
    same_title_other_class = replace(selected, hwnd=77, class_name="LauncherWndClass")
    similar_path = replace(selected, hwnd=78, pid=3, exe_path=r"C:\Games\Script-extra\Resonance Alt.exe")
    defaults = dict(WINDOW_FILTERS, hwnd=manual.hwnd, pid=manual.pid, exe_path_contains="Manual")
    configuration = {"runtime": {"provider": "windows", "target": defaults}}
    config = resolve_runtime_config(configuration).target

    assert config.exe_path_exact == selected_path
    assert config.pid is None and config.hwnd is None
    monkeypatch.setattr(windows, "list_window_candidates", lambda _: [manual, same_title_other_class, similar_path, selected])
    assert windows.resolve_window_candidate(config) == selected

    monkeypatch.setattr(windows, "list_window_candidates", lambda _: [manual, same_title_other_class, similar_path])
    with pytest.raises(TargetRuntimeError, match="selected executable") as error:
        windows.resolve_window_candidate(config)
    assert error.value.code == "window_not_found"


def test_same_selected_path_on_multiple_processes_is_ambiguous(selected_path, monkeypatch):
    first = game_window(1, SELECTED_EXE, "Resonance Alt.exe", foreground=True)
    second = game_window(2, SELECTED_EXE.lower(), "Resonance Alt.exe")
    monkeypatch.setattr(windows, "list_window_candidates", lambda _: [first, second])

    with pytest.raises(TargetRuntimeError, match="Multiple game processes") as error:
        windows.resolve_window_candidate(resolve_runtime_config(CONFIG).target)
    assert error.value.code == "window_target_ambiguous"


def test_worker_override_is_restricted_to_resonance_pc(selected_path):
    token = current_plan_name.set("another_pc_plan")
    try:
        config = resolve_runtime_config(CONFIG).target
        assert config.exe_path_exact is None
        assert config.process_name == "雷索纳斯.exe"
    finally:
        current_plan_name.reset(token)


def test_generic_exact_path_is_a_valid_process_selector():
    config = {"runtime": {"provider": "windows", "target": {"exe_path_exact": SELECTED_EXE}}}
    runtime = resolve_runtime_config(config)
    assert runtime.target.mode == "process"
    assert runtime.target.exe_path_exact == SELECTED_EXE
    assert windows_executable_paths_match(r"\\?\C:\Games\SCRIPT\Resonance Alt.exe", SELECTED_EXE)
    assert windows_executable_paths_match(r"\\?\UNC\Host\Share\Game.EXE", r"\\host\share\game.exe")


@pytest.mark.parametrize("value", [r"Game.exe", r"\Game.exe", "D:Game.exe", r"D:\Game.exe:other.exe", r"D:\Game?.exe"])
def test_invalid_exact_path_stops_resolution(selected_path, monkeypatch, value):
    monkeypatch.setenv("AURA_GUI_TARGET_EXE", value)
    with pytest.raises(TargetRuntimeError, match="fully qualified"):
        resolve_runtime_config(CONFIG)


def test_closing_missing_selected_game_leaves_manual_instance_alone(selected_path, monkeypatch):
    diagnostics = Mock()
    diagnostics.resolve_target_preview.side_effect = TargetRuntimeError("window_not_found", "unavailable")
    manual = SimpleNamespace(info={"pid": 2, "exe": MANUAL_EXE, "name": "雷索纳斯.exe", "create_time": 2})
    monkeypatch.setattr(lifecycle.psutil, "process_iter", lambda _: [manual])
    process, post_message = Mock(), Mock()
    monkeypatch.setattr(lifecycle.psutil, "Process", process)
    monkeypatch.setattr(lifecycle.win32gui, "PostMessage", post_message)

    assert lifecycle.resonance_pc_close_game(windows_diagnostics=diagnostics, config=CONFIG)["status"] == "already_stopped"
    process.assert_not_called()
    post_message.assert_not_called()


@pytest.mark.parametrize(("created_at", "owner_pid"), [(2, 1), (1, 2)])
def test_close_checks_creation_time_and_window_owner(selected_path, monkeypatch, created_at, owner_pid):
    diagnostics = Mock()
    diagnostics.resolve_target_preview.return_value = {
        "target": game_window(1, SELECTED_EXE, "Resonance Alt.exe").to_dict(),
    }
    process = Mock()
    process.exe.return_value = SELECTED_EXE
    process.create_time.return_value = created_at
    process.is_running.return_value = True
    post_message = Mock()
    monkeypatch.setattr(lifecycle.psutil, "Process", Mock(return_value=process))
    monkeypatch.setattr(lifecycle.win32gui, "IsWindow", lambda _: True)
    monkeypatch.setattr(lifecycle.win32process, "GetWindowThreadProcessId", lambda _: (52, owner_pid))
    monkeypatch.setattr(lifecycle.win32gui, "PostMessage", post_message)

    with pytest.raises(StopTaskException, match="变化"):
        lifecycle.resonance_pc_close_game(windows_diagnostics=diagnostics, config=CONFIG)
    post_message.assert_not_called()
    process.terminate.assert_not_called()


def test_startup_launches_selected_path_instead_of_manual_instance(selected_path, monkeypatch):
    window = game_window(1, SELECTED_EXE, "Resonance Alt.exe")
    diagnostics = Mock()
    diagnostics.resolve_target_preview.side_effect = [
        TargetRuntimeError("window_not_found", "unavailable"), {"target": window.to_dict()},
    ]
    manual = SimpleNamespace(info={"pid": 2, "exe": MANUAL_EXE, "name": "雷索纳斯.exe", "create_time": 2})
    monkeypatch.setattr(lifecycle.psutil, "process_iter", lambda _: [manual])
    monkeypatch.setattr(lifecycle.Path, "is_file", lambda _: True)
    monkeypatch.setattr(lifecycle, "resonance_pc_require_client_resolution", Mock(return_value={}))
    monkeypatch.setattr(lifecycle, "_detect_state", Mock(return_value={"state": "main", "main": True}))
    manager = Mock()
    manager.start_process.return_value = {"status": "success", "pid": window.pid}

    result = lifecycle.resonance_pc_enter_main(
        executable_path=MANUAL_EXE,
        windows_diagnostics=diagnostics,
        process_manager=manager,
        app=Mock(),
        ocr=Mock(),
        config=CONFIG,
    )

    assert result["pid"] == window.pid and result["launched"]
    manager.start_process.assert_called_once_with(
        identifier="resonance_pc", executable_path=selected_path, cwd=r"C:\Games\SCRIPT", strict_executable=True
    )


def test_strict_start_does_not_reuse_or_follow_manual_process(monkeypatch):
    config = Mock()
    config.get.side_effect = lambda key, default=None: ["--option"] if key == "apps.resonance_pc.args" else default
    manager = ProcessManagerService(config, Mock())
    manager._loaded = True
    manager._records["resonance_pc"] = SimpleNamespace(pid=2, executable=MANUAL_EXE)
    monkeypatch.setattr(manager, "_pid_alive", Mock(return_value=True))
    spawn = Mock(return_value=SimpleNamespace(pid=1))
    follow = Mock(return_value=SimpleNamespace(pid=2))
    monkeypatch.setattr(manager, "_spawn_detached", spawn)
    monkeypatch.setattr(manager, "_maybe_follow_successor", follow)
    monkeypatch.setattr(manager, "_persist", Mock())

    result = manager.start_process("resonance_pc", SELECTED_EXE, strict_executable=True)
    assert result == {"status": "success", "pid": 1}
    spawn.assert_called_once_with(SELECTED_EXE, ["--option"], None, None)
    follow.assert_not_called()
    assert manager._records["resonance_pc"].pid == 2
