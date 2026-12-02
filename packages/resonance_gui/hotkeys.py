"""Validated, thread-scoped Windows global hotkeys with rollback on conflicts."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from itertools import count
import sys
import weakref
from typing import Protocol

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, QThread, Qt, Signal
from packages.resonance_desktop.hotkeys import MOD_ALT, MOD_CONTROL, MOD_SHIFT, shortcut_spec as _shortcut_spec, validate_hotkeys

MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
_IDS = count(0x6000, 2)
_MODIFIER_KEYS = {Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_Shift, Qt.Key.Key_Meta,
                  Qt.Key.Key_AltGr, Qt.Key.Key_Super_L, Qt.Key.Key_Super_R}


class HotkeyBackend(Protocol):
    """Injected backends never need to call the real Windows registry API."""

    def register(self, hotkey_id: int, modifiers: int, virtual_key: int) -> bool: ...
    def unregister(self, hotkey_id: int) -> bool: ...


class WindowsHotkeyBackend:
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise OSError("全局快捷键仅支持 Windows")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        self._user32.RegisterHotKey.restype = wintypes.BOOL
        self._user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user32.UnregisterHotKey.restype = wintypes.BOOL
        self.last_error = ""

    def register(self, hotkey_id: int, modifiers: int, virtual_key: int) -> bool:
        ok = bool(self._user32.RegisterHotKey(None, hotkey_id, modifiers, virtual_key))
        self.last_error = "" if ok else str(ctypes.WinError(ctypes.get_last_error()))
        return ok

    def unregister(self, hotkey_id: int) -> bool:
        ok = bool(self._user32.UnregisterHotKey(None, hotkey_id))
        self.last_error = "" if ok else str(ctypes.WinError(ctypes.get_last_error()))
        return ok


class _NativeHotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, manager: GlobalHotkeyManager) -> None:
        super().__init__()
        self._manager = weakref.ref(manager)

    def nativeEventFilter(self, event_type, message):  # noqa: N802, ANN001
        if bytes(event_type) not in {b"windows_generic_MSG", b"windows_dispatcher_MSG"}:
            return False, 0
        msg = wintypes.MSG.from_address(int(message))
        if msg.message != WM_HOTKEY:
            return False, 0
        manager = self._manager()
        if manager is None:
            return False, 0
        handled = manager._handle_hotkey(int(msg.wParam), int(msg.lParam) & 0xFFFF,
                                               (int(msg.lParam) >> 16) & 0xFFFF)
        return handled, 0


class GlobalHotkeyManager(QObject):
    """Create/configure/close on the Qt GUI thread; defaults do not register keys.

    Backend methods are ``register(id, modifiers, vk)`` and ``unregister(id)``.
    Suspension releases registrations so the recorder can receive those keys.
    """

    activated = Signal(str)
    errorOccurred = Signal(str)

    def __init__(self, parent: QObject | None = None, *, backend: HotkeyBackend | None = None,
                 native_events: bool | None = None) -> None:
        super().__init__(parent)
        base = next(_IDS)
        if base + 1 > 0xBFFF:
            raise RuntimeError("全局快捷键标识已耗尽")
        self._ids = {"start": base, "stop": base + 1}
        self._backend = backend
        self._use_native_events = backend is None if native_events is None else bool(native_events)
        self._filter_installed = False
        self._configured = ("", "")
        self._registered: dict[int, tuple[str, int, int]] = {}
        self._suspended = False
        self._closed = False
        self._backend_error = ""
        self._native_filter = _NativeHotkeyFilter(self)
        self._app = QCoreApplication.instance()
        self._quit_connected = False
        if self._app is not None and self.thread() == self._app.thread():
            self._app.aboutToQuit.connect(self.close)
            self._quit_connected = True

    @property
    def active_shortcuts(self) -> tuple[str, str]:
        """Snapshot only effective registrations, not saved or desired values.

        A failed resume/rollback may leave no bindings or only one old binding.
        Stale registrations that no longer match the configured physical key
        are deliberately excluded, just as they are from activation dispatch.
        """
        if self._closed or self._suspended:
            return "", ""
        active = []
        for action, value in zip(("start", "stop"), self._configured):
            text, modifiers, vk = _shortcut_spec(value)
            binding = self._registered.get(self._ids[action])
            active.append(text if text and binding == (action, modifiers, vk) else "")
        return active[0], active[1]

    def _call(self, operation: str, *args: int) -> bool:
        try:
            if self._backend is None:
                self._backend = WindowsHotkeyBackend()
            ok = bool(getattr(self._backend, operation)(*args))
            self._backend_error = str(getattr(self._backend, "last_error", ""))
            return ok
        except Exception as exc:
            self._backend_error = str(exc)
            return False

    def _release(self) -> bool:
        ok = True
        for hotkey_id in list(self._registered):
            if self._call("unregister", hotkey_id):
                self._registered.pop(hotkey_id)
            else:
                ok = False
        return ok

    def _register(self, hotkey_id: int, binding: tuple[str, int, int]) -> bool:
        action, modifiers, vk = binding
        if not self._call("register", hotkey_id, modifiers | MOD_NOREPEAT, vk):
            return False
        self._registered[hotkey_id] = action, modifiers, vk
        return True

    def _restore(self, old: dict[int, tuple[str, int, int]]) -> bool:
        ok = True
        for hotkey_id, binding in old.items():
            if hotkey_id not in self._registered and not self._register(hotkey_id, binding):
                ok = False
        return ok

    def configure(self, start: str, stop: str) -> bool:
        if self._closed or QThread.currentThread() != self.thread():
            self.errorOccurred.emit("快捷键管理器已关闭或调用线程不正确")
            return False
        if self._app is not None and self.thread() != self._app.thread():
            self.errorOccurred.emit("全局快捷键必须在 Qt GUI 线程设置")
            return False
        if self._app is None and (start or stop):
            self.errorOccurred.emit("请在 Qt 应用初始化后设置全局快捷键")
            return False
        try:
            values = validate_hotkeys(start, stop)
        except ValueError as exc:
            self.errorOccurred.emit(str(exc))
            return False
        if self._suspended:
            self._configured = values
            return True
        desired = {}
        for action, value in zip(("start", "stop"), values):
            if value:
                _text, mods, vk = _shortcut_spec(value)
                desired[self._ids[action]] = action, mods, vk
        if desired == self._registered:
            self._configured = values
            return True
        if desired and self._use_native_events and not self._filter_installed:
            try:
                self._app.installNativeEventFilter(self._native_filter)
                self._filter_installed = True
            except RuntimeError as exc:
                self.errorOccurred.emit(f"全局快捷键消息监听失败：{exc}")
                return False
        old = dict(self._registered)
        if not self._release():
            recovered = self._restore(old)
            self.errorOccurred.emit("旧快捷键释放失败" + ("；恢复失败" if not recovered else ""))
            return False
        for hotkey_id, binding in desired.items():
            if not self._register(hotkey_id, binding):
                error = self._backend_error
                cleaned = self._release()
                recovered = self._restore(old) if cleaned else False
                recovery = ("；旧配置已恢复" if old else "；当前未注册快捷键") if recovered else "；旧配置恢复失败，请重新设置"
                self.errorOccurred.emit("快捷键注册失败，可能已被占用：" + error + recovery)
                return False
        self._configured = values
        return True

    def set_suspended(self, suspended: bool) -> None:
        if self._closed or self._suspended == bool(suspended):
            return
        if QThread.currentThread() != self.thread():
            self.errorOccurred.emit("快捷键暂停必须在管理器所属线程执行")
            return
        self._suspended = bool(suspended)
        if suspended:
            if not self._release():
                self.errorOccurred.emit("录制前释放全局快捷键失败")
        else:
            self.configure(*self._configured)

    def _handle_hotkey(self, hotkey_id: int, modifiers: int | None = None, vk: int | None = None) -> bool:
        if hotkey_id not in self._ids.values():
            return False
        binding = self._registered.get(hotkey_id)
        if not self._closed and not self._suspended and binding is not None:
            action_index = 0 if binding[0] == "start" else 1
            expected = _shortcut_spec(self._configured[action_index])[1:]
            if binding[1:] == expected and (modifiers is None or (modifiers & ~MOD_NOREPEAT, vk) == binding[1:]):
                self.activated.emit(binding[0])
        return True

    def close(self) -> None:
        if self._closed and not self._registered:
            return
        if QThread.currentThread() != self.thread():
            self.errorOccurred.emit("快捷键释放必须在管理器所属线程执行")
            return
        self._closed = True
        if not self._release():
            self.errorOccurred.emit("关闭时释放全局快捷键失败")
        if self._app is not None and self._filter_installed:
            self._app.removeNativeEventFilter(self._native_filter)
            self._filter_installed = False
        if self._app is not None and self._quit_connected:
            try:
                self._app.aboutToQuit.disconnect(self.close)
            except (RuntimeError, TypeError):
                pass
            self._quit_connected = False
