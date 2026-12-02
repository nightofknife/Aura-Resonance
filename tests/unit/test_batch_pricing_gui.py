"""Actual city tax overrides and settlement presentation, without game input."""
import json


import pytest
from packages.resonance_desktop.portable_settings import PortableSettings

from packages.resonance_desktop.config_repository import (
    ResonanceConfigRepository, TRADE_INPUTS_KEY, TRADE_PREVIEW_INPUT_KEYS, TRADE_PREVIEW_INPUTS_KEY,
)
from packages.resonance_desktop.logic import normalize_trade_task_inputs, freight_settlement_lines


@pytest.fixture
def repository(tmp_path):
    return ResonanceConfigRepository(PortableSettings(str(tmp_path / "tax.ini")))


def test_default_tax_map_is_empty_and_preview_can_use_overrides(repository):
    assert repository.load_trade_inputs()["city_tax_rates_bps"] == {}
    assert repository.load_trade_preview_inputs()["city_tax_rates_bps"] == {}
    assert "city_tax_rates_bps" in TRADE_PREVIEW_INPUT_KEYS


@pytest.mark.parametrize("rates", [None, [], "7.5", {14: 750}, {"": 750}, {" ": 750},
    {"14": True}, {"14": False}, {"14": 750.0}, {"14": "750"}, {"14": -1},
    {"14": 10001}, {"14": None}, {"14": []}])
def test_invalid_rates_rejected_without_overwriting_config(repository, rates):
    repository.save_trade_inputs({"city_tax_rates_bps": {"14": 750}})
    before = repository.settings.value(TRADE_INPUTS_KEY)
    with pytest.raises(ValueError, match="实际税率"):
        repository.save_trade_inputs({"city_tax_rates_bps": rates})
    assert repository.settings.value(TRADE_INPUTS_KEY) == before
    with pytest.raises(ValueError, match="实际税率"):
        normalize_trade_task_inputs({"city_tax_rates_bps": rates})


@pytest.mark.parametrize("preview", [False, True])
def test_invalid_saved_tax_is_reported_not_silently_reset(repository, preview):
    key = TRADE_PREVIEW_INPUTS_KEY if preview else TRADE_INPUTS_KEY
    raw = json.dumps({"cargo_capacity": 747, "city_tax_rates_bps": {"14": "750"}})
    repository.settings.setValue(key, raw)
    with pytest.raises(ValueError, match="实际税率"):
        (repository.load_trade_preview_inputs if preview else repository.load_trade_inputs)()
    assert repository.settings.value(key) == raw


@pytest.mark.parametrize("preview", [False, True])
def test_persistence_failure_rolls_back_tax_and_other_fields(repository, monkeypatch, preview):
    save = repository.save_trade_preview_inputs if preview else repository.save_trade_inputs
    load = repository.load_trade_preview_inputs if preview else repository.load_trade_inputs
    save({"city_tax_rates_bps": {"14": 750}, "cargo_capacity": 747})
    def fail_sync():
        raise OSError("access denied")
    monkeypatch.setattr(repository, "sync_checked", fail_sync)
    with pytest.raises(OSError, match="access denied"):
        save({"city_tax_rates_bps": {"14": 700}, "cargo_capacity": 555})
    assert load()["city_tax_rates_bps"] == {"14": 750}
    assert load()["cargo_capacity"] == 747


@pytest.mark.parametrize("values", [
    {"trade_mode": "free", "start_city_id": "21"},
    {"trade_mode": "fixed", "start_city_id": "21"},
    {"trade_mode": "free", "required_end_city_ids": ["21"]},
    {"trade_mode": "free", "available_city_ids": ["1", "21"]},
    {"trade_mode": "fixed", "fixed_route_city_ids": ["1", "21"]},
])
def test_unsupported_city_normalization_contract(values):
    with pytest.raises(ValueError, match="武林源"):
        normalize_trade_task_inputs(values)


SAMPLE_LEG = {
    "from_city": "贡露城", "to_city": "远星大桥", "from_city_id": "19", "to_city_id": "14",
    "expected_profit": 96, "expected_fatigue_cost": 3,
    "settlement": {"buy_goods_amount": 1376, "buy_tax": 96, "buy_total": 1472,
                   "sell_goods_amount": 1584, "taxable_profit": 208, "sell_tax": 16,
                   "sell_total": 1568, "net_profit": 96},
}


@pytest.mark.parametrize("settlement", [None, {}, "invalid", []])
def test_missing_settlement_is_not_fabricated(settlement):
    assert freight_settlement_lines({"settlement": settlement}) == []


def test_partial_settlement_shows_unknown_without_computing_net():
    details = "\n".join(freight_settlement_lines({"settlement": {"buy_total": 1472, "sell_total": 1568}}))
    assert "预计净收益 未提供" in details
    assert "买入税 未提供" in details
    assert "利润税 未提供" in details
