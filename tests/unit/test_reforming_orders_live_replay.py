"""Replay previously captured client pictures. These tests never launch a game."""
import asyncio
from contextlib import nullcontext
import os
from pathlib import Path
import threading

import cv2
import numpy as np
import pytest

from plans.aura_base.src.services.ocr_service import OcrService
from plans.resonance_pc.src.actions import _reforming_center_clicks as clicks
from plans.resonance_pc.src.actions import _reforming_order_vision as ui
from plans.resonance_pc.src.actions import _reforming_procurement as procurement
from plans.resonance_pc.src.actions import reforming_order_pc_actions as actions
from plans.resonance_pc.src.actions._reforming_order_runtime import OrderRuntime


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/reforming_orders/live_20261202"


def recorded(number):
    path, = FIXTURES.glob(f"{number}-*.webp")
    return cv2.imdecode(np.fromfile(path,np.uint8), cv2.IMREAD_COLOR)


@pytest.fixture(scope="module")
def ocr():
    repo = FIXTURES.parents[3]
    models = Path(os.environ.get("AURA_ORDER_TEST_OCR_MODELS",repo/"models/ocr")).resolve()
    if not (models/"ppocrv6_small").is_dir():
        pytest.skip("PP-OCR model bundle is required for the real-image OCR replay")

    class Config:
        def get(self, key, default=None):
            return {"ocr.models_root":str(models), "ocr.execution_provider":"cpu"}.get(key,default)

    service = OcrService(Config())
    loop = asyncio.new_event_loop()
    service._loop = loop
    worker = threading.Thread(target=loop.run_forever,daemon=True)
    worker.start()
    try:
        service.initialize_engine()
        yield service
    finally:
        loop.call_soon_threadsafe(loop.stop)
        worker.join(timeout=8)
        loop.close()


@pytest.mark.parametrize(("number","name","amount","coins","experience","tickets"),[
    (14,"棉花枕头",60,72900,10,500), (15,"尼龙晴雨伞",180,158193,24,1200),
    (16,"尼龙晴雨伞",120,105462,16,800), (17,"纯棉T恤",180,121257,18,900),
])
def test_four_short_orders_and_their_rewards(ocr,number,name,amount,coins,experience,tickets):
    image = recorded(number)
    assert ui.normal(ocr,image) == {
        "product":name, "required":amount, "owned":0, "state":"insufficient",
        "rewards":{"铁盟币":coins,"整顿中心经验":experience,"整顿中心工票":tickets},
    }
    cards = ui.sidebar(ocr,image,"normal")
    assert [c["name"] for c in cards] == ["棉花枕头","尼龙晴雨伞","尼龙晴雨伞","纯棉T恤",None,None,None,None]
    assert all(c["state"] == "locked" for c in cards[4:])
    assert [c["unlock_level"] for c in cards[4:]] == [20,30,40,50]
    assert [i for i,card in enumerate(cards) if ui.normal_selected(image,card)] == [number-14]
    assert OrderRuntime(None,ocr).list_end(image,"normal")


def test_duplicate_order_switch_waits_for_target_highlight(ocr,monkeypatch):
    old, new = recorded(15), recorded(16)
    runtime = OrderRuntime(None,ocr)
    cards = ui.sidebar(ocr,old,"normal")
    monkeypatch.setattr(runtime,"frame",lambda:old)
    sent = []
    monkeypatch.setattr(runtime,"click",lambda point,label:sent.append((point,label)))
    def wait(app,probe,**options):
        assert options["consecutive"] == 2
        assert probe(old) is None
        return probe(new)
    monkeypatch.setattr(clicks,"wait_confirmed",wait)
    result = runtime.choose("normal",cards[2],ui.normal)
    assert result["required"] == 120 and result["rewards"]["铁盟币"] == 105462
    assert sent == [(cards[2]["point"],"select_order")]


def test_full_eight_slot_visit_skips_short_and_locked_without_drag(ocr,monkeypatch):
    frames = [recorded(i) for i in (14,15,16,17)]
    current = [frames[0]]
    runtime = OrderRuntime(None,ocr)
    monkeypatch.setattr(runtime,"frame",lambda:current[0])
    monkeypatch.setattr(runtime,"scroll",lambda *a:pytest.fail("All eight slots are visible"))
    monkeypatch.setattr(runtime,"wait",lambda probe:probe(current[0]))
    monkeypatch.setattr(clicks,"wait_confirmed",lambda app,probe,**kw:probe(current[0]))
    def select(point,label):
        assert label == "select_order"
        y = point[1]
        index = min(range(4),key=lambda i:abs(y-(106,181,256,330)[i]))
        current[0] = frames[index]
    monkeypatch.setattr(runtime,"click",select)
    runtime.normal(["棉花枕头","尼龙晴雨伞","纯棉T恤"],{},4)
    assert not runtime.incomplete and runtime.output["attempted"] == []
    assert [o["required"] for o in runtime.output["orders"]] == [60,180,120,180]
    skipped = runtime.output["skipped"]
    assert [s["unlock_level"] for s in skipped if s["reason"] == "locked"] == [20,30,40,50]
    assert [s["required"] for s in skipped if s["reason"] == "insufficient_or_reserved"] == [60,180,120,180]


def test_visible_purchase_cards_skip_both_short_orders(ocr,monkeypatch):
    image = recorded(25)
    rows = procurement.cards(ocr,image)
    assert procurement.capacity(ocr,image) == (0,50)
    assert [(r["product"],r["quantity"],r["state"],r["cost"]) for r in rows] == [
        ("灯芯绒",100,"new",{"product":"棉花","required":50,"owned":1}),
        ("纯棉布料",150,"new",{"product":"棉花","required":60,"owned":1}),
    ]
    runtime = OrderRuntime(None,ocr)
    monkeypatch.setattr(runtime,"frame",lambda:image)
    # This capture covers the first two cards only. Stop before scrolling it.
    monkeypatch.setattr(runtime,"scroll",lambda mode:False)
    monkeypatch.setattr(runtime,"click",lambda *a:pytest.fail("Insufficient cotton must skip purchase"))
    procurement.run(runtime,["灯芯绒","纯棉布料"],2,0,{})
    assert len(runtime.output["skipped"]) == 2
    assert runtime.output["started"] == runtime.output["attempted"] == []


@pytest.mark.parametrize("number",[13,18])
def test_locked_weekly_skips_after_verified_overview(number,monkeypatch):
    station = recorded(number)
    assert ui.page(station) == "station" and ui.weekly_available(station) is False
    overview = recorded("03")
    assert ui.page(overview) == "overview"
    current = [overview]
    monkeypatch.setattr(clicks,"interaction_context",lambda *a:nullcontext())
    monkeypatch.setattr(actions,"resonance_pc_require_client_resolution",lambda **kw:None)
    monkeypatch.setattr(actions,"resonance_pc_open_reforming_center_room",
                        lambda *a,**kw:pytest.fail("A confirmed shortcut must not use map navigation"))
    monkeypatch.setattr(OrderRuntime,"frame",lambda self:current[0])
    monkeypatch.setattr(clicks,"wait_confirmed",lambda app,probe,**kw:probe(current[0]))
    sent = []
    def send(self,point,label):
        assert point is not None
        sent.append(label)
        current[0] = station if label == "station_shortcut" else overview
    monkeypatch.setattr(OrderRuntime,"click",send)
    monkeypatch.setattr(OrderRuntime,"wait",lambda self,probe:probe(current[0]))
    result = actions.resonance_pc_reforming_order_visit("weekly",{})
    assert result["success"] and result["status"] == "skipped"
    assert result["reason"] == "weekly_level_locked" and result["returned_to_overview"]
    assert result["page_after"] == "reforming_center_overview" and result["attempted"] == []
    assert sent == ["station_shortcut","return"]


def test_weekly_entry_needs_enabled_surface_or_positive_lock():
    path = FIXTURES.parent/"weekly_unlocked_buttons.webp"
    crop = cv2.imdecode(np.fromfile(path,np.uint8),cv2.IMREAD_COLOR)
    reconstructed = np.zeros((720,1280,3),np.uint8)
    reconstructed[281:444,725:1198] = crop
    assert ui.weekly_available(reconstructed) is True
    locked = recorded(13)
    locked[387:427,911:1123] = 0
    assert ui.weekly_available(locked) is None


@pytest.mark.parametrize(("before","mode","after"),[
    ("03","station",13),("09","station",18),("03","procurement",25),("09","procurement",25),
])
def test_overview_shortcut_requires_its_own_destination(before,mode,after,monkeypatch):
    runtime = OrderRuntime(None,None)
    overview, target = recorded(before), recorded(after)
    monkeypatch.setattr(runtime,"frame",lambda:overview)
    monkeypatch.setattr(clicks,"_sleep",lambda seconds:None)
    sent = []
    monkeypatch.setattr(runtime,"click",lambda point,label:sent.append((point,label)))
    def wait(app,probe,**options):
        assert options["consecutive"] == 2
        assert not probe(overview)
        return probe(target)
    monkeypatch.setattr(clicks,"wait_confirmed",wait)
    assert runtime.open_shortcut(mode)
    assert sent == [([165,626] if mode=="station" else [254,626],mode+"_shortcut")]


def test_unconfirmed_shortcut_cannot_fall_back_after_input(monkeypatch):
    current = recorded("03")
    monkeypatch.setattr(clicks,"interaction_context",lambda *a:nullcontext())
    monkeypatch.setattr(clicks,"_sleep",lambda sec:None)
    monkeypatch.setattr(actions,"resonance_pc_require_client_resolution",lambda **kw:None)
    monkeypatch.setattr(actions,"resonance_pc_open_reforming_center_room",
                        lambda *a,**kw:pytest.fail("Cannot navigate again after shortcut input"))
    monkeypatch.setattr(OrderRuntime,"frame",lambda self:current)
    sent = []
    monkeypatch.setattr(OrderRuntime,"click",lambda self,point,label:sent.append(label))
    monkeypatch.setattr(OrderRuntime,"stable_page",lambda self,*expected:None)
    result = actions.resonance_pc_reforming_order_visit("read",{})
    assert result["reason"] == "order_shortcut_destination_unconfirmed"
    assert result["success"] is False and sent == ["station_shortcut"]


def test_missing_shortcut_preserves_room_navigation_before_input(monkeypatch):
    overview = recorded("09")
    overview[593:659,128:204] = 0
    assert ui.page(overview) == "overview"
    runtime = OrderRuntime(None,None)
    monkeypatch.setattr(runtime,"frame",lambda:overview)
    monkeypatch.setattr(runtime,"click",lambda *a:pytest.fail("Missing control cannot receive input"))
    assert runtime.open_shortcut("station") is False


def test_entry_waits_through_transient_station_and_detail_fades(monkeypatch):
    station,normal = recorded(13),recorded(14)
    dark = np.zeros_like(station)
    frames = iter([station,dark,station,station,  # destination from overview
                   dark,station,station,          # fresh button evidence
                   normal,dark,normal,normal])    # destination from station
    monkeypatch.setattr(clicks,"read_frame",lambda app:next(frames))
    monkeypatch.setattr(clicks,"_sleep",lambda delay:None)
    runtime = OrderRuntime(None,None)
    sent = []
    monkeypatch.setattr(runtime,"click",lambda point,label:sent.append(label))
    runtime.enter("normal")
    assert sent == ["normal_entry"] and list(frames) == []
