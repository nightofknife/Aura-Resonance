"""Offline checks for the first freight departure after a profile refresh."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from packages.resonance_shared.freight_startup import recovery_snapshot_task_input
from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as trade
from plans.resonance_pc.src.actions import player_data_pc_actions as player
from plans.resonance_pc.src.actions._freight_threshold_recovery import FreightRecoverySession


def _cargo_frame(frame_id, *, pid=123, hwnd=456, stale=False):
    return SimpleNamespace(id=frame_id, target_identity=(("pid", pid), ("hwnd", hwnd)), stale=stale,
                           crop=lambda roi: SimpleNamespace(rgb_image=lambda: object()))


@pytest.mark.parametrize("text,expected", [
    ("0 / 928 +", "123:456"), ("0／928", "123:456"), ("10/928", None),
    ("0/920", None), ("928", None), ("", None),
])
def test_empty_cargo_requires_a_second_complete_read_in_a_bound_window(monkeypatch, text, expected):
    first, frame = _cargo_frame("first"), _cargo_frame("second")
    monkeypatch.setattr(player, "ObservationService", lambda **kw: SimpleNamespace(capture_regions=lambda r: frame))
    ocr = SimpleNamespace(recognize_all=Mock(return_value=SimpleNamespace(results=[{"text": text}])))
    assert player._confirm_empty_cargo_window(object(), ocr, {"current": 1, "max": 928}, first) is None
    ocr.recognize_all.assert_not_called()
    assert player._confirm_empty_cargo_window(object(), ocr, {"current": 0, "max": 928}, first) == expected
    frame.stale = True
    assert player._confirm_empty_cargo_window(object(), ocr, {"current": 0, "max": 928}, first) is None


@pytest.mark.parametrize("first,second,expected", [
    (_cargo_frame("a"), _cargo_frame("b"), ["123:456"]),
    (_cargo_frame("a"), _cargo_frame("a"), []),
    (_cargo_frame("a"), _cargo_frame("b", pid=999), []),
    (_cargo_frame("a"), _cargo_frame("b", hwnd=999), []),
    (_cargo_frame("a", hwnd=None), _cargo_frame("b"), []),
    (_cargo_frame("a"), _cargo_frame("b", hwnd=None), []),
    (_cargo_frame("a", stale=True), _cargo_frame("b"), []),
    (_cargo_frame(None), _cargo_frame("b"), []),
    (_cargo_frame("a"), _cargo_frame(None), []),
])
def test_opening_sale_skip_requires_two_distinct_fresh_frames_in_one_window(monkeypatch, first, second, expected):
    capture = Mock(side_effect=[first, second])
    monkeypatch.setattr(player, "ObservationService", lambda **kw: SimpleNamespace(capture_regions=capture))
    ocr = SimpleNamespace(recognize_all=Mock(return_value=SimpleNamespace(results=[{"text": "0/928"}])))
    windows = []
    result = player._read_profile_stage(SimpleNamespace(target_runtime=object()), ocr, ["cargo"],
                                        on_empty_cargo_window=windows.append)
    assert result == {"cargo": {"current": 0, "max": 928}}
    assert windows == expected
    assert ocr.recognize_all.call_count == 1 + len(expected)


def test_missing_first_cargo_observation_preserves_ordinary_read_without_skip(monkeypatch):
    capture = Mock(side_effect=player.CaptureError("target changed"))
    monkeypatch.setattr(player, "ObservationService", lambda **kw: SimpleNamespace(capture_regions=capture))
    monkeypatch.setattr(player, "_read_region_text", lambda *args: "0/928")
    windows = []
    result = player._read_profile_stage(SimpleNamespace(target_runtime=object()), object(), ["cargo"],
                                        on_empty_cargo_window=windows.append)
    assert result == {"cargo": {"current": 0, "max": 928}}
    assert not windows and capture.call_count == 1


@pytest.mark.parametrize("next_hwnd,second_id,expected", [
    (456, "second", (0, 928)), (999, "second", None), (456, "first", None),
])
def test_profile_refresh_only_exports_reusable_cargo_evidence(monkeypatch, next_hwnd, second_id, expected):
    for step in ("_wait_for_any_marker", "_open_profile_panel", "_close_profile_panel_to_main"):
        monkeypatch.setattr(player, step, Mock())

    class Runtime:
        hwnd = 456

        def target_summary(self):
            return {"pid": 123, "hwnd": self.hwnd}

    runtime = Runtime()
    frame_ids = iter(("first", second_id))

    def capture(*, rect):
        assert rect == player._PROFILE_FIELD_REGIONS["cargo"]
        return SimpleNamespace(success=True, frame_id=next(frame_ids),
                               image=np.zeros((rect[3], rect[2], 3), np.uint8))

    def recognize_all(*, source_image):
        runtime.hwnd = next_hwnd
        return SimpleNamespace(results=[{"text": "0/928"}])

    app = SimpleNamespace(target_runtime=runtime, capture=capture)
    result = player.resonance_pc_player_data_refresh(
        stages=["profile"], profile_sections=["cargo"], app=app, vision=object(),
        ocr=SimpleNamespace(recognize_all=recognize_all), persistent_data=Mock(),
    )
    snapshot = recovery_snapshot_task_input(result)
    assert snapshot["status"]["cargo"] == {"current": 0, "max": 928}
    assert ("cargo_window" in snapshot["metadata"]) == (expected is not None)
    assert trade._read_start_profile_pair(snapshot, app, "cargo") == expected


@pytest.mark.parametrize("field", ["cargo", "fatigue"])
@pytest.mark.parametrize("age,window,valid", [(1, "123:456", True), (121, "123:456", False),
                                              (-60, "123:456", False), (0, "123:999", False),
                                              (0, None, False)])
def test_start_observation_requires_fresh_field_specific_window_evidence(field, age, window, valid):
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
    data = {"status": {field: {"current": 0, "max": 928}},
            "metadata": {"persisted": True, "executed_profile_sections": [field],
                         f"{field}_window": window, "profile_section_updated_at": {field: stamp}}}
    app = SimpleNamespace(target_runtime=SimpleNamespace(target_summary=lambda: {"pid": 123, "hwnd": 456}))
    snapshot = recovery_snapshot_task_input(data)
    assert trade._read_start_profile_pair(snapshot, app, field) == ((0, 928) if valid else None)
    snapshot["metadata"]["persisted"] = False
    assert trade._read_start_profile_pair(snapshot, app, field) is None


@pytest.mark.parametrize("buy,cost", [
    (None, 8), ({"skipped": True, "requested_to_cap": False}, 8),
    ({"actual_fatigue_used": 16}, 24), ({"actual_fatigue_used": True}, None),
    ({"skipped": True, "requested_to_cap": True}, None), ({}, None),
])
def test_trade_fatigue_includes_only_confirmed_negotiations(buy, cost):
    sale = {"success": True, "negotiation": {"actual_fatigue_used": 8}}
    purchase = {"success": True, "negotiation": buy} if buy is not None else None
    assert trade._confirmed_trade_fatigue({"sell": sale, "buy": purchase}) == cost
    assert trade._confirmed_trade_fatigue({"buy": purchase}) is None


def _session(fatigue=560, **options):
    settings = dict(
        water_enabled=True, water_start=600, water_stop=100,
        bento_enabled=True, bento_start=700, bento_stop=100,
        medicine_enabled=True, medicine_start=650, medicine_stop=100,
        priority=["work_meals"], refresh_fatigue=AsyncMock(return_value=540),
        water_counts=lambda: (1, 6), has_rest=lambda city: True,
        drink_water=AsyncMock(), consume_bentos=AsyncMock(), consume_medicine=AsyncMock(),
    )
    session = FreightRecoverySession(**{**settings, **options})
    session.ledger.set_observed(fatigue, "profile", 1000)
    session.start_profile_valid = Mock(return_value=True)
    return session


def _depart(session, cost, *, index=0):
    return asyncio.run(session.check(
        city_name="A", city_index=index, page_state="city_main", phase="pre_departure",
        confirm_after_trade=True, confirmed_trade_fatigue=cost,
    ))["recovery"]


@pytest.mark.parametrize("cost", [0, 39])
def test_low_startup_estimate_skips_navigation_without_claiming_a_live_reading(cost):
    session = _session()
    event = _depart(session, cost)
    session.start_profile_valid.assert_called_once_with()
    session.refresh_fatigue.assert_not_awaited()
    assert event["status"] == "skipped"
    assert event["estimated_post_trade_fatigue"] == 560 + cost
    assert event["estimated_arrival_fatigue"] is None
    assert event["initial_fatigue"] is event["current_fatigue"] is event["final_fatigue"] is None
    summary = session.summary()
    assert summary["final_fatigue"] is summary["estimated_fatigue"] is None
    assert summary["fatigue_tracking"]["last_observed_fatigue"] == 560
    assert summary["fatigue_tracking"]["current_fatigue"] is None


@pytest.mark.parametrize("cost", [None, -1, True, 0.0, "0"])
def test_unknown_trade_cost_requires_live_profile(cost):
    session = _session()
    assert _depart(session, cost)["initial_fatigue"] == 540
    session.refresh_fatigue.assert_awaited_once_with("city_main")


@pytest.mark.parametrize("valid", [None, False])
def test_missing_or_expired_snapshot_validation_requires_live_profile(valid):
    session = _session()
    session.start_profile_valid = None if valid is None else lambda: valid
    assert _depart(session, 0)["initial_fatigue"] == 540
    session.refresh_fatigue.assert_awaited_once_with("city_main")


def test_cancellation_while_rechecking_snapshot_never_republishes_pre_trade_fatigue():
    session = _session()
    session.start_profile_valid.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        _depart(session, 0)
    assert session.summary()["fatigue_tracking"]["current_fatigue"] is None
    session.refresh_fatigue.assert_not_awaited()


def test_disabled_thresholds_are_ignored_but_unknown_baseline_still_refreshes():
    session = _session(water_enabled=False, medicine_enabled=False)
    assert _depart(session, 100)["status"] == "skipped"
    session.refresh_fatigue.assert_not_awaited()
    session = _session()
    session.invalidate_fatigue()
    assert _depart(session, 0)["initial_fatigue"] == 540
    session.refresh_fatigue.assert_awaited_once_with("city_main")


@pytest.mark.parametrize("threshold", ["water_start", "bento_start", "medicine_start"])
@pytest.mark.parametrize("cost", [20, 21])
def test_reaching_any_enabled_threshold_requires_live_fatigue_before_consumption(threshold, cost):
    session = _session(**{threshold: 580})
    event = _depart(session, cost)
    assert event["estimated_post_trade_fatigue"] == 560 + cost
    assert event["initial_fatigue"] == event["final_fatigue"] == 540
    session.refresh_fatigue.assert_awaited_once_with("city_main")
    session.drink_water.assert_not_awaited()
    session.consume_bentos.assert_not_awaited()
    session.consume_medicine.assert_not_awaited()


def test_due_water_uses_live_profile_and_confirms_after_consumption():
    session = _session(planned_water={"enabled": True, "planned": True, "city_index": 0,
                                      "free_uses": 1, "drink_count": 1})
    session.refresh_fatigue.side_effect = [115, 65]
    session.drink_water.return_value = {"success": True, "page_state": "city_panel", "completed_count": 1}
    event = _depart(session, 0)
    assert session.drink_water.await_args.args[0]["current_fatigue"] == event["initial_fatigue"] == 115
    assert event["final_fatigue"] == 65
    assert session.refresh_fatigue.await_count == 2


def test_profile_cannot_be_reused_after_first_check_or_at_another_station():
    session = _session()
    _depart(session, None)
    _depart(session, 0)
    assert session.refresh_fatigue.await_count == 2
    session = _session()
    _depart(session, 0, index=1)
    session.refresh_fatigue.assert_awaited_once_with("city_main")


def test_map_baseline_replaces_startup_estimate_and_encounter_still_requires_refresh():
    session = _session(travel_cost=lambda leg: 20)
    _depart(session, 30)
    travel = {"success": True, "status": "ok", "departure_fatigue": {
        "success": True, "source": "departure_map", "current_fatigue": 580, "max_fatigue": 1000,
    }}
    session.observe_travel(travel, session.begin_travel({}))
    event = _depart(session, 0, index=1)
    assert event["estimated_arrival_fatigue"] == 600 and event["status"] == "skipped"
    session.observe_travel({**travel, "encounter_actions": 1}, session.begin_travel({}))
    assert _depart(session, 0, index=2)["initial_fatigue"] == 540
    session.refresh_fatigue.assert_awaited_once_with("city_main")
