"""Exercise the real garbage-page recognizers with an offline game facade."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image
import pytest

from plans.aura_base.src.platform.contracts import CaptureResult
from plans.aura_base.src.services.vision_service import VisionService
from plans.resonance_pc.src.actions import _cape_island_garbage as garbage


PLAN = Path(__file__).resolve().parents[2] / "plans/resonance_pc"
BROOM, COLLECT, BACK, DISMISS = (416, 635), (1161, 645), (83, 37), (500, 500)


def _put(image, profile, x, y):
    with Image.open(PLAN / profile.path) as file:
        art = np.asarray(file.convert("RGB"))
    h, w = art.shape[:2]
    image[y:y+h, x:x+w] = art


class Replay:
    def __init__(self, source="1120/780", *, settled="0/780", reward=False, returned=True,
                 collect=True, duplicate=False):
        self.source = source
        self.settled = settled
        self.collect = collect
        self.reward = reward
        self.returned = returned
        self.duplicate = duplicate
        self.stage = "home"
        self.count = 0
        self.clicks = []
        self.target_runtime = self

    def capture(self, rect):
        assert rect == (0, 0, 1280, 720)
        self.count += 1
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        if self.stage == "home":
            _put(image, garbage._HOME, 1089, 587)
            _put(image, garbage._BROOM, 390, 614)
        elif self.stage in {"storage", "settled"}:
            _put(image, garbage._TITLE, 780, 3)
            _put(image, garbage.GLOBAL_BACK, 16, 14)
            if self.collect and not self.number.startswith("0/"):
                _put(image, garbage._COLLECT, 1101, 631)
        elif self.stage == "reward":
            _put(image, garbage._REWARD_TITLE, 510, 180)
            _put(image, garbage._REWARD_EXIT, 550, 670)
        return CaptureResult(True, image, frame_id="same" if self.duplicate else str(self.count), relative_rect=rect)

    @property
    def number(self):
        return self.source if self.stage == "storage" else self.settled

    def recognize_text(self, image, *, recognition_only):
        assert image.shape[:2] == (25, 128) and recognition_only
        return SimpleNamespace(found=True, text=self.number, confidence=.999)

    def move_to(self, x, y, duration):
        pass

    def click(self, *, x, y, button):
        self.clicks.append((x, y))
        if (x, y) == BROOM:
            self.stage = "storage"
        elif (x, y) == COLLECT:
            self.stage = "reward" if self.reward else "settled"
        elif (x, y) == DISMISS:
            self.stage = "settled"
        elif (x, y) == BACK:
            self.stage = "home" if self.returned else "unknown"
        else:
            pytest.fail(f"unexpected input at {(x, y)}")

    def run(self):
        engine = SimpleNamespace(orchestrator=SimpleNamespace(plan_name="resonance_pc", current_plan_path=PLAN))
        return asyncio.run(garbage.collect_island_garbage(app=self, vision=VisionService(), ocr=self, engine=engine))


@pytest.fixture(autouse=True)
def fast_clock(monkeypatch):
    class Scope(garbage.OperationScope):
        now = 0.

        def __init__(self, timeout=None, **kwargs):
            super().__init__(timeout, monotonic=lambda: Scope.now, **kwargs)

        def sleep(self, seconds):
            Scope.now += seconds
            self.checkpoint()

    monkeypatch.setattr(garbage, "OperationScope", Scope)
    monkeypatch.setattr(garbage, "_PAGE_TIMEOUT", 1.5)


@pytest.mark.parametrize("reward", [False, True])
def test_overcapacity_collect_and_return(reward):
    game = Replay(reward=reward)
    result = game.run()
    assert (result["status"], result["stored_before"], result["stored_after"], result["capacity"],
            result["collected_count"], result["page_state"]) == ("collected", 1120, 0, 780, 1120, "mirage_island_home")
    assert game.clicks == [BROOM, COLLECT, *([DISMISS] if reward else []), BACK]
    game.source = "0/780"
    assert game.run()["status"] == "skipped"
    assert game.clicks[-2:] == [BROOM, BACK]


@pytest.mark.parametrize("source", ["empty", "0", "1/0", "9/x", "0/0", "12/780"])
def test_unreadable_amount_or_absent_collect_stops_before_input(source):
    game = Replay(source=source, collect=False)
    with pytest.raises(garbage.IslandGarbageError) as error:
        game.run()
    assert error.value.code == "island_garbage_storage_unconfirmed"
    assert game.clicks == [BROOM]


@pytest.mark.parametrize("settled", ["1120/780", "4/780", "0/700", "不可识别"])
def test_unconfirmed_or_partial_reduction_never_reclicks_or_reports_success(settled):
    game = Replay(settled=settled)
    with pytest.raises(garbage.IslandGarbageError) as error:
        game.run()
    assert error.value.detail["collect_submitted"]
    assert game.clicks == [BROOM, COLLECT]
    assert "garbage" not in error.value.detail


def test_verified_count_retained_when_return_fails():
    game = Replay(returned=False)
    with pytest.raises(garbage.IslandGarbageError) as error:
        game.run()
    assert error.value.detail["garbage"]["collected_count"] == 1120
    assert game.clicks == [BROOM, COLLECT, BACK]


def test_duplicate_home_frame_does_not_authorize_broom():
    game = Replay(duplicate=True)
    with pytest.raises(garbage.IslandGarbageError):
        game.run()
    assert not game.clicks


def test_cancellation_stops_settlement_without_another_click(monkeypatch):
    game = Replay()
    monkeypatch.setattr(garbage, "is_current_task_cancel_requested", lambda: COLLECT in game.clicks)
    with pytest.raises(asyncio.CancelledError):
        game.run()
    assert game.clicks == [BROOM, COLLECT]
