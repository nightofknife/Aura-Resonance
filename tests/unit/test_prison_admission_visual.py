from types import SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from plans.resonance_pc.src.actions import _prison_admission_ui as ui
from plans.resonance_pc.src.actions import reforming_center_pc_actions as action


def read_image(path):
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


def ocr_for(rows):
    service = Mock()
    service.recognize_all.return_value.results = [
        SimpleNamespace(text=s, center_point=(x,y), confidence=score) for s,x,y,score in rows]
    return service


def test_real_overview_counter_template():
    image = read_image(ui.rooms._PLAN.parents[1]/"tests/fixtures/reforming_center_templates/overview_00.png")
    assert ui.overview(image)
    assert ui.roster_entry(image)["center"] == [813, 37]


@pytest.mark.parametrize(("filename","can_confirm"), [
    ("admission_before_footer.png", False), ("admission_selected_footer.png", True)])
def test_actual_footer_distinguishes_enabled_confirmation(filename, can_confirm):
    image = np.zeros((720,1280,3), np.uint8)
    image[650:] = read_image(ui.rooms._PLAN.parents[1]/"tests/fixtures/prison_workshop_visit"/filename)
    assert ui.marker(image, None, "一键全选", ui.SELECT)["center"] == [936,686]
    confirm = ui.marker(image, None, "确认办理", ui.CONFIRM)
    assert (confirm is not None) == can_confirm
    if can_confirm:
        assert confirm["center"] == [1154,686]


def test_roster_title_and_admit_share_existing_real_templates():
    frame = np.zeros((720,1280,3), dtype=np.uint8)
    specs = ui.rooms.load_catalog()["rooms"]["囚犯管理中心"]["destination_markers"]
    for label, spec in zip(("囚犯名册","办理囚犯入住"), specs):
        img = ui.rooms._asset(spec["image"])
        x,y,w,h = spec["source_bbox_xywh"]
        frame[y:y+h,x:x+w] = img
        result = ui.marker(frame, None, label, spec["search_region"])
        assert result["source"] == "template" and result["marker"] == label


def test_complete_native_glyph_matches_and_unsafe_neighbour_is_rejected():
    frame = np.full((720,1280,3), 42, np.uint8)
    pattern = ui._glyphs("一键全选")[1]
    h,w = pattern.shape
    frame[666:666+h,907:907+w] = pattern[:,:,None]
    assert ui.marker(frame, ocr_for([]), "一键全选", ui.SELECT)["source"] == "template"
    assert ui.marker(frame, ocr_for([("取消一键全选",125,25,.99)]), "一键全选", ui.SELECT) is None


@pytest.mark.parametrize("text", ["全", "一键", "全选", "全部放生", "确认放生", "取消一键全选"])
def test_ocr_fallback_requires_complete_unique_label(text):
    frame = np.zeros((720,1280,3), np.uint8)
    assert ui.marker(frame, ocr_for([(text,80,35,.99)]), "一键全选", ui.SELECT) is None


def test_selected_counts_match_the_original_baselines_and_both_signed_deltas():
    rows = [("携带囚犯", 33,681,.98), ("10",85,681,.99),("−3",106,681,.97), ("/24",131,681,.98)]
    assert ui.projection(rows, "-") == (10,3,24)
    assert ui.projection(rows, "+") is None
    assert ui.projection([("10/24",80,681,.98)], "-") is None
    assert ui.projection([("5+3/8",400,681,.99)], "+") == (5,3,8)


def test_unselected_counts_and_duplicate_reads_cannot_authorize_a_submit(monkeypatch):
    frame = object()
    app, ocr = Mock(), Mock()
    monkeypatch.setattr(ui, "capture", lambda _: frame)
    monkeypatch.setattr(ui, "marker", lambda *_: {"center":[1150,683]})
    monkeypatch.setattr(ui, "items", lambda f, o, r:
                        [("4-2/12" if r == ui.CARRIED else "3+1/5", 30,670,1.)])
    with pytest.raises(action.ReformingCenterNavigationError, match="unconfirmed"):
        action._click_waited_marker(app, ocr, markers=("确认办理",), region=ui.CONFIRM,
                                    timeout_sec=0, interval_sec=.05, error_code="confirm_not_ready",
                                    error_message="unconfirmed", expected_page="办理入住",
                                    expected_selection=(4,12,3,5,2))
    app.click.assert_not_called()
    monkeypatch.setattr(ui, "items", lambda f, o, r:
                        [("4-2/12" if r == ui.CARRIED else "3+2/5", 30,670,1.)])
    action._click_waited_marker(app, ocr, markers=("确认办理",), region=ui.CONFIRM,
                                timeout_sec=0, interval_sec=.05, error_code="confirm_not_ready",
                                error_message="unconfirmed", expected_page="办理入住",
                                expected_selection=(4,12,3,5,2))
    app.click.assert_called_once_with(x=1150,y=683)


def test_plain_capacity_rejects_projection_and_ambiguous_counts():
    item = lambda t,x: {"text":t,"center":[x,681],"confidence":.99}
    assert action._extract_fraction([item("42+2/50",30)]) is None
    assert action._extract_fraction([item("10/24",30),item("2/6",90)]) is None
    assert action._extract_fraction([item("10",30),item("/",51),item("24",75)]) == (10,24)


def test_wrong_station_banner_ends_admission_poll_without_timeout(monkeypatch):
    frame = np.full((720,1280,3), 32, np.uint8)
    line = ui._glyphs(ui.WRONG_STATION)[2]
    h,w = line.shape
    frame[345:345+h, 480:480+w] = line[:,:,None]
    monkeypatch.setattr(ui, "capture", lambda _: frame)
    app = Mock()
    result = action._wait_for_success_count(app, ocr_for([]), timeout_sec=15, interval_sec=.2)
    assert result["reason"] == "admission_requires_yunxiuqiao"
    assert result["game_message"] == "必须在云岫桥基地才可进行此项作业"
    app.click.assert_not_called()


def test_daily_report_is_dismissed_once_even_if_still_visible(monkeypatch):
    observed = iter([{"found":False, "page":"daily_report"}]*4 + [{"found":True}])
    monkeypatch.setattr(action, "_detect_overview_once", lambda *_: next(observed))
    monkeypatch.setattr(action.time, "sleep", lambda _: None)
    app = Mock()
    assert action._wait_for_overview(app, None, timeout_sec=3, interval_sec=.1, dismiss_report=True)["found"]
    app.click.assert_called_once_with(x=100,y=360)


def test_certificate_reads_the_isolated_number_only_on_the_actual_document():
    path = ui.rooms._PLAN.parents[1]/"tests/fixtures/prison_workshop_visit/certificate_header.png"
    frame = np.zeros((720,1280,3),np.uint8)
    frame[0:110,240:1041] = read_image(path)
    ocr = ocr_for([("2",0,0,.99)])
    assert ui.certificate_count(frame, ocr) == 2
    opts = ocr.recognize_all.call_args.kwargs
    assert opts["recognition_only"] and max(opts["source_image"].shape[:2]) < 160
    frame[60:95,507:527] = 255
    assert ui.certificate_count(frame, ocr) is None
    frame[0:110,240:1041] = read_image(path)
    frame[0:110,250:357] = 0
    assert ui.certificate_count(frame, ocr) is None


@pytest.mark.parametrize(("certificate","observed_roster","observed_final","outcome","click_count"), [
    (2,(2,24),(2,24),"admitted",2),
    (1,(2,24),(2,24),"unexpected_admission_count",0),
    (2,(0,24),(2,24),"admission_result_count_mismatch",1),
    (2,(2,25),(2,24),"admission_result_count_mismatch",1),
    (2,(2,24),(0,24),"admission_result_count_mismatch",2)])
def test_receipt_recovery_never_submits_again_and_verifies_both_pages(
        monkeypatch, certificate, observed_roster, observed_final, outcome, click_count):
    app = Mock()
    monkeypatch.setattr(action,"_wait_for_success_count",lambda *a,**kw:{"found":True,"admitted_count":certificate})
    monkeypatch.setattr(action,"_wait_for_marker",lambda *a,**kw:{"marker":"囚犯名册"})
    monkeypatch.setattr(action,"_back_from_prisoner_page",lambda app,ocr,page:app.click(x=83,y=37))
    monkeypatch.setattr(action,"_wait_for_overview",lambda *a,**kw:{"found":True})
    def count(app,ocr,region):
        a,b = observed_roster if region == action._ROSTER_PRISONER_COUNT_REGION else observed_final
        return [{"text":f"{a}/{b}","confidence":.99,"center":(33,15)}]
    monkeypatch.setattr(action,"_capture_text_items",count)
    if outcome == "admitted":
        got=action.resonance_pc_confirm_prison_admission_receipt(0,24,2,2,page_timeout_sec=0,app=app,ocr=object())
        assert got["status"] == "admitted" and got["final_count"] == got["admitted_count"] == 2
        assert got["roster_count_matches"] and got["returned_to_overview"]
    else:
        with pytest.raises(action.ReformingCenterNavigationError) as exc:
            action.resonance_pc_confirm_prison_admission_receipt(0,24,2,2,page_timeout_sec=0,app=app,ocr=object())
        assert exc.value.code == outcome
    assert [c.kwargs for c in app.click.call_args_list] == [{"x":100,"y":360},{"x":83,"y":37}][:click_count]
