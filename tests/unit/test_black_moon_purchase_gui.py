"""Offline GUI/configuration contracts; no game actions or input injection."""

import json


import pytest
from packages.resonance_desktop.portable_settings import PortableSettings

from packages.resonance_desktop.black_moon_catalog import (
    BlackMoonCatalogError, CATEGORY_NAMES, EXECUTION_KEYS, load_black_moon_catalog,
    normalize_black_moon_settings, normalize_purchase_table,
)
from packages.resonance_desktop.config_repository import ResonanceConfigRepository, TRADE_PREVIEW_INPUT_KEYS
from packages.resonance_desktop.logic import normalize_trade_task_inputs


@pytest.fixture
def catalog():
    return load_black_moon_catalog()


@pytest.fixture
def repository(tmp_path, ):
    return ResonanceConfigRepository(PortableSettings(str(tmp_path / "gui.ini")))


def test_canonical_catalog_complete_and_defaults(catalog, repository):
    assert len(catalog.item_ids) == len(set(catalog.item_ids)) == 140
    assert {key: sum(p.category == key for p in catalog.products) for key in CATEGORY_NAMES} == {
        "equipment": 100, "equipment_box": 15, "item": 11, "material": 14,
    }
    values = repository.load_trade_inputs()
    assert values["auto_black_moon_local_purchase"] is False
    assert values["black_moon_purchase_record_scope"] == "default"
    assert set(values["black_moon_purchase_table"]) == set(catalog.item_ids)
    assert not any(values["black_moon_purchase_table"].values())
    assert not set(EXECUTION_KEYS) & set(TRADE_PREVIEW_INPUT_KEYS)


@pytest.mark.parametrize("table", [None, [], ["blackstone_armor"], {"bad_id": True}, {"blackstone_armor": 1},
                                  {"blackstone_armor": "false"}, {1: True}])
def test_invalid_map_rejected_without_overwriting(table, catalog, repository):
    repository.save_trade_inputs({"cargo_capacity": 837})
    before = repository.settings.value("trade/two_mode_inputs_json")
    with pytest.raises(ValueError):
        normalize_purchase_table(table, catalog)
    with pytest.raises(ValueError):
        repository.save_trade_inputs({"black_moon_purchase_table": table})
    assert repository.settings.value("trade/two_mode_inputs_json") == before


def test_invalid_stored_table_does_not_reset_other_settings(repository):
    raw = json.dumps({"cargo_capacity": 837, "black_moon_purchase_table": {"unknown": True}})
    repository.settings.setValue("trade/two_mode_inputs_json", raw)
    with pytest.raises(ValueError, match="未知商品"):
        repository.load_trade_inputs()
    assert repository.settings.value("trade/two_mode_inputs_json") == raw


@pytest.mark.parametrize("scope", [None, 0, True, "", " ", " default", "default ", "\tdefault", "default\n", "x" * 129])
def test_invalid_record_scope_rejected_without_trimming_or_overwriting(repository, scope):
    repository.save_trade_inputs({"cargo_capacity": 837})
    before = repository.settings.value("trade/two_mode_inputs_json")
    inputs = {"black_moon_purchase_record_scope": scope}
    for validator in (normalize_black_moon_settings, normalize_trade_task_inputs,
                      repository.save_trade_inputs, repository.save_black_moon_settings):
        with pytest.raises(ValueError, match="记录范围"):
            validator(inputs)
    assert repository.settings.value("trade/two_mode_inputs_json") == before
    raw = json.dumps({"cargo_capacity": 837, **inputs})
    repository.settings.setValue("trade/two_mode_inputs_json", raw)
    with pytest.raises(ValueError, match="记录范围"):
        repository.load_trade_inputs()
    assert repository.settings.value("trade/two_mode_inputs_json") == raw


@pytest.mark.parametrize("scope", ["default", "a", "scope name", "x" * 128, "汉" * 128])
def test_record_scope_boundary_and_round_trip_preserve_exact_string(repository, scope):
    inputs = {"black_moon_purchase_record_scope": scope}
    assert normalize_black_moon_settings(inputs)["black_moon_purchase_record_scope"] == scope
    assert normalize_trade_task_inputs(inputs)["black_moon_purchase_record_scope"] == scope
    repository.save_black_moon_settings(inputs)
    assert repository.load_trade_inputs()["black_moon_purchase_record_scope"] == scope


def test_legacy_list_never_selects_products(repository, catalog):
    values = normalize_trade_task_inputs({"black_moon_local_purchase_items": list(catalog.item_ids)})
    assert "black_moon_local_purchase_items" not in values
    repository.save_trade_inputs({"black_moon_local_purchase_items": list(catalog.item_ids)})
    assert not any(repository.load_trade_inputs()["black_moon_purchase_table"].values())


def test_missing_icons_dont_drop_products(tmp_path, catalog):
    path = tmp_path / "plans/resonance_pc/data/meta/black_moon_local_shop_catalog.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"products": [dict(item_id=p.item_id, name=p.name, category=p.category, quality=p.quality)
                                              for p in catalog.products]}, ensure_ascii=False), encoding="utf-8")
    loaded = load_black_moon_catalog(tmp_path)
    assert loaded.item_ids == catalog.item_ids
    assert all(product.icon_path is None for product in loaded.products)


@pytest.mark.parametrize("products", [[], "invalid", [{"item_id": "x"}], [
    dict(item_id="x", name="商品", category="equipment", quality="Blue"),
    dict(item_id="x", name="重复商品", category="equipment", quality="Blue"),
]])
def test_malformed_catalog_is_explicitly_unavailable(tmp_path, products):
    path = tmp_path / "plans/resonance_pc/data/meta/black_moon_local_shop_catalog.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"products": products}, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(BlackMoonCatalogError):
        load_black_moon_catalog(tmp_path)
