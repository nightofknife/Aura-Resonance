from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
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


@pytest.mark.parametrize("at", [0,2,5])
def test_resume_once_from_blocked_room_preserves_completed_prefix(monkeypatch, at):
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


@pytest.mark.parametrize("fault", [
    "unknown_page", "no_cancel_receipt", "cancel_unknown", "claim_result_unknown", "later_visited",
    "wrong_stopped_room", "blocked_room_locked", "missing_unlocks", "wrong_origin", "reward_seen"])
def test_uncertain_history_is_rejected_before_any_runtime_usage(monkeypatch, fault):
    prior = original(1)
    stop = prior["results"][1]
    if fault == "unknown_page":
        prior["returned_to_overview"] = False
    elif fault == "no_cancel_receipt":
        stop["clicks"].pop()
    elif fault == "cancel_unknown":
        stop["clicks"][1]["effect_confirmed"] = False
    elif fault == "claim_result_unknown":
        stop["clicks"][0]["effect_evidence"] = None
    elif fault == "later_visited":
        prior["results"][3] = completed(collection.ROOMS[3], "collected")
    elif fault == "wrong_stopped_room":
        prior["stopped_room"] = collection.ROOMS[3]
    elif fault == "blocked_room_locked":
        prior["unlocks"][collection.ROOMS[1]] = "locked"
    elif fault == "missing_unlocks":
        del prior["unlocks"][collection.ROOMS[-1]]
    elif fault == "wrong_origin":
        stop["navigation"]["room_entered"] = False
    elif fault == "reward_seen":
        stop["reward_seen"] = True
    check = Mock(side_effect=AssertionError("preflight must not run"))
    monkeypatch.setattr(collection, "resonance_pc_product_collection_assets", check)
    with pytest.raises(ValueError, match="collection_resume_"):
        collection.resonance_pc_resume_product_collection(prior)
    check.assert_not_called()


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


def test_yaml_task_accepts_prior_and_preserves_the_public_return_keys():
    path = Path(collection.__file__).resolve().parents[2]/"tasks/collect_product_workshops_pc.yaml"
    definitions = yaml.safe_load(path.read_text("utf-8"))
    resume = definitions["resume_product_collection_pc"]
    assert resume["meta"]["role"] == "internal" and not resume["meta"]["entry_point"]
    assert resume["meta"]["inputs"][0] == {"name":"prior", "type":"dict", "required":True}
    assert resume["steps"]["resume"]["action"] == "resonance_pc.resume_product_collection"
    assert set(resume["returns"]) == set(definitions["collect_product_workshops_pc"]["returns"]) | {"resumed_from"}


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
