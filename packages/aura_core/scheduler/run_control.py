"""Cooperative pause and active-time budget for an opted-in root run."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Condition, RLock
import time

from .cancellation import is_task_cancel_requested


class InputNotSent(RuntimeError):
    """A pause invalidated input before it reached the backend."""


_active_run = ContextVar("active_run_control", default=None)
_recovery_run = ContextVar("recovery_run_control", default=None)
_runs = {}
_runs_lock = RLock()


def current_run_control():
    return _active_run.get()


def business_monotonic(fallback=None):
    control = current_run_control()
    return (fallback or time.monotonic)() if control is None else control.now()


async def business_sleep(seconds):
    control = current_run_control()
    if control is None:
        await asyncio.sleep(seconds)
        return
    until = control.now() + seconds
    while True:
        await control.wait()
        remaining = until - control.now()
        if remaining <= 0:
            return
        await asyncio.sleep(min(.05, remaining))


def get_pause_snapshot(cid):
    with _runs_lock:
        control = _runs.get(cid)
    return None if control is None else control.snapshot()


class RunControl:
    def __init__(self, cid, *, deadline=None, monotonic=time.monotonic):
        self.cid = cid
        self._loop = asyncio.get_running_loop()
        self._clock = monotonic
        self._deadline = deadline
        when = deadline.when() if deadline is not None else None
        self._deadline_budget = None if when is None else self._clock() + (when - self._loop.time())
        self._changed = Condition()
        self._resume = asyncio.Event()
        self._resume.set()
        self._paused_at = None
        self._last_interruption = None
        self._paused_total = 0.0
        self._state = "running"
        self._sequence = 0
        self._epoch = 0
        self._closed = False
        self._writes = 0
        self._input_lock = RLock()
        self.observer = None

    @property
    def recovery(self):
        return _recovery_run.get() is self

    @property
    def stopped(self):
        return self._closed or is_task_cancel_requested(self.cid)

    @property
    def epoch(self):
        with self._changed:
            return self._epoch

    @property
    def paused(self):
        with self._changed:
            return self._paused_at is not None

    @property
    def in_flight(self):
        with self._changed:
            return self._writes > 0

    def _paused_duration(self, now):
        return self._paused_total + (now - self._paused_at if self._paused_at is not None else 0.0)

    def now(self):
        with self._changed:
            now = self._clock()
            return now - self._paused_duration(now)

    def snapshot(self):
        with self._changed:
            return {"cid": self.cid, "state": self._state, "sequence": self._sequence,
                    "paused_seconds": self._paused_duration(self._clock())}

    def _update_loop(self):
        with self._changed:
            paused = self._paused_at is not None and not self._closed
            if paused:
                self._resume.clear()
            else:
                self._resume.set()
            if not self._closed and self._deadline_budget is not None and not self._deadline.expired():
                when = None if paused else self._loop.time() + max(0, self._deadline_budget - self.now())
                self._deadline.reschedule(when)

    def _notify(self):
        self._changed.notify_all()
        try:
            same_loop = asyncio.get_running_loop() is self._loop
        except RuntimeError:
            same_loop = False
        if same_loop:
            self._update_loop()
        elif not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._update_loop)

    def pause(self, state):
        with self._changed:
            if self.stopped or (self._deadline_budget is not None and self.now() >= self._deadline_budget):
                return False
            if self._paused_at is None:
                self._paused_at = self._clock()
                self._last_interruption = self._paused_at
                self._epoch += 1
            if state != self._state:
                self._state = state
                self._sequence += 1
                self._notify()
            return True

    def resume(self):
        with self._changed:
            if self._paused_at is None:
                return
            self._paused_total = self._paused_duration(self._clock())
            self._paused_at = None
            self._state = "running"
            self._sequence += 1
            self._notify()

    def check_stopped(self):
        if self.stopped:
            raise asyncio.CancelledError("Run stopped")

    def wait_sync(self, check_cancelled=None):
        if self.recovery:
            self.check_stopped()
            return
        try:
            on_loop = asyncio.get_running_loop() is self._loop
        except RuntimeError:
            on_loop = False
        with self._changed:
            while True:
                self.check_stopped()
                if check_cancelled is not None:
                    check_cancelled()
                if self._paused_at is None:
                    return
                if on_loop:
                    raise InputNotSent("Synchronous operation reached a pause on the event loop")
                self._changed.wait(.05)

    async def wait(self):
        while True:
            self.check_stopped()
            with self._changed:
                if self.recovery or self._paused_at is None:
                    return
                self._resume.clear()
            try:
                await asyncio.wait_for(self._resume.wait(), timeout=.1)
            except TimeoutError:
                pass

    def validate_input(self, epoch=None, *, captured_at=None):
        with self._changed:
            self.check_stopped()
            if self.recovery:
                return
            if (self._paused_at is not None or (epoch is not None and epoch != self._epoch)
                    or (captured_at is not None and self._last_interruption is not None
                        and captured_at <= self._last_interruption)):
                raise InputNotSent("Input prepared before or during run pause")

    @contextmanager
    def admission(self, epoch=None, *, cleanup=False):
        if cleanup:
            yield
            return
        with self._input_lock:
            with self._changed:
                self.validate_input(epoch)
                self._writes += 1
            try:
                yield
            finally:
                with self._changed:
                    self._writes -= 1

    @contextmanager
    def recovery_io(self):
        token = _recovery_run.set(self)
        try:
            yield
        finally:
            _recovery_run.reset(token)

    @contextmanager
    def context(self):
        token = _active_run.set(self)
        try:
            yield self
        finally:
            _active_run.reset(token)

    @contextmanager
    def bind(self):
        with _runs_lock:
            _runs[self.cid] = self
        try:
            with self.context():
                yield self
        finally:
            with self._changed:
                self._closed = True
                self._changed.notify_all()
                self._resume.set()
            with _runs_lock:
                _runs.pop(self.cid, None)
