from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest
import yaml

from plans.aura_base.src.services.interaction_service import InteractionService
from plans.resonance_pc.src.actions import prison_personnel_inspection_pc_actions as inspect

ROOT = Path(inspect.__file__).resolve().parents[4]
FIX = ROOT / "tests/fixtures/prison_workshop_visit"


def read(path):
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


def test_actual_two_cards_are_grouped_independently(monkeypatch):
    image = np.zeros((720,1280,3), np.uint8)
    image[67:245] = read(FIX/"candidate_cards.png")
    def items(_, ocr, rect):
        x,y,_,_ = rect
        if y < 125:
            name = "劫掠者·执剑" if x < 600 else "黑月电枪"
        else:
            name = "织造"
        return [(name,x,y,.99)]
    monkeypatch.setattr(inspect.ui, "items", items)
    expected = [{"name":"劫掠者·执剑", "specialty":"织造"}, {"name":"黑月电枪", "specialty":"织造"}]
    assert inspect.visible_candidates(image, None) == expected
    image[:, 644:] = 0
    assert inspect.visible_candidates(image, None) == expected[:1]


@pytest.mark.parametrize(("available","roster_total","reserve_capacity","expected"), [
    (2,0,24,True), (0,0,24,True), (2,24,24,True), (2,3,23,False)])
def test_inspection_navigation_allowlist_and_recovery(monkeypatch, available, roster_total, reserve_capacity, expected):
    pages = [inspect.OVERVIEW, inspect.ROSTER, inspect.CANDIDATES, inspect.ROSTER, inspect.OVERVIEW]
    pos = [0]
    sent = []
    app = SimpleNamespace(target_runtime=None)
    monkeypatch.setattr(inspect.clicks, "read_frame", lambda _: pages[pos[0]])
    monkeypatch.setattr(inspect.clicks, "_sleep", lambda _:None)
    monkeypatch.setattr(inspect, "resonance_pc_require_client_resolution", Mock())
    monkeypatch.setattr(inspect.ui, "overview", lambda p:p == inspect.OVERVIEW)
    monkeypatch.setattr(inspect.ui, "roster_entry", lambda p:{"center":(813,37)} if p == inspect.OVERVIEW else None)
    monkeypatch.setattr(inspect.ui, "back", lambda p:{"center":(83,37)} if p in (inspect.CANDIDATES,inspect.ROSTER) else None)
    def marker(page, _, label, __):
        if page == inspect.ROSTER and label == "囚犯名册": return {"center":(302,37)}
        if page == inspect.ROSTER and label == "办理囚犯入住": return {"center":(1175,685)}
        if page == inspect.CANDIDATES and label == "办理入住": return {"center":(302,37)}
        assert label in {"囚犯名册","办理囚犯入住","办理入住"}
        return None
    monkeypatch.setattr(inspect.ui, "marker", marker)
    def count(page, _, rect):
        if page == inspect.CANDIDATES and rect == inspect.ui.CARRIED: return (available,32)
        return (roster_total, reserve_capacity if page == inspect.CANDIDATES else 24)
    monkeypatch.setattr(inspect, "_count", count)
    fetch_candidates = Mock(return_value=[{"name":"黑月电枪","specialty":"织造"}])
    monkeypatch.setattr(inspect, "visible_candidates", fetch_candidates)
    def send(app, point):
        assert point == [(813,37),(1175,685),(83,37),(83,37)][pos[0]]
        sent.append(point)
        pos[0] += 1
    monkeypatch.setattr(inspect.clicks, "send_click", send)
    output = inspect.inspect_prison_admission(app=app,ocr=object(),interaction=InteractionService(app=app))
    assert output["success"] is expected and output["returned_to_overview"]
    assert output["page_after"] == inspect.OVERVIEW and len(sent) == 4
    if expected:
        assert output["available_count"] == available and output["initial_count"] == roster_total and output["capacity"] == 24
        assert bool(output["candidates"]) == bool(available)
    else:
        assert output["reason"] == "personnel_counts_disagree"
    assert fetch_candidates.called == bool(available and expected)


def test_wrong_start_performs_no_navigation(monkeypatch):
    app=SimpleNamespace(target_runtime=None)
    monkeypatch.setattr(inspect, "resonance_pc_require_client_resolution", Mock())
    monkeypatch.setattr(inspect.clicks, "read_frame", lambda _: np.zeros((720,1280,3),np.uint8))
    send=Mock()
    monkeypatch.setattr(inspect.clicks,"send_click",send)
    result=inspect.inspect_prison_admission(app=app, ocr=object(),interaction=InteractionService(app=app))
    assert not result["success"] and result["reason"] == "personnel_requires_ordinary_overview"
    assert result["available_count"] is None and result["initial_count"] is None
    send.assert_not_called()


def test_internal_entry_preserves_admission_and_has_no_select_or_submit_steps():
    tasks=yaml.safe_load((ROOT/"plans/resonance_pc/tasks/admit_prisoners_pc.yaml").read_text("utf8"))
    task=tasks["inspect_prison_admission_pc"]
    assert not task["meta"]["entry_point"] and task["meta"]["role"] == "internal"
    assert set(task["returns"]) == {"success","status","reason","page_after","returned_to_overview",
                                    "available_count","initial_count","capacity","candidates","candidate_scope"}
    assert task["steps"] == {"inspect":{"action":"resonance_pc.inspect_prison_admission"}}
    assert tasks["admit_prisoners_pc"]["steps"]["admit"]["action"] == "resonance_pc.admit_all_available_prisoners"
