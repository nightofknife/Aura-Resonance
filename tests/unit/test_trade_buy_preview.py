"""Only a live preview with its own button can authorize the second buy input."""
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

from plans.resonance_pc.src.actions import city_trade_flow_pc_actions as trade


BUY = (855, 596)
CONFIRM = (905, 626)
DISMISS = trade._SETTLEMENT_EXIT_POINT


def purchase(monkeypatch, *scenes, unsent=False, after_dismiss="shop"):
    scene_iter = iter(scenes)
    rig = NS(now=0., clicks=[], captures=[], scene="buy", cancelled=False, unsent=unsent)

    def capture(*, rect):
        if rig.clicks:
            rig.scene = after_dismiss if rig.clicks[-1][0] == DISMISS else next(scene_iter, rig.scene)
        rig.captures.append((rect, []))
        return NS(success=rig.scene != "unknown", image=np.zeros((rect[3], rect[2], 3), np.uint8))

    def match(*, template_image, source_image, **kwargs):
        name = Path(template_image).stem
        rig.captures[-1][1].append((name, source_image.shape[:2]))
        # The same button can be visible with no preview title at all.
        found = rig.scene in {
            "buy_page_ready": {"buy", "preview", "bad_center", "slow", "cancel"},
            "buy_scale_badge": {"settlement", "conflict"},
            "preview_title": {"preview", "conflict", "bad_center", "slow", "cancel", "preview_shop"},
            "menu_ready": {"shop", "preview_shop"},
        }[name]
        if name == "buy_page_ready":
            if rig.scene == "slow":
                rig.now += 2.1
            if rig.scene == "cancel":
                rig.cancelled = True
        center = (999, 999) if rig.scene == "bad_center" else (5, 6)
        return NS(found=found, confidence=.99 if found else .01, center_point=center)

    def click(*, x, y):
        if rig.unsent and (x, y) == CONFIRM:
            rig.unsent = False
            raise trade.InputNotSent("paused before confirmation")
        rig.clicks.append(((x, y), rig.now))

    monkeypatch.setattr(trade, "time", NS(monotonic=lambda: rig.now,
                                          sleep=lambda seconds: setattr(rig, "now", rig.now + seconds)))
    monkeypatch.setattr(trade, "is_current_task_cancel_requested", lambda: rig.cancelled)
    monkeypatch.setattr(trade, "load_product_templates", object)
    monkeypatch.setattr(trade, "select_buy_products", lambda **_: {
        "selected_products": ["A"], "selected_product_ids": ["1"], "missing_products": [],
        "warnings": [], "scan_trace": [], "stop_reason": "all_products_processed",
    })
    rig.run = lambda: trade.resonance_pc_buy_goods_on_buy_page(
        product_list=["A"], app=NS(capture=capture, click=click), vision=NS(find_template=match),
    )
    return rig


def test_preview_exits_settlement_wait_on_first_frame_and_rechecks_title_before_click(monkeypatch):
    rig = purchase(monkeypatch, "preview", "preview", "settlement")
    result = rig.run()
    assert result["bought_confirmed"] and result["confirm_click"]["clicked"]
    assert [point for point, _ in rig.clicks] == [BUY, CONFIRM, DISMISS]
    assert rig.clicks[1][1] - rig.clicks[0][1] < 1.
    assert rig.captures[1][1] == [("buy_scale_badge", (320, 320)), ("preview_title", (60, 180))]
    assert rig.captures[2][1] == rig.captures[1][1] + [("buy_page_ready", (70, 330))]


@pytest.mark.parametrize("scenes", [
    ("settlement",), ("preview", "settlement"), ("preview", "buy", "settlement"),
    ("buy",) * 13 + ("settlement",),
])
def test_direct_or_late_settlement_never_replays_a_purchase(monkeypatch, scenes):
    rig = purchase(monkeypatch, *scenes)
    assert rig.run()["bought_confirmed"]
    assert [point for point, _ in rig.clicks] == [BUY, DISMISS]


def test_delayed_preview_remains_eligible_during_the_response_grace_period(monkeypatch):
    rig = purchase(monkeypatch, *(("buy",) * 13), "preview", "preview", "settlement")
    assert rig.run()["bought_confirmed"]
    assert [point for point, _ in rig.clicks] == [BUY, CONFIRM, DISMISS]
    assert rig.clicks[1][1] > 3.5


@pytest.mark.parametrize("scenes", [
    ("unknown",), ("conflict",), ("preview", "unknown"), ("preview", "conflict"), ("preview", "bad_center"),
    ("preview", "buy"), ("preview", "slow"), ("preview", "cancel"),
])
def test_uncertain_or_stale_evidence_cannot_submit_or_dismiss(monkeypatch, scenes):
    rig = purchase(monkeypatch, *scenes)
    with pytest.raises(trade.CityTradeFlowError) as caught:
        rig.run()
    if scenes[-1] == "cancel":
        assert caught.value.code == "trade_cancelled"
    assert [point for point, _ in rig.clicks] == [BUY]


def test_unsent_confirmation_rechecks_whole_preview_before_retry(monkeypatch):
    rig = purchase(monkeypatch, "preview", "preview", "buy", "settlement", unsent=True)
    assert rig.run()["bought_confirmed"]
    assert not rig.unsent
    assert [point for point, _ in rig.clicks] == [BUY, DISMISS]


def test_after_confirmation_a_lingering_preview_may_clear_but_never_resubmits(monkeypatch):
    rig = purchase(monkeypatch, "preview", "preview", "preview", "settlement")
    assert rig.run()["bought_confirmed"]
    assert [point for point, _ in rig.clicks] == [BUY, CONFIRM, DISMISS]


@pytest.mark.parametrize("outcome", ["conflict", "preview", "unknown"])
def test_after_confirmation_only_an_unambiguous_report_can_be_dismissed(monkeypatch, outcome):
    rig = purchase(monkeypatch, "preview", "preview", outcome)
    with pytest.raises(trade.CityTradeFlowError) as caught:
        rig.run()
    assert caught.value.code == "buy_transaction_not_confirmed"
    assert [point for point, _ in rig.clicks] == [BUY, CONFIRM]


@pytest.mark.parametrize("scene", ["conflict", "preview_shop"])
def test_preview_during_exit_neither_authorizes_a_retry_nor_confirms_the_shop(monkeypatch, scene):
    rig = purchase(monkeypatch, "settlement", after_dismiss=scene)
    with pytest.raises(trade.CityTradeFlowError) as caught:
        rig.run()
    assert caught.value.code == "buy_settlement_close_unconfirmed"
    assert caught.value.detail["bought_confirmed"] is True
    assert [point for point, _ in rig.clicks] == [BUY, DISMISS]
