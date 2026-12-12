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
from plans.resonance_pc.src.actions import cape_island_investment_pc_actions as island
from plans.resonance_pc.src.actions._navigation_templates import MIRAGE_ISLAND_ADVOCACY


PLAN = Path(__file__).resolve().parents[2] / "plans/resonance_pc"


def island_frame(*, advocacy=True, entry=True, revenue=False, background=(242, 235, 218)):
    # The patrol artwork is absent. Only the two masked controls identify the source.
    frame = Image.new("RGBA", (1280, 720), (*background, 255))
    for visible, path, point in (
        (advocacy, MIRAGE_ISLAND_ADVOCACY.path, (1089, 587)),
        (revenue, income.MIRAGE_ISLAND_REVENUE.path, (620, 150)),
    ):
        if visible:
            with Image.open(PLAN / path) as icon:
                frame.alpha_composite(icon.convert("RGBA"), point)
    if entry:
        # The avatar, balance and background differ between accounts.
        with (Image.open(PLAN / island._INCOME_ENTRY_TEMPLATE) as icon,
              Image.open(PLAN / island._INCOME_ENTRY_MASK) as mask):
            frame.paste(icon.convert("RGBA"), (103, 593), mask.convert("L"))
    return np.asarray(frame.convert("RGB"))


def open_overview(monkeypatch, frames, *, stale_frames=()):
    pending = deque(frames)
    clicks = []

    def capture(rect):
        frame_id, image = pending.popleft()
        x, y, w, h = rect
        return CaptureResult(True, image[y:y+h, x:x+w], frame_id=frame_id, relative_rect=rect,
                             stale=frame_id in stale_frames)

    app = SimpleNamespace(capture=capture, click=lambda x, y: clicks.append((x, y)))
    engine = SimpleNamespace(orchestrator=SimpleNamespace(plan_name="resonance_pc", current_plan_path=PLAN))
    monkeypatch.setattr(island, "_INCOME_CLICK_INTERVAL_SEC", 0)
    result = asyncio.run(island._open_revenue_overview(
        app, VisionService(), engine, page_timeout_sec=12, interval_sec=0, transition_attempts=3,
    ))
    assert not pending
    return result, clicks


def test_revenue_opens_from_masked_island_controls_without_patrol(monkeypatch):
    home = island_frame()
    opened = island_frame(revenue=True)
    result, clicks = open_overview(monkeypatch, [
        ("home", home), ("home", home), ("overview", opened), ("overview", opened), ("confirmed", opened),
    ])
    assert clicks == [(178, 641)]
    assert result["confirmed_by"] == "overview_stable" and result["attempts"] == 1


def test_revenue_never_clicks_controls_from_different_frames_or_behind_overview(monkeypatch):
    opened = island_frame(revenue=True)
    result, clicks = open_overview(monkeypatch, [
        ("cached_home", island_frame()),
        ("home_only", island_frame(entry=False)), ("entry_only", island_frame(advocacy=False)),
        ("blue_background", island_frame(entry=False, background=(149, 191, 237))),
        ("fade", np.zeros_like(opened)),
        ("overview", opened), ("confirmed", opened),
    ], stale_frames={"cached_home"})
    assert clicks == [] and result["attempts"] == 0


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


@pytest.mark.parametrize("unconfirmed", [overview()])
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
