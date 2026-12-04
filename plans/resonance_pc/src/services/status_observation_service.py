"""Per-run observation of shared client frames and exclusive modal handling."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from numbers import Real
import math
from threading import RLock
import time

from packages.aura_core.api import service_info
from packages.aura_core.observability.logging.core_logger import logger
from packages.aura_core.observability.runtime_trace import log_event
from packages.aura_core.scheduler.operation_scope import OperationScope, TargetOperationBusy
from packages.resonance_shared.battle_control import stop_requested

from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.services.observation_service import Frame, Observation
from ._reconnect_rule import reconnect_rule


@dataclass(frozen=True)
class StatusRule:
    name: str
    region: tuple[int, int, int, int]
    probe: Callable[[Frame], Observation]
    enabled: Callable[[], bool] = lambda: True
    handler: Callable[[StatusObservationRun, StatusRule, tuple, Observation], Awaitable[None]] | None = None
    priority: int = 0
    pause_state: str = "handling_state"


def capture_interval(config, task_ref):
    def mapping(value, name):
        if not isinstance(value, dict):
            raise ValueError(f"resonance_pc.observation.{name} must be a mapping")
        return value

    config = mapping(config, "settings")
    tasks = mapping(config.get("tasks", {}), "tasks")
    override = mapping(tasks.get(task_ref, {}), f"tasks[{task_ref}]")
    key = "fallback_capture_interval_sec"
    for source in (config, override):
        if key in source:
            value = source[key]
            if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"resonance_pc.observation.{key} for {task_ref} must be positive finite seconds")
    return float(override.get(key, config.get(key, 30)))


def enclosing_region(regions):
    left = min(x for x, _, _, _ in regions)
    top = min(y for _, y, _, _ in regions)
    right = max(x + w for x, _, w, _ in regions)
    bottom = max(y + h for _, y, _, h in regions)
    return left, top, right - left, bottom - top


def _covers(outer, inner):
    x, y, w, h = outer
    left, top, width, height = inner
    return left >= x and top >= y and left + width <= x + w and top + height <= y + h


class StatusObservationRun:
    def __init__(self, control, runtime, observation, rules, interval, *, monotonic=time.monotonic):
        self.control = control
        self.runtime = runtime
        self.observation = observation
        self.rules = tuple(rules)
        self.interval = interval
        self.now = monotonic
        self._lock = RLock()
        self._loop = asyncio.get_running_loop()
        self._owner = asyncio.current_task()
        self._wake = asyncio.Event()
        self._started = self.now()
        self._next_enabled = {}
        self._last_valid = {}
        self._last_attempt = {}
        self._last_frame = {}
        self._last_results = {}
        self._active = None
        self._target = None
        self._closed = False

    @property
    def closed(self):
        return self._closed

    def target_matches(self, identity):
        return self._target == tuple(identity)

    def _enabled(self):
        rules = tuple(rule for rule in self.rules if rule.enabled())
        for rule in rules:
            self._next_enabled.setdefault(rule.name, self._started)
        return rules

    def _due(self, rule):
        return max(self._next_enabled[rule.name], self._last_valid.get(rule.name, 0),
                   self._last_attempt.get(rule.name, 0)) + self.interval

    def offer(self, capture, identity, visible):
        """Scan a business capture before releasing it to its caller."""
        with self._lock:
            if self._closed or self.control.stopped or self._active is not None:
                return {}
            if self._target is not None and identity != self._target:
                self._last_frame.clear()
                self._last_results.clear()
                self._last_valid.clear()
            results = self._scan(capture, identity, visible, self._enabled())
            if results:
                self._target = identity
            winners = [rule for rule in self.rules if rule.handler is not None and rule.name in results
                       and results[rule.name].state == "present"]
            if winners:
                rule = max(winners, key=lambda candidate: candidate.priority)
                if stop_requested(self.control.cid):
                    self._loop.call_soon_threadsafe(self._owner.cancel)
                    return results
                if self.control.pause(rule.pause_state):
                    self._active = (rule, identity, results[rule.name])
                    log_event("status_observation.hit", rule=rule.name, frame_id=results[rule.name].frame_id)
                    self._loop.call_soon_threadsafe(self._wake.set)
            return results

    def _scan(self, capture, identity, visible, rules, *, reuse=False):
        if (capture is None or not capture.success or capture.stale or capture.image is None
                or identity is None or not capture.relative_rect or capture.image_size != capture.relative_rect[2:]):
            return {}
        selected = [rule for rule in rules if _covers(capture.relative_rect, rule.region) and visible(rule.region)]
        if not selected:
            return {}
        rect = enclosing_region(tuple(rule.region for rule in selected))
        x, y, w, h = rect
        left, top = capture.relative_rect[:2]
        timestamp = capture.captured_at_monotonic
        if timestamp is not None and time.monotonic() - timestamp > .5:
            return {}
        frame = Frame.from_image(capture.image[y-top:y-top+h, x-left:x-left+w], roi=rect,
                                 target_identity=identity, timestamp=timestamp, frame_id=capture.frame_id)
        cached = {rule.name: self._last_results[rule.name] for rule in selected
                  if self._last_frame.get(rule.name) == (identity, frame.id)}
        selected = [rule for rule in selected if rule.name not in cached]
        if not selected:
            return cached if reuse else {}
        probes = {rule.name: (lambda source, item=rule: item.probe(source.crop(item.region))) for rule in selected}
        results = self.observation.observe(probes, frame=frame)
        for rule in selected:
            self._last_frame[rule.name] = identity, frame.id
            self._last_results[rule.name] = results[rule.name]
            if results[rule.name].state != "unknown":
                self._last_valid[rule.name] = self.now()
        return {**cached, **results} if reuse else results

    async def _io(self, function, *args):
        with self.control.recovery_io():
            scope = OperationScope(cid=self.control.cid, monotonic=time.monotonic)
            return await scope.run_async(function, *args)

    def _fallback(self, force=False):
        with self._lock:
            rules = self._enabled()
            now = self.now()
            if self._active is not None or not rules or (not force and not any(self._due(rule) <= now for rule in rules)):
                return
            for rule in rules:
                self._last_attempt[rule.name] = now
            region = enclosing_region(tuple(rule.region for rule in rules))
        packet = self.runtime.capture_for_status(region)
        if packet is not None:
            self.offer(*packet)

    async def sample(self, rule, identity):
        def read():
            packet = self.runtime.capture_for_status(rule.region)
            if packet is None or packet[1] != identity:
                return Observation("unknown", reason="target_unavailable")
            with self._lock:
                results = self._scan(*packet, (rule,), reuse=True)
            return results.get(rule.name, Observation("unknown", reason="frame_unavailable"))

        try:
            return await self._io(read)
        except (TargetRuntimeError, TargetOperationBusy) as exc:
            return Observation("unknown", reason=exc.code)

    async def confirm(self, rule, identity):
        def click():
            def locate():
                packet = self.runtime.capture_for_status(rule.region)
                if packet is None or packet[1] != identity:
                    return None
                with self._lock:
                    result = self._scan(*packet, (rule,), reuse=True).get(rule.name)
                return result.client_center if result is not None and result.state == "present" else None

            return self.runtime.confirm_status(identity, locate)

        try:
            return await self._io(click)
        except (TargetRuntimeError, TargetOperationBusy) as exc:
            log_event("status_observation.confirm_unavailable", rule=rule.name, reason=exc.code)
            return False

    async def run(self):
        while not self._closed and not self.control.stopped:
            self._wake.clear()
            with self._lock:
                active = self._active
                rules = self._enabled()
                delay = min((self._due(rule) - self.now() for rule in rules), default=1.)
            if active is not None:
                rule, identity, result = active
                await rule.handler(self, rule, identity, result)
                with self._lock:
                    self._active = None
                    rescan = any(other.name != rule.name for other in self._enabled())
                if rescan and not self.control.stopped:
                    await self._try_fallback(force=True)
                with self._lock:
                    if self._active is None:
                        self.control.resume()
                continue
            if delay <= 0:
                await self._try_fallback()
                continue
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=min(delay, 1.))
            except TimeoutError:
                pass

    async def _try_fallback(self, force=False):
        try:
            await self._io(self._fallback, force)
        except (TargetRuntimeError, TargetOperationBusy) as exc:
            log_event("status_observation.capture_unavailable", reason=exc.code)

    async def close(self, task):
        with self._lock:
            self._closed = True
        self._wake.set()
        if self.control.stopped or asyncio.current_task().cancelling():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@service_info(alias="resonance_pc_status_observation", public=False,
              deps={"config": "core/config", "runtime": "target_runtime",
                    "observation": "plans/aura_base/observation"})
class ResonancePcStatusObservationService:
    def __init__(self, config, runtime, observation):
        self.config = config
        self.runtime = runtime
        self.observation = observation
        self.rules = {}
        self.register(reconnect_rule(StatusRule))

    def register(self, rule):
        if rule.name in self.rules:
            raise ValueError(f"Status rule already registered: {rule.name}")
        self.rules[rule.name] = rule

    @asynccontextmanager
    async def observe_run(self, control, task_ref):
        interval = capture_interval(self.config.get("resonance_pc.observation", {}), task_ref)
        watcher = StatusObservationRun(control, self.runtime, self.observation, self.rules.values(), interval)
        control.observer = watcher
        owner = asyncio.current_task()
        task = asyncio.create_task(watcher.run(), name=f"status-observer:{control.cid}")

        def watch_failure(future):
            if not future.cancelled() and (failure := future.exception()) is not None:
                logger.error("Status observer failed for %s: %s", control.cid, failure, exc_info=failure)
                owner.cancel()

        task.add_done_callback(watch_failure)
        try:
            yield
        except asyncio.CancelledError:
            if task.done() and not task.cancelled() and (failure := task.exception()) is not None:
                raise failure from None
            raise
        finally:
            task.remove_done_callback(watch_failure)
            control.observer = None
            await watcher.close(task)
