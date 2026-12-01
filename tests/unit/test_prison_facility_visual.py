"""Native frame and mouse replay with annotated OCR in place of model weights.

Dynamic values in scripted transactions are scenario inputs. See the fixture
manifest for the original frame hashes and bounds of their lossless crops.
"""
import asyncio
import hashlib
import json
import os
from contextlib import nullcontext
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

from plans.resonance_pc.src.actions import _prison_management_visual as visual
from plans.resonance_pc.src.actions import _product_collection_ui as collection
from plans.resonance_pc.src.actions import _reforming_center_clicks as clicks
from plans.resonance_pc.src.actions import _reforming_center_room_templates as rooms
from plans.resonance_pc.src.actions import prison_facility_pc_actions as facility
from plans.resonance_pc.src.actions import prison_raw_collection_pc_actions as raw


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/fixtures"
DATA = FIXTURES / "prison_facility_visual"
PLAN = ROOT / "plans/resonance_pc"
SOURCES = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))["scenes"]
ROOM = "植物纤维原料车间"


def image(path):
    return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)


def canvas():
    return np.zeros((720, 1280, 3), np.uint8)


def add_crop(frame, name):
    spec = SOURCES[name]
    source = DATA / spec["file"]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == spec["sha256"]
    x, y, right, bottom = spec["crop_xyxy"]
    frame[y:bottom, x:right] = image(source)
    return frame


def paste_control(frame, spec, at):
    pixels = image(PLAN / spec["image"])
    x, y = at
    h, w = pixels.shape[:2]
    frame[y:y+h, x:x+w] = pixels


def finance_frame(on=False):
    frame = add_crop(canvas(), "finance_off")
    if on:
        add_crop(frame, "finance_on_switch")
    # The synthesized prefab leaves its dynamic deposit label unbound. The
    # complementary screenshot-derived locator retains its original position.
    marker = rooms.load_catalog()["rooms"]["财务中心"]["destination_markers"][1]
    paste_control(frame, marker, marker["source_bbox_xywh"][:2])
    return frame


def raw_room(claimable):
    frame = image(FIXTURES / "raw_workshop_ui/running.png")
    return add_crop(frame, "raw_claim" if claimable else "raw_empty")


def overlay(kind):
    frame = canvas()
    specs = collection.catalog()["templates"]
    if kind == "capacity":
        paste_control(frame, specs["capacity_warning_text"], specs["capacity_warning_text"]["bbox"][:2])
        paste_control(frame, specs["capacity_cancel"], (265, 509))
    else:
        for key in ("collection_complete", "exit_hint"):
            paste_control(frame, specs[key], specs[key]["bbox"][:2])
    return frame


def selected_building(room):
    frame = canvas()
    catalog = rooms.load_catalog()
    cv2.rectangle(frame, (100, 240), (700, 446), (0, 226, 255), 4)
    paste_control(frame, catalog["rooms"][room]["selected_title"], (110, 254))
    paste_control(frame, catalog["buttons"]["construction"], (725, 331))
    return frame


class Replay:
    """Replace the clock and mouse. All page, control and effect probes see real pixels."""

    def __init__(self, monkeypatch, frames, initial, transitions, labels=None):
        self.frames, self.page = frames, initial
        self.transitions, self.labels = list(transitions), labels or {}
        self.sent = []
        monkeypatch.setattr(clicks, "interaction_context", lambda *_: nullcontext())
        monkeypatch.setattr(clicks, "read_frame", lambda _: self.frame)
        monkeypatch.setattr(clicks, "wait_confirmed", lambda _, probe, **kw: self.confirm(probe))
        monkeypatch.setattr(clicks, "checked_click", self.click)
        monkeypatch.setattr(visual, "text_rows", self.ocr_rows)

    @property
    def frame(self):
        return self.frames[self.page]

    def ocr_rows(self, frame, _ocr, roi):
        x, y, w, h = roi
        assert frame is self.frame
        return [(line, (cx, cy)) for line, (cx, cy) in self.labels.get(self.page, [])
                if x <= cx < x+w and y <= cy < y+h]

    def confirm(self, probe):
        before, after = probe(self.frame), probe(self.frame)
        if not before or before != after:
            raise clicks.CheckedClickError("replay_effect_unconfirmed")
        return after

    def click(self, _app, point, effect, ready=None):
        assert self.transitions, f"unexpected click in {self.page} at {point}"
        current, rect, target = self.transitions.pop(0)
        assert current == self.page
        x, y, w, h = rect
        assert x <= point[0] < x+w and y <= point[1] < y+h, (current, point, rect)
        self.sent.append((current, tuple(point)))
        self.page = target
        self.confirm(effect)
        return {"ready_evidence": self.confirm(ready or effect)}


def test_finance_native_switch_and_balance_readback(monkeypatch):
    frames = {"off": finance_frame(), "on": finance_frame(True),
              "overview": image(FIXTURES / "reforming_center_templates/overview_02.png")}
    text = [("1000000/2000000", (988, 346))]
    replay = Replay(monkeypatch, frames, "off", [
        ("off", (1015, 400, 70, 45), "on"), ("on", (0, 210, 160, 290), "overview")],
        {"on": text, "off": text})
    result = facility.manage_prison_facility(
        facility.facility_request("财务中心", "auto_on", 0, 0),
        {"status": "completed", "room_name": "财务中心", "success": True}, app=replay)
    assert result["success"] and result["returned_to_overview"] and result["submitted"]
    assert result["before"] == {"balance": 1000000, "capacity": 2000000, "auto_top_up": False}
    assert result["after"]["auto_top_up"] is True and not replay.transitions


@pytest.mark.parametrize("prompt_amount, allowed, paid", [
    (1000000, 1000000, True), (999999, 1000000, False), (1000000, 999999, False)])
def test_finance_payment_checks_budget_prompt_and_balance(monkeypatch, prompt_amount, allowed, paid):
    frames = {"room": finance_frame(), "prompt": canvas(), "paid": finance_frame(),
              "overview": image(FIXTURES / "reforming_center_templates/overview_02.png")}
    close = (0, 210, 160, 290)
    steps = ([("room", (0, 210, 160, 290), "overview")] if allowed < 1000000 else
             [("room", (842, 465, 260, 75), "prompt")])
    if paid:
        steps += [("prompt", (740, 455, 310, 160), "paid"), ("paid", close, "overview")]
    replay = Replay(monkeypatch, frames, "room", steps, {
        "room": [("1000000/2000000", (987, 345))], "paid": [("2000000/2000000", (987, 345))],
        "prompt": [(f"是否消耗 {prompt_amount} 铁盟币补充保证金？", (631, 341)), ("确认", (960, 511))]})
    result = facility.manage_prison_facility(
        facility.facility_request("财务中心", "top_up", 0, allowed),
        {"status": "completed", "room_name": "财务中心", "success": True}, app=replay)
    assert result["submitted"] is paid
    if paid:
        assert result["success"] and result["after"]["balance"] == 2000000 and result["returned_to_overview"]
    else:
        assert result["success"] is False
    assert not replay.transitions


@pytest.mark.parametrize("kind, claim_remains", [
    ("reward", False), ("bonus", False), ("capacity", True), ("reward", True)])
def test_raw_claim_confirms_quantity_and_cancels_full_warehouse(monkeypatch, kind, claim_remains):
    frames = {"room": raw_room(True), "modal": overlay(kind), "after": raw_room(claim_remains),
              "overview": image(FIXTURES / "reforming_center_templates/overview_02.png")}
    modal_point = (240, 480, 170, 95) if kind == "capacity" else (500, 590, 300, 115)
    steps = [("room", (217, 238, 123, 70), "modal"), ("modal", modal_point, "bonus" if kind == "bonus" else "after")]
    if kind == "bonus":
        # Unchanged user-supplied screenshot of the same common ShowItem page.
        source = PLAN / "development/template_sources/rewards/daily"
        info = json.loads((source / "screenshots.json").read_text(encoding="utf-8"))
        left, top, right, bottom = info["client_crop_xyxy"]
        frames["bonus"] = image(source / "screenshots/04_reward_overlay.png")[top:bottom, left:right]
        steps.append(("bonus", (500, 590, 300, 126), "after"))
    if not (claim_remains and kind == "reward"):
        steps.append(("after", (0, 0, 167, 85), "overview"))
    labels = {"room": [("10+1", (277, 344)), ("0/50", (1003, 30))],
              "after": [("10+1" if claim_remains else "0", (277, 344))]}
    replay = Replay(monkeypatch, frames, "room", steps, labels)
    result = raw.collect_prison_raw(ROOM, {"room_name": ROOM, "success": True, "room_entered": True}, app=replay)
    if kind == "capacity":
        assert result["status"] == "blocked" and not result["collected"] and result["returned_to_overview"]
    elif claim_remains:
        assert not result["success"] and not result["collected"]
    else:
        assert result["collected"] and result["success"] and result["returned_to_overview"]
    assert result["claim_attempted"] and not replay.transitions


def test_power_readout_on_native_facility_screen(monkeypatch):
    power = add_crop(add_crop(canvas(), "facility_next"), "facility_power")
    replay = Replay(monkeypatch, {"power": power}, "power", [], {"power": [
        ("电力中心", (255, 416)), ("LV7", (621, 498)), ("660001", (154, 467)),
        ("660001", (335, 467)), ("660001", (528, 468))]})
    state = facility._building(replay.frame, None, "电力中心")
    assert state["power_total"] == state["power_used"] == state["power_extra"] == 660001


@pytest.mark.parametrize(("next_level","quote","verified"), [
    (10,"55k/1m",None), (10,"55000/100000",55000), (10,"50000/100000",None),
    (11,"55000/100000",None), (10,"55000",None)])
def test_real_power_page_requires_current_level_next_level_and_exact_price(monkeypatch, next_level, quote, verified):
    frame = image(FIXTURES/"prison_workshop_visit/power_level9_redacted.png")
    replay = Replay(monkeypatch, {"detail":frame}, "detail", [], {"detail":[
        ("LV9",(626,408)), ("17400",(152,469)), ("7950",(325,468)), ("0",(498,469)),
        (str(next_level),(1005,133)), (quote,(845,538))]})
    state = facility._building(replay.frame, None, "电力中心")
    assert (state["level"],state["power_total"],state["power_used"],state["power_extra"]) == (9,17400,7950,0)
    assert state["selected_upgrade_level"] == next_level and state["verified_coin_cost"] == verified
    assert state["displayed_coin_cost"] == (quote.split("/")[0] if "/" in quote else None)
    assert facility._building(replay.frame, None, "安保中心") is None
    assert facility._build_point(frame, live_power=True)
    disabled = cv2.cvtColor(cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY),cv2.COLOR_GRAY2BGR)
    assert facility._build_point(disabled, live_power=True) is None


def test_power_inspection_returns_and_abbreviated_quote_blocks_paid_upgrade(monkeypatch):
    room = "电力中心"
    frame = image(FIXTURES/"prison_workshop_visit/power_level9_redacted.png")
    labels = {"detail":[("LV9",(626,408)),("17400",(152,469)),("7950",(325,468)),("0",(498,469)),
                        ("10",(1005,133)),("55k/1m",(845,538))]}
    frames = {"detail":frame,"selected":selected_building(room),
              "overview":image(FIXTURES/"reforming_center_templates/overview_02.png")}
    for operation in ("inspect","upgrade"):
        replay = Replay(monkeypatch, frames, "selected", [
            ("selected",(716,313,154,75),"detail"), ("detail",(0,0,167,85),"overview")], labels)
        result = facility.manage_prison_facility(facility.facility_request(room,operation,10,55000),
                   {"room_name":room,"status":"selected_only","success":True}, app=replay)
        assert result["returned_to_overview"] and not result["submitted"] and not replay.transitions
        assert result["success"] == (operation == "inspect")
        if operation == "upgrade":
            assert result["reason"] == "facility_next_build_not_confirmed"


def test_raw_claim_animation_confirms_state_without_requiring_a_still_click_point(monkeypatch):
    badge = image(FIXTURES/"prison_workshop_visit/raw_claim_animation.png")
    first, second = raw_room(False), raw_room(False)
    first[215:295,200:360] = badge
    second[215:295,200:360] = np.roll(badge, (-5,3), axis=(0,1))
    frames = {"first": first, "second": second, "overview": image(FIXTURES/"reforming_center_templates/overview_02.png")}
    replay = Replay(monkeypatch, frames, "first", [("second", (0,0,170,80), "overview")],
                    {"second":[("18702+864",(277,344)), ("0/50",(1003,30))]})
    first_point = raw._claim_point(first, ROOM, None)
    second_point = raw._claim_point(second, ROOM, None)
    assert first_point and second_point and tuple(first_point) != tuple(second_point)
    def wait(app, probe, **kwargs):
        if replay.page == "first":
            before = probe(first)
            replay.page = "second"
            after = probe(second)
            assert before == after == "claim"
            return after
        return replay.confirm(probe)
    monkeypatch.setattr(clicks,"wait_confirmed",wait)
    result = raw.collect_prison_raw(ROOM, {"room_name": ROOM, "success":True, "room_entered":True}, app=replay)
    assert result["claimable_quantity"] == 19566 and result["raw_capacity"] == (0,50)
    assert result["reason"] == "warehouse_capacity_blocked" and result["returned_to_overview"]
    assert not result["claim_attempted"] and len(replay.sent) == 1
    assert facility._building(replay.frame, None, "安保中心") is None


@pytest.mark.parametrize("amount,capacity,reason", [
    ("18702+864", "0/50", "warehouse_capacity_blocked"), ("10+1", None, "raw_quantity_or_capacity_unconfirmed"),
])
def test_pending_raw_batch_stays_in_room_when_capacity_is_insufficient_or_unreadable(monkeypatch, amount, capacity, reason):
    frames = {"room": raw_room(True), "overview": image(FIXTURES / "reforming_center_templates/overview_02.png")}
    labels = [(amount, (277, 344))] + ([(capacity, (1003, 30))] if capacity else [])
    replay = Replay(monkeypatch, frames, "room", [("room", (0, 0, 167, 85), "overview")], {"room": labels})
    result = raw.collect_prison_raw(ROOM, {"room_name": ROOM, "success": True, "room_entered": True}, app=replay)
    assert result["status"] == "blocked" and result["reason"] == reason
    assert result["returned_to_overview"] and not result["claim_attempted"] and not replay.transitions


@pytest.mark.parametrize("quantity", ["0", "10+1", None])
def test_idle_room_requires_positive_empty_evidence_before_reporting_no_goods(monkeypatch, quantity):
    frame = add_crop(image(FIXTURES / "raw_workshop_ui/idle_blue.png"), "raw_empty")
    if quantity == "10+1":
        # Obscure the claim button while retaining actual positive output pixels.
        frame[316:373, 195:369] = raw_room(True)[316:373, 195:369]
    elif quantity is None:
        frame[316:373, 195:369] = 0
    frames = {"room": frame, "overview": image(FIXTURES / "reforming_center_templates/overview_02.png")}
    steps = [("room", (0, 0, 167, 85), "overview")] if quantity == "0" else []
    replay = Replay(monkeypatch, frames, "room", steps, {"room": [(quantity, (277, 344))] if quantity else []})
    result = raw.collect_prison_raw(ROOM, {"room_name": ROOM, "success": True, "room_entered": True}, app=replay)
    assert not result["claim_attempted"] and not replay.transitions
    if quantity == "0":
        assert result["status"] == "no_collectable" and result["success"]
    else:
        assert not result["success"]


@pytest.mark.parametrize("correct_room, sufficient", [(True, True), (True, False), (False, True)])
def test_room_upgrade_requires_identity_price_and_actual_new_level(monkeypatch, correct_room, sufficient):
    room = "安保中心"
    screen = add_crop(canvas(), "facility_next")
    # The prefab render leaves the navigation graphic unbound. Fill that
    # region with the equivalent original screenshot crop for this replay.
    screen[:80, :168] = image(FIXTURES / "raw_workshop_ui/running.png")[:80, :168]
    frames = {"selected": selected_building(room), "detail": screen, "upgraded": screen.copy(),
              "overview": image(FIXTURES / "reforming_center_templates/overview_02.png")}
    levels = visual.catalog()["facility_level_names"]
    cost = visual.catalog()["facility_upgrade_coins"][room]["8"]
    def labels(name, level):
        return [(levels[name][str(level)], (160, 499)), (f"LV{level}", (616, 498)),
                (str(cost), (899, 667))]
    steps = [("selected", (716, 313, 154, 75), "detail")]
    if sufficient and correct_room:
        steps.extend([("detail", (1030, 553, 200, 98), "upgraded"), ("upgraded", (0, 0, 164, 85), "overview")])
    elif correct_room:
        steps.append(("detail", (0, 0, 164, 85), "overview"))
    replay = Replay(monkeypatch, frames, "selected", steps, {
        "detail": labels(room if correct_room else "餐厅", 7), "upgraded": labels(room, 8)})
    result = facility.manage_prison_facility(
        facility.facility_request(room, "upgrade", 8, cost if sufficient else cost-1),
        {"room_name": room, "status": "selected_only", "success": True}, app=replay)
    if correct_room and sufficient:
        assert result["status"] == "upgraded" and result["level_started"] == 8
        assert result["success"] and result["submitted"] and result["returned_to_overview"]
    else:
        assert not result["success"] and not result["submitted"]
    assert not replay.transitions


def test_financial_truncation_cannot_be_a_zero_balance(monkeypatch):
    replay = Replay(monkeypatch, {"room": finance_frame()}, "room", [], {
        "room": [("0000/2000000", (1004, 345))]})
    assert facility._finance(replay.frame, None) is None


def test_finance_balance_with_installed_ocr_weights():
    """Also run the installed game OCR model when its optional bundle is present."""
    from plans.aura_base.src.services.ocr_service import OcrService

    model_root = Path(os.environ.get("AURA_OCR_MODELS_ROOT", ROOT / "models/ocr"))
    if not (model_root / "ppocrv6_small").is_dir():
        pytest.skip("PP-OCRv6 weights are not installed for this checkout")
    pytest.importorskip("onnxruntime")

    class Config:
        def get(self, key, default=None):
            return {"ocr.execution_provider": "cpu", "ocr.models_root": str(model_root)}.get(key, default)

    service = OcrService(Config())
    asyncio.run(service._initialize_engine_async())

    class Ocr:
        def recognize_all(self, source_image=None, **options):
            return asyncio.run(service._recognize_all_async(source_image, **options))

    frame = finance_frame()
    state = facility._finance(frame, Ocr())
    assert state["balance"] == 1000000 and state["capacity"] == 2000000


def test_task_files_pass_the_checked_room_and_navigation():
    for name, node in [("manage_prison_facility_pc", "manage"), ("collect_prison_raw_pc", "collect")]:
        task = yaml.safe_load((PLAN / f"tasks/{name}.yaml").read_text(encoding="utf-8"))[name]
        assert task["steps"]["open"]["params"]["inputs"]["room_name"] == "{{ inputs.room_name }}"
        assert task["steps"][node]["params"]["navigation"] == "{{ nodes.open.output }}"
