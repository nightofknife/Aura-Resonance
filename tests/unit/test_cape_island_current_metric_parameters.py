"""Current sampling limits reach the metric reader without the retired alias."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from itertools import combinations

import pytest

from plans.resonance_pc.src.actions import cape_island_investment_pc_actions as island


@pytest.mark.parametrize("actions", [list(combo) for n in range(4)
                                     for combo in combinations(("invest", "collect_income", "collect_garbage"), n)])
def test_each_choice_and_combination_uses_one_visit_and_at_most_one_overview(monkeypatch, actions):
    events = []
    def step(name, result):
        async def run(*args, **kwargs):
            events.append(name)
            return result
        return run
    monkeypatch.setattr(island, "_enter_island", step("enter", {}))
    monkeypatch.setattr(island, "collect_island_garbage", step("garbage", {"status": "collected", "collected_count": 9}))
    monkeypatch.setattr(island, "_open_revenue_overview", step("overview", {}))
    monkeypatch.setattr(island, "collect_island_income", step("income", {"status": "skipped", "reason": "no_income"}))
    monkeypatch.setattr(island, "_invest_from_overview", step("invest", {"status": "invested", "reason": None}))
    result = asyncio.run(island.resonance_pc_execute_cape_island_investment_from_city_panel(
        app=object(), ocr=object(), vision=object(), resonance_pc_city_shop_data=object(), engine=object(),
        cape_island_actions=actions,
    ))
    expected = ["enter"] if actions else []
    if "collect_garbage" in actions:
        expected.append("garbage")
    if "invest" in actions or "collect_income" in actions:
        expected.append("overview")
    if "collect_income" in actions:
        expected.append("income")
    if "invest" in actions:
        expected.append("invest")
    assert events == expected
    assert result["success"]
    if not actions:
        assert result["status"] == "skipped"


def test_confirmed_garbage_is_preserved_if_income_page_fails(monkeypatch):
    monkeypatch.setattr(island, "_enter_island", AsyncMock(return_value={}))
    receipt = {"status": "collected", "collected_count": 1120}
    monkeypatch.setattr(island, "collect_island_garbage", AsyncMock(return_value=receipt))
    error = island.CapeIslandInvestmentError("revenue_overview_timeout", "timeout")
    monkeypatch.setattr(island, "_open_revenue_overview", AsyncMock(side_effect=error))
    with pytest.raises(island.CapeIslandInvestmentError) as raised:
        asyncio.run(island.resonance_pc_execute_cape_island_investment_from_city_panel(
            app=object(), ocr=object(), vision=object(), resonance_pc_city_shop_data=object(), engine=object(),
            cape_island_actions=["collect_income", "collect_garbage"],
        ))
    assert raised.value.detail["cape_island_visit"]["garbage"] == receipt


def test_income_choice_returns_before_any_investment_click(monkeypatch):
    monkeypatch.setattr(island, "_enter_island", AsyncMock(return_value={}))
    monkeypatch.setattr(island, "_open_revenue_overview", AsyncMock(return_value={}))
    invest = AsyncMock(side_effect=AssertionError("income collection opened investment"))
    monkeypatch.setattr(island, "_click_template_required", invest)
    receipt = {"status": "collected", "reason": None, "collected_amount": 2817976}
    collect = AsyncMock(return_value=receipt)
    monkeypatch.setattr(island, "collect_island_income", collect)
    result = asyncio.run(island.resonance_pc_execute_cape_island_investment_from_city_panel(
        app=object(), ocr=object(), vision=object(), resonance_pc_city_shop_data=object(), engine=object(),
        cape_island_action="collect_income",
    ))
    collect.assert_awaited_once()
    invest.assert_not_awaited()
    assert result["income"] == receipt and result["status"] == "collected"


def test_retired_metric_timeout_parameter_is_rejected():
    with pytest.raises(TypeError, match="metric_timeout_sec"):
        island.resonance_pc_execute_cape_island_investment_from_city_panel(metric_timeout_sec=1)


def test_current_metric_limits_are_forwarded_without_live_input(monkeypatch):
    async def transition(*args, **kwargs):
        return {}
    async def match(**kwargs):
        return SimpleNamespace(found=True)
    calls = []
    def metrics(*args, **kwargs):
        calls.append(kwargs)
        return {"values": {}, "ocr_history": [], "completed_rounds": 2, "elapsed_sec": .3,
                "sample_timeout_sec": kwargs["sample_timeout_sec"], "max_rounds": kwargs["max_rounds"],
                "total_timeout_sec": kwargs["total_timeout_sec"]}
    for name in ("_enter_island", "_open_revenue_overview", "_click_template_required"):
        monkeypatch.setattr(island, name, transition)
    monkeypatch.setattr(island, "wait_for_image", match)
    monkeypatch.setattr(island, "_match_payload", lambda *a, **k: {})
    monkeypatch.setattr(island, "_read_investment_metrics", metrics)
    monkeypatch.setattr(island, "_metric_caps", lambda values: {"investment": True})
    result = asyncio.run(island.resonance_pc_execute_cape_island_investment_from_city_panel(
        app=object(), ocr=object(), vision=object(), resonance_pc_city_shop_data=object(), engine=object(),
        metric_sample_timeout_sec=1.25, metric_max_rounds=5, metric_total_timeout_sec=17, interval_sec=.2,
    ))
    assert calls == [{"sample_timeout_sec": 1.25, "max_rounds": 5, "total_timeout_sec": 17, "interval_sec": .2}]
    assert result["status"] == "skipped" and result["reason"] == "all_metrics_capped"
    assert result["metric_read"]["sample_timeout_sec"] == 1.25
