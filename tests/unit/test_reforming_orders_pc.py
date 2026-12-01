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
from plans.resonance_pc.src.actions import _reforming_weekly_orders as weekly
from plans.resonance_pc.src.actions import _reforming_procurement as procurement
from plans.resonance_pc.src.actions import reforming_order_pc_actions as actions
from plans.resonance_pc.src.actions._reforming_order_runtime import OrderRuntime, OrderError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/reforming_orders"
TASKS = ui.ROOT / "tasks"


def frame(name):
    return cv2.imdecode(np.fromfile(FIXTURES / (name+".webp"), dtype=np.uint8), cv2.IMREAD_COLOR)


@pytest.mark.parametrize("name,page,positive,negative", [
    ("order_denim_60","normal","deliver","insufficient"),
    ("order_denim_59","normal","insufficient","deliver"),
    ("weekly_sample","weekly","weekly_reward","accept"),
    ("weekly_quantity_sample","weekly_quantity","popup_min","normal_need"),
    ("procure_sample","procurement","procure_ready","procure_new"),
])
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


@pytest.mark.parametrize("filename",[
    "01_city_main.png","02_daily_claimable.png","03_activity_claimable.png","06_city_main_no_red.png"
])
def test_other_supplied_pages_never_dismissed_as_reward(filename):
    assert ui.reward_exit(supplied_daily_client(filename)) is None


@pytest.mark.parametrize("task,mode,options", [
    ("read_reforming_normal_orders_pc","read",{}),
    ("deliver_reforming_normal_orders_pc","deliver",{"allowed_products":["牛仔布"],"reserve_quantities":{"牛仔布":1},"max_deliveries":1}),
    ("maintain_reforming_weekly_orders_pc","weekly",{"target_products":["冲锋衣"],"accept_orders":True,"deliver_batches":2,"claim_rewards":False}),
    ("maintain_reforming_procurement_pc","procurement",{"target_products":["纯棉布料"],"reserve_quantities":{"棉花":12},"max_claims":1,"max_starts":0}),
])
def test_task_settings_match_runner(task,mode,options):
    spec = yaml.safe_load((TASKS / (task+".yaml")).read_text(encoding="utf8"))[task]
    assert spec["steps"]["visit"]["params"]["mode"] == mode
    args = {row["name"]:row for row in spec["meta"]["inputs"]}
    assert options.keys() <= args.keys()
    if "reserve_quantities" in args:
        assert args["reserve_quantities"]["additionalProperties"] is True
    assert actions._validate(mode,options)[1] == options.get("reserve_quantities",{})


@pytest.mark.parametrize("options", [
    {"max_deliveries":True},{"max_deliveries":1.5},{"allowed_products":["不是商品"]},
    {"reserve_quantities":{"牛仔布":-4}},{"reserve_quantities":{"牛仔布":True}},
])
def test_invalid_spending_policy_rejected(options):
    with pytest.raises(ValueError):
        actions._validate("deliver",options)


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


@pytest.mark.parametrize("acknowledged", [True, False])
def test_normal_single_submission_requires_a_receipt_or_changed_stock(monkeypatch, acknowledged,tmp_path):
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


@pytest.mark.parametrize("inventory_changed", [False, True])
def test_reward_dismissal_requires_new_order_or_inventory(monkeypatch,inventory_changed):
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


@pytest.mark.parametrize("response", [False,{"success":False}])
def test_explicit_scroll_rejection_is_never_list_end(monkeypatch,response):
    runtime = OrderRuntime(SimpleNamespace(drag=lambda **kw:response),None)
    sample = frame("order_denim_60")
    monkeypatch.setattr(runtime,"frame",lambda:sample)
    monkeypatch.setattr(runtime,"list_end",lambda *args:pytest.fail("Rejected inputs cannot establish a list end"))
    with pytest.raises(OrderError,match="order_list_scroll_input_failed"):
        runtime.scroll("normal")


def test_unchanged_list_without_end_marker_is_uncertain(monkeypatch):
    runtime = OrderRuntime(SimpleNamespace(drag=lambda **kw:None),None)
    sample = frame("order_denim_60")
    monkeypatch.setattr(runtime,"frame",lambda:sample)
    monkeypatch.setattr(runtime,"list_end",lambda *args:False)
    from plans.resonance_pc.src.actions import _reforming_center_clicks as inputs
    monkeypatch.setattr(inputs,"_sleep",lambda seconds:None)
    with pytest.raises(OrderError,match="order_list_scroll_end_unconfirmed"):
        runtime.scroll("normal")


def test_weekly_ambiguous_list_cannot_accept(monkeypatch):
    runtime = OrderRuntime(None,None)
    monkeypatch.setattr(runtime,"enter",lambda mode: None)
    monkeypatch.setattr(runtime,"frame",lambda: frame("weekly_sample"))
    monkeypatch.setattr(ui,"sidebar",lambda *args: [{"name":"冲锋衣"}]*5)
    with pytest.raises(OrderError,match="weekly_five_order_list_unconfirmed"):
        weekly.run(runtime,["冲锋衣"],True,1,True,{})
    assert runtime.output["attempted"] == []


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
