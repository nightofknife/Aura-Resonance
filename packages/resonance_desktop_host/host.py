"""Translate desktop IPC to the existing isolated game runner."""

from __future__ import annotations

import asyncio
from collections import deque
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from packages.aura_core.config.loader import get_config_value
from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.observability.logging.log_session import get_log_session, resolve_log_root
from packages.aura_game.executable_locator import find_registry_executables, validate_executable_path
from packages.resonance_desktop import logic
from packages.resonance_desktop.workflow_results import auto_prison_continuation_detail
from .bridge import RunnerBridge
from packages.resonance_desktop.independent_progress_controller import IndependentProgressController
from packages.resonance_desktop.update_checker import find_available_update
from packages.resonance_shared.battle_schedule import BATTLE_PROGRESS_SCHEMA, battle_progress_summary
from packages.resonance_shared.freight_startup import startup_profile_summary

from .settings import GAME_EXECUTABLE, GAME_NAME, Settings, object_value
from .tasks import (
    AUTO_PRISON_PROGRESS, TOOL_PROGRESS_SIGNALS, TOOLS_BY_MODE, TOOLS_BY_REF, RunRequest, failure_fields, history_row,
    prepare_tool, prepare_workflow, present_auto_prison, require_auto_prison, successful_result,
)

_RUN_COMMANDS = frozenset({"run_workflow", "run_tool", "run_trade", "run_battle", "preview_trade"})
_WORKER_WRITES = _RUN_COMMANDS | {"bridge_reinstall", "stop_after_round"}
_WORKER_READS = frozenset({"history", "target", "bridge_status"})


class DesktopHost:
    def __init__(self, root: Path, send: Callable[[dict[str, Any]], None], *, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.closed = asyncio.Event()
        self._disconnect_deadline: asyncio.TimerHandle | None = None
        self._root = root
        self._send = send
        self._settings = Settings(root)
        self._bridge = RunnerBridge(loop=loop)
        self._bridge.set_input_bridge_enabled(self._settings.input_bridge_enabled())
        self._bridge.set_target_executable_path(self._settings.target_executable_path())
        self._progress = IndependentProgressController(self._inspector)
        self._tasks: list[dict[str, Any]] | None = None
        self._preparation: asyncio.Task[None] | None = None
        self._after_preparation: deque[dict[str, Any]] = deque()
        self._preparation_error = ""
        self._desktop_startup = False
        self._history: list[dict[str, Any]] = []
        self._target: dict[str, Any] = {}
        self._bridge_status: dict[str, Any] = {}
        self._lookup_errors: dict[str, str] = {}
        self._reinstall_error = ""
        self._cancel_error = ""
        self._active: RunRequest | None = None
        self._cid = ""
        self._stopping = False
        self._last_poll: dict[str, Any] | None = None
        self._latest_progress: dict[str, Any] | None = None
        self._last_result: dict[str, Any] | None = None
        self._inspector_view: dict[str, Any] | None = None
        self._workflow_id = ""
        self._step_finished: tuple[str, float] | None = None
        self._submission: tuple[str, float] | None = None
        self._workflow_active = False
        self._workflow_error = ""
        self._workflow_error_payload: dict[str, Any] | None = None
        self._workflow_steps: dict[str, dict[str, Any]] = {}
        self._workflow_results: dict[str, dict[str, Any]] = {}
        self._pending: deque[RunRequest] = deque()
        self._close_on_failure = False
        self._recovery_snapshot: dict[str, Any] | None = None
        self._shutdown = False
        self._shutdown_error = ""
        self._closed = False
        self._connected = True
        self._bridge.on("tasksLoaded", self._tasks_loaded)
        self._bridge.on("historyLoaded", self._history_loaded)
        self._bridge.on("targetStatusChanged", self._target_loaded)
        self._bridge.on("inputBridgeStatusChanged", self._bridge_status_loaded)
        self._bridge.on("inputBridgeReinstallFinished", self._bridge_reinstalled)
        self._bridge.on("busyChanged", self._busy_changed)
        self._bridge.on("taskStarted", self._started)
        self._bridge.on("taskDispatched", self._dispatched)
        self._bridge.on("runUpdated", self._run_updated)
        self._bridge.on("cancelRequested", self._cancel_requested)
        self._bridge.on("taskFinished", self._result)
        self._bridge.on("taskFailed", self._failure)
        self._bridge.on("logMessage", self._log_event)
        self._bridge.on("closeCompleted", self._bridge_closed)
        self._bridge.on("closeFailed", self._bridge_close_failed)
        for event in ("battleProgress", "tradeProgress", "deepDiveLoopProgress", "deepDivePlannedRunProgress",
                      AUTO_PRISON_PROGRESS.signal, *TOOL_PROGRESS_SIGNALS):
            self._bridge.on(event, self._backend_progress)
        self._commands = {
            "get_state": self._get_state, "get_config": self._get_config, "save_config": self._save_config,
            "run_workflow": self._run_workflow, "run_tool": self._run_tool, "cancel": self._cancel,
            "stop_after_round": self._stop_after_round,
            "run_trade": self._run_trade, "run_battle": self._run_battle, "preview_trade": self._preview_trade,
            "history": self._get_history, "target": self._get_target, "bridge_status": self._get_bridge_status,
            "bridge_reinstall": self._reinstall_bridge, "shutdown": self._request_shutdown,
            "detect_executable": self._detect_executable, "validate_executable": self._validate_executable,
            "startup_timings": self._startup_timings,
        }

    @staticmethod
    def _startup_timings(args: dict[str, Any]) -> dict[str, Any]:
        # WPF measures from App.OnStartup. Only accept known numeric fields.
        fields = ("process_init", "window_created", "first_render", "host_connected",
                  "hotkeys_finished", "hotkeys_failed", "workflow_config", "workflow_editable",
                  "workflow_failed", "freight_ready", "freight_failed", "battle_ready", "battle_failed",
                  "editors_finished", "runtime_finished")
        values = {key: args[key] for key in fields if type(args.get(key)) is int and args[key] >= 0}
        logger.info("[Startup] phase=wpf milestones_ms=%s", values)
        return {}

    def start_update_check(self) -> None:
        def run() -> None:
            try:
                if latest_tag := find_available_update(base_path=self._root):
                    self._loop.call_soon_threadsafe(self._publish_available_update, latest_tag)
            except Exception:
                if not self._loop.is_closed():
                    logger.exception("[DesktopHost] update check failed")

        threading.Thread(target=run, name="aura-update-check", daemon=True).start()

    def _publish_available_update(self, latest_tag: str) -> None:
        if not self._shutdown:
            self._emit("update_available", {"latest_tag": latest_tag})

    def _receive(self, message: Any) -> None:
        request_id = message.get("id") if isinstance(message, dict) else None
        if type(request_id) not in (str, int):
            request_id = None
        try:
            request = object_value(message, "请求")
            command = request.get("command")
            if not isinstance(command, str) or command not in self._commands:
                raise ValueError(f"未知命令：{command}")
            if request_id is None:
                raise ValueError("请求必须包含字符串或整数 ID。")
            args = object_value(request.get("args", {}), "命令参数")
            if self._shutdown and command not in {"get_state", "shutdown", "cancel"}:
                raise RuntimeError("正在退出执行端。")
            if self._preparation is not None:
                # No second reader may enter the untagged worker pipe while
                # startup owns it. Never queue a run for later execution.
                if command in _WORKER_WRITES:
                    raise RuntimeError("执行端正在初始化，请稍后再试。")
                if (command in _WORKER_READS
                        or command == "get_state" and args.get("refresh_tasks") is True):
                    if len(self._after_preparation) >= 64:
                        raise RuntimeError("执行端正在初始化，等待请求过多，请稍后重试。")
                    self._after_preparation.append(request)
                    return
            if self._preparation_error and (command in _WORKER_READS or command in _WORKER_WRITES):
                raise RuntimeError("执行端初始化失败，请点击刷新目标重试。")
            submitted = time.perf_counter() if command in _RUN_COMMANDS else None
            result = self._commands[command](args)
            if submitted is not None and result.get("accepted"):
                self._submission = (command, submitted)
        except (TypeError, ValueError, OSError, RuntimeError) as exc:
            self._write({"id": request_id, "ok": False, "error": str(exc)})
        except Exception as exc:
            logger.exception("[DesktopHost] command failed")
            self._write({"id": request_id, "ok": False, "error": str(exc)})
        else:
            self._write({"id": request_id, "ok": True, "result": result})

    def _write(self, message: dict[str, Any]) -> None:
        if not self._connected:
            return
        try:
            self._send(message)
        except OSError:
            self._connected = False
            self._loop.call_soon(self._on_disconnect)

    def _emit(self, event: str, data: dict[str, Any]) -> None:
        self._write({"event": event, "data": data})

    def _route(self) -> dict[str, Any]:
        active = self._active
        return {"cid": self._cid, "game_name": logic.PC_GAME_NAME,
                "active_kind": active.kind if active else "", "kind": active.kind if active else "",
                "task_ref": active.task_ref if active else "", "task_id": active.task_id if active else "",
                "mode": active.mode if active else "", "step": active.step if active else "",
                "parent": active.parent if active else "", "workflow_id": self._workflow_id if self._workflow_active else ""}

    def _state(self) -> dict[str, Any]:
        state = {**self._route(), "busy": self._busy(), "workflow_active": self._workflow_active,
                 "stopping": self._stopping, "shutting_down": self._shutdown,
                 "shutdown_error": self._shutdown_error, "tasks": self._tasks or [],
                 "tasks_error": self._lookup_errors.get("list_tasks", ""),
                 "workflow_steps": list(self._workflow_steps.values())}
        if self._active and self._last_poll and self._last_poll.get("pause"):
            state["pause"] = self._last_poll["pause"]
        if self._desktop_startup:
            state.update(runtime_preparing=self._preparation is not None, runtime_error=self._preparation_error)
        if session := get_log_session():
            state["log_root"] = str(session.root)
        return state

    def _publish_state(self, *, catalog_changed: bool = False) -> None:
        state = self._state()
        if self._desktop_startup and not catalog_changed:
            # Full get_state responses always include the catalog. The WPF
            # session merges subsequent deltas before notifying its listeners.
            state.pop("tasks")
        self._emit("state", state)

    def _busy(self) -> bool:
        return self._active is not None or self._bridge.busy or self._workflow_active

    def _require_idle(self, message: str = "当前有任务正在运行，请稍后再试。") -> None:
        if self._busy():
            raise RuntimeError(message)

    async def _prepare_desktop(self) -> None:
        started = time.perf_counter()
        try:
            await self._bridge.prepare_runtime()
        except Exception as exc:
            if not self._shutdown:
                self._preparation_error = str(exc) or type(exc).__name__
                if self._tasks is None:
                    self._lookup_errors["list_tasks"] = self._preparation_error
                logger.exception("[Startup] Desktop runtime initialization failed")
        finally:
            self._preparation = None
            while self._after_preparation:
                self._loop.call_soon(self._receive, self._after_preparation.popleft())
            if self._shutdown:
                self._drained()
            else:
                logger.info("[Startup] phase=desktop_runtime elapsed_ms=%.1f ready=%s",
                            (time.perf_counter() - started) * 1000, not self._preparation_error)
                self._publish_state()

    def _get_state(self, args: dict[str, Any]) -> dict[str, Any]:
        first = args.get("desktop_startup") is True and not self._desktop_startup
        retry = self._desktop_startup and self._preparation_error and args.get("retry_startup") is True
        if not self._shutdown and (first or retry) and not self._busy() and self._preparation is None:
            self._desktop_startup = True
            self._preparation_error = ""
            self._lookup_errors.pop("list_tasks", None)
            self._bridge.set_history_auto_refresh(False)
            self._preparation = self._loop.create_task(self._prepare_desktop())
        elif (not self._shutdown and self._preparation is None and not self._preparation_error
              and (self._tasks is None or args.get("refresh_tasks") is True)):
            self._bridge.refresh_tasks()
        state = self._state()
        if first and self._desktop_startup:
            try:
                state["initial_config"] = self._settings.startup_config()
            except Exception:
                # Preserve the regular section-level error reporting and retry.
                logger.exception("[Startup] Falling back to individual settings requests")
        if "log_root" not in state:
            try:
                configured = os.environ.get("AURA_LOG_ROOT") or get_config_value(
                    "logging.log_dir", "logs", base_path=str(self._root),
                )
                state["log_root"] = str(resolve_log_root(self._root, configured))
            except (OSError, TypeError, ValueError):
                state["log_root"] = None
        latest = self._latest_progress
        if latest and latest.get("battle_progress"):
            observed = self._bridge.battle_progress_snapshot(latest.get("cid", ""))
            if observed:
                latest = {**latest, "battle_progress": observed}
        return {**state, "target": self._target, "bridge_status": self._bridge_status,
                "latest_progress": latest, "last_result": self._last_result,
                "workflow_results": self._workflow_results,
                "root_path": str(self._root)}

    def _tasks_loaded(self, rows: list[dict[str, Any]]) -> None:
        self._lookup_errors.pop("list_tasks", None)
        self._tasks = rows
        self._publish_state(catalog_changed=True)

    def _get_config(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"value": self._settings.get(str(args.get("section") or ""), str(args.get("task_id") or ""))}

    def _save_config(self, args: dict[str, Any]) -> dict[str, Any]:
        section = str(args.get("section") or "")
        value = object_value(args.get("value"), "配置")
        previous_target = None
        if section in {"game", "settings"} and "target_executable_path" in value:
            previous_target = self._settings.target_executable_path()
            if value["target_executable_path"] != previous_target:
                self._require_idle("请先停止正在运行的任务，再切换游戏连接目标。")
        if section in {"game", "settings"} and "use_input_bridge" in value:
            enabled = self._settings.input_bridge_enabled()
            if value["use_input_bridge"] != enabled:
                self._require_idle("请先停止正在运行的任务，再切换桥接输入器。")
        result = self._settings.save(section, value, str(args.get("task_id") or ""))
        if section in {"game", "settings"}:
            self._bridge.set_input_bridge_enabled(self._settings.input_bridge_enabled())
        if previous_target is not None and result["target_executable_path"] != previous_target:
            self._bridge.set_target_executable_path(result["target_executable_path"])
            # Save immediately even during startup. Only the preparation
            # coroutine may switch workers and refresh the target at that time.
            if self._preparation is None and not self._preparation_error:
                self._bridge.refresh_target()
        return {"value": result}

    def _get_history(self, _args: dict[str, Any]) -> dict[str, Any]:
        self._lookup_errors.pop("list_runs", None)
        self._bridge.refresh_history()
        if error := self._lookup_errors.get("list_runs"):
            raise RuntimeError(error)
        return {"rows": self._history}

    def _history_loaded(self, rows: list[dict[str, Any]]) -> None:
        try:
            limit = self._settings.preferences().history_limit
        except (ValueError, TypeError, OverflowError):
            limit = 50
        self._history = [history_row(row) for row in rows[:max(limit, 0)]]
        if not self._desktop_startup:
            self._emit("history", {"rows": self._history})

    def _get_target(self, _args: dict[str, Any]) -> dict[str, Any]:
        self._bridge.refresh_target()
        return self._target

    def _target_loaded(self, target: dict[str, Any]) -> None:
        self._target = target
        self._emit("target", target)

    def _get_bridge_status(self, _args: dict[str, Any]) -> dict[str, Any]:
        self._bridge.refresh_input_bridge()
        return self._bridge_status

    def _bridge_status_loaded(self, status: dict[str, Any]) -> None:
        self._bridge_status = status
        self._emit("bridge_status", status)

    def _bridge_reinstalled(self, error: str) -> None:
        self._reinstall_error = error

    def _reinstall_bridge(self, _args: dict[str, Any]) -> dict[str, Any]:
        self._require_idle("请先停止正在运行的任务，再重装桥接器。")
        self._reinstall_error = ""
        self._bridge.reinstall_input_bridge()
        if self._reinstall_error:
            raise RuntimeError(self._reinstall_error)
        return self._bridge_status

    @staticmethod
    def _validate_executable(args: dict[str, Any]) -> dict[str, Any]:
        path = validate_executable_path(str(args.get("path") or ""), executable_name=GAME_EXECUTABLE)
        return {"valid": path is not None, "path": str(path) if path is not None else ""}

    @staticmethod
    def _detect_executable(args: dict[str, Any]) -> dict[str, Any]:
        if str(args.get("path") or "").strip():
            return DesktopHost._validate_executable(args)
        matches = find_registry_executables(display_name_fragment=GAME_NAME, executable_name=GAME_EXECUTABLE)
        return {"valid": bool(matches), "path": str(matches[0]) if matches else "",
                "matches": [str(path) for path in matches]}

    def _run_workflow(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_idle()
        options = object_value(args.get("options", {}), "流程选项")
        requests, close_on_failure = prepare_workflow(
            self._settings, args.get("steps"), options,
            target_executable_path=self._settings.target_executable_path(),
        )
        self._workflow_id = uuid4().hex
        self._step_finished = None
        self._workflow_active = True
        self._workflow_error = ""
        self._workflow_error_payload = None
        self._recovery_snapshot = None
        self._close_on_failure = close_on_failure
        self._pending = deque(requests)
        self._workflow_steps = {}
        self._workflow_results = {}
        self._last_result = None
        self._latest_progress = None
        self._stopping = False
        self._mark("workflow", "running", "开始执行工作流程。")
        for request in requests:
            self._mark(request.step, "waiting", "等待执行", request=request)
        self._publish_state()
        self._loop.call_soon(self._advance)
        return {"accepted": True, "workflow_id": self._workflow_id}

    def _run_tool(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_idle()
        request = prepare_tool(self._settings, str(args.get("task_ref") or ""), str(args.get("mode") or ""),
                               object_value(args.get("inputs", {}), "任务参数"))
        return self._accept_run(request)

    def _run_trade(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._run_workflow({"steps": [{"id": "trade", "inputs": args.get("inputs", {})}]})

    def _run_battle(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_idle()
        requests, _ = prepare_workflow(self._settings, [{"id": "battle", "inputs": args.get("inputs", {})}], {})
        requests[0].step = ""
        return self._accept_run(requests[0])

    def _preview_trade(self, args: dict[str, Any]) -> dict[str, Any]:
        return self._run_tool({"task_ref": logic.PC_TRADE_PREVIEW_TASK_REF, "inputs": args.get("inputs", {})})

    def _accept_run(self, request: RunRequest) -> dict[str, Any]:
        self._set_active(request)
        self._last_result = None
        self._stopping = False
        self._publish_state()
        self._loop.call_soon(self._dispatch, request)
        return {"accepted": True, "task_ref": request.task_ref, "task_id": request.task_id, "mode": request.mode}

    def _set_active(self, request: RunRequest) -> None:
        self._active = request
        self._cid = ""
        self._last_poll = None
        self._latest_progress = None
        self._inspector_view = None

    def _advance(self) -> None:
        if self._shutdown or not self._workflow_active or self._active or self._bridge.busy:
            return
        if self._stopping or not self._pending:
            self._finish_workflow()
            return
        request = self._pending.popleft()
        self._set_active(request)
        if request.parent:
            self._mark(request.parent, "running", "准备货运")
        self._mark(request.step, "running", f"正在执行{request.label}", request=request)
        self._dispatch()

    def _dispatch(self, expected: RunRequest | None = None) -> None:
        request = self._active
        if request is None or (expected is not None and request is not expected) or self._shutdown or self._stopping:
            return
        try:
            self._dispatch_request(request)
        except Exception as exc:
            logger.exception("[DesktopHost] could not dispatch %s", request.task_ref)
            self._failure({"stage": "run_task", "error": str(exc)})
            if not self._bridge.busy:
                self._busy_changed(False)

    def _dispatch_request(self, request: RunRequest) -> None:
        if request.task_ref == logic.PC_AUTO_PRISON_MANAGEMENT_TASK_REF:
            if request.step != "prison_management" or not self._workflow_active:
                raise ValueError("整顿中心自动经营只能从工作流启动。")
            require_auto_prison(self._settings, request.inputs)
        self._bridge.set_input_bridge_enabled(self._settings.input_bridge_enabled())
        if request.task_id and request.mode not in {"cache", "scan", "plan"}:
            shown_inputs = request.inputs.get("config", request.inputs) if request.task_id == "affix_refresh" else request.inputs
            if request.task_id == "daily_rewards":
                shown_inputs = {"component": request.mode}
            self._progress.begin(request.task_id, shown_inputs, mode=request.mode)
        if request.kind == "trade_run":
            inputs = dict(request.inputs)
            if self._recovery_snapshot is not None:
                inputs["recovery_snapshot"] = self._recovery_snapshot
            self._bridge.run_pc_trade(inputs, request.timeout_sec)
        elif request.kind == "trade_preview":
            self._bridge.preview_pc_trade(request.inputs, request.timeout_sec)
        elif request.kind == "battle_run":
            self._bridge.run_pc_battle(request.inputs, request.timeout_sec)
        else:
            self._bridge.run_pc_task(request.task_ref, request.inputs, request.label, request.timeout_sec)

    def _mark(self, step: str, state: str, detail: str, *, request: RunRequest | None = None,
              result: dict[str, Any] | None = None, cid: str | None = None) -> None:
        previous = self._workflow_steps.get(step, {})
        data = {"id": step, "step": step, "state": state, "detail": detail, "workflow_id": self._workflow_id,
                "label": request.label if request else previous.get("label", "工作流程"),
                "parent": request.parent if request else previous.get("parent", ""),
                "task_ref": request.task_ref if request else previous.get("task_ref", ""),
                "cid": cid if cid is not None else previous.get("cid", "")}
        self._workflow_steps[step] = data
        if result is not None and step != "workflow":
            self._workflow_results[step] = result
        self._emit("workflow_step", {**data, "result": result} if result is not None else data)

    def _mark_current(self, state: str, detail: str, result: dict[str, Any] | None = None) -> None:
        request = self._active
        if not self._workflow_active or not request or not request.step:
            return
        self._mark(request.step, state, detail, request=request, cid=self._cid, result=result)
        if request.parent and state in {"stopping", "cancelled", "failed"}:
            self._mark(request.parent, state, detail, cid=self._cid)

    def _started(self, item: dict[str, Any]) -> None:
        self._emit("progress", {**self._route(), "phase": "started", "item": item,
                                "label": item.get("label", ""), **(self._inspector_view or {})})

    def _dispatched(self, payload: dict[str, Any]) -> None:
        self._cid = logic.extract_run_id(payload)
        if self._submission is not None:
            command, submitted = self._submission
            self._submission = None
            logger.info("[Workflow] phase=first_dispatch command=%s elapsed_ms=%.1f",
                        command, (time.perf_counter() - submitted) * 1000)
        if self._workflow_active and self._active:
            if self._step_finished is not None:
                previous, finished = self._step_finished
                logger.info("[Workflow] phase=step_handoff previous=%s next=%s elapsed_ms=%.1f",
                            previous, self._active.step, (time.perf_counter() - finished) * 1000)
                self._step_finished = None
            self._mark_current("running", f"正在执行{self._active.label}")
        self._emit("progress", {**payload, **self._route(), "phase": "dispatched"})
        self._publish_state()

    @staticmethod
    def _snapshot_content(snapshot: dict[str, Any]) -> dict[str, Any]:
        """Ignore ticking clocks only. Pause transitions and active IDs matter."""
        content = dict(snapshot)
        if isinstance(pause := content.get("pause"), dict):
            content["pause"] = {key: value for key, value in pause.items() if key != "paused_seconds"}
        if isinstance(activities := content.get("pending_activities"), list):
            content["pending_activities"] = [
                {key: value for key, value in row.items() if key != "elapsed_ms"} if isinstance(row, dict) else row
                for row in activities
            ]
        return content

    def _run_updated(self, payload: dict[str, Any]) -> None:
        if self._active is None:
            return
        previous = self._last_poll
        self._last_poll = payload
        if payload == previous or (self._desktop_startup and previous is not None
                                   and self._snapshot_content(previous) == self._snapshot_content(payload)):
            return
        if self._active.task_ref == logic.PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF:
            snapshot = logic.extract_deep_dive_planned_run_result(payload)
            if snapshot:
                self._progress.progress(self._active.task_id, snapshot)
        snapshot = {**payload, **self._route(), "phase": "snapshot", **(self._inspector_view or {})}
        if self._desktop_startup:
            # The terminal result event still carries the full node list.
            snapshot.pop("nodes", None)
        else:
            snapshot["payload"] = payload
        self._emit("progress", snapshot)

    def _inspector(self, task_id: str, view: dict[str, Any], state: str) -> None:
        self._inspector_view = {"task_id": task_id, "view": view, "view_state": state}

    def _backend_progress(self, event: dict[str, Any]) -> None:
        if self._active is None:
            return
        item = self._active
        if item.task_id:
            self._progress.progress(item.task_id, event)
        data = {**event, **self._route(), "phase": "event", **(self._inspector_view or {})}
        if item.kind == "battle_run":
            data["battle_progress"] = event["payload"]
        self._latest_progress = data
        self._emit("progress", data)

    def _stop_after_round(self, args: dict[str, Any]) -> dict[str, Any]:
        cid = args.get("cid")
        if not isinstance(cid, str) or not cid or args.keys() != {"cid"}:
            raise ValueError("完成本轮后停止需要当前任务的 CID。")
        response = {"cid": cid, "accepted": False, "stop_after_round": False}
        if (not self._active or self._active.task_id != "bstower" or self._cid != cid
                or self._stopping or not self._bridge.busy):
            return {**response, "message": "该冬之塔任务未在运行或正在停止。"}
        try:
            result = self._bridge.stop_after_round(cid)
        except (ValueError, RuntimeError, OSError) as exc:
            return {**response, "message": str(exc)}
        accepted = result.get("stop_after_round") is True
        return {"cid": cid, "accepted": accepted, "stop_after_round": accepted,
                "message": result.get("message", "")}

    def _cancel(self, _args: dict[str, Any]) -> dict[str, Any]:
        if not self._busy():
            return {"accepted": False, "cancel_requested": False, "stopping": False}
        self._cancel_error = ""
        if self._workflow_active:
            self._stop_workflow_steps()
        if self._bridge.busy:
            self._bridge.cancel_current()
        else:
            self._cancel_before_dispatch()
            if self._workflow_active:
                self._finish_workflow()
        self._publish_state()
        return {"accepted": not self._cancel_error, "cancel_requested": not self._cancel_error,
                "message": self._cancel_error, "stopping": self._stopping, "cid": self._cid}

    def _cancel_before_dispatch(self) -> None:
        if self._active:
            self._result({"status": "cancelled", "message": "派发前已停止",
                          "gui_item": {"task_ref": self._active.task_ref, "kind": self._active.kind},
                          "final_result": {"user_data": {}}})
        self._active = None

    def _stop_workflow_steps(self) -> None:
        self._pending.clear()
        self._stopping = True
        self._mark_current("stopping", "等待执行端停止确认")

    def _cancel_requested(self, payload: dict[str, Any]) -> None:
        if self._workflow_active and not self._stopping:
            self._stop_workflow_steps()
        self._stopping = True
        self._emit("progress", {**payload, **self._route(), "phase": "cancel_requested"})
        self._publish_state()

    def _failure(self, payload: dict[str, Any]) -> None:
        stage = str(payload.get("stage") or "")
        if stage in {"list_tasks", "list_runs"}:
            self._lookup_errors[stage] = str(payload.get("error") or "")
            self._emit("failure", {**payload, **failure_fields(payload)})
            return
        active = self._active
        data = {**self._route(), **payload, **failure_fields(payload, active.label if active else "")}
        message = str(data.get("failure_text") or payload.get("error") or "执行中断。")
        if stage == "poll_run" and payload.get("recoverable"):
            self._emit("progress", {**data, "phase": "poll_error"})
            self._log_event(message)
            return
        if active and stage == "run_task":
            if active.task_ref == logic.PC_AUTO_PRISON_MANAGEMENT_TASK_REF:
                error = str(payload.get("error") or "")
                if any(word in error for word in ("桥接输入器", "自动经营", "勾选")):
                    message = data["failure_text"] = error
            if active.task_id:
                self._progress.finish(active.task_id, {"reason": message}, "failed")
            if self._workflow_active:
                self._abort_workflow(message, data)
        if stage == "cancel_task":
            self._cancel_error = message
            if not self._workflow_active:
                self._stopping = False
        self._emit("failure", {**data, **(self._inspector_view or {})})

    def _result(self, payload: dict[str, Any]) -> None:
        active = self._active
        if active is None:
            return
        if self._workflow_active:
            self._step_finished = (active.step, time.perf_counter())
        final = logic.extract_final_result(payload)
        failure = failure_fields(payload, active.label)
        data = {**payload, **self._route(), **failure, "business": final,
                "result_text": failure.get("failure_text") or logic.render_result_text(payload)}
        if active.task_ref == logic.PC_AUTO_PRISON_MANAGEMENT_TASK_REF:
            present_auto_prison(data, final)
        elif active.task_ref == logic.PC_PRISON_MANAGEMENT_TASK_REF:
            data["business"] = logic.prison_business_result(payload, final)
            if (logic.extract_status(payload) == "failed" and not payload.get("gui_timeout_cancelled")
                    and not payload.get("gui_soft_stop_requested")):
                data["failure_text"] = logic.prison_failure_detail(data["business"], data["result_text"])
                data["result_text"] = data["failure_text"]
        if active.kind in {"trade_run", "trade_preview"}:
            summary = logic.trade_result_summary(payload)
            if active.kind == "trade_run":
                passenger = logic.extract_freight_passenger_cleanup_evidence(payload, expected_cid=self._cid)
                if passenger:
                    summary["passenger"] = passenger
            data["trade_summary"] = summary
        if active.kind == "battle_run":
            evidence = logic.extract_battle_cleanup_evidence(payload, expected_cid=self._cid)
            data["battle_cleanup"] = evidence
            # A run can finish before the UI queue delivers its final event. The
            # durable root receipt supersedes that event and survives the next workflow step.
            snapshot = logic.extract_battle_progress_snapshot(payload, expected_cid=self._cid)
            latest = self._bridge.battle_progress_snapshot(self._cid)
            if evidence:
                header = {**latest, "schema": BATTLE_PROGRESS_SCHEMA, "cid": self._cid,
                          "stage": evidence.get("status", ""), **snapshot}
                data["battle_progress"] = battle_progress_summary(header, {**snapshot.get("result", {}), **evidence})
            elif latest:
                data["battle_progress"] = latest
        if active.task_id:
            self._complete_inspector(active, data, final)
            data.update(self._inspector_view or {})
        # Avoid re-broadcasting the UID and individual pulls on later state polls.
        self._last_result = ({k: v for k, v in data.items() if k != "task_result"}
                             if active.task_id == "recruit_history" else data)
        self._emit("result", data)
        if self._workflow_active:
            self._complete_workflow_step(active, data, final)

    def _complete_inspector(self, active: RunRequest, data: dict[str, Any], result: dict[str, Any]) -> None:
        tool = TOOLS_BY_MODE.get((active.task_id, active.mode)) or TOOLS_BY_REF[active.task_ref]
        reason = data.get("failure_text")
        if tool.result_key:
            selected = result.get(tool.result_key)
            business = dict(selected) if isinstance(selected, dict) else {}
        else:
            business = dict(data.get("trade_summary") if active.kind == "trade_preview" else result)
        if active.task_id == "prison_management":
            business = logic.prison_business_result(data, business)
        if reason and (active.task_id not in {"prison_management", "bstower"} or not business.get("reason")):
            business["reason"] = reason
        status = logic.extract_status(data)
        state = "success"
        if status == "cancelled" or data.get("gui_soft_stop_requested") or (
            active.task_id == "bstower" and business.get("status") == "cancelled"
        ):
            state = "cancelled"
        elif (active.task_id == "bstower" and status == "success" and not data.get("gui_timeout_cancelled")
              and business.get("status") == "blocked"):
            state = "blocked"
        elif reason or not successful_result(data, business) or not business:
            state = "failed"
        elif active.task_id == "daily_rewards" and (
            business.get("success") is not True or business.get("component") != active.mode
            or business.get("returned_to_main") is not True
            or business.get("status") not in {"collected", "nothing_to_claim", "skipped_no_reminder"}
        ):
            state = "failed"
        elif tool.requires_completed and business.get("status") != "completed":
            state = "failed"
        elif active.task_id == "bstower" and (
            type(business.get("completed_runs")) is not int or business["completed_runs"] < 0
            or (active.inputs["run_count"] > 0 and (
                business["completed_runs"] > active.inputs["run_count"]
                or (business["completed_runs"] < active.inputs["run_count"]
                    and business.get("reason") not in ("stop_after_round", "soul_target_reached", "clarity_reserve"))
            ))
        ):
            state = "failed"
            business["message"] = "冬之塔未确认完成指定轮数。"
            data["result_text"] = data["failure_text"] = business["message"]
        elif active.mode == "planned_run" and (
            business.get("success") is not True or business.get("terminal_reached") is not True
            or business.get("status") != "completed"
        ):
            state = "failed"
        if active.task_id == "recruit_history":
            data["result_text"] = reason or ""
            try:
                records = self._take_recruit_history(business)
                if state == "success":
                    data["task_result"] = records
                    data["result_text"] = f"同步完成，共读取 {business['count']} 条招募记录。"
            except (OSError, ValueError, TypeError, KeyError):
                if state == "success":
                    state = "failed"
                    business["reason"] = "未取得完整的抽卡数据，请重新同步。"
                    data["result_text"] = data["failure_text"] = business["reason"]
        else:
            data["task_result"] = business
        self._progress.finish(active.task_id, business, state)

    def _take_recruit_history(self, receipt: dict[str, Any]) -> dict:
        """Consume the worker's one-use handoff, never a path supplied by a caller."""
        token = receipt.get("transfer")
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
            raise ValueError("Invalid recruitment receipt")
        path = self._root / "user-data" / "recruit-inbox" / f"{token}.json"
        try:
            records = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(records, dict) or not isinstance(records.get("groups"), dict)
                    or not records.get("account_id")
                    or sum(map(len, records["groups"].values())) != receipt["count"]):
                raise ValueError("Incomplete recruitment transfer")
            return records
        finally:
            path.unlink(missing_ok=True)

    def _complete_workflow_step(self, request: RunRequest, payload: dict[str, Any], result: dict[str, Any]) -> None:
        if self._stopping or self._shutdown:
            detail = "执行端已确认任务结束"
            if request.step == "prison_management" and payload.get("prison_state") == "cancelled":
                detail = payload["prison_summary"]
            self._mark_current("cancelled", detail, payload)
            return
        try:
            item = payload.get("gui_item")
            if not isinstance(item, dict) or item.get("task_ref") != request.task_ref:
                raise ValueError(f"{request.label}返回了不匹配的任务结果。")
            if request.step == "battle":
                if (logic.extract_status(payload) != "success" or payload.get("gui_timeout_cancelled")
                        or payload.get("gui_soft_stop_requested")):
                    raise ValueError(payload.get("failure_text") or "作战执行异常或被取消。")
                state, detail = logic.battle_continuation_detail(result)
            elif request.step == "prison_management":
                if (request.task_ref != logic.PC_AUTO_PRISON_MANAGEMENT_TASK_REF
                        or logic.extract_status(payload) != "success" or payload.get("gui_timeout_cancelled")
                        or payload.get("gui_soft_stop_requested") or payload.get("execution_pending")):
                    raise ValueError(payload.get("failure_text") or "整顿中心自动经营被取消或执行异常。")
                state, detail = auto_prison_continuation_detail(result)
            elif not successful_result(payload, result):
                raise ValueError(payload.get("failure_text") or f"{request.label}未成功完成。")
            elif request.step == "refresh_recovery":
                state, detail = self._finish_recovery(result, request.inputs["profile_sections"])
            elif request.step == "rewards":
                state, detail = logic.reward_continuation_detail(result, request.inputs)
            else:
                state, detail = "success", f"{request.label}已完成"
        except ValueError as exc:
            self._abort_workflow(str(exc), payload)
        else:
            self._mark_current(state, detail, payload)
            if request.step in {"battle", "refresh_recovery", "prison_management"}:
                self._log(detail)

    def _finish_recovery(self, result: dict[str, Any], sections: list[str]) -> tuple[str, str]:
        player = logic.validate_recovery_refresh(result, sections)
        self._recovery_snapshot = player
        resources = startup_profile_summary(player, sections)
        return "success", f"货运前数据已刷新：{resources}，数据已保存（CID: {self._cid}）"

    def _abort_workflow(self, message: str, payload: dict[str, Any]) -> None:
        if not self._workflow_error:
            self._workflow_error = message
            self._workflow_error_payload = payload
        self._mark_current("failed", message, payload)
        # A failed automatic visit can mean a changed target, broken bridge or
        # unresolved payment. Even a configured close action must not follow it.
        allow_close = self._close_on_failure and not (
            self._active and self._active.task_ref == logic.PC_AUTO_PRISON_MANAGEMENT_TASK_REF)
        self._pending = deque(row for row in self._pending if allow_close and row.step == "close")
        if self._pending:
            self._log("流程失败，按设置继续执行关闭游戏。")

    def _finish_workflow(self) -> None:
        if self._workflow_error:
            status, message = "failed", self._workflow_error
        elif self._stopping or self._shutdown:
            status, message = "cancelled", "流程已停止。"
        elif (prison := self._workflow_steps.get("prison_management", {})).get("state") in {"success", "partial"}:
            status, message = "success", f"本轮流程已结束。{prison['detail']}"
        else:
            status, message = "success", "全部启用任务已完成。"
        trade_summary = self._workflow_results.get("trade", {}).get("trade_summary", {})
        if island_collections := logic.cape_island_collection_text(trade_summary):
            message = f"{message} · {island_collections}"
        attention = logic.freight_passenger_attention(trade_summary.get("passenger"), cancelled=status != "success")
        if attention:
            message = f"{message} {attention}"
        if trade_summary.get("rubbish_recycling_status"):
            recycling = logic.freight_rubbish_recycling_text(trade_summary)
            if recycling:
                message = f"{message} · {recycling}"
        if status != "success":
            for step, data in list(self._workflow_steps.items()):
                if data["state"] == "waiting":
                    self._mark(step, "skipped", "流程已停止，未执行")
        self._mark("workflow", status, message, result=self._workflow_error_payload)
        self._log(message)
        self._workflow_active = False
        self._pending.clear()
        self._recovery_snapshot = None
        self._stopping = False
        self._publish_state()

    def _busy_changed(self, busy: bool) -> None:
        if not busy:
            self._active = None
            self._cid = ""
            if not self._workflow_active:
                self._stopping = False
            self._loop.call_soon(self._drained)
        self._publish_state()

    def _drained(self) -> None:
        if self._shutdown:
            if self._workflow_active:
                self._finish_workflow()
            if not self._closed and not self._shutdown_error:
                self._bridge.close()
        else:
            self._advance()

    def _log_event(self, message: str) -> None:
        self._emit("log", {**self._route(), "message": message})

    def _log(self, message: str) -> None:
        logger.info("[DesktopHost] %s", message)
        self._log_event(message)

    def _request_shutdown(self, args: dict[str, Any]) -> dict[str, Any]:
        force = args.get("force", False)
        if type(force) is not bool:
            raise ValueError("force 必须为布尔值。")
        self._shutdown = True
        if self._preparation is not None:
            # Signal before the next event-loop turn can begin another stage.
            # _prepare_desktop owns the pipe and closes it in its finally block.
            self._bridge.request_shutdown(force=force)
        else:
            self._loop.call_soon(self._force_close if force else self._graceful_close)
        self._publish_state()
        return {"accepted": True, "pending": not self._closed, "force": force}

    def _graceful_close(self) -> None:
        if self._closed or self._shutdown_error:
            return
        if self._preparation is not None:
            # The owner closes the pipe in its finally block after the last
            # response. request_shutdown itself never sends a pipe command.
            self._bridge.request_shutdown()
            return
        if self._workflow_active:
            self._stop_workflow_steps()
        if not self._bridge.busy:
            self._cancel_before_dispatch()
            self._drained()
        elif self._active and self._active.kind == "battle_run":
            # The bridge requires positive native-automation cleanup evidence here.
            self._bridge.close()
        else:
            self._bridge.cancel_current()

    def _force_close(self) -> None:
        if self._closed:
            return
        try:
            self._bridge.request_shutdown(force=True)
            if self._preparation is not None:
                return
            self._bridge.close()
        except Exception as exc:
            logger.exception("[DesktopHost] forced shutdown failed")
            self._bridge_close_failed(str(exc))
        if not self._connected and not self._closed:
            # No controller remains to acknowledge an unrecoverable shutdown failure.
            self.closed.set()

    def _bridge_closed(self) -> None:
        self._closed = True
        if self._disconnect_deadline is not None:
            self._disconnect_deadline.cancel()
        self.closed.set()

    def _bridge_close_failed(self, message: str) -> None:
        self._shutdown_error = message
        self._emit("failure", {**self._route(), "stage": "shutdown", "error": message, "failure_text": message})
        self._publish_state()

    def _on_disconnect(self) -> None:
        self._connected = False
        if self._closed or self._disconnect_deadline is not None:
            return
        self._shutdown = True
        self._disconnect_deadline = self._loop.call_later(30, self._force_close)
        self._graceful_close()
