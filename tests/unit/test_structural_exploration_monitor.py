"""Exercise native hunt transitions with a scripted OCR stream and clock."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from plans.resonance_pc.src.actions import _structural_exploration_runtime as structural


def text(value, x, y):
    return {"text": value, "center": [x, y], "confidence": 0.99}


DETAIL = [text("开始作战", 999, 629), text("推荐等级", 1050, 570)]
START_ONLY = [text("开始作战", 999, 629)]
IN_FIGHT = [text("130", 560, 260)]
VICTORY = [text("清剿完成", 635, 190)]
STOPPED_MAP = [text("开启自动讨伐", 160, 640), text("全域勘测", 1100, 605)]


def scripted_monitor(monkeypatch, samples):
    now = 0.0
    samples = iter(samples)
    runtime = structural.StructuralRuntime(
        ["birch_buoy"], ui=SimpleNamespace(sleep=AsyncMock()), execution=None,
    )
    runtime.result = {"observed": {"won": 0, "lost": 0}}

    async def read():
        nonlocal now
        sample = next(samples, None)
        assert sample is not None, "monitor read past the expected terminal condition"
        now, items = sample
        # The monitor should need only OCR. No frame pixel data is available.
        return object(), items

    monkeypatch.setattr(structural, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(runtime, "_read", read)
    monkeypatch.setattr(runtime, "_stop_native", AsyncMock())
    monkeypatch.setattr(runtime, "_has_selected_targets", AsyncMock(return_value=False))
    return runtime


def test_next_detail_after_unrecognized_fight_gets_its_own_deadline(monkeypatch):
    runtime = scripted_monitor(monkeypatch, [
        (0, []), (0.5, DETAIL), (1, START_ONLY),
        (2, IN_FIGHT), (3, IN_FIGHT), (65, IN_FIGHT),
        (68, DETAIL), (69, DETAIL), (89, DETAIL),
        (90, IN_FIGHT), (91, IN_FIGHT),
        (93, VICTORY), (94, VICTORY),
        (96, STOPPED_MAP), (97, STOPPED_MAP),
    ])

    result = asyncio.run(runtime._monitor())

    assert result["reason"] == "no_matching_targets"
    assert result["outcome"] == "completed"
    assert result["observed"] == {"won": 1, "lost": 0}
    assert [(step["at"], step["page"]) for step in runtime.trace] == [
        (0, "unknown"), (0.5, "structural_detail"), (2, "battle"),
        (68, "structural_detail"), (90, "battle"), (93, "victory"), (96, "world_scan"),
    ]
    runtime._stop_native.assert_awaited_once_with("explain_idle")
    runtime._has_selected_targets.assert_awaited_once()


@pytest.mark.parametrize("samples", [
    [(0, DETAIL), (1, START_ONLY), (46, START_ONLY)],
    [(0, DETAIL), (1, DETAIL), (2, IN_FIGHT), (3, IN_FIGHT),
     (68, DETAIL), (69, DETAIL), (114, DETAIL)],
])
def test_continuously_visible_start_button_still_times_out(monkeypatch, samples):
    runtime = scripted_monitor(monkeypatch, samples)

    with pytest.raises(structural.StructuralExplorationError) as error:
        asyncio.run(runtime._monitor())

    assert error.value.code == "structural_native_phase_timeout"
    assert error.value.detail["page"] == "structural_detail"
    assert structural.time.monotonic() == samples[-1][0]


def test_unfinished_fight_still_has_a_watchdog(monkeypatch):
    runtime = scripted_monitor(monkeypatch, [
        (0, DETAIL), (1, DETAIL), (2, IN_FIGHT), (3, IN_FIGHT), (720, IN_FIGHT),
    ])

    with pytest.raises(structural.StructuralExplorationError) as error:
        asyncio.run(runtime._monitor())

    assert error.value.code == "structural_native_phase_timeout"


@pytest.mark.parametrize(("items", "reason", "lost"), [
    ([text("作战失败", 631, 190)], "defeat", 1),
    ([text("澄明度不足", 580, 360), text("无法自动战斗", 580, 410)],
     "insufficient_stamina", 0),
])
def test_fight_stops_on_defeat_or_energy_shortage(monkeypatch, items, reason, lost):
    runtime = scripted_monitor(monkeypatch, [
        (0, DETAIL), (1, DETAIL), (2, IN_FIGHT), (3, IN_FIGHT), (10, items),
    ])

    result = asyncio.run(runtime._monitor())

    assert result["reason"] == result["outcome"] == reason
    assert result["observed"] == {"won": 0, "lost": lost}
    runtime._stop_native.assert_awaited_once()
    assert runtime._stop_native.await_args.args == (reason,)
    runtime._has_selected_targets.assert_not_awaited()


def test_cancellation_during_the_fight_requests_a_graceful_stop(monkeypatch):
    runtime = scripted_monitor(monkeypatch, [
        (0, DETAIL), (1, DETAIL), (2, IN_FIGHT), (3, IN_FIGHT), (4, IN_FIGHT),
    ])
    monkeypatch.setattr(runtime, "_requested_stop", lambda: structural.time.monotonic() >= 3)

    result = asyncio.run(runtime._monitor())

    assert result["outcome"] == "cancelled"
    runtime._stop_native.assert_awaited_once()
    assert runtime._stop_native.await_args.args == ("cancelled",)
    assert runtime._stop_native.await_args.kwargs["timeout_sec"] >= 600
