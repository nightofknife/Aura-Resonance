from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np

from plans.resonance_pc.src.actions import product_collection_pc_actions as collection


def at_overview():
    return {"success": True, "safe_to_continue": True, "returned_to_overview": True,
            "page_after": collection.OVERVIEW}


def completed(room, status):
    row = {**at_overview(), "room_name": room, "status": status, "reason": "",
           "collection_attempted": status == "collected", "reward_seen": status == "collected"}
    if status != "locked":
        row["navigation"] = {"room_name":room, "success":True, "room_entered":True}
    return row


def blocked(room):
    click = {"input_attempted":True, "call_returned":True, "effect_confirmed":True}
    return {**completed(room,"blocked"), "success":False, "safe_to_continue":False,
            "reason":"warehouse_capacity_blocked", "collection_status":"blocked", "collection_attempted":True,
            "clicks":[{**click, "control":"collect_all", "effect_evidence":"capacity_blocked"},
                      {**click, "control":"capacity_cancel", "transition_ready":True}]}


def original(at):
    unlocks = {room: "open" if i <= max(at,3) else "locked" for i,room in enumerate(collection.ROOMS)}
    rows = [completed(room,"collected") if i < at else blocked(room) if i == at else None
            for i,room in enumerate(collection.ROOMS)]
    return collection.resonance_pc_product_collection_summarize({"success": True}, {**at_overview(), "unlocks":unlocks}, rows)


def test_resume_once_from_blocked_room_preserves_completed_prefix(monkeypatch):
    at = 2
    prior = original(at)
    saved = deepcopy(prior)
    monkeypatch.setattr(collection, "resonance_pc_product_collection_assets", lambda: {"success":True})
    monkeypatch.setattr(collection, "resonance_pc_require_client_resolution", Mock())
    monkeypatch.setattr(collection.clicks, "wait_confirmed", Mock(return_value=True))
    called = []
    def visit(room, unlocks, previous, **_):
        assert previous["success"] and previous["returned_to_overview"]
        called.append(room)
        return completed(room, "no_collectable" if unlocks[room] == "open" else "locked")
    monkeypatch.setattr(collection, "resonance_pc_product_collection_collect_room", visit)
    result = collection.resonance_pc_resume_product_collection(prior)
    assert prior == saved
    assert called == list(collection.ROOMS[at:])
    assert result["success"] and result["returned_to_overview"]
    assert result["results"][:at] == prior["results"][:at]
    assert result["resumed_from"] == collection.ROOMS[at] and result["stopped_room"] is None
    assert result["collected_count"] == at


def test_second_capacity_block_stops_without_visiting_later_rooms(monkeypatch):
    prior = original(1)
    monkeypatch.setattr(collection, "resonance_pc_product_collection_assets", lambda: {"success":True})
    monkeypatch.setattr(collection, "resonance_pc_require_client_resolution", Mock())
    monkeypatch.setattr(collection.clicks, "wait_confirmed", Mock(return_value=True))
    again = Mock(return_value=blocked(collection.ROOMS[1]))
    monkeypatch.setattr(collection, "resonance_pc_product_collection_collect_room", again)
    result = collection.resonance_pc_resume_product_collection(prior)
    assert again.call_count == 1
    assert result["status"] == "blocked" and result["stopped_room"] == collection.ROOMS[1]
    assert result["results"][0] == prior["results"][0] and result["collected_count"] == 1
    assert all(r["status"] == "not_processed" for r in result["results"][2:])


def test_resume_requires_a_fresh_ordinary_overview(monkeypatch):
    prior = original(3)
    monkeypatch.setattr(collection, "resonance_pc_product_collection_assets", lambda: {"success":True})
    monkeypatch.setattr(collection, "resonance_pc_require_client_resolution", Mock())
    monkeypatch.setattr(collection.clicks, "wait_confirmed",
                        Mock(side_effect=collection.clicks.CheckedClickError("confirmation_timeout")))
    visit = Mock()
    monkeypatch.setattr(collection, "resonance_pc_product_collection_collect_room", visit)
    result = collection.resonance_pc_resume_product_collection(prior)
    assert result["status"] == "failed" and not result["returned_to_overview"] and result["page_after"] is None
    visit.assert_not_called()


def test_unlock_scan_reads_whole_captured_navigation_without_drag(monkeypatch):
    root = Path(collection.__file__).resolve().parents[4]/"tests/fixtures"
    read = lambda p: cv2.imdecode(np.fromfile(root/p,np.uint8),1)
    room = read("product_workshop_staff/live_room1_entry_20261017.png")
    menu = np.zeros_like(room)
    menu[235:472,165:1140] = read("prison_workshop_visit/navigation.png")
    overview = read("reforming_center_templates/overview_00.png")
    frames = iter([menu, room, overview])
    current = [room]
    def send(app, point, record):
        current[0] = next(frames)
        record.update(input_attempted=True, call_returned=True, point=point)
        return record
    def back(**_):
        current[0] = next(frames)
        return {"success":True}
    drag = Mock(side_effect=AssertionError("all six cards are already in view"))
    monkeypatch.setattr(collection, "resonance_pc_require_client_resolution", Mock())
    monkeypatch.setattr(collection.clicks, "read_frame", lambda _: current[0])
    monkeypatch.setattr(collection.clicks, "send_click", send)
    monkeypatch.setattr(collection.clicks, "_sleep", lambda _: None)
    monkeypatch.setattr(collection, "resonance_pc_tap_back_once", back)
    monkeypatch.setattr(collection, "_scroll_navigation", drag)
    result = collection.resonance_pc_product_collection_scan_unlocks(
        {"success":True, "room_entered":True, "room_name":collection.ROOMS[0]}, app=Mock(), vision=Mock())
    assert result["success"], result
    assert result["returned_to_overview"] and result["page_after"] == collection.OVERVIEW
    assert result["unlocks"] == dict(zip(collection.ROOMS, ["open","open"]+["locked"]*4))
    assert [c["control"] for c in result["clicks"]] == ["navigation_button","native_navigation_background"]
    assert result["scrolls"] == []
    drag.assert_not_called()
