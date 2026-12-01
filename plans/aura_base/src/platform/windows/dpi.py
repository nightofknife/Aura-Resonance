# -*- coding: utf-8 -*-
from __future__ import annotations

import ctypes
import threading
from contextlib import contextmanager
from typing import Any

import win32api
import win32gui


_DPI_LOCK = threading.Lock()
_DPI_INITIALIZED = False
_DPI_MODE: str | None = None
_PER_MONITOR_V2 = -4
_PER_MONITOR = -3


def _context_api(name: str):
    function = getattr(ctypes.windll.user32, name, None)
    if function is not None:
        # DPI_AWARENESS_CONTEXT is an opaque handle, including on Win64.
        function.argtypes = [ctypes.c_void_p]
        function.restype = ctypes.c_void_p
    return function


_set_thread_context = _context_api("SetThreadDpiAwarenessContext")
_get_window_context = _context_api("GetWindowDpiAwarenessContext")


@contextmanager
def physical_pixel_context():
    """Run desktop geometry and pixel operations in per-monitor coordinates."""
    previous = None
    if _set_thread_context is not None:
        # Windows 10 1607 supports per-monitor V1 but not V2.
        previous = _set_thread_context(_PER_MONITOR_V2) or _set_thread_context(_PER_MONITOR)
    if not previous:
        ensure_process_dpi_awareness()
    try:
        yield
    finally:
        if previous:
            _set_thread_context(previous)


@contextmanager
def window_pixel_context(hwnd: int):
    """Use the coordinate space in which the target renders and handles input."""
    context = _get_window_context(hwnd) if _get_window_context is not None else None
    previous = _set_thread_context(context) if context and _set_thread_context is not None else None
    if not previous:
        with physical_pixel_context():
            yield
        return
    try:
        yield
    finally:
        _set_thread_context(previous)


def native_client_rect(hwnd: int) -> tuple[int, int, int, int]:
    with window_pixel_context(hwnd):
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        return 0, 0, max(right - left, 0), max(bottom - top, 0)


def physical_client_rect(hwnd: int) -> tuple[int, int, int, int]:
    with physical_pixel_context():
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        left, top = win32gui.ClientToScreen(hwnd, (left, top))
        right, bottom = win32gui.ClientToScreen(hwnd, (right, bottom))
        return left, top, max(right - left, 0), max(bottom - top, 0)


def physical_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    with physical_pixel_context():
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        return left, top, right - left, bottom - top


def ensure_process_dpi_awareness() -> dict[str, Any]:
    global _DPI_INITIALIZED, _DPI_MODE
    with _DPI_LOCK:
        if _DPI_INITIALIZED:
            return {"ok": _DPI_MODE not in {"unknown", "unaware"}, "mode": _DPI_MODE, "already_initialized": True}

        user32 = getattr(ctypes.windll, "user32", None)
        shcore = getattr(ctypes.windll, "shcore", None)

        # Prefer Per-Monitor V2 on modern Windows.
        awareness_context = ctypes.c_void_p(_PER_MONITOR_V2)
        set_context = getattr(user32, "SetProcessDpiAwarenessContext", None) if user32 else None
        if callable(set_context):
            try:
                if bool(set_context(awareness_context)):
                    _DPI_INITIALIZED = True
                    _DPI_MODE = "per_monitor_v2"
                    return {"ok": True, "mode": _DPI_MODE, "already_initialized": False}
            except Exception:
                pass

        set_awareness = getattr(shcore, "SetProcessDpiAwareness", None) if shcore else None
        if callable(set_awareness):
            try:
                result = int(set_awareness(2))
                if result == 0:
                    _DPI_INITIALIZED = True
                    _DPI_MODE = "per_monitor"
                    return {"ok": True, "mode": _DPI_MODE, "already_initialized": False}
                if result == -2147024891:  # E_ACCESSDENIED: the host chose the process default.
                    mode = ctypes.c_int()
                    read_mode = shcore.GetProcessDpiAwareness(None, ctypes.byref(mode))
                    modes = {0: "unaware", 1: "system", 2: "per_monitor"}
                    _DPI_MODE = modes.get(mode.value, "unknown") if read_mode == 0 else "unknown"
                    _DPI_INITIALIZED = True
                    return {"ok": _DPI_MODE not in {"unknown", "unaware"}, "mode": _DPI_MODE, "already_initialized": True}
            except Exception:
                pass

        set_legacy = getattr(user32, "SetProcessDPIAware", None) if user32 else None
        if callable(set_legacy):
            try:
                if bool(set_legacy()):
                    _DPI_INITIALIZED = True
                    _DPI_MODE = "system"
                    return {"ok": True, "mode": _DPI_MODE, "already_initialized": False}
            except Exception:
                pass

        _DPI_INITIALIZED = True
        _DPI_MODE = "unknown"
        return {"ok": False, "mode": _DPI_MODE, "already_initialized": False}


def get_window_dpi(hwnd: int) -> int:
    user32 = getattr(ctypes.windll, "user32", None)
    get_dpi = getattr(user32, "GetDpiForWindow", None) if user32 else None
    if callable(get_dpi):
        try:
            value = int(get_dpi(ctypes.c_void_p(int(hwnd))))
            if value > 0:
                return value
        except Exception:
            pass
    return 96


def get_window_scale_factor(hwnd: int) -> float:
    return float(get_window_dpi(hwnd)) / 96.0


def get_monitor_scale_factor(monitor_index: int | None = None) -> float:
    monitors = win32api.EnumDisplayMonitors()
    if not monitors:
        return 1.0
    index = 0 if monitor_index is None else max(int(monitor_index), 0)
    if index >= len(monitors):
        index = 0
    monitor_handle = monitors[index][0]
    shcore = getattr(ctypes.windll, "shcore", None)
    get_scale = getattr(shcore, "GetScaleFactorForMonitor", None) if shcore else None
    if callable(get_scale):
        scale = ctypes.c_int()
        try:
            result = int(get_scale(ctypes.c_void_p(int(monitor_handle)), ctypes.byref(scale)))
            if result == 0 and int(scale.value) > 0:
                return float(scale.value) / 100.0
        except Exception:
            pass
    return 1.0
