"""Offline revenue overview inputs and wallet acknowledgement."""
import asyncio
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image
import pytest

from plans.aura_base.src.platform.contracts import CaptureResult
from plans.aura_base.src.services.vision_service import VisionService
from plans.resonance_pc.src.actions import _cape_island_income as income


PLAN = Path(__file__).resolve().parents[2] / "plans/resonance_pc"


def overview(*, pending="2817976", wallet="224261600", anchor=True, button=True, frame_id=None):
    return SimpleNamespace(pending=pending, wallet=wallet, anchor=anchor, button=button, frame_id=frame_id)


class Replay:
    def __init__(self, pages):
        self.pages = deque(pages)
        self.target_runtime = self
        self.page = None
        self.clicks = []
        self.frames = 0

    def capture(self, rect):
        assert rect == (0, 0, 1280, 720)
        self.page = self.pages.popleft() if self.pages else self.page
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        for enabled, path, (x, y) in (
            (self.page.anchor, income.MIRAGE_ISLAND_REVENUE.path, (620, 150)),
            (self.page.button, income._BUTTON_TEMPLATE, (1098, 626)),
        ):
            if enabled:
                icon = np.asarray(Image.open(PLAN / path).convert("RGB"))
                h, w = icon.shape[:2]
                frame[y:y+h, x:x+w] = icon
        self.frames += 1
        return CaptureResult(True, frame, frame_id=self.page.frame_id or str(self.frames), relative_rect=rect)

    def recognize_text(self, image, *, recognition_only):
        assert recognition_only
        value = {214: self.page.pending, 132: self.page.wallet}[image.shape[1]]
        return SimpleNamespace(found=True, text=value, confidence=.999)

    def move_to(self, x, y, duration):
        pass

    def click(self, *, x, y, button):
        self.clicks.append((x, y))

    def run(self):
        engine = SimpleNamespace(orchestrator=SimpleNamespace(plan_name="resonance_pc", current_plan_path=PLAN))
        return asyncio.run(income.collect_island_income(app=self, vision=VisionService(), ocr=self, engine=engine))


@pytest.fixture(autouse=True)
def fast_clock(monkeypatch):
    class ClockScope(income.OperationScope):
        now = 0.

        def __init__(self, timeout=None, **kwargs):
            super().__init__(timeout, monotonic=lambda: ClockScope.now, **kwargs)

        def sleep(self, seconds):
            ClockScope.now += seconds
            self.checkpoint()

    monkeypatch.setattr(income, "OperationScope", ClockScope)
    monkeypatch.setattr(income, "_READ_TIMEOUT", 1.5)
    monkeypatch.setattr(income, "_SETTLEMENT_TIMEOUT", 1.5)


def test_wait_for_pending_and_matching_wallet_then_skip_on_rerun():
    old = overview()
    credited = overview(pending="0", wallet="227079576", button=False)
    replay = Replay([old, old, old, old, overview(pending="0"), credited, credited])
    result = replay.run()
    assert result == {"success": True, "status": "collected", "reason": None, "collected_amount": 2817976,
                      "pending_before": 2817976, "pending_after": 0,
                      "wallet_before": 224261600, "wallet_after": 227079576}
    assert replay.run()["status"] == "skipped"
    assert replay.clicks == [(1169, 647)]


@pytest.mark.parametrize("page", [
    overview(anchor=False), overview(button=False), overview(pending=""), overview(pending="2.8M"),
    overview(wallet="227O79576"), overview(frame_id="stale"),
])
def test_unconfirmed_source_never_submits(page):
    replay = Replay([page])
    with pytest.raises(income.IslandIncomeError, match="收钱按钮") as error:
        replay.run()
    assert error.value.code == "island_income_unreadable"
    assert not replay.clicks


@pytest.mark.parametrize("unconfirmed", [
    overview(), overview(pending="0", wallet="224261600"), overview(pending="0", wallet="227079577"),
    overview(pending="1", wallet="227079576"), overview(anchor=False),
])
def test_acknowledgement_requires_zero_and_exact_credit_without_reclicking(unconfirmed):
    replay = Replay([overview(), overview(), unconfirmed])
    with pytest.raises(income.IslandIncomeError) as error:
        replay.run()
    assert error.value.code == "island_income_settlement_unconfirmed"
    assert error.value.detail["wallet_before"] == 224261600
    assert error.value.detail["click_submitted"] is True
    assert len(replay.clicks) == 1


def test_cancel_during_read_or_settlement(monkeypatch):
    for after_click in (False, True):
        replay = Replay([overview()])
        monkeypatch.setattr(income, "is_current_task_cancel_requested",
                            lambda: bool(replay.clicks) if after_click else True)
        with pytest.raises(asyncio.CancelledError):
            replay.run()
        assert len(replay.clicks) == int(after_click)
