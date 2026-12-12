"""Stable, overlapping page reads for warehouse and character grids."""
from __future__ import annotations

import time

import cv2
import numpy as np

from packages.aura_core.scheduler.cancellation import is_current_task_cancel_requested
from packages.aura_core.utils.exceptions import StopTaskException


def _check_cancelled():
    if is_current_task_cancel_requested():
        raise StopTaskException("Player grid scan cancelled", success=False)


def fast_grid_drag(app) -> bool:
    bridge = getattr(getattr(app, "controller", None), "bridge", None)
    return (bridge is not None and bridge.enabled is True and
            bridge.config.get("resonance_pc.input.stop_inertia", True) is True)


def stable_grid(app, capture, *, attempts, interval, max_diff):
    _check_cancelled()
    previous = capture()
    fast = fast_grid_drag(app)
    for attempt in range(max(attempts, 1)):
        _check_cancelled()
        wait = min(interval, .10 + .05 * attempt) if fast else interval
        time.sleep(max(wait, .01))
        current = capture()
        if (current.shape == previous.shape and
                float(cv2.absdiff(current, previous).mean()) <= max_diff):
            return current
        previous = current
    raise StopTaskException("列表画面仍在移动，无法确认当前页。", success=False)


def _overlap(previous: np.ndarray, current: np.ndarray) -> float:
    """Check the old bottom strip anywhere in the next view, including a clamped scroll."""
    if previous.shape != current.shape:
        return 0.0
    needle = cv2.cvtColor(previous[-155:-23, 16:-16], cv2.COLOR_RGB2GRAY)
    grid = cv2.cvtColor(current[:, 16:-16], cv2.COLOR_RGB2GRAY)
    return float(cv2.matchTemplate(grid, needle, cv2.TM_CCOEFF_NORMED).max())


def next_grid(app, previous, capture, start, end, *, duration, hold, equipment=False):
    """Keep the original gesture on system input or when inertia is enabled."""
    _check_cancelled()
    fast = fast_grid_drag(app)
    if fast:
        # Only the equipment identity strip (60 px) must fit in both views.
        # Leave 176 px in common, enough to verify the whole overlap probe.
        if (equipment and previous.shape[:2] == (626, 680) and
                tuple(start) == (1000, 620) and tuple(end) == (1000, 310)):
            end = (1000, 170)
        duration, hold = .35, .12
    result = app.drag(*start, *end, duration=duration, hold_before_release_sec=hold)
    if getattr(result, "success", True) is False:
        raise StopTaskException("列表拖动未成功，停止更新此项。", success=False)
    current = capture()
    if fast and previous.shape[:2] in ((626, 680), (650, 1280)):
        for attempt in range(2):
            if _overlap(previous, current) >= .80:
                return current
            if not attempt:
                _check_cancelled()
                current = capture()
        raise StopTaskException("翻页前后的列表没有可确认的重叠，停止更新此项。", success=False)
    return current
