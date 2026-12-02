"""Goods investment remains a freight option, not a separate GUI task."""

import pytest
from packages.resonance_desktop.portable_settings import PortableSettings

from packages.resonance_desktop.config_repository import ResonanceConfigRepository
from packages.resonance_desktop.logic import (
    TRADE_PROGRESS_EVENT,
    TRADE_PROGRESS_SCHEMA,
    WorkflowFreightProgressState,
    reduce_workflow_freight_progress,
    trade_goods_investment_detail,
    trade_result_summary,
)


@pytest.fixture
def repository(tmp_path):
    return ResonanceConfigRepository(PortableSettings(tmp_path / "investment.ini"))


def event(sequence, stage, state, **fields):
    return {"name": TRADE_PROGRESS_EVENT, "payload": {
        "schema": TRADE_PROGRESS_SCHEMA, "cid": "investment-run", "sequence": sequence,
        "stage": stage, "state": state, **fields,
    }}


def test_missing_level_loads_default_and_malformed_json_keeps_existing_fallback(repository):
    repository.settings.setValue("trade/two_mode_inputs_json", "{}")
    assert repository.load_trade_inputs()["trade_goods_investment_mode"] == 10
    repository.settings.setValue("trade/two_mode_inputs_json", "malformed json")
    assert repository.load_trade_inputs()["trade_goods_investment_mode"] == 10


def test_workflow_places_investment_after_arrival_not_initial_city():
    route = [{"from_city": "修格里城", "to_city": "贡露城", "buy_products": ["铁矿石"]},
             {"from_city": "贡露城", "to_city": "远星大桥", "buy_products": ["扇贝"]}]
    state = reduce_workflow_freight_progress(None, event(1, "planning", "completed", data={"route": route}),
                                            goods_investment_enabled=True, rubbish_recycling_enabled=False)
    assert "trade_goods_investment" not in [phase.key for phase in state.cities[0].phases]
    assert [phase.key for phase in state.cities[1].phases] == ["arrival", "trade_goods_investment", "sell", "buy", "travel"]
    assert [phase.key for phase in state.cities[2].phases] == ["arrival", "trade_goods_investment", "final_sale"]
    state = reduce_workflow_freight_progress(state, event(2, "trade_goods_investment", "working", city_index=1,
        data={"product_index": 2, "current_level": 0, "target_level": 10, "preview_level": 6}))
    assert state.active_city_index == 1
    assert state.active_phase == "trade_goods_investment"
    assert "等级 0/10" in state.current_label
    assert "预览 6 级" in state.current_label


def test_explicit_backend_phase_and_result_summary_preserved():
    state = reduce_workflow_freight_progress(WorkflowFreightProgressState(), event(1, "planning", "completed", data={
        "route": [{"from_city": "A", "to_city": "B"}], "city_visits": [
            {"city_index": 0, "city_name": "A", "phases": [{"key": "sell"}]},
            {"city_index": 1, "city_name": "B", "phases": [{"key": "trade_goods_investment"}, {"key": "final_sale"}]},
        ],
    }))
    state = reduce_workflow_freight_progress(state, event(2, "trade_goods_investment", "completed", city_index=1,
        data={"transaction_count": 1, "reason": "no_further_upgrade"}))
    assert state.cities[1].phases[0].state == "completed"
    assert "本次无法继续投资" in state.cities[1].phases[0].detail
    result = {"completed_count": 1}
    assert trade_result_summary({"execution": {"trade_goods_investment": result}})["trade_goods_investment"] == result
    assert "交易品投资" in trade_goods_investment_detail({}, "started")


def test_next_product_attempted_reason_is_localized():
    assert "已尝试下一项，结束本次投资" in trade_goods_investment_detail(
        {"reason": "next_product_attempted"}, "completed")
