from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
import yaml

from plans.resonance_pc.src.actions import prison_production_receipt_pc_actions as actions


ROOM = "1号生产车间"
SLOTS = [{"row": 1, "column": 1}, {"row": 2, "column": 1}]
ROOT = Path(__file__).resolve().parents[2]


def prepare(monkeypatch):
    monkeypatch.setattr(actions.clicks, "interaction_context", lambda *args: nullcontext())
    monkeypatch.setattr(actions, "resonance_pc_open_reforming_center_room",
                        Mock(return_value={"success": True, "room_entered": True}))
    enter = Mock()
    monkeypatch.setattr(actions.ProductSchedule, "enter_editor", enter)
    def leave(run):
        run.result.update(returned_to_overview=True, page_after=actions.ui.OVERVIEW)
    monkeypatch.setattr(actions.ProductSchedule, "leave", leave)
    monkeypatch.setattr(actions.ProductSchedule, "click", lambda *args: pytest.fail("unexpected editor input"))
    monkeypatch.setattr(actions.ProductSchedule, "schedule", lambda *args: pytest.fail("unexpected schedule"))
    monkeypatch.setattr(actions.clicks, "_sleep", lambda _: None)
    return enter


def replay(monkeypatch, samples, *, lower_product="牛仔裤"):
    """Keep a captured physical layout and replay specified icons plus immutable OCR observations."""
    fixture = ROOT / "tests/fixtures/prison_product_schedule/two_staff_idle.webp"
    frame = cv2.imdecode(np.fromfile(fixture, np.uint8), cv2.IMREAD_COLOR)
    frames = []
    observations = {}
    for sample in samples:
        image = frame.copy()
        rows = [(ROOM, 514, 33), ("0/6", 1031, 495)]
        for y, name, timer in zip((101, 221), ("牛仔裤", lower_product), sample):
            recipe, _ = actions.ui.resolve(ROOM, name, 2)
            tile = next(t for key, t, _ in actions.ui._product_icons() if key == recipe["goods_id"])
            image[y+57:y+84, 164:191] = tile
            if timer is not None:
                rows.append((timer, 198, y+99))
        frames.append(image)
        observations[id(image)] = rows
    stream = iter(frames)
    capture = Mock(side_effect=lambda _: next(stream))
    monkeypatch.setattr(actions.clicks, "read_frame", capture)
    monkeypatch.setattr(actions.ui, "text_rows", lambda ocr, image: observations[id(image)])
    monkeypatch.setattr(actions, "monotonic", iter(range(len(frames))).__next__)
    return capture


def inspect(slots=SLOTS):
    return actions.inspect_prison_production_receipts(ROOM, "牛仔裤", 2, slots)


def test_two_positions_tick_across_hour_boundary_and_exit_after_two_frames(monkeypatch):
    enter = prepare(monkeypatch)
    capture = replay(monkeypatch, [("02:00:00", "01:15:03"), ("01:59:59", "01:15:02")])
    result = inspect()
    enter.assert_called_once()
    assert result["success"] and result["status"] == "completed" and result["production_verified"]
    assert result["returned_to_overview"] and result["page_after"] == actions.ui.OVERVIEW
    assert capture.call_count == 2
    a, b = result["receipts"]
    assert [(r["row"], r["column"], r["product"], r["goods_id"]) for r in (a,b)] == [
        (1, 1, "牛仔裤", "82"), (2, 1, "牛仔裤", "82")]
    assert a["slot"]["rect"] == [44,101,193,113] and b["slot"]["rect"] == [44,221,193,113]
    assert (a["first_remaining_seconds"], a["remaining_seconds"]) == (7200,7199)
    assert (b["first_remaining_seconds"], b["remaining_seconds"]) == (4503,4502)


@pytest.mark.parametrize("bad", ["wrong_product","neighbor","frozen","jump","over_duration","zero"])
def test_each_unproven_slot_retains_its_reason_and_other_receipt(monkeypatch,bad):
    prepare(monkeypatch)
    normal = [f"01:54:{55-i:02d}" for i in range(6)]
    lower = {"frozen": ["01:55:00"]*6, "jump": ["02:00:00","01:58:00"]*3,
             "over_duration": ["03:20:00"]*6, "zero":["00:00:00"]*6}.get(bad, normal)
    replay(monkeypatch, zip(normal, lower), lower_product="牛仔布" if bad=="wrong_product" else "牛仔裤")
    slots = [SLOTS[0], {"row":2, "column":2}] if bad=="neighbor" else SLOTS
    result = inspect(slots)
    assert result["status"] == "partial" and not result["success"] and not result["production_verified"]
    assert result["returned_to_overview"] and result["reason"] == "production_receipts_unconfirmed"
    assert result["receipts"][0]["verified"] and not result["receipts"][1]["verified"]
    assert result["receipts"][1]["reason"] == "running_product_countdown_unconfirmed"


def test_wrong_page_cannot_supply_evidence_or_hide_failed_return(monkeypatch):
    prepare(monkeypatch)
    monkeypatch.setattr(actions.clicks, "read_frame", lambda _: None)
    monkeypatch.setattr(actions.ProductSchedule, "view", lambda *args: None)
    def fail_return(run):
        raise actions.clicks.CheckedClickError("return_source_not_confirmed")
    monkeypatch.setattr(actions.ProductSchedule, "leave", fail_return)
    result = inspect()
    assert not result["success"] and result["status"] == "failed"
    assert result["reason"] == "production_editor_not_confirmed"
    assert result["return_error"] == "return_source_not_confirmed"
    assert not result["returned_to_overview"] and result["page_after"] is None


@pytest.mark.parametrize("value", [[], {}, [SLOTS[0], SLOTS[0]], [{"row": True,"column":1}],
                                    [{"row":0,"column":1}], [{"row":1,"column":7}],
                                    [{"row":1,"column":1,"unused":2}], [{"row":1}]])
def test_invalid_positions_rejected_before_navigation(value):
    assert inspect(value)["reason"] == "invalid_production_slots"


def test_registered_task_only_calls_inspection():
    path = ROOT / "plans/resonance_pc/tasks/inspect_prison_production_receipts_pc.yaml"
    task = yaml.safe_load(path.read_text("utf-8"))[path.stem]
    assert task["meta"]["role"] == "internal" and not task["meta"]["entry_point"]
    assert list(task["steps"]) == ["inspect"]
    assert task["steps"]["inspect"]["action"] == "resonance_pc.inspect_prison_production_receipts"
    assert {"receipts","production_verified","returned_to_overview","page_after"} <= task["returns"].keys()
