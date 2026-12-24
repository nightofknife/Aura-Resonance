"""Exercise the production task loop across resume, playback, and paid restart."""

import asyncio
from collections import deque
from unittest.mock import AsyncMock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.resonance_pc.src.actions import _bstower_run as tower


def _frame(run, scene, **ui):
    return {
        "activity_id": 86000462, "run_id": run, "scene": scene, "status": "ready",
        "floor": 26, "pos": 19, "difficulty_index": 2, "difficulty_limit": 2,
        "can_start": True, "start_clarity_cost": 50, "clarity": 244,
        "player": {"hp": 1115, "max_hp": 1116}, "progress": {}, "ui": ui,
    }


def _receipt(run, **ui):
    return dict(_frame(run, "ending", receipted=True, **ui), progress={"ending": "lastSquare"})


def _fight(run):
    return dict(_frame(run, "battle", controls=["turn.slash"]),
                battle={"enemy": {"hp": 300, "type": "blackGoat"}},
                preview={"modes": {"slash": {"total": 398, "remainingHp": 1116, "battleEnds": True}}})


class Replay:
    enabled = True

    def __init__(self, *frames):
        self.frames = deque(frames)
        self.buttons = []
        self.starts = []

    async def run_async(self, method, *args, **kwargs):
        return method(*args, **kwargs)

    def read_bstower_snapshot(self, task_id, **kwargs):
        s = self.frames.popleft()
        if isinstance(s, Exception):
            raise s
        return dict(s, token=len(self.frames))

    def execute_bstower_action(self, task_id, s, button, request_id):
        self.buttons.append(button)
        if button == "start":
            self.starts.append((s["run_id"], s["start_difficulty"], s["clarity_reserve"]))
        return {"status": "submitted", "request_id": request_id}


@pytest.fixture(autouse=True)
def skip_poll_delays(monkeypatch):
    monkeypatch.setattr(tower.asyncio, "sleep", AsyncMock())


def test_one_restart_does_not_count_old_receipt_or_replay_a_paid_start():
    menu = _receipt("old", menu="restart", difficultyIndex=2, controls=["start"])
    replay = Replay(
        _receipt("old", completion=True, observerGain=999, controls=["observerReturn"]),
        _receipt("old", ending_menu=True, controls=["restart"]),
        _receipt("old", menu="restart", difficultyIndex=1, controls=["difficulty2", "start"]),
        menu, menu,
        _fight("new"),
        dict(_frame("new", "battle", playback=True), status="waiting", wait_reason="animating"),
        _receipt("new", completion=True, observerGain=500),
    )
    result = asyncio.run(tower.TowerRun(replay, None, "").run(1, difficulty=2, clarity_reserve=194))
    assert result["status"] == "completed" and result["completed_runs"] == 1
    assert result["total_observer_gain"] == 500
    assert replay.starts == [("old", 2, 194)]
    assert [b for b in replay.buttons if not b.startswith("@")] == [
        "observerReturn", "restart", "difficulty2", "start", "turn.slash",
    ]
    assert replay.buttons[-1] == "@release"


def test_resuming_after_client_exit_finishes_existing_round_without_paying():
    replay = Replay(_fight("saved"), _receipt("saved", completion=True, observerGain=25))
    run = tower.TowerRun(replay, None, "")
    run.stopping = True
    result = asyncio.run(run.run(0, difficulty=1))
    assert result["reason"] == "stop_after_round" and result["completed_runs"] == 1
    assert result["actual_difficulty"] == 2
    assert replay.buttons == ["@renew", "turn.slash", "@release"]


@pytest.mark.parametrize("changes,reason", [
    ({"clarity": 243}, "clarity_reserve"),
    ({"start_clarity_cost": 51}, "clarity_reserve"),
    ({"start_clarity_cost": None}, "unknown_cost"),
    ({"difficulty_limit": 1}, "difficulty_locked"),
])
def test_start_stops_before_spending_when_conditions_change(changes, reason):
    replay = Replay(dict(_receipt("old", menu="restart", difficultyIndex=2, controls=["start"]), **changes))
    result = asyncio.run(tower.TowerRun(replay, None, "").run(1, difficulty=2, clarity_reserve=194))
    assert result["reason"] == reason and result["completed_runs"] == 0
    assert replay.buttons == ["@renew", "@release"]


def test_unconfirmed_input_aborts_without_counting_or_replaying():
    replay = Replay(_fight("saved"), TargetRuntimeError("frame_stalled", "No response"))
    result = asyncio.run(tower.TowerRun(replay, None, "").run(0))
    assert result["reason"] == "frame_stalled" and result["completed_runs"] == 0
    assert replay.buttons == ["@renew", "turn.slash", "@release"]
