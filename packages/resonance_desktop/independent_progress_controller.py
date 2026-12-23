"""Route one independent run's observations to its task-specific inspector."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .deep_dive_progress import deep_dive_view
from .independent_progress import independent_view
from .scuffle_progress import scuffle_view


class IndependentProgressController:
    def __init__(self, display: Callable[[str, dict, str], None]) -> None:
        self._display = display
        self.active_task_id = ""
        self.mode = ""
        self._inputs: dict[str, Any] = {}
        self._payload: dict[str, Any] = {}

    def begin(self, task_id: str, inputs: Mapping | None = None, mode: str = "") -> None:
        self.active_task_id = task_id
        self.mode = mode
        self._inputs = dict(inputs or {})
        if mode:
            self._inputs.setdefault("mode", mode)
        self._payload = {}
        self._render(task_id, "running")

    def progress(self, task_id: str, payload: Mapping) -> None:
        if task_id != self.active_task_id:
            return
        data = payload.get("payload", payload)
        if not isinstance(data, Mapping):
            return
        if task_id in {"consciousness_deep_dive", "witches", "bstower"}:
            # Each observation describes one board or run. Never carry decisions
            # or rewards from the previous run into a fresh observation.
            self._payload = dict(data)
        else:
            self._payload.update(data)
        self._render(task_id, "running")

    def finish(self, task_id: str, payload: Mapping, state: str = "success") -> None:
        if task_id != self.active_task_id:
            return
        if (task_id == "witches" and "run_index" in payload) or (task_id == "bstower" and "scene" in payload):
            self._payload = dict(payload)
        else:
            self._payload.update(payload)
        self._render(task_id, state)
        self.active_task_id = ""
        self.mode = ""
        self._inputs = {}
        self._payload = {}

    def _render(self, task_id: str, state: str) -> None:
        self._display(task_id, self._view(task_id, self._inputs, self._payload, self.mode, state), state)

    def idle(self, task_id: str, inputs: Mapping | None = None, mode: str = "") -> dict:
        options = dict(inputs or {})
        if mode:
            options.setdefault("mode", mode)
        return self._view(task_id, options, {}, mode, "idle")

    @staticmethod
    def _view(task_id: str, inputs: Mapping, payload: Mapping, mode: str, state: str) -> dict:
        if task_id == "consciousness_deep_dive":
            return deep_dive_view({**inputs, **payload}, mode=mode, state=state)
        if task_id == "eternal_scuffle":
            return scuffle_view({**inputs, **payload}, state=state)
        return independent_view(task_id, payload, inputs=inputs, state=state)
