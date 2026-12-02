"""The desktop host applies saved game targets only between runs."""

import pytest

from packages.resonance_desktop_host.host import DesktopHost
from packages.resonance_desktop_host.bridge import RunnerBridge


def test_host_persists_and_applies_game_target(tmp_path, monkeypatch, desktop_loop):
    selected_paths = []
    refreshes = []
    monkeypatch.setattr(RunnerBridge, "set_target_executable_path", lambda _, path: selected_paths.append(path))
    monkeypatch.setattr(RunnerBridge, "refresh_target", lambda bridge: refreshes.append(bridge))

    host = DesktopHost(tmp_path, lambda _: None, loop=desktop_loop)
    assert selected_paths == [""]
    assert host._settings.get("game")["target_executable_path"] == ""

    target = str(tmp_path / "SecondClient.exe")
    args = {"section": "settings", "value": {"target_executable_path": target}}
    assert host._save_config(args)["value"]["target_executable_path"] == target
    assert selected_paths == ["", target]
    assert refreshes == [host._bridge]

    reopened = DesktopHost(tmp_path, lambda _: None, loop=desktop_loop)
    assert selected_paths == ["", target, target]
    assert reopened._settings.get("game")["target_executable_path"] == target

    clear = {"section": "game", "value": {"target_executable_path": ""}}
    reopened._workflow_active = True
    with pytest.raises(RuntimeError, match="再切换游戏连接目标"):
        reopened._save_config(clear)
    assert reopened._settings.target_executable_path() == target

    reopened._workflow_active = False
    assert reopened._save_config(clear)["value"]["target_executable_path"] == ""
    assert selected_paths == ["", target, target, ""]
    assert refreshes == [host._bridge, reopened._bridge]
