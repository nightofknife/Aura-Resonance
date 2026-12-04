"""Regression coverage for the live passenger startup reader."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from packages.aura_core.scheduler.operation_scope import OperationScope
from plans.aura_base.src.services.observation_service import Frame, Observation, ObservationService
from plans.aura_base.src.services.vision_service import VisionService
from plans.resonance_pc.src.actions import _passenger_startup as startup
from plans.resonance_pc.src.actions.passenger_pc_actions import PassengerPcError


@pytest.mark.parametrize("dimmed,expected", [(False, "enabled"), (True, "disabled")])
def test_entry_availability_ignores_label_pixels_and_requires_fresh_frames(dimmed, expected, monkeypatch):
    profile = startup._profile("management_entry", .84, mask=True)
    observer = ObservationService(vision=VisionService())
    template = observer.vision.load_template_image(startup._PLAN_ROOT / profile.path)
    mask = observer.vision.load_template_image(startup._PLAN_ROOT / profile.mask)
    assert not mask[66:].any()
    x, y, width, height = profile.roi
    image = np.full((height, width, 3), 17, dtype=np.uint8)
    th, tw = template.shape[:2]
    image[5:5 + th, 5:5 + tw] = template // 2 if dimmed else template
    image[5 + 66:5 + th, 5:5 + tw] = 100
    ids = iter(("a", "a", "b"))

    def capture(*args, **kwargs):
        return Frame.from_image(image, roi=(x, y, width, height), frame_id=next(ids))

    monkeypatch.setattr(observer, "capture_regions", capture)
    result = startup._entry_availability(observer, OperationScope(), profile)
    assert (result.matched, result.value, result.probes) == (True, expected, 3)


@pytest.mark.parametrize("main_confirmed", [True, False])
def test_dimmed_entry_defers_only_on_confirmed_station_without_clicking(main_confirmed, monkeypatch):
    monkeypatch.setattr(startup, "_entry_availability", lambda *args: SimpleNamespace(matched=True, value="disabled"))
    monkeypatch.setattr(startup, "wait_depart_button", lambda **kwargs: {"confirmed": main_confirmed})
    monkeypatch.setattr(startup, "open_station_page", lambda *args, **kwargs: pytest.fail("Disabled entry was clicked"))

    if main_confirmed:
        result = startup.read_passenger_startup(object(), object(), object(), defer_unreadable=True)
        assert result["page_state"] == "city_main" and result["deferred_reason"] == "passenger_entry_unavailable"
    else:
        with pytest.raises(PassengerPcError, match="未确认返回站场主界面"):
            startup.read_passenger_startup(object(), object(), object(), defer_unreadable=True)


@pytest.mark.parametrize("name,text,confidence,expected", [
    ("seat_capacity", "１４ ／ ６４", 0.99, (14, 64)),
    ("seat_capacity", "0/0", 0.99, (0, 0)),
    ("seat_capacity", "1/0", 0.99, None),
    ("seat_capacity", "65/64", 0.99, None),
    ("seat_capacity", "0/64", 0.69, None),
    ("flyers", "455 / 475", 0.99, (455, 475)),
    ("flyers", "4S5/475", 0.99, None),
    ("cleanliness_bps", "100％", 0.99, 10_000),
    ("cleanliness_bps", "101%", 0.99, None),
    ("transport_level", "Lv. 29", 0.99, 29),
    ("comfort", "5,943", 0.99, 5943),
])
def test_read_number_accepts_only_unambiguous_passenger_values(name, text, confidence, expected):
    region = (2, 3, 4, 5)
    frame = Frame.from_image(np.zeros((10, 10, 3), dtype=np.uint8))

    def recognize_text(image, *, recognition_only, use_textline_orientation):
        assert image.shape == (10, 8, 3)
        assert recognition_only and not use_textline_orientation
        return SimpleNamespace(text=text, confidence=confidence, found=True, debug_info={})

    value, evidence = startup._read_number(SimpleNamespace(recognize_text=recognize_text), frame,
                                           OperationScope(), name, region)

    assert value == expected
    assert evidence["region"] == list(region)
    assert evidence["confidence"] == confidence


def test_seat_capacity_requires_matching_values_from_distinct_frames(monkeypatch):
    ids = iter(("old", "old", "new-1", "new-2"))
    captured_ids = []
    value_by_frame = {"old": (0, 64), "new-1": (14, 64), "new-2": (14, 64)}
    observer = ObservationService(app=object(), vision=object(), ocr=object())
    notes = startup._profile("notes_marker", 0.85, mask=True)
    marker = startup._profile("capacity_marker", 0.84, mask=True)

    def capture(regions, *, scope):
        assert notes.roi in regions and marker.roi in regions
        frame_id = next(ids)
        captured_ids.append(frame_id)
        return SimpleNamespace(id=frame_id, target_identity="game")

    def read(ocr, frame, scope, name, region):
        assert name == "seat_capacity"
        return value_by_frame[frame.id], {}

    monkeypatch.setattr(observer, "capture_regions", capture)
    monkeypatch.setattr(startup, "_match",
                        lambda observer, frame, scope, profile: Observation("present", frame.id))
    monkeypatch.setattr(startup, "_read_number", read)

    assert startup._read_seat_capacity(observer, object(), OperationScope(), notes, marker) == (14, 64)
    assert captured_ids == ["old", "old", "new-1", "new-2"]


@pytest.mark.parametrize("occupied", [0, 14])
@pytest.mark.parametrize("defer_unreadable", [False, True])
def test_missing_profile_fields_are_handled_only_after_return_to_main(occupied, defer_unreadable, monkeypatch):
    operations = []
    app = SimpleNamespace(click=lambda **point: operations.append(("passenger_list", point)))
    profile = {"scores": {}, "transport_level": 29, "cleanliness_bps": 10000}
    missing = {"flyers": {"text": "", "confidence": 0}}

    def open_management(target, **kwargs):
        assert kwargs["check_start"] is True
        operations.append("management")
        return {"success": True}

    def read_panel(*args):
        operations.append("read_management")
        return profile, missing

    def read_capacity(*args):
        operations.append("read_passenger_list")
        return occupied, 64

    monkeypatch.setattr(startup, "open_station_page", open_management)
    monkeypatch.setattr(startup, "_read_panel", read_panel)
    monkeypatch.setattr(startup, "_wait_control", lambda *args: SimpleNamespace(client_center=(693, 504)))
    monkeypatch.setattr(startup, "_read_seat_capacity", read_capacity)
    monkeypatch.setattr(startup, "_return_to_main", lambda *args: operations.append("station_main"))
    monkeypatch.setattr(startup, "_entry_availability", lambda *args: SimpleNamespace(matched=True, value="enabled"))
    monkeypatch.setattr(startup, "wait_depart_button", lambda **kwargs: {"confirmed": operations[-1] == "station_main"})

    if occupied:
        result = startup.read_passenger_startup(app, object(), object(), defer_unreadable=defer_unreadable)
        assert result == {**profile, "page_state": "city_main", "occupied_seats": 14,
                          "seat_capacity": 64, "available_seats": 50, "unreadable_fields": ["flyers"]}
    elif defer_unreadable:
        result = startup.read_passenger_startup(app, object(), object(), defer_unreadable=True)
        assert result == {"page_state": "city_main", "deferred_reason": "passenger_startup_unreadable",
                          "detail": {"fields": missing}}
    else:
        with pytest.raises(PassengerPcError) as error:
            startup.read_passenger_startup(app, object(), object())
        assert error.value.code == "passenger_startup_fields_unreadable"
        assert error.value.detail["fields"] == missing
    assert operations == ["management", "read_management", ("passenger_list", {"x": 693, "y": 504}),
                          "read_passenger_list", "station_main"]
