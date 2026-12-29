"""Desktop runner lifecycle, event projection and cancellation."""

from __future__ import annotations

import asyncio
import itertools
import os
import threading
import time
import uuid
import weakref
from typing import Any, Callable

from packages.aura_game import SubprocessGameRunner
from packages.resonance_shared.battle_schedule import BATTLE_PROGRESS_EVENT
from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.observability.logging.coordinator import get_session_descriptor, subscribe

from packages.resonance_desktop.config_repository import TRADE_PREVIEW_REQUEST_KEYS
from packages.resonance_desktop.battle_progress import BattleExecutionProgress
from .tasks import AUTO_PRISON_PROGRESS, TOOLS_BY_REF
from packages.resonance_desktop.logic import (
    DEEP_DIVE_LOOP_PROGRESS_EVENT,
    PC_CONSCIOUSNESS_DEEP_DIVE_LOOP_TASK_REF,
    PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF,
    PC_BATTLE_TASK_REF,
    PC_BSTOWER_TASK_REF,
    PC_AUTO_PRISON_MANAGEMENT_TASK_REF,
    PC_GAME_NAME,
    PC_TRADE_PREVIEW_TASK_REF,
    PC_TRADE_TASK_REF,
    TERMINAL_STATUSES,
    TRADE_PROGRESS_EVENT,
    TRADE_PROGRESS_SCHEMA,
    extract_run_id,
    extract_battle_cleanup_evidence,
    extract_status,
    normalize_run_payload,
    normalize_trade_task_inputs,
    recovery_snapshot_task_input,
)

RunnerFactory = Callable[[], Any]


DEEP_DIVE_PLANNED_RUN_PROGRESS_EVENT = "task.resonance_pc_deep_dive_planned_run_progress"
DEEP_DIVE_OPENING_PROGRESS_EVENT = "task.resonance_pc_deep_dive_opening_progress"


class RunnerBridge:
    def __init__(self, runner_factory: RunnerFactory | None = None, *, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._loop = loop
        self._listeners: dict[str, list[Callable[..., None]]] = {}
        if runner_factory is None:
            base_path = str(os.environ.get("AURA_BASE_PATH") or "").strip()
            runner_factory = lambda: SubprocessGameRunner(
                env_overrides={"AURA_BASE_PATH": base_path} if base_path else None,
            )
        self._runner_factory = runner_factory
        self._runner: Any | None = None
        self._retiring_runner = False
        self._use_input_bridge = False
        self._runner_input_bridge = False
        self._target_executable_path = ""
        self._runner_target_executable_path = ""
        self._shutdown_requested = threading.Event()
        self._closed = False
        self._busy = False
        self._current_cid = ""
        self._tool_sequence: int | None = None
        self._battle_execution = BattleExecutionProgress("")
        self._deep_loop_sample: dict[str, Any] = {}
        self._deep_child_sample: dict[str, Any] = {}
        self._deep_opening_sample: dict[str, Any] = {}
        self._current_item: dict[str, Any] | None = None
        self._started_monotonic = 0.0
        self._cancel_sent = False
        self._timeout_cancel = False
        self._battle_soft_stop_requested = False
        self._close_after_battle = False
        self._poll_error_count = 0
        self._input_close_failed = False
        self._history_auto_refresh = True
        self._ticket_counter = itertools.count(1)
        self._poll_timer: asyncio.TimerHandle | None = None
        self._log_display_id = uuid.uuid4().hex
        self._log_unsubscribe: Callable[[], None] | None = None
        self._subscribe_log_messages()

    def on(self, event: str, listener: Callable[..., None]) -> None:
        self._listeners.setdefault(event, []).append(listener)

    def _emit(self, event: str, *args: Any) -> None:
        for listener in self._listeners.get(event, ()):
            listener(*args)

    @property
    def current_cid(self) -> str:
        return self._current_cid

    @property
    def current_task_ref(self) -> str:
        return str((self._current_item or {}).get("task_ref") or "")

    @property
    def busy(self) -> bool:
        return self._busy

    def _log_message(self, message: str) -> None:
        self._subscribe_log_messages()
        logger.info("[GuiStatus] %s", message, extra={
            "gui_display_id": self._log_display_id,
            "gui_display_message": message,
        })
        if self._log_unsubscribe is None and not self._closed:
            # Isolated/offline widgets may intentionally have no log session.
            self._emit("logMessage", message)

    def _subscribe_log_messages(self) -> None:
        if self._log_unsubscribe is not None or self._closed or get_session_descriptor() is None:
            return
        weak_self = weakref.ref(self)
        display_id = self._log_display_id

        def committed(record) -> None:
            if getattr(record, "gui_display_id", None) != display_id:
                return
            bridge = weak_self()
            if bridge is not None and not bridge._closed:
                message = str(record.gui_display_message)
                if bridge._loop is None:
                    bridge._emit("logMessage", message)
                else:
                    try:
                        bridge._loop.call_soon_threadsafe(bridge._emit, "logMessage", message)
                    except RuntimeError:
                        if not bridge._loop.is_closed():
                            raise

        self._log_unsubscribe = subscribe(committed)

    def _unsubscribe_log_messages(self) -> None:
        unsubscribe, self._log_unsubscribe = self._log_unsubscribe, None
        if unsubscribe is not None:
            unsubscribe()

    def _runner_instance(self) -> Any:
        if self._shutdown_requested.is_set():
            raise RuntimeError("GUI runner is shutting down")
        if not self._busy and (
            isinstance(self._runner, SubprocessGameRunner)
            and self._runner_target_executable_path != self._target_executable_path
        ):
            self._runner.close()
            self._runner = None
        if self._runner is None:
            self._runner = self._runner_factory()
            if isinstance(self._runner, SubprocessGameRunner):
                self._runner.env_overrides["AURA_GUI_INPUT_BRIDGE"] = (
                    "1" if self._use_input_bridge else "0"
                )
                self._runner.env_overrides["AURA_GUI_TARGET_EXE"] = self._target_executable_path
            self._runner_input_bridge = self._use_input_bridge
            self._runner_target_executable_path = self._target_executable_path
        if self._shutdown_requested.is_set():
            if isinstance(self._runner, SubprocessGameRunner):
                self._runner.request_shutdown()
            raise RuntimeError("GUI runner is shutting down")
        return self._runner

    def set_input_bridge_enabled(self, enabled: bool) -> None:
        """Save the desired mode; an active task keeps its existing worker."""
        self._use_input_bridge = bool(enabled)

    def set_history_auto_refresh(self, enabled: bool) -> None:
        """Allow an on-demand history view to handle refreshes after task completion."""
        self._history_auto_refresh = bool(enabled)

    def set_target_executable_path(self, path: str) -> None:
        self._target_executable_path = path

    def _task_runner_instance(self) -> Any:
        # Rebuild only between tasks so no gesture or held button changes backend.
        if (
            isinstance(self._runner, SubprocessGameRunner)
            and (
                self._runner_input_bridge != self._use_input_bridge
                or self._runner_target_executable_path != self._target_executable_path
            )
        ):
            self._runner.close()
            self._runner = None
        return self._runner_instance()

    def request_shutdown(self, *, force: bool = False) -> None:
        """Signal shutdown from any thread. Polling and runner requests stay on the owning thread."""
        self._shutdown_requested.set()
        if force and (self._current_item or {}).get("task_ref") == PC_BATTLE_TASK_REF:
            logger.warning("[NativeBattleStop] forced_worker_exit=true native_stopped=unconfirmed cid=%s", self._current_cid)
        runner = self._runner
        if isinstance(runner, SubprocessGameRunner):
            runner.request_shutdown(force=force)

    def initialize(self) -> None:
        if self._shutdown_requested.is_set():
            return
        self._log_message("正在加载雷索纳斯任务列表。")
        self.refresh_tasks()
        self.refresh_history()
        self.refresh_target()

    def _startup_settings_changed(self) -> bool:
        return (self._runner_target_executable_path != self._target_executable_path
                or self._runner_input_bridge != self._use_input_bridge)

    async def _retire_startup_runner(self) -> None:
        # If close fails, keep the reference. Retry must reclaim it before
        # creating a replacement, and shutdown must still be able to reach it.
        self._retiring_runner = True
        if hasattr(self._runner, "close"):
            await asyncio.to_thread(self._runner.close)
        self._runner = None
        self._retiring_runner = False

    async def prepare_runtime(self) -> None:
        """Serialize startup IPC and keep all listeners on the host event loop."""
        if self._retiring_runner and not self._shutdown_requested.is_set():
            await self._retire_startup_runner()
        while not self._shutdown_requested.is_set():
            runner = self._runner_instance()
            try:
                target = await self._prepare_worker(runner)
            except Exception:
                if not self._shutdown_requested.is_set():
                    await self._retire_startup_runner()
                raise
            if self._shutdown_requested.is_set():
                return
            if self._startup_settings_changed():
                # A settings save raced with an IPC call. Drain it and switch
                # workers before publishing readiness for the new settings.
                await self._retire_startup_runner()
                continue
            self._publish_target(target)
            self._log_message("执行端已就绪。")
            return

    async def _prepare_worker(self, runner: Any) -> dict[str, Any]:
        started = time.perf_counter()
        rows = await asyncio.to_thread(runner.list_tasks, PC_GAME_NAME)
        if self._shutdown_requested.is_set() or self._startup_settings_changed():
            return {}
        logger.info("[Startup] phase=worker_catalog elapsed_ms=%.1f tasks=%d",
                    (time.perf_counter() - started) * 1000, len(rows))
        self._emit("tasksLoaded", list(rows))
        self._log_message(f"已加载 {len(rows)} 个雷索纳斯任务，正在准备识别服务。")
        started = time.perf_counter()
        status = await asyncio.to_thread(runner.start)
        if isinstance(status, dict) and status.get("ready") is False:
            raise RuntimeError("执行端未完成服务初始化。")
        if self._shutdown_requested.is_set() or self._startup_settings_changed():
            return {}
        logger.info("[Startup] phase=scheduler_ready elapsed_ms=%.1f", (time.perf_counter() - started) * 1000)
        started = time.perf_counter()
        try:
            target = await asyncio.to_thread(runner.target_status, game_name=PC_GAME_NAME)
        except RuntimeError as exc:
            # A missing window is a remote error. Broken pipes and timeouts
            # invalidate the worker and must reach the caller.
            target = {"ok": False, "game_name": PC_GAME_NAME, "error": str(exc)}
        logger.info("[Startup] phase=target elapsed_ms=%.1f", (time.perf_counter() - started) * 1000)
        return target

    def refresh_tasks(self) -> None:
        try:
            rows = list(self._runner_instance().list_tasks(PC_GAME_NAME))
        except Exception as exc:  # noqa: BLE001
            self._emit("taskFailed", {"stage": "list_tasks", "error": str(exc)})
            return
        self._emit("tasksLoaded", rows)
        self._log_message(f"已加载 {len(rows)} 个雷索纳斯任务。")

    def refresh_history(self) -> None:
        try:
            rows = list(self._runner_instance().list_runs(limit=50, game_name=PC_GAME_NAME))
        except Exception as exc:  # noqa: BLE001
            self._emit("taskFailed", {"stage": "list_runs", "error": str(exc)})
            return
        self._emit("historyLoaded", [normalize_run_payload(row) for row in rows])

    def refresh_target(self) -> None:
        try:
            payload = self._runner_instance().target_status(game_name=PC_GAME_NAME)
        except Exception as exc:  # noqa: BLE001
            payload = {"ok": False, "game_name": PC_GAME_NAME, "error": str(exc)}
        self._publish_target(payload)

    def _publish_target(self, payload: dict[str, Any]) -> None:
        payload = dict(payload or {})
        payload["target_executable_path"] = (
            self._runner_target_executable_path if self._busy else self._target_executable_path
        )
        self._emit("targetStatusChanged", payload)

    def refresh_input_bridge(self) -> None:
        try:
            payload = self._runner_instance().input_bridge_status()
        except Exception as exc:  # noqa: BLE001
            payload = {"state": "unreachable", "error": str(exc)}
        self._emit("inputBridgeStatusChanged", payload)

    def reinstall_input_bridge(self) -> None:
        if self._busy:
            self._emit("inputBridgeReinstallFinished", "请先停止正在运行的任务，再重装桥接器。")
            return
        try:
            payload = self._runner_instance().reinstall_input_bridge()
        except Exception as exc:  # noqa: BLE001
            logger.warning("[InputBridge] reinstall failed: %s", exc)
            self.refresh_input_bridge()
            self._emit("inputBridgeReinstallFinished", str(exc))
        else:
            self._emit("inputBridgeStatusChanged", payload)
            self._emit("inputBridgeReinstallFinished", "")

    def run_pc_task(self, task_ref: str, inputs: object, label: object = None, timeout_sec: float = 0.0) -> None:
        """Run one generic Resonance PC task without enabling bridge queue chaining."""
        if self._busy:
            self._emit("taskFailed", {"stage": "run_pc_task", "error": "已有任务正在运行。"})
            return
        item = self._make_item(PC_GAME_NAME, task_ref, inputs, label, timeout_sec)
        item["kind"] = "workflow_task"
        self._run_item(item)

    def run_pc_trade(self, inputs: object, timeout_sec: float = 0.0) -> None:
        if self._busy:
            self._emit("taskFailed", {"stage": "run_pc_trade", "error": "已有任务正在运行。"})
            return
        run_inputs = dict(inputs or {}) if isinstance(inputs, dict) else {}
        run_inputs.pop("start_city_id", None)
        item = self._make_item(PC_GAME_NAME, PC_TRADE_TASK_REF, run_inputs, "PC 自动跑商", timeout_sec)
        item["kind"] = "trade_run"
        self._run_item(item)


    def preview_pc_trade(self, inputs: object, timeout_sec: float = 0.0) -> None:
        if self._busy:
            self._emit("taskFailed", {"stage": "preview_pc_trade", "error": "已有任务正在运行。"})
            return
        preview_inputs = dict(inputs or {}) if isinstance(inputs, dict) else {}
        preview_inputs = {
            key: value for key, value in preview_inputs.items() if key in TRADE_PREVIEW_REQUEST_KEYS
        }
        item = self._make_item(
            PC_GAME_NAME,
            PC_TRADE_PREVIEW_TASK_REF,
            preview_inputs,
            "计算跑商方案",
            timeout_sec,
        )
        item["kind"] = "trade_preview"
        self._run_item(item)

    def run_pc_battle(self, inputs: object, timeout_sec: float = 0.0) -> None:
        if self._busy:
            self._emit("taskFailed", {"stage": "run_pc_battle", "error": "已有任务正在运行。"})
            return
        run_inputs = dict(inputs or {}) if isinstance(inputs, dict) else {}
        item = self._make_item(
            PC_GAME_NAME,
            PC_BATTLE_TASK_REF,
            run_inputs,
            "PC 自动战斗",
            timeout_sec,
        )
        item["kind"] = "battle_run"
        self._run_item(item)


    def cancel_current(self) -> None:
        if not self._current_cid:
            self._log_message("当前没有可取消的任务。")
            return
        if self._cancel_sent:
            return
        self._request_cancel(reason="user")

    def stop_after_round(self, cid: str) -> dict[str, Any]:
        # Leave immediate cancellation and the normal success path available.
        if (not cid or cid != self._current_cid or self.current_task_ref != PC_BSTOWER_TASK_REF
                or self._cancel_sent or self._shutdown_requested.is_set()):
            raise ValueError("该冬之塔任务未在运行或正在停止。")
        result = self._runner_instance().stop_after_round(cid)
        if not isinstance(result, dict) or result.get("cid") != cid:
            raise RuntimeError("未取得当前冬之塔任务的停止回执。")
        return result

    def poll_current(self) -> None:
        if self._shutdown_requested.is_set():
            return
        if not self._current_cid or not self._current_item:
            self._stop_polling()
            return
        try:
            runner = self._runner_instance()
            events = list(runner.poll_events(limit=200, timeout_sec=0.0))
            self._consume_events(events)
            read = getattr(runner, "get_run_for_poll", None) or runner.get_run
            run = normalize_run_payload(read(self._current_cid))
            if (self.current_task_ref == PC_AUTO_PRISON_MANAGEMENT_TASK_REF
                    and (extract_status(run) in TERMINAL_STATUSES or extract_run_id(run))
                    and (extract_run_id(run) != self._current_cid
                         or run.get("task_ref") not in (None, self.current_task_ref))):
                # Do not relabel a stale visit with the active route's CID or
                # release this worker's input lock on another task's receipt.
                raise RuntimeError("整顿中心经营回执与当前任务不匹配。")
            if extract_status(run) in TERMINAL_STATUSES and not run.get("execution_pending"):
                # The worker can finish between poll_events and get_run. Drain its final
                # progress before publishing the result or allowing the next workflow step.
                last = list(runner.poll_events(limit=200, timeout_sec=0.0))
                self._consume_events(last)
                if len(last) == 200:
                    return  # Keep the owner and CID; yield to requests between large batches.
        except Exception as exc:  # noqa: BLE001
            self._poll_error_count += 1
            # Losing visibility is never proof that the worker exited, including
            # before a user cancellation. Preserve its CID and the busy lock;
            # repeated failures request cancellation but still need a real
            # terminal snapshot with execution_pending=False before draining.
            request_cancel = self._poll_error_count >= 3 and not self._cancel_sent
            self._emit("taskFailed",
                {
                    "stage": "poll_run",
                    "cid": self._current_cid,
                    "error": str(exc),
                    "recoverable": True,
                    "attempt": self._poll_error_count,
                }
            )
            if request_cancel:
                logger.warning("[TaskPoll] cid=%s error=%s", self._current_cid, exc)
                self._log_message("多次无法读取任务状态，正在请求停止并等待确认。")
                self._request_cancel(reason="poll_error")
            return

        self._poll_error_count = 0
        if run:
            self._emit("runUpdated", run)
            status = extract_status(run)
            if status in TERMINAL_STATUSES:
                if run.get("execution_pending", False):
                    return
                if self._runner_input_bridge and self._current_item.get("game_name") == PC_GAME_NAME:
                    try:
                        if not runner.close_task_input(self._current_cid):
                            return
                    except Exception as exc:  # noqa: BLE001
                        if not self._input_close_failed:
                            logger.warning("[TaskInput] cid=%s close error=%s", self._current_cid, exc)
                            self._log_message("游戏操作尚未确认结束，正在重试关闭。")
                            self._input_close_failed = True
                        return
                self._finish_current(run)
                return

        timeout_sec = float(self._current_item.get("timeout_sec") or 0.0)
        pause = run.get("pause") if run else None
        if not isinstance(pause, dict) or pause.get("cid") != self._current_cid:
            pause = {}
        elapsed = time.monotonic() - self._started_monotonic - float(pause.get("paused_seconds", 0.0))
        if (
            timeout_sec > 0
            and not self._cancel_sent
            and pause.get("state", "running") == "running"
            and elapsed >= timeout_sec
        ):
            self._timeout_cancel = True
            self._request_cancel(reason="timeout")

    def close(self) -> None:
        if (not self._shutdown_requested.is_set() and self._current_cid
                and (self._current_item or {}).get("task_ref") == PC_BATTLE_TASK_REF):
            self._close_after_battle = True
            if not self._cancel_sent:
                self._request_cancel(reason="shutdown")
            self._log_message("正在请求作战软停止；等待关闭原生自动并完成收尾后退出。")
            return
        self.request_shutdown()
        self._stop_polling()
        if self._closed:
            self._emit("closeCompleted")
            return
        runner = self._runner
        try:
            if runner is not None and hasattr(runner, "close"):
                runner.close()
        except Exception as exc:
            logger.exception("[GuiShutdown] phase=bridge_close_failed")
            self._emit("closeFailed", str(exc))
            return
        self._runner = None
        self._closed = True
        self._unsubscribe_log_messages()
        logger.info("[GuiShutdown] phase=bridge_closed")
        self._emit("closeCompleted")

    def _make_item(
        self,
        game_name: str,
        task_ref: str,
        inputs: object,
        label: object,
        timeout_sec: float,
    ) -> dict[str, Any]:
        return {
            "ticket": next(self._ticket_counter),
            "game_name": str(game_name),
            "task_ref": str(task_ref),
            "label": str(label or task_ref),
            "inputs": dict(inputs or {}) if isinstance(inputs, dict) else {},
            "timeout_sec": float(timeout_sec if timeout_sec is not None else 0.0),
        }

    def _run_item(self, item: dict[str, Any]) -> None:
        if self._shutdown_requested.is_set():
            return
        self._set_busy(True)
        self._current_cid = ""
        self._current_item = item
        self._tool_sequence = None
        self._cancel_sent = False
        self._timeout_cancel = False
        self._battle_soft_stop_requested = False
        self._poll_error_count = 0
        self._started_monotonic = time.monotonic()
        self._emit("taskStarted", dict(item))
        self._log_message(f"开始执行：{item['label']}")

        try:
            dispatch_inputs = dict(item["inputs"])
            if item["game_name"] == PC_GAME_NAME:
                if item["task_ref"] in {PC_TRADE_TASK_REF, PC_TRADE_PREVIEW_TASK_REF}:
                    dispatch_inputs = normalize_trade_task_inputs(dispatch_inputs)
            if (
                item["game_name"] == PC_GAME_NAME
                and item["task_ref"] == PC_TRADE_TASK_REF
                and dispatch_inputs.get("recovery_snapshot") is not None
            ):
                dispatch_inputs["recovery_snapshot"] = recovery_snapshot_task_input(
                    dispatch_inputs["recovery_snapshot"]
                )
            logger.info("[TaskDispatch] phase=request game=%s task=%s input_fields=%s",
                        item["game_name"], item["task_ref"], sorted(item["inputs"]))
            runner = self._task_runner_instance()
            if item["task_ref"] == PC_AUTO_PRISON_MANAGEMENT_TASK_REF:
                if dispatch_inputs:
                    raise ValueError("整顿中心自动经营不接受任务参数。")
                if (not self._use_input_bridge or not self._runner_input_bridge
                        or isinstance(runner, SubprocessGameRunner) and runner.env_overrides.get("AURA_GUI_INPUT_BRIDGE") != "1"):
                    raise ValueError("整顿中心自动经营需要使用桥接输入器，当前执行端未启用桥接。")
            raw_dispatch = runner.run_task(
                game_name=item["game_name"],
                task_ref=item["task_ref"],
                inputs=dispatch_inputs,
                wait=False,
                timeout_sec=0.0,
            )
            if not isinstance(raw_dispatch, dict):
                raise RuntimeError("任务派发协议异常：后台返回值不是对象。")
            dispatch = normalize_run_payload(raw_dispatch)
            status = str(dispatch.get("status") or "").lower()
            if status not in {"success", "queued"} or dispatch.get("success") is False:
                message = dispatch.get("message") or dispatch.get("error") or "后台未返回成功状态。"
                raise RuntimeError(f"任务派发失败：{message}")
            self._current_cid = extract_run_id(dispatch)
            if not self._current_cid:
                raise RuntimeError("任务派发协议异常：后台返回成功，但缺少 CID。")
            logger.info("[TaskDispatch] phase=accepted game=%s task=%s cid=%s",
                        item["game_name"], item["task_ref"], self._current_cid)
            payload = {"item": dict(item), "dispatch": dispatch, "cid": self._current_cid}
            self._emit("taskDispatched", payload)
            self._start_polling()
        except Exception as exc:  # noqa: BLE001
            logger.error("[TaskDispatch] phase=rejected game=%s task=%s reason=%s",
                         item["game_name"], item["task_ref"], exc)
            self._emit("taskFailed",
                {
                    "stage": "run_task",
                    "task_ref": item["task_ref"],
                    "label": item["label"],
                    "kind": item.get("kind"),
                    "error": str(exc),
                }
            )
            self._reset_current()
            self._set_busy(False)

    def _consume_events(self, events: list[dict[str, Any]]) -> None:
        tool = TOOLS_BY_REF.get(self.current_task_ref)
        stream = tool.progress if tool else None
        if self.current_task_ref == PC_AUTO_PRISON_MANAGEMENT_TASK_REF:
            stream = AUTO_PRISON_PROGRESS
        is_battle = (self._current_item or {}).get("task_ref") == PC_BATTLE_TASK_REF and bool(self._current_cid)
        if is_battle and self._battle_execution.cid != self._current_cid:
            self._battle_execution = BattleExecutionProgress(self._current_cid)
        battle = self._battle_execution
        nodes_changed = False
        for event in events:
            name = str(event.get("name") or "")
            if name == BATTLE_PROGRESS_EVENT:
                payload = event.get("payload")
                if is_battle and isinstance(payload, dict):
                    if nodes_changed:
                        self._emit("battleProgress", {"name": BATTLE_PROGRESS_EVENT, "payload": battle.snapshot()})
                        nodes_changed = False
                    if battle.accept_plan(payload):
                        self._emit("battleProgress", {**event, "payload": battle.snapshot()})
                continue
            if is_battle and name in {"task.started", "task.finished", "node.started", "node.finished",
                                       "node.failed", "node.skipped"}:
                payload = event.get("payload")
                if isinstance(payload, dict) and battle.observe(name, payload):
                    nodes_changed = True
                continue
            if stream is not None and name == stream.event:
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    continue
                sequence = payload.get("sequence")
                previous = self._tool_sequence if self._tool_sequence is not None else stream.initial_sequence
                if (not self._current_cid or payload.get("cid") != self._current_cid
                        or payload.get("schema") != stream.schema
                        or type(sequence) is not int or sequence <= previous):
                    continue
                if stream is AUTO_PRISON_PROGRESS:
                    if not isinstance(payload.get("message"), str) or not payload["message"].strip():
                        continue
                    event = {"name": name, "payload": {
                        key: payload[key] for key in ("schema", "cid", "sequence", "message")
                    }}
                self._tool_sequence = sequence
                self._emit(stream.signal, dict(event))
                continue
            if name == DEEP_DIVE_OPENING_PROGRESS_EVENT:
                if self.current_task_ref == PC_CONSCIOUSNESS_DEEP_DIVE_LOOP_TASK_REF:
                    self._forward_loop_child_progress(event.get("payload"), opening=True)
                continue
            if name == DEEP_DIVE_PLANNED_RUN_PROGRESS_EVENT:
                payload = event.get("payload")
                if self.current_task_ref == PC_CONSCIOUSNESS_DEEP_DIVE_LOOP_TASK_REF:
                    self._forward_loop_child_progress(payload)
                    continue
                if (isinstance(payload, dict) and self._current_cid
                        and (self._current_item or {}).get("task_ref") == PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF
                        and payload.get("schema") == "resonance_pc.deep_dive_planned_run.v1"
                        and payload.get("cid") == self._current_cid):
                    previous = getattr(self, "_deep_dive_planned_progress_cursor", ("", 0))
                    sequence = payload.get("sequence")
                    if type(sequence) is int and (previous[0] != self._current_cid or sequence > previous[1]):
                        self._deep_dive_planned_progress_cursor = (self._current_cid, sequence)
                        self._emit("deepDivePlannedRunProgress", dict(event))
                continue
            if name == DEEP_DIVE_LOOP_PROGRESS_EVENT:
                payload=event.get('payload')
                if (isinstance(payload,dict) and self._current_cid
                        and (self._current_item or {}).get('task_ref') == PC_CONSCIOUSNESS_DEEP_DIVE_LOOP_TASK_REF
                        and payload.get('schema') == 'resonance_pc.deep_dive_loop.v1'
                        and payload.get('cid') == self._current_cid):
                    previous=getattr(self,'_deep_dive_progress_cursor',('',0))
                    sequence=payload.get('sequence')
                    if type(sequence) is int and (previous[0]!=self._current_cid or sequence>previous[1]):
                        self._deep_dive_progress_cursor=(self._current_cid,sequence)
                        same_cycle = payload.get("cycle_cid") == self._deep_loop_sample.get("cycle_cid")
                        if not same_cycle or payload.get("stage") != "single" or payload.get("status") != "running":
                            self._deep_child_sample = {}
                        if not same_cycle or payload.get("stage") != "entry" or payload.get("status") != "running":
                            self._deep_opening_sample = {}
                        self._deep_loop_sample = dict(payload)
                        snapshot = dict(payload)
                        if self._deep_child_sample:
                            snapshot["planned_run"] = self._deep_child_sample
                        if self._deep_opening_sample:
                            snapshot.update(opening_reward=self._deep_opening_sample["reward"],
                                            opening_sequence=self._deep_opening_sample["sequence"])
                        self._emit("deepDiveLoopProgress", {**event, "payload": snapshot})
                continue
            if name != TRADE_PROGRESS_EVENT:
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            schema = str(payload.get("schema") or "")
            if schema != TRADE_PROGRESS_SCHEMA:
                continue
            if str(payload.get("cid") or "") != self._current_cid:
                continue
            self._emit("tradeProgress", dict(event))

        if nodes_changed:
            self._emit("battleProgress", {"name": BATTLE_PROGRESS_EVENT, "payload": battle.snapshot()})

    def battle_progress_snapshot(self, cid: str) -> dict:
        if not cid or cid != self._battle_execution.cid:
            return {}
        return self._battle_execution.snapshot(history=True)

    def _forward_loop_child_progress(self, payload: Any, *, opening: bool = False) -> None:
        outer = self._deep_loop_sample
        stage = "entry" if opening else "single"
        schema = "resonance_pc.deep_dive_opening.v1" if opening else "resonance_pc.deep_dive_planned_run.v1"
        if (not isinstance(payload, dict) or not self._current_cid
                or outer.get("cid") != self._current_cid or outer.get("stage") != stage
                or outer.get("status") != "running" or not outer.get("cycle_cid")
                or payload.get("parent_cid") != outer["cycle_cid"]
                or payload.get("schema") != schema
                or not payload.get("cid")):
            return
        previous = self._deep_opening_sample if opening else self._deep_child_sample
        sequence = payload.get("sequence")
        if type(sequence) is not int or (previous and (
                previous["cid"] != payload["cid"] or sequence <= previous["sequence"])):
            return
        if opening:
            reward = payload.get("reward")
            if not isinstance(reward, dict) or reward.get("owner_id") != outer["cycle_cid"]:
                return
            self._deep_opening_sample = dict(payload)
            snapshot = {**outer, "opening_reward": reward, "opening_sequence": sequence}
        else:
            self._deep_child_sample = dict(payload)
            snapshot = {**outer, "planned_run": self._deep_child_sample}
        self._emit("deepDiveLoopProgress", {
            "name": DEEP_DIVE_LOOP_PROGRESS_EVENT,
            "payload": snapshot,
        })

    def _request_cancel(self, *, reason: str) -> None:
        self._cancel_sent = True
        battle = (self._current_item or {}).get("task_ref") == PC_BATTLE_TASK_REF
        try:
            runner = self._runner_instance()
            if battle:
                stop = getattr(runner, "request_battle_stop", None)
                if not callable(stop):
                    raise RuntimeError("执行端不支持作战软停止；原生自动停止尚未确认。")
                result = stop(self._current_cid)
                if (not isinstance(result, dict) or result.get("status") != "success"
                        or not (result.get("soft_stop_requested") is True or result.get("already_finished") is True
                                or result.get("paused_cancel_requested") is True)):
                    raise RuntimeError("执行端未接受作战软停止；原生自动停止尚未确认。")
                battle = result.get("paused_cancel_requested") is not True
                self._battle_soft_stop_requested = battle
            else:
                result = runner.cancel_task(self._current_cid)
        except Exception as exc:  # noqa: BLE001
            self._cancel_sent = False
            message = str(exc)
            if battle:
                message = f"作战软停止请求失败，原生自动停止未确认：{message}"
                logger.warning("[NativeBattleStop] soft_request_failed=true native_stopped=unconfirmed cid=%s error=%s", self._current_cid, exc)
            self._emit("taskFailed", {"stage": "cancel_task", "cid": self._current_cid, "error": message})
            return
        payload = {
            "cid": self._current_cid,
            "reason": reason,
            "timeout": reason == "timeout",
            "soft_stop": battle,
            "result": result if isinstance(result, dict) else {"result": result},
        }
        self._emit("cancelRequested", payload)
        if battle:
            self._log_message("已请求作战软停止，等待原生自动关闭与页面收尾；不会启动后续工作流程。")
            return
        self._log_message(
            f"已因等待超时请求取消任务 {self._current_cid}。"
            if reason == "timeout"
            else f"正在停止任务 {self._current_cid}，等待旧任务退出后才能再次运行。"
        )

    def _finish_current(self, run: dict[str, Any]) -> None:
        if self._shutdown_requested.is_set():
            self._reset_current()
            return
        item = dict(self._current_item or {})
        payload = dict(run)
        payload.setdefault("cid", self._current_cid)
        payload["gui_timeout_cancelled"] = self._timeout_cancel
        payload["gui_soft_stop_requested"] = self._battle_soft_stop_requested
        payload["gui_item"] = item
        battle_evidence = (
            extract_battle_cleanup_evidence(payload, expected_cid=self._current_cid)
            if item.get("task_ref") == PC_BATTLE_TASK_REF else {}
        )
        if item.get("task_ref") == PC_BATTLE_TASK_REF and self._battle_soft_stop_requested:
            business = battle_evidence
            structural = business.get("structural")
            if isinstance(structural, dict):
                if structural.get("native_stopped") is True:
                    self._log_message("执行端已确认原生自动关闭。")
                else:
                    logger.warning("[NativeBattleStop] terminal_without_native_stop_confirmation cid=%s", self._current_cid)
                    self._log_message("后台任务已结束，但原生自动停止未确认，请在游戏内手动检查。")
            elif extract_status(payload) != "success":
                logger.warning("[NativeBattleStop] terminal_error_native_stopped=unconfirmed cid=%s", self._current_cid)
                self._log_message("后台异常结束，原生自动停止未确认，请在游戏内手动检查。")
        elif item.get("task_ref") == PC_BATTLE_TASK_REF:
            structural = battle_evidence.get("structural")
            if isinstance(structural, dict) and structural.get("native_stopped") is not True:
                logger.warning("[NativeBattleStop] execution_failed_native_stop_unconfirmed cid=%s", self._current_cid)
                self._log_message("构析执行异常，原生自动停止未确认；后续流程已阻止，请在游戏内手动检查。")
        self._emit("taskFinished", payload)
        self._log_message(f"执行结束：{item.get('label', '')}")
        if self._close_after_battle and not self._battle_close_is_confirmed(battle_evidence):
            # The task may be terminal while the game's native automation is
            # still running. Keep its identity/busy lock for explicit force-exit;
            # a failed soft cleanup must not silently become worker termination.
            self._stop_polling()
            message = "后台任务已结束，但原生自动停止未确认；请在游戏内手动检查，再次关闭窗口可明确选择强制退出。"
            logger.warning("[NativeBattleStop] close_blocked=true native_stopped=unconfirmed cid=%s", self._current_cid)
            self._log_message(message)
            self._emit("closeFailed", message)
            return
        self._reset_current()
        if self._close_after_battle:
            self._close_after_battle = False
            self._set_busy(False)
            self.close()
            return
        if self._history_auto_refresh:
            self.refresh_history()
        self.refresh_target()
        self._set_busy(False)

    @staticmethod
    def _battle_close_is_confirmed(business: dict[str, Any]) -> bool:
        if business.get("schema") != "resonance_pc.battle_plan_result.v1":
            return False
        structural = business.get("structural")
        if isinstance(structural, dict):
            return (
                structural.get("schema") == "resonance_pc.structural_native_result.v1"
                and structural.get("mode") == "native_auto"
                and structural.get("native_stopped") is True
            )
        if "structural" not in business or structural is not None:
            return False
        cleanup = business.get("cleanup")
        if not isinstance(cleanup, dict) or business.get("status") not in {
            "cancelled", "skipped", "completed", "stopped",
        }:
            return False
        return (
            cleanup.get("returned_to_main") is True
            or (cleanup.get("touched_game") is False and cleanup.get("required") is False)
        )

    def _reset_current(self) -> None:
        self._stop_polling()
        self._deep_loop_sample = {}
        self._deep_child_sample = {}
        self._deep_opening_sample = {}
        self._tool_sequence = None
        self._current_cid = ""
        self._current_item = None
        self._cancel_sent = False
        self._timeout_cancel = False
        self._battle_soft_stop_requested = False
        self._poll_error_count = 0
        self._input_close_failed = False

    def _start_polling(self) -> None:
        if self._loop is not None and self._poll_timer is None:
            self._poll_timer = self._loop.call_later(0.5, self._poll_tick)

    def _poll_tick(self) -> None:
        timer = self._poll_timer
        try:
            self.poll_current()
        finally:
            if timer is not None and self._poll_timer is timer:
                self._poll_timer = None
                if self._current_cid and not self._shutdown_requested.is_set():
                    self._start_polling()

    def _stop_polling(self) -> None:
        if self._poll_timer is not None:
            self._poll_timer.cancel()
            self._poll_timer = None

    def _set_busy(self, value: bool) -> None:
        if self._busy == value:
            return
        self._busy = value
        self._emit("busyChanged", value)
