import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from plans.aura_base.src.services.vision_service import VisionService
from plans.resonance_pc.src.actions import city_travel_pc_actions as travel
from plans.resonance_pc.src.actions._operation_progress import operation_progress


@pytest.fixture
def journey(monkeypatch):
    state = SimpleNamespace(now=0, arrival_at=12, arrival="city", horn_at=0, captures=[], clicks=[], events=[],
                            cancel_on_probe=False, cancelled=False, fail_first_probe=False)
    vision = VisionService()
    horn = tuple(travel._TRAVEL_HORN_REGION)
    station = tuple(travel._ARRIVAL_BUTTON_REGION)
    templates = {horn: travel._TRAVEL_HORN_TEMPLATE, station: travel._ARRIVAL_BUTTON_TEMPLATE,
                 travel.VISIT_REGION: "templates/navigation/city/visit_entry.png"}
    pixels = {rect: vision.load_template_image(travel._PLAN_ROOT / path) for rect, path in templates.items()}

    def capture(*, rect):
        image = np.full((rect[3], rect[2], 3), 35, np.uint8)
        if rect == horn:
            state.captures.append(state.now)
            if state.cancel_on_probe:
                state.cancelled = True
            if state.fail_first_probe and len(state.captures) == 1:
                raise RuntimeError("optional capture unavailable")
            visible = state.now >= state.horn_at
        elif rect == station:
            visible = state.arrival == "button" and state.now >= state.arrival_at and not state.clicks
        else:
            assert rect == travel.VISIT_REGION
            visible = state.arrival == "city" and state.now >= state.arrival_at
        if visible:
            template = pixels[rect]
            height, width = template.shape[:2]
            image[3:3 + height, 3:3 + width] = template
        return SimpleNamespace(success=True, image=image)

    def check_cancelled():
        if state.cancelled:
            raise asyncio.CancelledError

    monkeypatch.setattr(travel.time, "monotonic", lambda: state.now)
    monkeypatch.setattr(travel, "_sleep_with_cancel", lambda seconds: setattr(state, "now", state.now + seconds))
    monkeypatch.setattr(travel, "_check_intercity_cancelled", check_cancelled)
    app = SimpleNamespace(capture=capture, click=lambda **point: state.clicks.append(point))

    def run(subscribed=True):
        with operation_progress(state.events.append if subscribed else None):
            return travel.resonance_pc_wait_intercity_arrival(
                app=app, vision=vision, auto_pickup=False, timeout_sec=20, interval_sec=1)

    state.run = run
    return state


def test_ordinary_departure_observes_real_horn_once_after_failed_read(journey):
    journey.fail_first_probe = True
    journey.horn_at = 4
    result = journey.run()
    assert result["arrival_mode"] == "city_main_detected" and result["pickup_click_count"] == 0
    assert journey.captures == [0, 5] and journey.clicks == []
    assert [(op["key"], op["state"], op["detail"]) for op in journey.events] == [
        ("travel.road_visible", "completed", {"horn_observed": True})]


@pytest.mark.parametrize(("subscribed", "arrival_at", "probes"), [
    (True, 0, []), (True, 12, [0, 5, 10]), (False, 12, []),
])
def test_absent_horn_or_observer_preserves_arrival_without_input(journey, subscribed, arrival_at, probes):
    journey.arrival_at = arrival_at
    journey.horn_at = float("inf")
    assert journey.run(subscribed)["arrival_mode"] == "city_main_detected"
    assert journey.captures == probes and journey.events == [] and journey.clicks == []


def test_station_button_receives_only_its_existing_arrival_click(journey):
    journey.arrival = "button"
    result = journey.run()
    assert result["arrival_click_attempts"] == 1 and result["pickup_click_count"] == 0
    assert journey.captures == [0] and len(journey.clicks) == 1
    assert journey.clicks[0] == result["arrival_point"]


def test_cancel_during_passive_capture_prevents_publication_and_input(journey):
    journey.cancel_on_probe = True
    with pytest.raises(asyncio.CancelledError):
        journey.run()
    assert journey.captures == [0] and journey.events == [] and journey.clicks == []
