"""Plan-scoped bridge session, normalization and serialized gesture ownership."""
from __future__ import annotations

import asyncio
import contextvars
from contextlib import contextmanager, nullcontext
import math
import os
import subprocess
import threading
import time
from uuid import uuid4

import psutil
import win32gui
import win32process
from winerror import ERROR_FILE_NOT_FOUND

from packages.aura_core.api import service_info
from packages.aura_core.context.plan import current_plan_name
from packages.aura_core.observability.logging.core_logger import current_cid
from packages.aura_core.observability.runtime_trace import (
    activity, current_root_cid, log_event, update_runtime, register_diagnostic_provider, tracked_to_thread,
)
from packages.aura_core.scheduler.operation_scope import current_operation_scope, target_operation_guard
from packages.aura_core.scheduler.run_control import current_run_control
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ....aura_base.src.platform.windows.dpi import native_client_rect
from ....aura_base.src.platform.windows.window_selector import resolve_window_candidate
from ..bridge.client import BridgeClient
from ..bridge.frame_stream import BridgeFrameStream
from ..bridge.native_bundle import ASSETS, bundled_host_hash, stage_bootstrap, stage_host
from ..bridge.native_bundle import HOST_DLL as HOST_DLL

_CANCEL_TOKEN = contextvars.ContextVar("resonance_bridge_cancel_token", default=None)
_PINNED_BOOTSTRAP_ABI = 1
_RELOADABLE_BOOTSTRAP_ABI = 2
_BOOTSTRAP_ABIS = (_PINNED_BOOTSTRAP_ABI, _RELOADABLE_BOOTSTRAP_ABI)
_HOST_ABI = 1


def _witches_preferences(strategy: dict | None) -> dict:
    """Transmit only the preferences evaluated by native Witches panels."""
    if strategy is None:
        return {}
    if not isinstance(strategy, dict):
        raise TargetRuntimeError("witches_invalid", "书林迷津策略格式不正确。")
    panel = {}
    for key in ("upgrade_follow_books", "free_refresh"):
        value = strategy.get(key, True)
        if type(value) is not bool:
            raise TargetRuntimeError("witches_invalid", "书林迷津策略开关值不正确。")
        panel[key] = value
    for key in ("book_priority", "upgrade_priority", "blocked_books", "flame_priority", "tea_priority"):
        ids = strategy.get(key, [])
        if (not isinstance(ids, list) or len(ids) > (11 if key == "tea_priority" else 35)
                or any(type(i) is not int or not 0 < i <= 99_999_999 for i in ids)
                or len(set(ids)) != len(ids)):
            raise TargetRuntimeError("witches_invalid", "书林迷津优先级列表格式不正确。")
        panel[key] = ids.copy()
    return {"strategy": panel}


def _valid_bstower_snapshot(data, include_map: bool) -> bool:
    if not isinstance(data, dict) or data.get("schema") != "resonance_pc.bstower.v1":
        return False
    if data.get("status") in ("waiting", "unavailable"):
        return bool(data.get("wait_reason"))
    if data.get("status") != "ready" or not data.get("scene"):
        return False
    floor, pos = data.get("floor"), data.get("pos")
    if type(floor) is not int or floor < 0 or type(pos) is not int or not 0 <= pos < 64:
        return False
    if not include_map:
        return True
    board = data.get("map")
    if not isinstance(board, dict) or board.get("width") != 8 or board.get("height") != 8:
        return False
    tiles = board.get("tiles")
    if not isinstance(tiles, list) or len(tiles) != 64 or board.get("unknown") != 0:
        return False
    # A partial board must never be interpreted as a navigable floor.
    return all(isinstance(t, dict) and t.get("p") == i and t.get("x") == i % 8
               and t.get("y") == i // 8 and isinstance(t.get("kind"), str)
               and t["kind"] not in ("", "unknown") for i, t in enumerate(tiles))


def finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise TargetRuntimeError("input_parameter_invalid", "Input values must be finite.")
    return number


def seconds(value):
    return max(finite(value), 0.0)


def mouse_button(value):
    name = str(value or "left").strip().lower()
    if name not in ("left", "right", "middle"):
        raise TargetRuntimeError("unsupported_mouse_button", f"Unsupported mouse button: {name}")
    return name, ("left", "right", "middle").index(name)


@service_info(alias="resonance_pc_input_bridge", public=True,
              deps={"config": "core/config"})
class ResonancePcInputBridgeService:
    def __init__(self, screen=None, *, config=None):
        self.target_runtime = screen.target_runtime if screen is not None else None
        self.config = config if config is not None else self.target_runtime.config
        self._client = None
        self._last_host = None
        self._assets = ASSETS
        self._frame_stream = None
        self._status_stream = None
        self._session_root_cid = None
        self._session_generation = 0
        self._lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._mode = None
        self._switching = False
        self._active = False
        self._system_active = 0
        self._system_held = lambda: False
        self._cancel_epoch = 0
        self._held = set()
        self._position = None
        self._viewport = {}
        self._identity = None
        self._needs_hello = True
        self._capabilities = {}
        self._deep_dive_trace = os.environ.get("AURA_DEEP_DIVE_EVENT_TRACE") == "1"
        self._deep_dive_trace_state = None
        self._trace_mode = None
        self._trace_cids = set()
        self._trace_plan = current_plan_name.get()
        register_diagnostic_provider("input_bridge", self._diagnostic_snapshot)

    @property
    def enabled(self):
        mode = str(self.config.get("resonance_pc.input.mode", "system")).strip().lower()
        configured_mode = mode
        # GUI workers explicitly opt in; standalone runners retain plan config.
        gui_override = os.environ.get("AURA_GUI_INPUT_BRIDGE")
        if gui_override is not None:
            mode = "bridge" if gui_override == "1" else "system"
        if mode not in ("system", "bridge"):
            raise TargetRuntimeError("input_parameter_invalid", f"Unknown input mode: {mode}")
        with self._state_lock:
            if self._switching:
                raise TargetRuntimeError("input_gesture_busy", "Input mode is being switched.")
            if self._mode is not None and mode != self._mode and (
                    self._active or self._held or self._system_active or self._system_held()):
                raise TargetRuntimeError("input_gesture_busy", "Input mode cannot change during a gesture.")
            previous = self._mode
            if previous == "bridge" and mode == "system":
                self._switching = True
            else:
                self._mode = mode
        if previous == "bridge" and mode == "system":
            try:
                self.close(unload=True)
                with self._state_lock:
                    self._mode = mode
            finally:
                with self._state_lock:
                    self._switching = False
        owners = {cid for cid in (current_cid(), current_root_cid()) if cid and cid != "-"}
        if len(self._trace_cids | owners) > 64:
            self._trace_cids.clear()
        self._trace_cids.update(owners)
        self._trace_plan = current_plan_name.get()
        settings = {"input_mode": mode, "configured_input_mode": configured_mode,
                    "gui_bridge_override": gui_override, "bridge_enabled": mode == "bridge"}
        if settings != self._trace_mode:
            self._trace_mode = settings
            log_event("input.mode", **settings)
        update_runtime(settings)
        return mode == "bridge"

    def _diagnostic_snapshot(self, request):
        cid = request.get("cid")
        plan = request.get("plan") or request.get("plan_name") or request.get("runtime", {}).get("plan")
        if not cid or cid not in self._trace_cids or (plan and plan != self._trace_plan):
            return {"status": "unavailable", "reason": "request_does_not_own_bridge"}
        if not self._state_lock.acquire(blocking=False):
            return {"status": "busy"}
        try:
            result = {"status": "ok", "mode": self._mode, "active": self._active,
                      "system_active": self._system_active, "cancel_epoch": self._cancel_epoch}
        finally:
            self._state_lock.release()
        if not self._lock.acquire(blocking=False):
            result["gesture_state"] = "busy"
            return result
        try:
            result.update(held_mouse_buttons=sorted(self._held.copy()), identity=self._identity,
                          client_connected=self._client is not None,
                          result_uncertain=bool(getattr(self._client, "uncertain", False)))
            return result
        finally:
            self._lock.release()

    def system_call(self, function, *args, **kwargs):
        with self.system_scope():
            return function(*args, **kwargs)

    @contextmanager
    def system_scope(self):
        with self._state_lock:
            self._system_active += 1
        try:
            yield
        finally:
            with self._state_lock:
                self._system_active -= 1

    @property
    def cleanup_in_bridge(self):
        # A rejected config switch must never prevent releasing the old backend's keys.
        with self._state_lock:
            mode = self._mode
        return mode == "bridge" if mode is not None else self.enabled

    def _timing(self, key, default):
        resolved = resolve_runtime_config(self.config)
        options = resolved.input.provider_options(resolved.provider)
        return seconds(float(options.get(key, default)) / 1000.0)

    def _duration(self, duration):
        return self._timing("mouse_move_duration_ms", 120) if duration is None else seconds(duration)

    def _load(self, pid):
        loader = self._assets / "resonance_bridge_loader.exe"
        if not loader.is_file():
            raise TargetRuntimeError("input_bridge_not_built", "Native bridge loader is missing.",
                                     {"directory": str(self._assets)})
        library = stage_bootstrap(self._assets)
        result = subprocess.run([str(loader), "--pid", str(pid), "--dll", str(library)],
                                capture_output=True, text=True, timeout=30,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise TargetRuntimeError("input_bridge_load_failed", result.stderr or result.stdout,
                                     {"returncode": result.returncode})

    def _bridge_target(self):
        # The desktop adapter must never bind or recover a window in bridge mode.
        if self._identity is not None:
            pid, hwnd = self._identity[:2]
            if not win32gui.IsWindow(hwnd):
                changed_field = "hwnd"
            elif win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
                changed_field = "pid"
            else:
                return pid, hwnd
            log_event("input.target_changed", phase="bridge_bind", changed_fields=[changed_field])
            raise TargetRuntimeError("viewport_changed", "Bridge target window or process changed")
        return self._find_bridge_target()

    def _find_bridge_target(self):
        candidate = resolve_window_candidate(resolve_runtime_config(self.config).target)
        if not candidate.pid:
            raise TargetRuntimeError("input_viewport_invalid", "Bridge needs a live game process")
        return candidate.pid, candidate.hwnd

    @staticmethod
    def _missing_bridge_pipe(exc: TargetRuntimeError) -> bool:
        return exc.code == "input_bridge_unavailable" and exc.detail.get("winerror") == ERROR_FILE_NOT_FOUND

    def loaded_version(self, pid: int | None) -> dict:
        """Read the existing host identity without acquiring a bridge session."""
        try:
            bundled_hash = bundled_host_hash(self._assets)
        except OSError:
            bundled_hash = None
        version = {"bundled_hash": bundled_hash}
        if not pid:
            return {**version, "state": "no_target"}
        try:
            status = BridgeClient(pid, record_requests=False).request("status", timeout=0.5).get("result") or {}
        except TargetRuntimeError as exc:
            if self._missing_bridge_pipe(exc) or (
                    exc.code == "input_bridge_unavailable" and "winerror" not in exc.detail):
                return {**version, "state": "unavailable"}
            return {**version, "state": "unknown", "error": str(exc)}
        if not isinstance(status, dict):
            return {**version, "state": "unknown"}
        host_state = status.get("host_state")
        bootstrap_abi = status.get("bootstrap_abi")
        if bootstrap_abi is not None and bootstrap_abi not in _BOOTSTRAP_ABIS:
            return {**version, "state": "legacy"}
        if host_state == "unloaded":
            if status.get("state") == "failed":
                return {**version, "state": "failed", "error": status.get("error")}
            state = "bootstrap_only" if bootstrap_abi in _BOOTSTRAP_ABIS else "unloaded"
            return {**version, "state": state}
        if host_state in {"loading", "draining", "unloading"}:
            return {**version, "state": "transition"}
        digest = str(status.get("host_hash") or "").upper()
        if host_state in {"loaded", "unload_failed"} and len(digest) == 64 and all(
                char in "0123456789ABCDEF" for char in digest):
            version["host_hash"] = digest
            if host_state == "unload_failed" or status.get("state") == "failed":
                return {**version, "state": "failed",
                        "error": status.get("error") or status.get("lifecycle_error")}
            if status.get("state") == "ready" and not status.get("capabilities", {}).get("frame_stream"):
                return {**version, "state": "capture_unsupported"}
            if status.get("state") not in (None, "ready"):
                return {**version, "state": "starting"}
            return {**version, "state": "loaded"}
        if not host_state and bootstrap_abi is None and status.get("state") == "ready":
            return {**version, "state": "legacy"}
        return {**version, "state": "unknown"}

    def installation_status(self) -> dict:
        """Inspect the selected game without preparing a host or opening an input session."""
        result = {"host_hash": "", "bundled_hash": ""}
        try:
            result["bundled_hash"] = bundled_host_hash(self._assets)
        except OSError as exc:
            result["bundle_error"] = str(exc)

        try:
            pid, _ = self._find_bridge_target()
        except TargetRuntimeError as exc:
            if exc.code == "window_not_found":
                return {**result, "state": "no_game"}
            return {**result, "state": "unreachable", "error": str(exc)}

        try:
            status = BridgeClient(pid, record_requests=False).request("status", timeout=0.5).get("result")
        except TargetRuntimeError as exc:
            if self._missing_bridge_pipe(exc):
                return {**result, "state": "not_detected"}
            return {**result, "state": "unreachable", "error": str(exc)}
        if not isinstance(status, dict):
            return {**result, "state": "unreachable", "error": "桥接器返回了无效的状态。"}

        result["host_hash"] = str(status.get("host_hash") or "").upper()
        abi = status.get("bootstrap_abi")
        if (abi not in _BOOTSTRAP_ABIS
                or (abi == _PINNED_BOOTSTRAP_ABI and status.get("trusted_host_hash") != result["bundled_hash"])
                or (abi == _RELOADABLE_BOOTSTRAP_ABI and status.get("host_abi") != _HOST_ABI)):
            return {**result, "state": "restart_required"}
        if not result["bundled_hash"]:
            return {**result, "state": "unreachable", "error": "无法读取随包桥接宿主。"}
        if status.get("state") == "failed" or status.get("host_state") == "unload_failed":
            error = status.get("error") or status.get("lifecycle_error")
            return {**result, "state": "failed", "error": str(error or "")}
        if status.get("host_state") == "loaded":
            if result["host_hash"] != result["bundled_hash"]:
                state = "update_available" if abi == _RELOADABLE_BOOTSTRAP_ABI else "restart_required"
                return {**result, "state": state}
            if status.get("state") != "ready":
                state = "starting"
            else:
                capabilities = status.get("capabilities")
                frame_stream = isinstance(capabilities, dict) and capabilities.get("frame_stream")
                state = "ready" if frame_stream else "capture_unsupported"
        elif status.get("host_state") == "unloaded":
            state = "bootstrap_only"
        else:
            state = "transition"
        return {**result, "state": state}

    def reinstall(self) -> dict:
        """Reload the packaged host with the existing bootstrap lifecycle."""
        with self._lock:
            if self._client is not None or self._frame_stream is not None:
                raise TargetRuntimeError("input_session_busy", "桥接输入会话正在使用中，请先停止任务。")
            try:
                pid, _ = self._find_bridge_target()
            except TargetRuntimeError as exc:
                if exc.code != "window_not_found":
                    raise
                raise TargetRuntimeError(exc.code, "请先启动雷索纳斯，再重装桥接器。") from exc
            client = BridgeClient(pid)
            try:
                return self._connect_bridge(client, reinstall=True)
            except TargetRuntimeError as exc:
                if not self._missing_bridge_pipe(exc):
                    raise
                self._load(pid)
                return self._connect_bridge(client, wait_for_pipe=True, reinstall=True)
            finally:
                client.flush_request_log()

    def _connect_bridge(self, client, *, hwnd=None, wait_for_pipe=False, reinstall=False):
        deadline = time.monotonic() + 10.0
        host_hash = None
        prepared = False
        unload_pending = reinstall
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TargetRuntimeError("input_bridge_unavailable", "Bridge startup readiness deadline expired.")
            timeout = min(2.0, remaining)
            try:
                status = client.request("status", timeout=timeout)["result"]
                abi = status.get("bootstrap_abi")
                approved = status.get("trusted_host_hash") if abi == _PINNED_BOOTSTRAP_ABI else None
                if (abi not in _BOOTSTRAP_ABIS
                        or (abi == _PINNED_BOOTSTRAP_ABI and (not isinstance(approved, str) or len(approved) != 64))
                        or (abi == _RELOADABLE_BOOTSTRAP_ABI and status.get("host_abi") != _HOST_ABI)):
                    raise TargetRuntimeError("bridge_restart_required", "请重启雷索纳斯以载入兼容的桥接引导器。")
                host_state = status.get("host_state")
                loaded_hash = status.get("host_hash")
                if approved is not None and host_state == "loaded" and loaded_hash != approved:
                    raise TargetRuntimeError("bridge_restart_required", "已载入的宿主不匹配，请重启雷索纳斯以使用随包桥接器。")
                if status["state"] == "failed" and host_state == "unloaded":
                    raise TargetRuntimeError("bridge_failed", status["error"])
                if host_hash is None:
                    host_hash = stage_host(self._assets, status["cache_root"], approved_hash=approved)
                if approved is not None and approved != host_hash:
                    raise TargetRuntimeError("bridge_restart_required", "当前游戏使用的桥接器与安装包版本不同，请重启雷索纳斯。")
                if unload_pending:
                    if host_state == "loaded" and loaded_hash == host_hash:
                        client.request("unload_host", {"host_instance": status["host_instance"]}, timeout=timeout)
                        unload_pending = False
                        continue
                    if host_state in {"loading", "draining", "unloading"}:
                        raise TargetRuntimeError("bridge_transition", "The bridge is loading or unloading")
                    unload_pending = False
                if (not prepared or status.get("host_instance") != client.host_instance
                        or host_state != "loaded" or loaded_hash != host_hash):
                    prepared_host = client.request("prepare_host", {"host_hash": host_hash}, timeout=timeout)["result"]
                    client.host_instance = prepared_host["host_instance"]
                    if not reinstall:
                        self._last_host = client
                    prepared = True
                    continue
                if status["state"] == "failed":
                    raise TargetRuntimeError("bridge_failed", status["error"])
                if status["state"] != "ready":
                    raise TargetRuntimeError("bootstrap_pending", "Unity bridge is starting up")
                if not status["capabilities"].get("frame_stream"):
                    raise TargetRuntimeError("bridge_capture_unsupported", "当前 Unity 配置不支持桥接截图。")
                if reinstall:
                    return {"state": "ready", "host_hash": status["host_hash"], "bundled_hash": host_hash}
                args = {"hwnd": hwnd}
                if self._position is not None:
                    args["position"] = self._position
                return client.request("hello", args, viewport=self._viewport, timeout=timeout)
            except TargetRuntimeError as exc:
                # Only explicit no-action outcomes may be retried.
                retryable = exc.code in {"bootstrap_pending", "bridge_transition"} or (
                    wait_for_pipe and exc.code == "input_bridge_unavailable")
                if not retryable or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    def _ready(self):
        root_cid = current_root_cid()
        if self._client is not None and self._session_root_cid != root_cid:
            raise TargetRuntimeError("input_session_busy", "Another task owns the bridge session")
        pid, hwnd = self._bridge_target()
        if self._identity is None:
            self._needs_hello = True
            self._viewport = {"width": 0, "height": 0, "generation": 1}
            if win32gui.IsIconic(hwnd):
                self._viewport["minimized"] = True
            self._identity = (pid, hwnd, 0, 0)
            log_event("input.bridge_bound", target_pid=pid, target_hwnd=hwnd, viewport=dict(self._viewport))
            update_runtime({"bridge_pid": pid, "bridge_hwnd": hwnd})
        if self._client is None:
            self._session_root_cid = root_cid
            client = BridgeClient(pid)
            try:
                try:
                    reply = self._connect_bridge(client, hwnd=hwnd)
                except TargetRuntimeError as exc:
                    if client.uncertain:
                        self._client = client
                    if exc.code != "input_bridge_unavailable":
                        raise
                    self._load(pid)
                    reply = self._connect_bridge(client, hwnd=hwnd, wait_for_pipe=True)
            finally:
                if client.uncertain:
                    self._client = client
                client.flush_request_log()
            self._client = client
            self._accept(reply)
            self._session_generation += 1
            self._needs_hello = False
        elif self._client.uncertain:
            raise TargetRuntimeError("input_result_unknown", "Previous result is uncertain; cancel input before continuing.")
        elif self._needs_hello:
            raise TargetRuntimeError("viewport_changed", "Bridge viewport changed during the task")

    def _accept(self, reply):
        result = reply.get("result") or {}
        if "capabilities" in result:
            self._capabilities = dict(result["capabilities"])
        if "viewport" in result:
            self._viewport = dict(result["viewport"])
        position = result.get("position")
        if isinstance(position, (list, tuple)) and len(position) == 2:
            self._position = tuple(map(int, position))

    def _clip(self, x, y):
        return (min(max(int(x), 0), int(self._viewport["width"]) - 1),
                min(max(int(y), 0), int(self._viewport["height"]) - 1))

    def _point(self, x, y):
        if x is None or y is None:
            return self._clip(*(self._position or (self._viewport["width"] // 2, self._viewport["height"] // 2)))
        return self._clip(x, y)

    def _execute(self, op, args, capability="absolute_pointer", endpoint=None, timeout=10.0, complete=False):
        parameters = {key: value for key, value in args.items()
                      if key in {"x", "y", "to_x", "to_y", "button", "clicks", "interval", "post_delay",
                                 "duration", "hold", "stop_inertia", "signed_detents"}}
        with target_operation_guard(self.target_runtime, cleanup=op == "button_up"), activity(
                "input", op, log_lifecycle=False, backend="bridge", parameters=parameters, target=self._identity):
            return self._execute_request(op, args, capability, endpoint, timeout, complete)

    def _execute_request(self, op, args, capability, endpoint, timeout, complete):
        with self._lock:
            if op == "button_up":
                # Release only the existing bridge session. Cancellation must
                # not trigger runtime rebinding, HELLO or block this request.
                if self._client is not None:
                    self._accept(self._client.request(op, args, self._viewport, timeout))
                return
            self._ready()
            token = _CANCEL_TOKEN.get()
            if token is not None and token.is_set():
                raise TargetRuntimeError("input_cancelled", "Queued input was cancelled.")
            if not self._capabilities.get(capability, False):
                raise TargetRuntimeError("input_capability_unsupported", f"Bridge capability unavailable: {capability}")
            if complete and self._held:
                raise TargetRuntimeError("input_gesture_busy", "A button is already held.")
            with self._state_lock:
                epoch = self._cancel_epoch
                self._active = True
            try:
                control = current_run_control()
                scope = current_operation_scope()
                admission = (control.admission(scope.input_epoch if scope is not None else None)
                             if control is not None else nullcontext())
                with admission:
                    if control is not None and control.recovery:
                        identity = (*self._identity[:2], self._viewport["width"], self._viewport["height"])
                        if control.observer is None or not control.observer.target_matches(identity):
                            raise TargetRuntimeError("session_invalid", "Recovery target changed.")
                    reply = self._client.request(op, args, self._viewport, timeout, cancel_token=token)
                if epoch != self._cancel_epoch:
                    raise TargetRuntimeError("input_cancelled", "Input was cancelled.")
                self._accept(reply)
                if endpoint is not None:
                    self._position = endpoint
                return reply
            except TargetRuntimeError as exc:
                if exc.code == "viewport_changed":
                    self._needs_hello = True
                    log_event("input.target_changed", phase="bridge_input", changed_fields=["viewport"],
                              reason=str(exc))
                elif exc.code == "session_invalid":
                    log_event("input.target_changed", phase="bridge_input", changed_fields=["bridge_session_generation"],
                              reason=str(exc))
                raise
            finally:
                with self._state_lock:
                    self._active = False

    def ensure_ready(self):
        with self._lock:
            self._ready()
            return dict(self._capabilities)

    def viewport(self):
        with self._lock:
            self._ready()
            return (0, 0, self._viewport["width"], self._viewport["height"])

    def interaction_target_identity(self):
        """Bind the session before the first observation and use Unity coordinates."""
        with self._lock:
            self._ready()
            pid, hwnd = self._identity[:2]
            return {
                "pid": pid,
                "hwnd": hwnd,
                "process_created": self._client.process_created,
                "bridge_session_generation": self._session_generation,
                "host_instance": self._client.host_instance,
                "viewport_width": self._viewport["width"],
                "viewport_height": self._viewport["height"],
                "viewport_generation": self._viewport["generation"],
            }

    def read_combat_snapshot(self, include_piles: bool = False, *, strategy: bool = False,
                             rule_card_ids: tuple[int, ...] = ()) -> dict:
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "请启用桥接输入器后读取原生战斗状态。")
        with target_operation_guard(self.target_runtime), activity("data", "bridge.combat_snapshot", log_lifecycle=False), self._lock:
            self._ready()
            if not self._capabilities.get("combat_snapshot"):
                raise TargetRuntimeError("combat_snapshot_unsupported", "当前桥接宿主未提供原生战斗快照。")
            args = {"include_piles": include_piles}
            if strategy:
                if not self._capabilities.get("combat_strategy"):
                    raise TargetRuntimeError("combat_strategy_unsupported", "请更新桥接宿主后运行原生自律方案。")
                args.update(strategy=True, rule_card_ids=list(rule_card_ids))
            result = self._client.request("combat_snapshot", args, timeout=3.0)["result"]
        snapshot = result.get("combat")
        if (not isinstance(snapshot, dict) or snapshot.get("schema") != "resonance_pc.combat_snapshot.v1"
                or snapshot.get("status") not in {"ready", "waiting"}):
            raise TargetRuntimeError("combat_snapshot_invalid", "桥接器返回了无效的战斗快照。")
        return snapshot

    def execute_combat_action(self, command: str, **parameters) -> dict:
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "请启用桥接输入器后执行原生战斗操作。")
        reply = self._execute("combat_action", {"command": command, **parameters},
                              capability="combat_actions", timeout=3.0, complete=True)
        result = reply.get("result", {}).get("combat_action")
        if (not isinstance(result, dict) or result.get("schema") != "resonance_pc.combat_action.v1"
                or result.get("status") not in {"submitted", "blocked"}):
            raise TargetRuntimeError("input_result_unknown", "桥接器返回了无效的原生战斗操作结果。")
        return result

    def _read_player_snapshot(self, op: str, args: dict, key: str, label: str) -> dict:
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", f"{label}直读需要启用桥接输入器。")
        with self._business_read(), target_operation_guard(self.target_runtime), activity(
                "data", f"bridge.{op}", log_lifecycle=False), self._lock:
            self._ready()
            if not self._capabilities.get(op):
                raise TargetRuntimeError(f"{op}_unsupported", f"当前桥接宿主不支持{label}直读，请更新桥接器。")
            reply = self._client.request(op, args, viewport=self._viewport, timeout=3.0)
            data = reply["result"].get(key)
            if (not isinstance(data, dict) or data.get("schema") != f"resonance_pc.{op}.v1"
                    or data.get("status") not in ("waiting", "ready")):
                raise TargetRuntimeError(f"{op}_invalid", f"桥接器返回了无效的{label}数据。")
            if op == "prison_snapshot":
                data["session_generation"] = self._session_generation
            return data

    def read_prison_snapshot(self, section: str = "summary") -> dict:
        """Bounded data from the current player's reforming center, never a visitor."""
        if section not in ("summary", "production", "people", "supply", "panel"):
            raise TargetRuntimeError("input_parameter_invalid", "未知的整顿中心数据类别。")
        return self._read_player_snapshot("prison_snapshot", {"section": section}, "prison", "整顿中心")

    def execute_prison_action(self, snapshot: dict, command: str, request_id: str, **params) -> dict:
        """Dispatch a named UI operation once, bound to this player, panel and session."""
        if (not self.enabled or not isinstance(snapshot, dict)
                or snapshot.get("schema") != "resonance_pc.prison_snapshot.v1"
                or snapshot.get("status") != "ready" or not snapshot.get("panel")
                or type(snapshot.get("generation")) is not int or not command
                or len(request_id) != 32 or any(c not in "0123456789abcdef" for c in request_id)):
            raise TargetRuntimeError("prison_action_invalid", "整顿中心操作缺少已确认的桥接快照。")
        with target_operation_guard(self.target_runtime), self._lock:
            self._ready()
            if not self._capabilities.get("prison_action"):
                raise TargetRuntimeError("prison_action_unsupported", "请更新整顿中心桥接宿主。")
            if snapshot.get("session_generation") != self._session_generation:
                raise TargetRuntimeError("prison_session_changed", "整顿中心桥接会话已变化。")
            args = dict(params, command=command, request_id=request_id,
                        panel=snapshot["panel"], generation=snapshot["generation"])
            reply = self._client.request("prison_action", args, viewport=self._viewport, timeout=5.0)
            result = reply["result"].get("prison")
            if (not isinstance(result, dict) or result.get("schema") != "resonance_pc.prison_action.v1"
                    or result.get("status") not in ("sent", "blocked")
                    or result.get("request_id") != request_id):
                raise TargetRuntimeError("prison_action_unknown", "整顿中心操作回执不明，禁止重发。")
            return result

    def read_warehouse_inventory(self, *, items: bool = False, materials: bool = False, equipment: bool = False) -> dict:
        """Read selected Depot categories together while the warehouse is open."""
        if not (items or materials or equipment):
            raise TargetRuntimeError("input_parameter_invalid", "仓库直读至少需要选择一项分类。")
        args = {"items": items, "materials": materials, "equipment": equipment}
        return self._read_player_snapshot("warehouse_inventory", args, "warehouse", "仓库")

    def read_recruit_history(self, pool: str | None = None, page: int = 1, *, sync: str | None = None) -> dict:
        """Read avatar and pools, or submit/poll one 25-row history page on MainUI."""
        args = {} if pool is None else {"pool": str(pool), "page": page}
        if sync:
            args["sync"] = sync
        return self._read_player_snapshot("recruit_history", args, "recruit", "招募记录")

    def collect_recruit_history(self, *, cancel_check=None) -> dict:
        """Read each shared history once. Preserve server order and repeated pulls."""
        sync = uuid4().hex

        def fetch(pool=None, page=1):
            deadline = time.monotonic() + 10
            while True:
                if cancel_check is not None:
                    cancel_check()
                reply = self.read_recruit_history(pool, page, sync=sync)
                if reply.get("reason"):
                    detail = {
                        "main_page_required": "请回到游戏主界面后再同步招募记录。",
                        "account_unavailable": "尚未读取到游戏 UID，请等待登录完成后重试。",
                        "session_changed": "同步期间游戏账号或会话发生变化，请重新同步。",
                        "timeout": "等待招募记录超时，请稍后重试。",
                    }.get(reply["reason"], "游戏未返回有效招募记录，请稍后重试。")
                    raise TargetRuntimeError("recruit_history_unavailable", detail)
                if reply["status"] == "ready":
                    return reply
                if time.monotonic() >= deadline:
                    raise TargetRuntimeError("recruit_history_timeout", "等待招募记录超时。")
                time.sleep(0.12)

        info = fetch()
        account = info.get("account_id")
        if not isinstance(account, str) or not account.isascii() or not account.isdecimal():
            raise TargetRuntimeError("recruit_history_invalid", "未读取到账号 UID，请更新桥接器后重新同步。")
        if not isinstance(info.get("pools"), list) or not info["pools"]:
            raise TargetRuntimeError("recruit_history_unavailable", "尚未读取到卡池，请等待游戏加载完成后重试。")
        groups = {}
        for pool in info["pools"]:
            tag = pool["tag"]
            if tag in groups:
                continue
            if groups:
                time.sleep(0.18)
            rows = []
            page = 1
            total = None
            while True:
                result = fetch(pool["id"], page)
                if result.get("account_id") != account:
                    raise TargetRuntimeError("recruit_history_changed", "同步期间账号已变化，请重新同步。")
                if total is None:
                    total = result["total"]
                batch = result["rows"] or []
                if (result["tag"] != tag or result["page"] != page or result["total"] != total
                        or not isinstance(batch, list) or len(batch) != min(25, total - len(rows))):
                    raise TargetRuntimeError("recruit_history_changed", "招募记录分页不完整或已变化，请重新同步。")
                rows.extend(batch)
                if len(rows) == total:
                    break
                page += 1
            groups[tag] = rows
        return {"account_id": account, "avatar": info["avatar"], "groups": groups}

    def read_player_characters(self) -> dict:
        return self._read_player_snapshot("player_characters", {}, "characters", "角色")

    def read_bstower_snapshot(self, run_id: str, *, include_map: bool = True,
                              include_preview: bool = True) -> dict:
        """Read Winter Tower in place. The task run ID is independent of the game's saved run."""
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "冬之塔直读需要启用桥接输入器。")
        args = {"run_id": run_id, "include_map": include_map, "include_preview": include_preview}
        with self._business_read(), target_operation_guard(self.target_runtime), activity(
                "data", "bridge.bstower_snapshot", log_lifecycle=False), self._lock:
            self._ready()
            if not self._capabilities.get("bstower"):
                raise TargetRuntimeError("bstower_unsupported", "当前桥接宿主未提供冬之塔接口，请更新桥接器。")
            reply = self._client.request("bstower_snapshot", args, viewport=self._viewport, timeout=5.0)
            data = reply["result"].get("bstower")
            if not _valid_bstower_snapshot(data, include_map):
                raise TargetRuntimeError("bstower_invalid", "桥接器返回了无效的冬之塔快照。")
            data["session_generation"] = self._session_generation
            return data

    def execute_bstower_action(self, run_id: str, snapshot: dict, button: str, request_id: str) -> dict:
        """Submit one tower control against an observation from this exact bridge session."""
        if (not self.enabled or snapshot.get("task_run_id") != run_id
                or snapshot.get("schema") != "resonance_pc.bstower.v1"
                or not button or (button not in {"@enter", "@release", "@renew"} and not snapshot.get("token"))):
            raise TargetRuntimeError("bstower_invalid", "冬之塔操作需要本轮的有效快照。")
        args = {"run_id": run_id, "request_id": request_id, "button": button,
                "token": snapshot.get("token", 0)}
        if button == "start":
            args.update(start_difficulty=snapshot.get("start_difficulty"),
                        clarity_reserve=snapshot.get("clarity_reserve"))
        with target_operation_guard(self.target_runtime, cleanup=button == "@release"), self._lock:
            if button == "@release":
                # A cancelled run must never reconnect to another window just to release a lease.
                if self._client is None or snapshot.get("session_generation") != self._session_generation:
                    return {"status": "changed"}
                reply = self._client.request("bstower_action", args, viewport=self._viewport, timeout=1.0)
            else:
                self._ready()
                if self._session_generation != snapshot.get("session_generation"):
                    raise TargetRuntimeError("session_invalid", "桥接会话已变化，冬之塔操作已取消。")
                reply = self._execute("bstower_action", args, capability="bstower_action",
                                      timeout=5.0, complete=True)
        result = reply["result"].get("bstower")
        if (not isinstance(result, dict) or result.get("schema") != "resonance_pc.bstower.v1"
                or result.get("request_id") != request_id
                or result.get("status") not in {"submitted", "changed", "waiting"}):
            raise TargetRuntimeError("input_result_unknown", "冬之塔操作未获得有效回执，已停止。")
        return result

    def read_witches_snapshot(self, run_id: str, *, include_map: bool = False,
                              strategy: dict | None = None) -> dict:
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "书林迷津需要启用桥接输入器。")
        args = {"run_id": run_id, "include_map": include_map, **_witches_preferences(strategy)}
        with self._business_read(), target_operation_guard(self.target_runtime), activity(
                "data", "bridge.witches_snapshot", log_lifecycle=False), self._lock:
            self._ready()
            if not self._capabilities.get("witches"):
                raise TargetRuntimeError("witches_unsupported", "当前桥接宿主未提供书林迷津接口。")
            reply = self._client.request("witches_snapshot", args, viewport=self._viewport, timeout=5.0)
            data = reply["result"].get("witches")
            if (not isinstance(data, dict) or data.get("schema") != "resonance_pc.witches.v1"
                    or data.get("activity_id") != 86000384 or not isinstance(data.get("kind"), str)
                    or data.get("status") not in {"waiting", "ready", "submitted"}
                    or not isinstance(data.get("rows"), list)
                    or any(not isinstance(row, dict) or row.get("index") != n or not row.get("action")
                           or "id" not in row for n, row in enumerate(data["rows"], 1))
                    or (data["status"] == "ready" and (not data["rows"] or not data.get("revision")))):
                raise TargetRuntimeError("witches_invalid", "书林迷津页面数据不完整。")
            if strategy is not None and data.get("strategy_version") != 1:
                raise TargetRuntimeError("witches_strategy_unsupported", "当前桥接宿主不支持巡游策略，请更新桥接器。")
            if data.get("wait_reason") == "strategy_changed":
                raise TargetRuntimeError("witches_invalid", "巡游策略在运行中发生变化，已停止本次任务。")
            data["session_generation"] = self._session_generation
            return data

    def execute_witches_action(self, run_id: str, snapshot: dict, row: dict, request_id: str, *,
                               strategy: dict | None = None) -> str:
        if not self.enabled or snapshot.get("status") != "ready" or row not in snapshot.get("rows", ()):
            raise TargetRuntimeError("witches_invalid", "书林迷津操作需要当前页面的可用选项。")
        if strategy is not None and snapshot.get("strategy_version") != 1:
            raise TargetRuntimeError("witches_strategy_unsupported", "当前桥接宿主不支持巡游策略，请更新桥接器。")
        args = {"run_id": run_id, "request_id": request_id, "revision": snapshot["revision"],
                "kind": snapshot["kind"], "index": row["index"], "action": row["action"], "id": row["id"],
                **_witches_preferences(strategy)}
        with target_operation_guard(self.target_runtime), self._lock:
            self._ready()
            if self._session_generation != snapshot["session_generation"]:
                raise TargetRuntimeError("session_invalid", "桥接会话已变化，书林迷津操作已取消。")
            reply = self._execute("witches_action", args, capability="witches", timeout=5.0, complete=True)
        result = reply["result"].get("witches")
        if (not isinstance(result, dict) or result.get("schema") != "resonance_pc.witches.v1"
                or result.get("request_id") != request_id
                or result.get("status") not in {"submitted", "changed", "waiting"}):
            raise TargetRuntimeError("input_result_unknown", "书林迷津操作未获得有效回执，已停止。")
        return result["status"]

    def read_deep_dive_board(self) -> dict:
        return self._read_deep_dive("board")

    def read_deep_dive_turn(self) -> dict:
        return self._read_deep_dive("turn")

    def read_deep_dive_controls(self) -> dict:
        return self._read_deep_dive("controls")

    def read_island_inventory(self) -> dict:
        return self._read_island_layout("island_inventory", {})

    def read_island_inventory_summary(self) -> dict:
        return self._read_island_layout("island_inventory", {"summary_only": True})

    def place_island_furniture(self, *, room_id: str, revision: int, furniture_id: int, x: int, y: int) -> dict:
        return self._change_island_layout({"command": "place", "room_id": room_id, "revision": revision,
                                           "furniture_id": furniture_id, "x": x, "y": y})

    def store_island_furniture(self, *, room_id: str, revision: int, instance_id: str) -> dict:
        return self._change_island_layout({"command": "store", "room_id": room_id, "revision": revision,
                                           "instance_id": instance_id})

    def read_island_placement_status(self, operation_id: int) -> dict:
        return self._read_island_layout("island_placement", {"command": "status", "operation_id": operation_id})

    def open_island_editor(self, room_id: str) -> dict:
        return self._change_island_layout({"command": "open_editor", "room_id": room_id})

    def close_island_editor(self, *, room_id: str, revision: int) -> dict:
        return self._change_island_layout({"command": "close_editor", "room_id": room_id, "revision": revision})

    def arrange_island(self, *, room_id: str, revision: int, placements: list[dict]) -> dict:
        return self._change_island_layout({"command": "arrange", "room_id": room_id, "revision": revision,
                                           "placements": placements})

    def _read_island_layout(self, operation, args):
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "海岛装修需要桥接输入器。")
        with self._business_read(), target_operation_guard(self.target_runtime), activity(
                "data", f"bridge.{operation}", log_lifecycle=False), self._lock:
            self._ready()
            if not self._capabilities.get("island_layout"):
                raise TargetRuntimeError("island_layout_unsupported", "当前桥接宿主未提供海岛装修接口。")
            reply = self._client.request(operation, args, viewport=self._viewport, timeout=5.0)
        return self._island_layout_result(reply, {"ready", "blocked", "pending", "applied"})

    def _change_island_layout(self, args):
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "海岛装修需要桥接输入器。")
        reply = self._execute("island_placement", args, capability="island_layout", timeout=5.0, complete=True)
        return self._island_layout_result(reply, {"submitted", "blocked", "unknown", "unchanged", "opening", "closed"})

    @staticmethod
    def _island_layout_result(reply, statuses):
        result = reply.get("result", {}).get("island")
        if (not isinstance(result, dict) or result.get("schema") != "resonance_pc.island_layout.v1"
                or result.get("status") not in statuses):
            raise TargetRuntimeError("island_layout_invalid", "桥接器返回了无效的海岛装修结果。")
        return result

    def buy_island_commodity(self, *, commodity_id: int, quantity: int, request_id: str | None = None,
                             expected_furniture_id: int | None = None) -> dict:
        """Buy exactly `quantity` units of a decoration shop commodity."""
        args = {"command": "buy", "commodity_id": commodity_id, "quantity": quantity}
        if expected_furniture_id is not None:
            args["expected_furniture_id"] = expected_furniture_id
        return self._trade_island_shop(args, request_id)

    def sell_island_instance(self, *, instance_id: str, request_id: str | None = None) -> dict:
        """Recycle one stored decoration shop instance by its full string ID."""
        return self._trade_island_shop({"command": "sell", "instance_id": instance_id}, request_id)

    def read_island_shop_trade(self, request_id: str) -> dict:
        return self._read_island_shop({"command": "status", "request_id": request_id},
                                      {"pending", "confirmed", "blocked"})

    def read_island_stored_instances(self, furniture_id: int) -> dict:
        return self._read_island_shop({"command": "instances", "furniture_id": furniture_id}, {"ready", "blocked"})

    def read_island_shop_page(self) -> dict:
        return self._read_island_shop({"command": "page"}, {"ready", "blocked"})

    def open_island_decoration_shop(self) -> dict:
        self._require_island_shop_bridge()
        args = {"command": "open"}
        reply = self._execute("island_shop", args, capability="island_shop", timeout=3.0, complete=True)
        return self._island_shop_result(reply, args, {"ready", "opening", "blocked"})

    def close_island_decoration_shop(self) -> dict:
        self._require_island_shop_bridge()
        args = {"command": "close"}
        reply = self._execute("island_shop", args, capability="island_shop", timeout=3.0, complete=True)
        return self._island_shop_result(reply, args, {"ready", "opening", "blocked"})

    def _read_island_shop(self, args, statuses):
        self._require_island_shop_bridge()
        with self._business_read(), target_operation_guard(self.target_runtime), activity(
                "data", "bridge.island_shop", log_lifecycle=False), self._lock:
            self._ready()
            if not self._capabilities.get("island_shop"):
                raise TargetRuntimeError("island_shop_unsupported", "当前桥接宿主未提供海岛商店接口。")
            reply = self._client.request("island_shop", args, viewport=self._viewport, timeout=3.0)
        return self._island_shop_result(reply, args, statuses)

    def _trade_island_shop(self, args, request_id):
        self._require_island_shop_bridge()
        request_id = uuid4().hex if request_id is None else request_id
        args = dict(args, request_id=request_id)
        receipt = self._change_island_shop(dict(args, phase="prepare"))
        if receipt["status"] == "prepared":
            deadline = time.monotonic() + 2.0
            while receipt["status"] == "prepared":
                try:
                    receipt = self._change_island_shop(dict(args, phase="commit"))
                except TargetRuntimeError as exc:
                    if exc.code not in {"input_result_unknown", "input_cancelled", "island_shop_failed",
                                        "island_shop_invalid_reply"}:
                        raise
                    receipt = {"schema": "resonance_pc.island_shop.v1", "status": "unknown",
                               "request_id": request_id, "reason": exc.code}
                    if exc.code == "input_cancelled":
                        return receipt
                    break
                if receipt["status"] == "prepared":
                    if time.monotonic() >= deadline:
                        return dict(receipt, status="blocked", reason="popup_not_ready")
                    time.sleep(0.05)
        return self._verify_island_shop_trade(receipt)

    def _change_island_shop(self, args):
        reply = self._execute("island_shop", args, capability="island_shop", timeout=3.0, complete=True)
        return self._island_shop_result(reply, args, {"prepared", "pending", "confirmed", "blocked"})

    def _verify_island_shop_trade(self, receipt):
        if receipt["status"] not in {"pending", "unknown"}:
            return receipt
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            try:
                observed = self.read_island_shop_trade(receipt["request_id"])
            except TargetRuntimeError as exc:
                return dict(receipt, reason="trade_readback_interrupted", readback_error=exc.code)
            if observed["status"] == "confirmed":
                return observed
            if observed["status"] == "pending":
                receipt = observed
            time.sleep(0.15)
        return dict(receipt, reason="trade_readback_timeout")

    def _require_island_shop_bridge(self):
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "海岛商店需要桥接输入器。")

    @staticmethod
    def _island_shop_result(reply, args, statuses):
        result = reply.get("result", {}).get("island_shop")
        if (not isinstance(result, dict) or result.get("schema") != "resonance_pc.island_shop.v1"
                or result.get("status") not in statuses or result.get("request_id") != args.get("request_id")):
            raise TargetRuntimeError("island_shop_invalid_reply", "桥接器返回了无效的海岛商店结果。")
        return result

    def read_deep_dive_choice(self, formation_policy: dict | None = None) -> dict:
        return self._read_deep_dive_choice(formation_policy, include_screen=False)

    def read_deep_dive_screen(self, formation_policy: dict | None = None, *, observe_event: bool = False) -> dict:
        return self._read_deep_dive_choice(formation_policy, include_screen=True, observe_event=observe_event)

    @contextmanager
    def _business_read(self):
        control = current_run_control()
        scope = current_operation_scope()
        if control is None:
            yield
            return
        control.wait_sync(scope.check_cancelled if scope is not None else None)
        epoch = control.epoch
        yield
        if scope is not None and control.epoch == epoch:
            scope.input_epoch = epoch

    def _read_deep_dive_choice(self, formation_policy, *, include_screen, observe_event=False):
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "识海深潜选项需要桥接输入器。")
        with self._business_read(), target_operation_guard(self.target_runtime), activity(
                "data", "bridge.deep_dive_choice", log_lifecycle=False), self._lock:
            self._ready()
            if not self._capabilities.get("deep_dive_choices"):
                raise TargetRuntimeError("deep_dive_choice_unsupported", "当前桥接宿主未提供识海深潜选项。")
            if include_screen and not self._capabilities.get("deep_dive_screen"):
                raise TargetRuntimeError("deep_dive_screen_unsupported", "当前桥接宿主未提供识海深潜原生页面读取。")
            args = {"command": "read", "include_screen": include_screen, **(formation_policy or {})}
            sample_event = self._deep_dive_trace or observe_event
            if sample_event:
                args["event_trace"] = "sample"
            reply = self._client.request("deep_dive_choice", args,
                                         viewport=self._viewport, timeout=5.0)
            snapshot = reply.get("result", {}).get("choice")
            if sample_event and isinstance(snapshot, dict):
                event_trace = snapshot.pop("event_trace", None)
                if observe_event and isinstance(event_trace, dict):
                    snapshot["event_trace"] = event_trace
                trace = dict(event_trace) if isinstance(event_trace, dict) else {"status": "missing"}
                records = trace.pop("records", [])
                trace["choice_kind"] = snapshot.get("kind")
                trace["choice_status"] = snapshot.get("status")
                trace["choice_wait_reason"] = snapshot.get("wait_reason")
                if records or trace != self._deep_dive_trace_state:
                    # The RPC receipt already carries the sampled protocols. Keep this view for failure diagnostics.
                    log_event("deep_dive.event_trace", detail=True, snapshot=trace, records=records)
                self._deep_dive_trace_state = trace
        if (not isinstance(snapshot, dict) or snapshot.get("schema") != "resonance_pc.deep_dive_choice.v1"
                or snapshot.get("kind") not in {"none", "options", "cards", "replacement",
                                                "battle_defeat", "battle_victory", "rest_shortage", "rest_finish",
                                                "battle_retry_confirm",
                                                "rest_main", "rest_recruit", "rest_revive", "rest_intensify",
                                                "rest_awake", "rest_feedback",
                                                "shop", "shop_feedback", "opening", "cleanup",
                                                "item_feedback", "boss_entry", "event_end",
                                                "formation_fill", "formation_start", "formation_leave",
                                                "formation_quit", "formation_finish"}
                or snapshot.get("status") not in {"absent", "waiting", "ready", "submitted"}
                or include_screen and not isinstance(snapshot.get("scene"), str)):
            raise TargetRuntimeError("deep_dive_choice_invalid", "桥接器返回了无效的识海深潜选项快照。")
        return snapshot

    def execute_deep_dive_choice(self, target: dict) -> str:
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "识海深潜选项需要桥接输入器。")
        reply = self._execute("deep_dive_choice", target, capability="deep_dive_choices",
                              timeout=3.0, complete=True)
        status = reply.get("result", {}).get("choice", {}).get("status")
        if status == "not_started" and target.get("kind") == "rest_main":
            return status
        if status not in {"applied", "submitted", "waiting", "changed"}:
            raise TargetRuntimeError("deep_dive_choice_invalid", "桥接器返回了无效的识海深潜选项操作状态。")
        return status

    def execute_deep_dive_action(self, command: str, **state) -> str:
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "识海深潜操作需要桥接输入器。")
        reply = self._execute("deep_dive_action", {"command": command, **state},
                              capability="deep_dive_actions", timeout=3.0, complete=True)
        result = reply.get("result", {}).get("action", {})
        status = result.get("status")
        if status not in {"waiting", "ready", "mode_changed", "move_selected",
                          "rotation_previewed", "submitted", "preview_changed",
                          "unsupported_move_options"}:
            raise TargetRuntimeError("deep_dive_action_invalid", "桥接器返回了无效的识海深潜操作状态。")
        return status

    def _read_deep_dive(self, kind):
        if not self.enabled:
            raise TargetRuntimeError("input_bridge_required", "请启用桥接输入器后读取识海深潜棋盘。")
        capability = f"deep_dive_{kind}"
        with self._business_read(), target_operation_guard(self.target_runtime), activity(
                "data", f"bridge.{capability}", log_lifecycle=False), self._lock:
            self._ready()
            if not self._capabilities.get(capability):
                raise TargetRuntimeError("deep_dive_board_unsupported", "当前桥接宿主未提供识海深潜棋盘读取。")
            result = self._client.request("deep_dive_board", {"turn_only": kind == "turn",
                                          "controls_only": kind == "controls"},
                                          viewport=self._viewport, timeout=3.0)["result"]
        board = result.get("board")
        schema = f"resonance_pc.{capability}.v1"
        if not isinstance(board, dict) or board.get("schema") != schema:
            raise TargetRuntimeError("deep_dive_board_invalid", "桥接器返回了无效的棋盘快照。")
        return dict(board, frame=result["frame"])

    def _new_frame_stream(self):
        # A lost stop acknowledgement leaves the mapping owned by this
        # session. Confirm the stop before reusing its shared-memory name.
        self._stop_status_stream()
        return BridgeFrameStream(self._client.session,
                                 max_stale_ms=resolve_runtime_config(self.config).capture.max_stale_ms,
                                 target_key=self._frame_target_key())

    def _stop_status_stream(self):
        if self._status_stream is not None:
            self._client.request("stream_stop", viewport=self._viewport, timeout=2.0)
            self._status_stream.close()
            self._status_stream = None

    def capture_status_frame(self, root_cid):
        """Sample the reconnect dialog without leaving Unity capturing at 30 FPS."""
        with self._lock:
            if not self._client or not self._identity or self._session_root_cid != root_cid:
                return None
            if self._frame_stream is not None:
                return self._frame_stream.capture_stream_frame()
            # Data-only tasks such as Winter Tower never open a business
            # stream. Do not publish the temporary stream to lock-free readers.
            self._ready()
            self._status_stream = self._new_frame_stream()
            try:
                self._client.request("stream_start", {"frame_diagnostics": True},
                                     viewport=self._viewport, timeout=2.0)
                deadline = time.monotonic() + .5
                while True:
                    packet = self._status_stream.capture_stream_frame()
                    if packet is not None or time.monotonic() >= deadline:
                        return packet
                    time.sleep(.005)
            finally:
                self._stop_status_stream()

    def open_frame_stream(self):
        stream = self.active_frame_stream(current_root_cid())
        if stream is not None:
            return stream
        with self._lock:
            self._ready()
            if self._frame_stream is None:
                stream = self._new_frame_stream()
                try:
                    self._client.request("stream_start", {"frame_diagnostics": True},
                                         viewport=self._viewport, timeout=2)
                except BaseException:
                    stream.close()
                    raise
                self._frame_stream = stream
                log_event("capture.bridge_started", stream_id=stream.session_id)
            return self._frame_stream

    def _frame_target_key(self):
        viewport = tuple(self._viewport.get(key) for key in ("width", "height", "generation"))
        size = None
        if self._identity is not None:
            _, hwnd = self._bridge_target()
            if not win32gui.IsIconic(hwnd):
                size = native_client_rect(hwnd)[2:]
        return self._identity, viewport, size

    def validate_frame_cache(self, stream):
        if not self._lock.acquire(blocking=False):
            stream.invalidate_cache()
            raise TargetRuntimeError("capture_stream_replaced", "Bridge frame session is changing")
        try:
            if stream is not self._frame_stream:
                raise TargetRuntimeError("capture_stream_replaced", "Bridge frame session changed")
            if stream.target_key is None:
                return
            identity, viewport, size = self._frame_target_key()
            expected_identity, expected_viewport, expected_size = stream.target_key
            if (identity != expected_identity or viewport != expected_viewport
                    or (size is not None and expected_size is not None and size != expected_size)
                    or (self._client is not None and self._needs_hello)):
                raise TargetRuntimeError("viewport_changed", "Bridge target window or viewport changed")
        except TargetRuntimeError:
            stream.invalidate_cache()
            raise
        except Exception as exc:
            stream.invalidate_cache()
            raise TargetRuntimeError("viewport_changed", "Bridge target geometry is unavailable") from exc
        finally:
            self._lock.release()

    def active_frame_stream(self, root_cid):
        stream = self._frame_stream
        return stream if root_cid == self._session_root_cid else None

    def click(self, x=None, y=None, button="left", clicks=1, interval=None):
        _, button_id = mouse_button(button)
        n = max(int(clicks), 1)
        spacing = self._timing("key_interval_ms", 40) if interval is None else seconds(interval)
        post = self._timing("click_post_delay_ms", 30)
        if x is not None and y is not None:
            finite(x); finite(y)
        with self._lock:
            self._ready()
            point = self._point(x, y)
            self._execute("click", {"x": point[0], "y": point[1], "button": button_id,
                                    "clicks": n, "interval": spacing, "post_delay": post},
                          endpoint=point, timeout=10 + n * (post + spacing + 1), complete=True)

    def move_to(self, x, y, duration=None):
        finite(x); finite(y)
        duration = self._duration(duration)
        with self._lock:
            self._ready()
            point = self._point(x, y)
            self._execute("move", {"x": point[0], "y": point[1], "duration": duration},
                          endpoint=point, timeout=duration + 10)

    def move_relative(self, dx, dy, duration=None):
        finite(dx); finite(dy)
        with self._lock:
            self._ready()
            x, y = self._point(None, None)
            self.move_to(x + int(dx), y + int(dy), duration)

    def button(self, button, down):
        name, button_id = mouse_button(button)
        with self._lock:
            self._execute("button_down" if down else "button_up", {"button": button_id})
            (self._held.add if down else self._held.discard)(name)

    def drag(self, start_x, start_y, end_x, end_y, button="left", duration=None,
             hold_before_release_sec=0.0, *, stop_inertia=None):
        _, button_id = mouse_button(button)
        duration, hold = self._duration(duration), seconds(hold_before_release_sec)
        finite(end_x); finite(end_y)
        for value in (start_x, start_y):
            if value is not None:
                finite(value)
        stop = self.config.get("resonance_pc.input.stop_inertia", True) if stop_inertia is None else stop_inertia
        if not isinstance(stop, bool):
            raise TargetRuntimeError("input_parameter_invalid", "stop_inertia must be boolean.")
        with self._lock:
            self._ready()
            start, end = self._point(start_x, start_y), self._point(end_x, end_y)
            self._execute("drag", {"x": start[0], "y": start[1], "to_x": end[0], "to_y": end[1],
                                   "duration": duration, "hold": hold, "button": button_id,
                                   "stop_inertia": stop}, "direct_drag", endpoint=end,
                          timeout=duration + hold + 10, complete=True)

    def scroll(self, amount, direction="down"):
        ticks = max(abs(int(amount)), 1)
        signed = -ticks if str(direction or "down").lower() == "down" else ticks
        self._execute("scroll", {"signed_detents": signed}, "scroll")

    def release_all(self):
        with activity("input", "release_all", log_lifecycle=False, backend="bridge"), self._lock:
            had_held_buttons = bool(self._held)
            if self._client:
                self._accept(self._client.request("release_all", viewport=self._viewport))
                self._held.clear()
            if self._client or self._held:
                log_event("input.release_result", backend="bridge", detail=not had_held_buttons, success=not self._held,
                          remaining_mouse_buttons=sorted(self._held))

    def cancel_input(self):
        with activity("input", "cancel_input", log_lifecycle=False, backend="bridge"):
            return self._cancel_input()

    def _cancel_input(self):
        with self._state_lock:
            self._cancel_epoch += 1
            client = self._client
        if client:
            self._accept(client.request("cancel", viewport=self._viewport))
            client.uncertain = False
        had_held_buttons = bool(self._held)
        self._held.clear()
        if client or had_held_buttons:
            log_event("input.release_result", backend="bridge", detail=not had_held_buttons,
                      success=True, remaining_mouse_buttons=[])

    async def run_async(self, function, *args, **kwargs):
        # Shield keeps the worker alive until native cancellation and cleanup complete.
        token = threading.Event()

        def invoke():
            marker = _CANCEL_TOKEN.set(token)
            try:
                if token.is_set():
                    raise TargetRuntimeError("input_cancelled", "Queued input was cancelled.")
                return function(*args, **kwargs)
            finally:
                _CANCEL_TOKEN.reset(marker)

        task = asyncio.create_task(tracked_to_thread(invoke))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            token.set()
            cleanup = asyncio.create_task(tracked_to_thread(self.cancel_input))
            try:
                await asyncio.shield(cleanup)
            finally:
                try:
                    await asyncio.shield(task)
                except (TargetRuntimeError, asyncio.CancelledError):
                    pass
            raise

    def close_for_task(self, cid):
        with self._lock:
            if self._session_root_cid == cid:
                self.close()

    def close(self, *, unload=False):
        with activity("input", "close", log_lifecycle=False, backend="bridge"), self._lock:
            client = self._client
            stream = self._frame_stream or self._status_stream
            if stream is not None:
                # Reject new reads before stopping native production. Keep the
                # client/session on a lost close acknowledgement so it can retry.
                stream.stop_reading()
            if client:
                try:
                    if stream is not None:
                        client.request("stream_stop", viewport=self._viewport, timeout=2.0)
                except TargetRuntimeError as exc:
                    log_event("capture.bridge_stop_unconfirmed", code=exc.code)
                if self._deep_dive_trace_state is not None:
                    try:
                        client.request("deep_dive_choice", {"command": "read", "event_trace": "stop"},
                                       viewport=self._viewport, timeout=2.0)
                    except TargetRuntimeError as exc:
                        log_event("deep_dive.event_trace_stop_unconfirmed", code=exc.code)
                    self._deep_dive_trace_state = None
                try:
                    client.request("close", viewport=self._viewport, timeout=2.0)
                except TargetRuntimeError as exc:
                    # A lost close acknowledgement is followed by session_invalid.
                    # A process that has exited cannot still own virtual input.
                    if exc.code != "session_invalid" and psutil.pid_exists(client.pid):
                        raise
            if stream is not None:
                stream.close()
                self._frame_stream = None
                self._status_stream = None
                log_event("capture.bridge_closed", stream_id=stream.session_id)
            self._client = None
            self._session_root_cid = None
            self._held.clear()
            self._position = None
            self._identity = None
            self._needs_hello = True
            self._capabilities.clear()
            if unload and self._last_host is not None:
                host = self._last_host
                self._last_host = None
                try:
                    host.request("unload_host", {"host_instance": host.host_instance}, timeout=2.0)
                except TargetRuntimeError as exc:
                    if exc.code not in {"session_invalid", "input_bridge_unavailable", "input_session_busy"}:
                        log_event("input.bridge_unload_unconfirmed", code=exc.code)

    def shutdown(self):
        """Framework lifecycle hook: cancel first, so shutdown does not wait for a long drag."""
        try:
            self.cancel_input()
        finally:
            self.close(unload=True)
