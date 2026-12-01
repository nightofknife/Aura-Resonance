"""Window selection and capture must agree on native and desktop pixel geometry."""
import ctypes
from dataclasses import dataclass

import pytest
import win32con
import win32gui

from plans.aura_base.src.platform.runtime_config import RuntimeTargetConfig
from plans.aura_base.src.platform.windows import dpi, window_selector
from plans.aura_base.src.platform.windows.capture_backends import _get_dwm_extended_frame_bounds
from plans.aura_base.src.platform.windows.window_target import WindowBinding, WindowTarget


UNAWARE = -1
SYSTEM = -2
PER_MONITOR = -4
HWND = 123


@dataclass
class Desktop:
    """A 120-DPI system and a movable 1280x720 game window."""

    caller: int = SYSTEM
    game: int = UNAWARE
    monitor_dpi: int = 96
    origin: tuple[int, int] = (96, 48)

    def effective_dpi(self, context):
        return {UNAWARE: 96, SYSTEM: 120}.get(context, self.monitor_dpi)

    def set_thread_context(self, context):
        previous, self.caller = self.caller, context
        return previous

    def client_rect(self, hwnd):
        ratio = self.effective_dpi(self.caller) / self.effective_dpi(self.game)
        return (0, 0, round(1280 * ratio), round(720 * ratio))

    def client_to_screen(self, hwnd, point):
        ratio = self.effective_dpi(self.caller) / self.monitor_dpi
        return (round(self.origin[0] * ratio) + point[0],
                round(self.origin[1] * ratio) + point[1])

    def window_rect(self, hwnd):
        x, y = self.client_to_screen(hwnd, (0, 0))
        _, _, width, height = self.client_rect(hwnd)
        return (x - 8, y - 30, x + width + 8, y + height + 8)


@pytest.fixture
def desktop(monkeypatch):
    state = Desktop()
    monkeypatch.setattr(dpi, "_set_thread_context", state.set_thread_context)
    monkeypatch.setattr(dpi, "_get_window_context", lambda hwnd: state.game)
    monkeypatch.setattr(win32gui, "GetClientRect", state.client_rect)
    monkeypatch.setattr(win32gui, "ClientToScreen", state.client_to_screen)
    monkeypatch.setattr(win32gui, "GetWindowRect", state.window_rect)
    monkeypatch.setattr(win32gui, "IsWindow", lambda hwnd: hwnd == HWND)
    monkeypatch.setattr(win32gui, "IsWindowVisible", lambda hwnd: True)
    monkeypatch.setattr(win32gui, "IsWindowEnabled", lambda hwnd: True)
    monkeypatch.setattr(win32gui, "GetParent", lambda hwnd: 0)
    monkeypatch.setattr(win32gui, "GetWindowText", lambda hwnd: "game")
    monkeypatch.setattr(win32gui, "GetClassName", lambda hwnd: "test")
    monkeypatch.setattr(win32gui, "GetForegroundWindow", lambda: HWND)
    monkeypatch.setattr(window_selector.win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 0))
    monkeypatch.setattr(window_selector, "_safe_monitor_index", lambda hwnd: 0)
    return state


@pytest.fixture
def target():
    config = RuntimeTargetConfig(mode="hwnd", hwnd=HWND, client_size_exact=(1280, 720))
    binding = WindowBinding(HWND, "hwnd", None, None, None, "game", "test")
    return WindowTarget(config, binding)


@pytest.mark.parametrize(("game", "monitor_dpi", "physical_size"), [
    (PER_MONITOR, 96, (1280, 720)),
    (PER_MONITOR, 120, (1280, 720)),
    (PER_MONITOR, 144, (1280, 720)),
    (UNAWARE, 96, (1280, 720)),
    (UNAWARE, 120, (1600, 900)),
    (UNAWARE, 144, (1920, 1080)),
    (SYSTEM, 144, (1536, 864)),
])
def test_selector_and_target_share_native_and_physical_bounds(desktop, target, game, monitor_dpi, physical_size):
    desktop.game = game
    desktop.monitor_dpi = monitor_dpi
    desktop.origin = (-2400, 120)
    width, height = physical_size

    candidate = window_selector.resolve_window_candidate(target.config)
    assert target.get_client_rect() == candidate.client_rect == (0, 0, 1280, 720)
    assert target.get_client_rect_screen() == candidate.client_rect_screen == (-2400, 120, width, height)
    assert target.get_window_rect_screen() == candidate.window_rect_screen == (-2408, 90, width + 16, height + 38)
    assert desktop.caller == SYSTEM


def test_moving_between_monitors_recomputes_bounds_for_existing_binding(desktop, target):
    assert target.get_client_rect_screen() == (96, 48, 1280, 720)
    desktop.origin = (-2200, 180)
    desktop.monitor_dpi = 144
    assert target.get_client_rect_screen() == (-2200, 180, 1920, 1080)
    assert target.get_client_rect() == (0, 0, 1280, 720)
    assert desktop.caller == SYSTEM


def test_failed_native_window_query_restores_nested_thread_context(desktop, target, monkeypatch):
    def lost_window(hwnd):
        assert desktop.caller == UNAWARE
        raise OSError("test window disappeared")

    monkeypatch.setattr(win32gui, "GetClientRect", lost_window)
    with dpi.physical_pixel_context():
        with pytest.raises(OSError, match="test window disappeared"):
            target.get_client_rect()
        assert desktop.caller == PER_MONITOR
    assert desktop.caller == SYSTEM


def test_older_windows_uses_per_monitor_v1_when_v2_is_unavailable(desktop, monkeypatch):
    def change_if_supported(context):
        return None if context == PER_MONITOR else desktop.set_thread_context(context)

    monkeypatch.setattr(dpi, "_set_thread_context", change_if_supported)
    with dpi.physical_pixel_context():
        assert desktop.caller == -3
    assert desktop.caller == SYSTEM


def test_physical_reads_restore_real_windows_thread_awareness():
    user32 = ctypes.WinDLL("user32")
    if not hasattr(user32, "SetThreadDpiAwarenessContext"):
        pytest.skip("This version of Windows does not support thread DPI contexts.")
    change = user32.SetThreadDpiAwarenessContext
    change.argtypes = [ctypes.c_void_p]
    change.restype = ctypes.c_void_p
    current = user32.GetThreadDpiAwarenessContext
    current.restype = ctypes.c_void_p
    awareness = user32.GetAwarenessFromDpiAwarenessContext
    awareness.argtypes = [ctypes.c_void_p]
    previous = change(UNAWARE)
    assert previous
    try:
        assert awareness(current()) == 0
        with dpi.physical_pixel_context():
            assert awareness(current()) == 2
        assert awareness(current()) == 0
    finally:
        assert change(previous)


def test_real_bitmap_scaled_client_matches_compositor_bounds():
    if dpi._set_thread_context is None:
        pytest.skip("Thread DPI contexts are unavailable.")
    previous = dpi._set_thread_context(UNAWARE)
    assert previous
    hwnd = None
    try:
        # No border: DWM's independent physical frame bounds are also the client
        # bounds. On a scaled display this 80x60 window is bitmap-stretched.
        hwnd = win32gui.CreateWindowEx(
            win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE,
            "STATIC", "Aura DPI test", win32con.WS_POPUP,
            40, 40, 80, 60, 0, 0, 0, None,
        )
        win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
        dwm_bounds = _get_dwm_extended_frame_bounds(hwnd)
        if dwm_bounds is None:
            pytest.skip("DWM did not provide compositor bounds for the test window.")
        with dpi.physical_pixel_context():
            assert dpi.native_client_rect(hwnd) == (0, 0, 80, 60)
        assert dpi.physical_client_rect(hwnd) == dwm_bounds
    finally:
        if hwnd:
            win32gui.DestroyWindow(hwnd)
        dpi._set_thread_context(previous)
