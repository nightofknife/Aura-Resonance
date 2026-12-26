"""Exercise the production task loop across resume, playback, and paid restart."""

import asyncio
from collections import deque
from unittest.mock import AsyncMock, Mock

import pytest

from packages.resonance_desktop.independent_progress import independent_view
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


def _gift(souls, page=0, **ui):
    s = _frame("saved", "story", dialogId="mabelMystery", storyPage=page, nextAction="storyNext",
               controls=["next", "storyScroll", "skipLast"], **ui)
    s["player"]["outsiderSouls"] = souls
    s["progress"]["rushCleared"] = True
    return s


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


@pytest.mark.parametrize("remaining", [0, 12, 200, 1500, None, -1, "pending"])
def test_playback_timer_only_schedules_reads(remaining):
    playing = _fight("saved")
    playing["ui"].update(playback=True, playback_remaining_ms=remaining)
    replay = Replay(playing, _fight("saved"), _receipt("saved", completion=True, observerGain=25))
    run = tower.TowerRun(replay, None, "")
    result = asyncio.run(run.run(1))
    assert result["completed_runs"] == 1
    assert replay.buttons == ["@renew", "turn.slash", "@release"]
    delay = tower._poll_delay(playing, 0)
    assert 0 < delay <= 0.45
    if remaining == 200:
        assert delay == pytest.approx(0.175)
    if remaining == 0:
        assert delay < 0.05


@pytest.mark.parametrize(("timers", "advances"), [
    ([1634, 1567, 1500, 1400, 1334], True),
    ([1634, 1634, 1634, 1634, 1634], False),
    ([1634, 1567, 1634, 1567, 1634], False),
    ([1634, None, 1634, None, 1634], False),
])
def test_slow_playback_only_resets_watchdog_on_progress(monkeypatch, timers, advances):
    clock = Mock()
    clock.monotonic.return_value = 0
    monkeypatch.setattr(tower, "time", clock)

    class SlowReplay(Replay):
        def read_bstower_snapshot(self, task_id, **kwargs):
            s = super().read_bstower_snapshot(task_id, **kwargs)
            clock.monotonic.return_value += 10
            if s["ui"].get("playback"):
                s["token"] = 100
            return s

    frames = [dict(_frame("saved", "battle", playback=True, playback_remaining_ms=ms),
                   status="waiting", wait_reason="animating") for ms in timers]
    replay = SlowReplay(*frames, _fight("saved"), _receipt("saved", completion=True))
    result = asyncio.run(tower.TowerRun(replay, None, "").run(1))
    if advances:
        assert result["completed_runs"] == 1
    else:
        assert result["reason"] == "no_progress"
    assert [b for b in replay.buttons if not b.startswith("@")] == (["turn.slash"] if advances else [])


def test_playback_rate_uses_samples_from_one_revision_and_only_advances_reads():
    clock = tower._ProgressClock()
    s = dict(_frame("saved", "battle", playback=True, playback_remaining_ms=2000), token=10)
    clock.observe(s, 0, 1)
    s["token"] = 11
    s["ui"]["playback_remaining_ms"] = 1200
    clock.observe(s, 0, 1.4)
    assert clock.rate == 1
    s["ui"]["playback_remaining_ms"] = 400
    clock.observe(s, 0, 1.8)
    assert clock.rate == pytest.approx(1.5)
    assert 0.2 < tower._poll_delay(s, 0, clock.rate) < tower._poll_delay(s, 0)
    s["ui"]["playback_remaining_ms"] = 390
    clock.observe(s, 0, 2.1)
    assert clock.rate == 1


def test_tower_waits_less_for_local_taps_and_backs_off_during_slow_sync():
    local = ("orb1", "@bagDown", "@serviceUp", "inv.close", "purchase.plus")
    assert all(0 < tower._after_action_delay(b) < tower._after_action_delay("turn.slash") for b in local)
    assert tower._after_action_delay("start") == 0.14
    assert 0.235 <= tower._after_action_delay("purchase.ok") <= 0.25
    busy = {"wait_reason": "network_busy", "ui": {"busy": True}}
    assert 0 < tower._poll_delay(busy, 0) < tower._poll_delay(busy, 2)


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


@pytest.mark.parametrize("strategy", ["fast", "balanced", "rewards"])
def test_trial_gift_uses_next_until_soul_received_and_preserves_observer_target(strategy):
    gift = _gift(2, 2, outsider_soul_receipt=True, outsider_soul_claimed=True)
    gift["progress"]["mabelGiftOffered"] = True
    replay = Replay(_gift(1), _gift(1, 1, busy=True), _gift(1, 1), gift,
                    _gift(2, 3, outsider_soul_claimed=True),
                    _receipt("saved", completion=True, observerGain=10))
    bus = AsyncMock()
    result = asyncio.run(tower.TowerRun(replay, bus, "").run(1, strategy=strategy, soul_target=11))
    assert [b for b in replay.buttons if not b.startswith("@")] == ["next", "next", "skipLast", "skipLast"]
    assert result["completed_runs"] == 1 and result["total_observer_gain"] == 10
    assert result.get("reason") != "soul_target_reached"
    reports = [call.args[0].payload for call in bus.publish.await_args_list]
    assert [r["message"] for r in reports if "外来者之魂" in r["message"]] == ["已领取外来者之魂。"]
    rows = dict(independent_view("bstower", result, inputs={}, state="success")["rows"])
    assert rows["外来者之魂"] == "2" and rows["观测者之魂（累计转出）"] == "10"


@pytest.mark.parametrize("frame,notice", [
    (_gift(1, outsider_soul_claimed=True), "当前难度已领取过外来者之魂。"),
    (_gift(4), "外来者之魂已达到持有上限。"),
    (_gift(1, 2, outsider_soul_receipt=True), "已领取外来者之魂。"),
    (dict(_gift(1, 2), progress={"rushCleared": True, "mabelGiftOffered": True}), None),
])
def test_resumed_or_repeated_trial_does_not_wait_for_another_soul(frame, notice):
    replay = Replay(frame, _receipt("saved", completion=True, observerGain=0))
    bus = AsyncMock()
    result = asyncio.run(tower.TowerRun(replay, bus, "").run(1))
    assert result["completed_runs"] == 1
    assert replay.buttons == ["@renew", "skipLast", "@release"]
    messages = [call.args[0].payload["message"] for call in bus.publish.await_args_list]
    assert [m for m in messages if "外来者之魂" in m] == ([notice] if notice else [])


def test_trial_gift_checks_count_after_floor_change_without_a_visible_receipt():
    before = _gift(0)
    before["ui"]["controls"] = ["skipLast"]
    after = _gift(1)
    after["floor"] = 27
    after["ui"]["dialogId"] = "lastVertigo"
    replay = Replay(before, after, _receipt("saved", completion=True, observerGain=0))
    bus = AsyncMock()
    result = asyncio.run(tower.TowerRun(replay, bus, "").run(1))
    assert replay.buttons == ["@renew", "skipLast", "skipLast", "@release"]
    assert result["outsider_souls"] == 1
    assert any(call.args[0].payload["message"] == "已领取外来者之魂。" for call in bus.publish.await_args_list)


def test_trial_gift_report_resets_on_restart_and_only_changes_mystery_dialogue():
    prior = _gift(0)
    prior["ui"]["dialogId"] = "lastGift"
    replay = Replay(prior, _gift(0), _gift(1, 2, outsider_soul_receipt=True),
                    _receipt("saved", completion=True, observerGain=9),
                    _receipt("saved", menu="restart", difficultyIndex=2, controls=["start"]),
                    dict(_gift(1, outsider_soul_claimed=True), run_id="new"),
                    _receipt("new", completion=True, observerGain=10))
    bus = AsyncMock()
    result = asyncio.run(tower.TowerRun(replay, bus, "").run(2, difficulty=2))
    assert result["completed_runs"] == 2 and result["outsider_souls"] == 1
    assert [b for b in replay.buttons if not b.startswith("@")] == [
        "skipLast", "next", "skipLast", "start", "skipLast",
    ]
    messages = [call.args[0].payload["message"] for call in bus.publish.await_args_list]
    assert [m for m in messages if "外来者之魂" in m] == [
        "已领取外来者之魂。", "当前难度已领取过外来者之魂。",
    ]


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
