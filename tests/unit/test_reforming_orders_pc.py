from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml
from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from plans.resonance_pc.src.actions._reforming_delivery_journal import DeliveryJournal
from types import SimpleNamespace
import json

from plans.resonance_pc.src.actions import _reforming_order_vision as ui
from plans.resonance_pc.src.actions import _reforming_procurement as procurement
from plans.resonance_pc.src.actions import reforming_order_pc_actions as actions
from plans.resonance_pc.src.actions._reforming_order_runtime import OrderRuntime, OrderError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/reforming_orders"
TASKS = ui.ROOT / "tasks"


def frame(name):
    return cv2.imdecode(np.fromfile(FIXTURES / (name+".webp"), dtype=np.uint8), cv2.IMREAD_COLOR)


@pytest.mark.parametrize("name,page,positive,negative", [("order_denim_60","normal","deliver","insufficient")])
def test_distinguish_native_layouts(name,page,positive,negative):
    sample = frame(name)
    assert ui.page(sample) == page
    assert ui.match(sample,positive)
    assert not ui.match(sample,negative)


def supplied_daily_client(filename):
    source = ui.ROOT / "development/template_sources/rewards/daily"
    x,y,x2,y2 = json.loads((source/"screenshots.json").read_text(encoding="utf8"))["client_crop_xyxy"]
    pixels = cv2.imdecode(np.fromfile(source/"screenshots"/filename,np.uint8),cv2.IMREAD_COLOR)
    return pixels[y:y2,x:x2].copy()


def test_real_reward_overlay_and_calibrated_dismissal():
    client = supplied_daily_client("04_reward_overlay.png")
    point = ui.reward_exit(client)
    assert point is not None and 520 <= point[0] <= 760 and 645 <= point[1] < 720
    assert ui.page(client) == "reward"
    assert ui.reward_exit((client*.18).astype(np.uint8)) is None
    client[645:720,520:760] = 0
    assert ui.reward_exit(client) is None


@pytest.mark.parametrize("task,mode,options", [
    ("deliver_reforming_normal_orders_pc","deliver",{"allowed_products":["牛仔布"],"reserve_quantities":{"牛仔布":1},"max_deliveries":1}),
])
def test_task_settings_match_runner(task,mode,options):
    spec = yaml.safe_load((TASKS / (task+".yaml")).read_text(encoding="utf8"))[task]
    assert spec["steps"]["visit"]["params"]["mode"] == mode
    args = {row["name"]:row for row in spec["meta"]["inputs"]}
    assert options.keys() <= args.keys()
    if "reserve_quantities" in args:
        assert args["reserve_quantities"]["additionalProperties"] is True
    assert actions._validate(mode,options)[1] == options.get("reserve_quantities",{})


def test_changed_normal_selection_never_sends(monkeypatch):
    runtime = OrderRuntime(None,None)
    monkeypatch.setattr(runtime,"frame",lambda: frame("order_denim_60"))
    monkeypatch.setattr(runtime,"enter",lambda mode: None)
    row = {"product":"牛仔布","required":60,"owned":65,"state":"deliverable"}
    monkeypatch.setattr(runtime,"choose",lambda *args: row)
    monkeypatch.setattr(ui,"normal",lambda *args: {**row,"owned":64})
    monkeypatch.setattr(ui,"sidebar",lambda *args: [{"name":"牛仔布","point":(1128,107)}])
    with pytest.raises(OrderError,match="normal_order_changed"):
        runtime.normal(["牛仔布"],{"牛仔布":5},1)
    assert runtime.output["attempted"] == []


def test_normal_reserved_goods_preserved(monkeypatch):
    runtime = OrderRuntime(None,None)
    monkeypatch.setattr(runtime,"frame",lambda: frame("order_denim_60"))
    monkeypatch.setattr(runtime,"enter",lambda mode: None)
    monkeypatch.setattr(runtime,"scroll",lambda mode: False)
    row = {"product":"牛仔布","required":60,"owned":60,"state":"deliverable"}
    monkeypatch.setattr(runtime,"choose",lambda *args: row)
    monkeypatch.setattr(ui,"normal",lambda *args: row)
    monkeypatch.setattr(ui,"sidebar",lambda *args: [{"name":"牛仔布","point":(1128,107)}])
    runtime.normal(["牛仔布"],{"牛仔布":1},1)
    assert runtime.output["delivered"] == runtime.output["attempted"] == []
    assert runtime.output["skipped"][0]["reason"] == "insufficient_or_reserved"


def test_normal_single_submission_requires_a_receipt_or_changed_stock(monkeypatch, tmp_path):
    acknowledged = True
    sample = frame("order_denim_60")
    row = {"product":"牛仔布","required":60,"owned":60,"state":"deliverable","rewards":{"铁盟币":1234}}
    ledger = DeliveryJournal(PersistentDataService(tmp_path))
    runtime = OrderRuntime(None,None,ledger)
    clicks = []
    monkeypatch.setattr(runtime,"frame",lambda: sample)
    monkeypatch.setattr(runtime,"enter",lambda mode: None)
    monkeypatch.setattr(runtime,"choose",lambda *args: row)
    monkeypatch.setattr(runtime,"scroll",lambda mode: False)
    monkeypatch.setattr(ui,"normal",lambda *args: row)
    monkeypatch.setattr(ui,"order_wallet",lambda *args:12345)
    monkeypatch.setattr(ui,"sidebar",lambda *args: [{"name":"牛仔布","point":(1128,107)}])
    monkeypatch.setattr(runtime,"click",lambda point,label: clicks.append(label))
    def receipt(mode, predicate):
        if acknowledged:
            return "inventory_changed"
        assert not predicate(sample)
        raise OrderError("unconfirmed_submit")
    monkeypatch.setattr(runtime,"after_submission",receipt)
    with ledger.locked():
        if acknowledged:
            runtime.normal(["牛仔布"],{},5)
            assert runtime.output["delivered"] == [{**row,"evidence":"inventory_changed"}]
        else:
            with pytest.raises(OrderError,match="unconfirmed_submit"):
                runtime.normal(["牛仔布"],{},5)
            assert runtime.output["delivered"] == []
    assert clicks == ["deliver_normal"]


def test_reward_dismissal_requires_new_order_or_inventory(monkeypatch):
    inventory_changed = False
    runtime = OrderRuntime(None,None)
    frames = iter(["reward","normal"])
    monkeypatch.setattr(ui,"page",lambda frame: frame)
    monkeypatch.setattr(ui,"reward_exit",lambda frame: (640,675))
    monkeypatch.setattr(runtime,"frame",lambda: "reward")
    sent = []
    monkeypatch.setattr(runtime,"click",lambda point,label: sent.append(label))
    def wait(probe):
        value = probe(next(frames))
        if not value:
            raise OrderError("confirmation_timeout")
        return value
    monkeypatch.setattr(runtime,"wait",wait)
    def verify(frame):
        return "inventory_changed" if inventory_changed and frame == "normal" else None
    if inventory_changed:
        assert runtime.after_submission("normal",verify) == "inventory_changed"
    else:
        with pytest.raises(OrderError,match="confirmation_timeout"):
            runtime.after_submission("normal",verify)
    assert sent == ["reward_exit"]


@pytest.mark.parametrize("response", [{"success":False}])
def test_explicit_scroll_rejection_is_never_list_end(monkeypatch,response):
    runtime = OrderRuntime(SimpleNamespace(drag=lambda **kw:response),None)
    sample = frame("order_denim_60")
    monkeypatch.setattr(runtime,"frame",lambda:sample)
    monkeypatch.setattr(runtime,"list_end",lambda *args:pytest.fail("Rejected inputs cannot establish a list end"))
    with pytest.raises(OrderError,match="order_list_scroll_input_failed"):
        runtime.scroll("normal")


def test_procurement_requires_whole_claim_to_fit(monkeypatch):
    runtime = OrderRuntime(None,None)
    monkeypatch.setattr(runtime,"frame",lambda: frame("procure_sample"))
    monkeypatch.setattr(runtime,"scroll",lambda mode: False)
    monkeypatch.setattr(procurement,"cards",lambda *args:[
        {"product":"纯棉布料","quantity":100,"state":"ready","cost":None,"center_x":757}])
    monkeypatch.setattr(procurement,"capacity",lambda *args: (950,1000))
    procurement.run(runtime,["纯棉布料"],0,1,{})
    assert runtime.output["claimed"] == runtime.output["attempted"] == []
    assert runtime.output["skipped"][0]["reason"] == "warehouse_capacity_insufficient"
