import asyncio
import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from packages.aura_core.observability import failure_evidence
from packages.aura_core.utils.exceptions import StopTaskException
from plans.resonance_pc.src.actions import _train_formation_vision as vision
from plans.resonance_pc.src.actions import train_carriage_counts_pc_actions as inventory
from plans.resonance_pc.src.actions import train_formation_pc_actions as formation


def _screen(*controls):
    image = np.full((720, 1280, 3), (18, 30, 56), np.uint8)
    for key, x, y in controls:
        template = vision._template(key)
        h, w = template.shape[:2]
        image[y:y + h, x:x + w] = template
    return image


@pytest.mark.parametrize("return_fails,save_fails", [(False, False), (True, False), (False, True)])
def test_inventory_saves_exact_unreadable_length_frame_before_return(monkeypatch, tmp_path, return_fails, save_fails):
    station = _screen(("station_maintenance", 940, 656))
    maintenance = _screen(("back", 48, 18), ("maintenance_selected", 300, 20), ("formation_tab", 595, 20))
    view = _screen(("back", 48, 18), ("formation_selected", 595, 20), ("edit", 1150, 480),
                   ("car_view_badge", 600, 207), ("number_01", 440, 208), ("train_head", 492, 208),
                   ("train_length_label", 250, 430))
    view[430:449, 370] = 255  # Ratio separator. The OCR result below is deliberately unreliable.
    screens = [station, maintenance, view]
    clicks, captures, returns, logs = [], [], [], []
    session = SimpleNamespace(root=tmp_path, session_id="formation-test", available=True)
    monkeypatch.setattr(failure_evidence, "get_log_session", lambda: session)
    monkeypatch.setattr(inventory, "resonance_pc_require_client_resolution", lambda **_: None)
    monkeypatch.setattr(formation, "business_monotonic", lambda _: len(captures) * 5)
    monkeypatch.setattr(inventory.OperationScope, "sleep", lambda *_: None)
    monkeypatch.setattr(formation.logger, "warning", lambda fmt, *args: logs.append(fmt % args))

    def capture(**_):
        image = screens[len(clicks)].copy()
        image[0, 0] = (len(captures), 57, 89)
        captures.append(image)
        return SimpleNamespace(success=True, image=image, frame_id=str(len(captures)))

    def go_home(**_):
        files = list(tmp_path.rglob("*.png"))
        returns.append(files)
        if return_fails:
            raise RuntimeError("home unavailable")
        return {"success": True, "page_state": "city_main"}

    def fail_write(_):
        raise OSError("disk full")

    if save_fails:
        monkeypatch.setattr(vision, "save_evidence_png", fail_write)
    monkeypatch.setattr(inventory.city_trade_flow_pc_actions, "resonance_pc_go_city_main_direct", go_home)
    app = SimpleNamespace(capture=capture, click=lambda **point: clicks.append(point))
    ocr = SimpleNamespace(recognize_text=lambda *_a, **_kw: SimpleNamespace(
        found=True, confidence=.54, text="1/10", debug_info={}))
    with pytest.raises(StopTaskException, match="maintenance.*formation_view") as caught:
        inventory.read_train_carriage_counts(app=app, ocr=ocr)

    assert len(clicks) == 2 and len(returns) == 1
    failure = json.loads(next(line.split("phase=failed ")[1] for line in logs if "phase=failed " in line))
    assert failure["observation"]["page"] == formation.VIEW
    assert failure["observation"]["cars"][0]["name"] == "车长室"
    assert failure["wait"]["checks"] == {"not_ready": 4}
    probes = failure["vision"]
    assert failure["wait"]["issues"] == {"ratio_unreadable": 4}
    assert probes["templates"]["formation_selected"][0]["score"] > .99
    assert probes["labels"][0]["selected"] == 1
    assert probes["train_length_error"] == "ratio_unreadable"
    assert probes["ocr"][-1]["raw"] == "1/10" and probes["ocr"][-1]["confidence"] == .54
    if save_fails:
        assert returns == [[]] and any("disk full" in line for line in logs)
        return
    # The framework must find the source screenshot through both kinds of exception wrapping.
    ref, = asyncio.run(failure_evidence.capture_failure(caught.value, terminal=True))
    assert ref["origin"] == "source" and ref["scene_may_have_changed"] is False
    assert ref["frame_id"] == probes["frame_id"] == str(len(captures))
    path = tmp_path / ref["screenshot"]
    assert returns == [[path]]
    saved = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    np.testing.assert_array_equal(saved[:, :, ::-1], captures[-1])


def test_capture_error_marks_previous_frame_as_older(monkeypatch, tmp_path):
    session = SimpleNamespace(root=tmp_path, session_id="formation-test", available=True)
    monkeypatch.setattr(failure_evidence, "get_log_session", lambda: session)
    frames = iter([SimpleNamespace(success=True, image=_screen(), frame_id="prior"),
                   SimpleNamespace(success=False, error_message="frame unavailable")])
    reader = vision.TrainFormationVision(SimpleNamespace(capture=lambda **_: next(frames)), None, None)
    reader.observe()
    assert reader.observe()["frame_id"] is None
    assert "frame unavailable" in reader.diagnostics["capture_error"]
    error = RuntimeError("timeout")
    reader.save_failure(error, "train_formation")
    ref, = failure_evidence.evidence_from(error)
    assert ref["frame_id"] == "prior" and ref["scene_may_have_changed"]


def test_wait_distinguishes_duplicate_frames_and_unstable_values(monkeypatch):
    frames = iter([("a", 8), ("a", 8), ("b", 9), ("c", 8)])
    clock = iter([0, 1, 2, 3, 18])
    monkeypatch.setattr(formation, "business_monotonic", lambda _: next(clock))

    def observe(**_):
        frame_id, length = next(frames)
        return dict(page=formation.VIEW, frame_id=frame_id, train_length=length, train_capacity=10)

    scope = SimpleNamespace(checkpoint=lambda: None, sleep=lambda _: None)
    browser = formation.TrainFormationBrowser(None, SimpleNamespace(observe=observe), scope)
    with pytest.raises(StopTaskException, match="无法读取列车节数"):
        browser.read_train_size()
    assert browser.wait_stats["checks"] == {"first_hit": 1, "same_frame": 1, "value_changed": 2}
    assert browser.wait_stats["previous"] == (9, 10)
    assert browser.wait_stats["current"] == (8, 10)


def test_missing_badges_and_length_label_are_distinct_from_page_mismatch():
    view = _screen(("back", 48, 18), ("formation_selected", 595, 20), ("edit", 1150, 480))
    images = iter([view, _screen(("back", 48, 18))])
    reader = vision.TrainFormationVision(
        SimpleNamespace(capture=lambda **_: SimpleNamespace(success=True, image=next(images))), None, None)
    assert reader.observe(read_cars=True, view_only=True)["page"] == formation.VIEW
    assert reader.diagnostics["cars_error"] == "no_badges"
    assert reader.diagnostics["train_length_error"] == "label_missing"
    assert reader.observe(read_cars=True, view_only=True)["page"] == "unknown"
    assert reader.diagnostics["reason"] == "formation_not_selected"
    assert "cars_error" not in reader.diagnostics
