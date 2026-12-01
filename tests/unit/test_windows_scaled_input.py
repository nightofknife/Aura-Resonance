from types import SimpleNamespace

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.aura_base.src.platform.runtime_config import RuntimeWindowSpecConfig
from plans.aura_base.src.platform.windows import input_backends as inputs
from plans.aura_base.src.platform.windows import window_geometry, window_spec


def scaled_target(screen_size=(1600, 900)):
    return SimpleNamespace(
        hwnd=123, binding=SimpleNamespace(class_name="UnityWndClass"),
        get_client_rect=lambda: (0, 0, 1280, 720),
        get_client_rect_screen=lambda: (-1800, 100, *screen_size),
        get_window_rect_screen=lambda: (-1810, 60, screen_size[0] + 20, screen_size[1] + 50),
    )


@pytest.mark.parametrize(("screen_size", "point", "destination"), [
    ((1280, 720), (640, 360), (-1160, 460)),
    ((1600, 900), (640, 360), (-1000, 550)),
    ((1920, 1080), (1279, 719), (119, 1179)),
    ((960, 540), (1279, 719), (-841, 639)),
])
def test_sendinput_maps_game_point_to_displayed_pixels(monkeypatch, screen_size, point, destination):
    backend = inputs.WindowsSendInputBackend(scaled_target(screen_size), {
        "focus_before_input": False, "allow_integrity_mismatch": True,
    })
    positions = []
    monkeypatch.setattr(inputs.win32api, "GetCursorPos", lambda: (0, 0))
    monkeypatch.setattr(inputs.win32api, "SetCursorPos", positions.append)
    backend.move_to(*point, duration=0.0)
    assert positions == [destination]
    assert backend.self_check()["cursor_position"] == list(point)


def test_window_message_click_stays_in_game_coordinates(monkeypatch):
    backend = inputs.WindowsWindowMessageInputBackend(scaled_target(), {
        "allow_integrity_mismatch": True, "click_post_delay_ms": 0,
    })
    messages = []
    monkeypatch.setattr(inputs, "_send_window_message", lambda *args: messages.append(args))
    backend.click(640, 360)
    assert [arguments[1] for arguments in messages] == [
        inputs.win32con.WM_MOUSEMOVE, inputs.win32con.WM_LBUTTONDOWN, inputs.win32con.WM_LBUTTONUP,
    ]
    assert all(arguments[3] == inputs.win32api.MAKELONG(640, 360) for arguments in messages)


def test_window_message_wheel_uses_recipient_screen_coordinates(monkeypatch):
    backend = inputs.WindowsWindowMessageInputBackend(scaled_target(), {"allow_integrity_mismatch": True})
    messages = []
    monkeypatch.setattr(inputs.win32gui, "ClientToScreen", lambda hwnd, point: (point[0] - 1400, point[1] + 80))
    monkeypatch.setattr(inputs, "_send_window_message", lambda *args: messages.append(args))
    backend.scroll(1)
    assert messages[0][1] == inputs.win32con.WM_MOUSEWHEEL
    assert messages[0][3] == inputs.win32api.MAKELONG(-760, 440)


def test_window_spec_sizes_physical_frame_with_scaled_borders(monkeypatch):
    calls = []
    monkeypatch.setattr(window_spec.win32gui, "SetWindowPos", lambda *args: calls.append(args))
    target = scaled_target()
    window_spec.apply_window_spec(target, RuntimeWindowSpecConfig(mode="try_resize_then_verify", client_size=(960, 540)))
    assert calls == [(123, None, 0, 0, 1220, 725, window_spec.win32con.SWP_NOMOVE | window_spec.win32con.SWP_NOZORDER)]


def test_scaled_position_preflight_checks_physical_client_extent(monkeypatch):
    target = scaled_target()
    target.config = SimpleNamespace(require_visible=True, visibility_recovery=SimpleNamespace(enabled=True))
    monkeypatch.setattr(window_geometry.win32api, "EnumDisplayMonitors", lambda: [(1, None, None)])
    monkeypatch.setattr(window_geometry.win32api, "GetMonitorInfo", lambda handle: {"Monitor": (0, 0, 1920, 1080)})
    spec = RuntimeWindowSpecConfig(mode="try_resize_then_verify", position=(400, 0), client_size=(1280, 720))
    with pytest.raises(TargetRuntimeError) as error:
        window_geometry.validate_window_position(target, spec)
    assert error.value.code == "window_position_spec_conflict"
