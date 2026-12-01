from types import SimpleNamespace
from unittest.mock import Mock
import hashlib
import json

import cv2
import numpy as np
import pytest

from plans.resonance_pc.src.actions import _prison_product_schedule_ui as ui
from plans.resonance_pc.src.actions import prison_product_schedule_pc_actions as actions
from plans.resonance_pc.src.actions import _product_collection_ui as collect


def paste(image, key, x, y):
    sprite = ui._png(ui.ASSETS / (key + ".png"))
    h, w = sprite.shape[:2]
    roi = image[y:y+h, x:x+w]
    if sprite.shape[2] == 4:
        a = sprite[:, :, 3:] / 255
        roi[:] = np.rint(roi * (1-a) + sprite[:, :, :3] * a).astype(np.uint8)
    else:
        roi[:] = sprite


def editor_scene(*, marked=True, count=1, active_time=True, amount=22, available_power=300):
    recipe, _ = ui.resolve(ui.ROOMS[0], "牛仔裤", 2)
    rng = np.random.default_rng(8)
    frame = rng.integers(25, 78, (720, 1280, 3), dtype=np.uint8)
    slot = (220, 132, 193, 113)
    paste(frame, "editor", 821, 483)
    paste(frame, "confirm", 1147, 653)
    paste(frame, "worker_selected" if count else "worker_frame", *slot[:2])
    paste(frame, "assigned", 220, 224)
    paste(frame, "recipe_corner", 138, 535)
    if marked:
        paste(frame, "recipe_selected", 6, 523)
    if active_time:
        paste(frame, "time_active", 735, 682)
    rows = [(ui.ROOMS[0], 511, 35), ("--:--:--", 373, 233), (f"{count}/12", 1026, 495),
            ("牛仔裤缝制法", 78, 673), ("2小时", 798, 699), ("30/2", 808, 643),
            (f"{amount}/2", 940, 642), (f"150/{available_power}", 1150, 43)]
    ocr = Mock()
    ocr.recognize_all.return_value.results = [
        SimpleNamespace(text=s, center_point=(x,y), confidence=.97) for s,x,y in rows]
    return frame, ocr, slot, recipe


def test_native_editor_controls_and_dynamic_preconditions():
    frame, ocr, slot, recipe = editor_scene()
    view = ui.editor(frame, ocr, ui.ROOMS[0], recipe, 2, slot)
    assert view["selected_count"] == 1 and view["selected_slot"]
    assert view["hour_selected"] and view["card_selected"] and view["confirm"]
    assert view["materials_ok"] and view["power_ok"]
    assert view["idle"] == []


@pytest.mark.parametrize(("kwargs", "key"), [({"amount": 1}, "materials_ok"),
                                               ({"available_power": 149}, "power_ok"),
                                               ({"marked": False}, "card_selected"),
                                               ({"active_time": False}, "hour_selected")])
def test_missing_authorizing_state(kwargs, key):
    frame, ocr, slot, recipe = editor_scene(**kwargs)
    assert not ui.editor(frame, ocr, ui.ROOMS[0], recipe, 2, slot)[key]


def test_idle_requires_visible_assigned_marker_and_free_timer():
    image, ocr, slot, recipe = editor_scene(count=0)
    read = lambda: ui.editor(image, ocr, ui.ROOMS[0], recipe, 2)
    assert read()["idle"] == [slot]
    paste(image, "occupied", slot[0]+31, slot[1]+37)
    assert not read()["idle"]


def test_same_grid_position_product_and_positive_countdown_required():
    frame, _, slot, recipe = editor_scene()
    x,y = slot[:2]
    _, tpl, _ = next(i for i in ui._product_icons() if i[0] == recipe["goods_id"])
    frame[y+57:y+84, x+120:x+147] = tpl
    view = {"rows": [("01:58:12", x+150, y+100)]}
    assert ui.running(frame, view, slot, recipe, 2)
    assert not ui.running(frame, {"rows": [("00:00:00", x+150,y+100)]}, slot, recipe, 2)
    assert not ui.running(frame, view, (x+193,y,193,113), recipe, 2)
    assert not ui.running(frame, view, slot, ui.resolve(ui.ROOMS[0], "纯棉T恤", 2)[0], 2)
    assert ui.running_evidence(frame,view,slot,recipe,2) == {
        "slot":{"rect":list(slot),"center":list(ui.center(slot))},
        "goods_id":recipe["goods_id"],"product":"牛仔裤","remaining_seconds":7092,
    }


def test_timer_glyph_can_attest_idle_only_with_staff_and_without_empty_label():
    frame,ocr,slot,recipe = editor_scene(count=0)
    ocr.recognize_all.return_value.results = [v for v in ocr.recognize_all.return_value.results
                                               if v.text != "--:--:--"]
    x,y,w,h = slot
    paste(frame,"idle_timer",x+w-60,y+h-18)
    assert ui.editor(frame,ocr,ui.ROOMS[0],recipe,2)["idle"] == [slot]
    paste(frame,"unassigned_text",x+5,y+48)
    assert not ui.editor(frame,ocr,ui.ROOMS[0],recipe,2)["idle"]


def recorded_editor(name):
    fixtures = ui.PLAN.parents[1]/"tests/fixtures/prison_product_schedule"
    frame = cv2.imdecode(np.fromfile(fixtures/(name+".webp"),np.uint8),1)
    captures = json.loads((fixtures/"ocr_replay.json").read_text("utf8"))
    class RecordedOCR:
        def recognize_all(self, source_image, **kwargs):
            rows = captures[hashlib.sha256(source_image.tobytes()).hexdigest()]
            return SimpleNamespace(results=[SimpleNamespace(**row) for row in rows])
    return frame,RecordedOCR()


def test_captured_two_staff_editor_with_recorded_ppocr_rows():
    frame,ocr = recorded_editor("two_staff_idle")
    recipe,_ = ui.resolve(ui.ROOMS[0],"牛仔布",2)
    view = ui.editor(frame,ocr,ui.ROOMS[0],recipe,2)
    assert view["unlocked_slots"] == 6 and view["unassigned_slots"] == 4
    assert view["idle"] == [(44,101,193,113),(44,221,193,113)]
    assert view["selected_count"] == 0 and not view["card_selected"] and not view["confirm"]
    assert view["card"] and view["power"] == (7950,17400)


@pytest.mark.parametrize(("filename","product","needs","enough"),[
    ("04-slot","牛仔布",[],False),("05-denim","牛仔布",[(0,2)],False),
    ("06-jeans","牛仔裤",[(6,2),(4,2)],True),
])
def test_recorded_real_selection_materials_and_hour(filename,product,needs,enough):
    frame,ocr = recorded_editor(filename)
    recipe,_ = ui.resolve(ui.ROOMS[0],product,2)
    view = ui.editor(frame,ocr,ui.ROOMS[0],recipe,2,(44,101,193,113))
    assert view["selected_slot"] and view["selected_count"] == 1
    assert view["stock"] == needs and view["materials_ok"] == enough
    if filename == "06-jeans":
        assert view["materials"] == [{"name":"牛仔布","owned":6,"required":2},
                                     {"name":"绣线","owned":4,"required":2}]
    if filename == "05-denim":
        assert view["materials"] == [{"name":"亚麻","owned":0,"required":2}]
    assert bool(view["confirm"]) == bool(needs)
    assert view["card_selected"] == view["hour_selected"] == bool(needs)
    assert not ui._hours(frame,view["rows"],4)[1] and not ui._hours(frame,view["rows"],8)[1]
    assert view["power"] == ((8000,17400) if needs else (7950,17400))


def test_physical_running_room_never_uses_green_accelerate_and_editor_attests_work():
    room,ocr = recorded_editor("first_running")
    assert ui.production_button(room,ui.ROOMS[0],ocr) == (1132,631)
    assert ui.production_button(room,ui.ROOMS[1],ocr) is None
    frame,ocr = recorded_editor("first_running_editor")
    recipe,_ = ui.resolve(ui.ROOMS[0],"牛仔裤",2)
    slot=(44,101,193,113)
    view=ui.editor(frame,ocr,ui.ROOMS[0],recipe,2,slot)
    assert view["idle"] == [(44,221,193,113)]
    evidence = ui.running_evidence(frame,view,slot,recipe,2)
    assert evidence == {"slot":{"row":1,"column":1,"rect":list(slot),"center":[140,157]},
                        "goods_id":recipe["goods_id"],"product":"牛仔裤","remaining_seconds":7125}
    assert ui.running_evidence(frame,view,(44,221,193,113),recipe,2) is None
    assert ui.running_evidence(frame,view,slot,ui.resolve(ui.ROOMS[0],"牛仔布",2)[0],2) is None


def test_two_running_staffed_slots_have_independent_recipe_and_clock_receipts():
    frame, ocr = recorded_editor("two_running_editor")
    recipe, _ = ui.resolve(ui.ROOMS[0], "牛仔裤", 2)
    view = ui.editor(frame, ocr, ui.ROOMS[0], recipe, 2)
    assert view["idle"] == []
    assert view["unassigned_slots"] == 4
    for row, y, seconds in [(1, 101, 6623), (2, 221, 7189)]:
        slot = (44, y, 193, 113)
        assert ui.running_evidence(frame, view, slot, recipe, 2) == {
            "slot": {"row": row, "column": 1, "rect": list(slot), "center": [140, y + 56]},
            "goods_id": recipe["goods_id"], "product": "牛仔裤", "remaining_seconds": seconds,
        }
    assert ui.running_evidence(frame, view, (44, 341, 193, 113), recipe, 2) is None


@pytest.mark.parametrize(("tokens","result"),[
    (["7950+50/17400"],(8000,17400)),
    (["7950","(+50)","/","17400"],(8000,17400)),
    (["7950","+200","/","17400"],None),
    (["7950/", "17400"],(7950,17400)),
])
def test_power_prediction_uses_configured_selected_job(tokens,result):
    recipe,_ = ui.resolve(ui.ROOMS[0],"牛仔裤",2)
    assert ui._power([(t,1080+i*20,36) for i,t in enumerate(tokens)],recipe,1) == result


def test_real_physical_room_production_button():
    path = ui.PLAN.parents[1]/"tests/fixtures/product_workshop_staff/live_room1_entry_20261017.png"
    frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    point = ui.production_button(frame, ui.ROOMS[0])
    assert point and 1195 < point[0] < 1262 and 600 < point[1] < 667
    assert ui.production_button(frame, ui.ROOMS[1]) is None
    assert collect.collection_state(frame, ui.ROOMS[0]) == "idle"
    nx,ny = collect.control(frame, "navigation_button")["center"]
    assert 129 < nx < 195 and 600 < ny < 667
    assert not any(collect.physical(frame, room) for room in ui.ROOMS[1:])
    frame[20:43,641:652] = 0
    assert not collect.physical(frame, ui.ROOMS[0])


def test_real_room_two_title_rejects_room_one_and_reads_idle():
    fixtures = ui.PLAN.parents[1]/"tests/fixtures"
    frame = cv2.imdecode(np.fromfile(fixtures/"product_workshop_staff/live_room1_entry_20261017.png",np.uint8),1)
    header = cv2.imdecode(np.fromfile(fixtures/"prison_workshop_visit/room2_header.png",np.uint8),1)
    frame[8:62,605:805] = header
    assert not collect.physical(frame, ui.ROOMS[0])
    assert collect.collection_state(frame, ui.ROOMS[1]) == "idle"


def test_captured_editor_with_six_unstaffed_slots_blocks_without_input(monkeypatch):
    path = ui.PLAN.parents[1]/"tests/fixtures/prison_workshop_visit/editor_no_staff.png"
    frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    ocr = Mock()
    ocr.recognize_all.return_value.results = [
        SimpleNamespace(text=s, center_point=pt, confidence=.99) for s,pt in (
            (ui.ROOMS[0], (515,33)), ("0/6",(1031,495)), ("7950/17400",(1185,36)))]
    recipe, _ = ui.resolve(ui.ROOMS[0], "牛仔裤", 2)
    view = ui.editor(frame, ocr, ui.ROOMS[0], recipe, 2)
    assert view["idle"] == [] and view["unassigned_slots"] == view["unlocked_slots"] == 6
    assert view["selected_count"] == 0 and view["power"] == (7950,17400)
    result = {"submission_attempted": False}
    run = actions.ProductSchedule(None,ocr,None,ui.ROOMS[0],recipe,2,result)
    monkeypatch.setattr(run, "read", lambda: view)
    monkeypatch.setattr(run, "click", Mock())
    with pytest.raises(actions.clicks.CheckedClickError, match="no_staff_assigned"):
        run.schedule()
    run.click.assert_not_called()
    assert result == {"submission_attempted":False, "unassigned_slots":6, "unlocked_slots":6}
    # A missing/occluded label must not turn the whole room into "no staff".
    frame[153:179,44:141] = 0
    assert ui.editor(frame, ocr, ui.ROOMS[0], recipe, 2)["unassigned_slots"] == 5


@pytest.mark.parametrize(("recipe", "hours", "reason"), [
    ("", 2, "recipe_required"), ("涤纶", 1, "unknown_product_workshop_recipe"),
    ("纯棉T恤", 7, "duration_unavailable_for_recipe"), ("牛仔裤", True, "duration_unavailable_for_recipe")])
def test_invalid_config_never_uses_runtime(recipe, hours, reason):
    result = actions.resonance_pc_schedule_prison_product(ui.ROOMS[0], recipe, hours)
    assert result["reason"] == reason and not result["submission_attempted"]


def test_submit_once_then_unreadable_result_is_not_retried(monkeypatch):
    result = {"submission_attempted": False, "clicks": []}
    recipe, _ = ui.resolve(ui.ROOMS[0], "牛仔裤", 2)
    run = actions.ProductSchedule(None, None, None, ui.ROOMS[0], recipe, 2, result)
    selected = {"selected_count": 1, "selected_slot": True, "card_selected": True,
                "hour_selected": True, "materials_ok": True, "power_ok": True,
                "confirm": (1180, 678), "stock": [(2,2), (30,2)], "power": (90,300)}
    reads = iter([{"idle": [(55, 130, 193, 113)], "selected_count": 0}, selected, selected, selected])
    monkeypatch.setattr(run, "read", lambda: next(reads))
    monkeypatch.setattr(run, "checked_view", Mock())
    monkeypatch.setattr(run, "choose_recipe", Mock())
    monkeypatch.setattr(run, "click", Mock())
    monkeypatch.setattr(run, "wait", Mock(side_effect=actions.clicks.CheckedClickError("uncertain")))
    with pytest.raises(actions.clicks.CheckedClickError, match="uncertain"):
        run.schedule()
    assert result["submission_attempted"] and run.click.call_count == 2
    assert run.click.call_args.args[1] == "submit_schedule"


@pytest.mark.parametrize("returns_to_physical",[False,True])
def test_single_submission_accepts_both_screen_paths_and_returns_observed_work(monkeypatch,returns_to_physical):
    result = {"clicks":[],"submission_attempted":False,"production_verified":False}
    recipe,_ = ui.resolve(ui.ROOMS[0],"牛仔裤",2)
    run = actions.ProductSchedule(None,None,None,ui.ROOMS[0],recipe,2,result)
    slot = (44,101,193,113)
    ready = {"selected_count":1,"selected_slot":True,"card_selected":True,"hour_selected":True,
             "materials_ok":True,"power_ok":True,"confirm":(1180,678),"stock":[(3,2),(4,2)],"power":(8000,17400)}
    views = iter([{"idle":[slot],"selected_count":0},ready,ready,ready])
    monkeypatch.setattr(run,"read",lambda: next(views))
    monkeypatch.setattr(run,"checked_view",Mock())
    monkeypatch.setattr(run,"choose_recipe",Mock())
    monkeypatch.setattr(run,"click",Mock())
    evidence = {"slot":{"row":1,"column":1,"rect":list(slot),"center":list(ui.center(slot))},
                "product":"牛仔裤","goods_id":recipe["goods_id"],"remaining_seconds":7198}
    after_frames = iter(("physical","running") if returns_to_physical else ("running",))
    def wait(predicate,reason):
        value = predicate(next(after_frames))
        assert value, reason
        return value
    monkeypatch.setattr(run,"wait",wait)
    monkeypatch.setattr(run,"view",lambda image:{})
    monkeypatch.setattr(ui,"physical",lambda image,*a:image=="physical")
    monkeypatch.setattr(ui,"running_evidence",lambda image,*a:evidence if image=="running" else None)
    monkeypatch.setattr(run,"enter_editor",Mock())
    run.schedule()
    assert [c.args[1] for c in run.click.call_args_list].count("submit_schedule") == 1
    assert run.enter_editor.call_count == int(returns_to_physical)
    assert result["production_verified"] and result["actual_product"] == "牛仔裤"
    assert result["remaining_seconds"] == 7198 and result["slot"] == evidence["slot"]
