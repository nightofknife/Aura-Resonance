"""Depot fast path, selection, and cache compatibility for player refresh."""
from __future__ import annotations

from copy import deepcopy
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from packages.aura_core.utils.exceptions import StopTaskException
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.resonance_pc.src.actions import _warehouse_inventory as warehouse
from plans.resonance_pc.src.actions import player_data_pc_actions as player
from plans.resonance_pc.src.actions.team_recommendation_pc_actions import _character_inventory, _equipment_inventory
from plans.resonance_pc.src.bridge.request_log import _outcome, _read_only


def snapshot():
    return {
        "schema": "resonance_pc.warehouse_inventory.v1", "status": "ready",
        "items": {"size": 3, "stacks": 5, "rows": [
            {"id": 11400001, "count": 5, "stacks": 1, "name": "铁盟币"},
            {"id": 11400139, "count": 6, "stacks": 1, "name": "骰子"},
            {"id": 11400066, "count": 4, "stacks": 3, "name": "提神棒棒糖"},
        ]},
        "materials": {"size": 2, "rows": [{"id": 11700207, "count": 3}, {"id": 11700215, "count": 7}]},
        "equipment": {"size": 1, "instances": 9, "rows": [{"id": 11800001, "count": 9}]},
    }


def roster():
    return {"schema": "resonance_pc.player_characters.v1", "status": "ready", "size": 2,
            "rows": [{"id": 10001593, "name": "梅贝尔", "stars": 0},
                     {"id": 10000145, "name": "丽桑德拉", "stars": 5}]}


@pytest.fixture
def refresh(tmp_path, monkeypatch):
    store = PersistentDataService(tmp_path)
    calls = []
    bridge = NS(enabled=True, config={"resonance_pc.input.stop_inertia": False},
                read_player_characters=Mock(return_value=roster()),
                read_warehouse_inventory=Mock(return_value=snapshot()))
    app = NS(controller=NS(bridge=bridge), click=lambda **kw: calls.append("back"))
    for name in ("_wait_for_any_marker", "_open_profile_panel", "_enter_warehouse_page",
                 "_wait_for_profile_panel", "_close_profile_panel_to_main"):
        monkeypatch.setattr(player, name, lambda *a, key=name, **kw: calls.append(key))
    monkeypatch.setattr(player.time, "sleep", lambda *_: None)
    monkeypatch.setattr(player, "_grid_visible", lambda *a: True)
    monkeypatch.setattr(player, "prepare_inventory_catalog", lambda c, v: calls.append(("load", c)) or c)
    monkeypatch.setattr(player, "_select_inventory_category", lambda a, c: calls.append(("select", c)))

    def scan(*args, category, catalog):
        assert category == catalog
        calls.append(("scan", category))
        return {"scan_complete": True, category: [{"item_id": "iron_alliance_coin", "count": 5}]}

    monkeypatch.setattr(player, "_scan_inventory_stage", scan)

    def run(*categories, stages=None):
        return player.resonance_pc_player_data_refresh(
            stages=stages or ["inventory"], inventory_categories=list(categories) or None, app=app,
            ocr=object(), vision=object(), persistent_data=store, interaction=object(),
        )
    return run, bridge, store, calls


def test_one_snapshot_after_entry_and_no_templates_or_tabs(refresh):
    run, bridge, store, calls = refresh

    def read(**flags):
        assert calls[-1] == "_enter_warehouse_page"
        return snapshot()

    bridge.read_warehouse_inventory.side_effect = read
    result = run("equipment", "materials")
    bridge.read_warehouse_inventory.assert_called_once_with(items=False, materials=True, equipment=True)
    assert calls == ["_wait_for_any_marker", "_open_profile_panel", "_enter_warehouse_page",
                     "back", "_wait_for_profile_panel", "_close_profile_panel_to_main"]
    stored = store.read(player.USER_INFO_FILE)
    assert stored["inventory"] == result["inventory"]
    assert stored["metadata"]["source"] == result["metadata"]["source"] == "bridge"
    mats, gear = (stored["inventory"]["categories"][k] for k in ("materials", "equipment"))
    assert mats["matched_stack_count"] == 2 and len(mats["materials"]) == 1
    assert mats["materials"][0]["material_id"] == "neutrino_or_negative_scale_wing"
    assert mats["materials"][0]["count"] == 10
    assert gear["equipment_instance_count"] == 9 and gear["matched_equipment_count"] == 1
    assert gear["equipment"] == [{"equipment_id": "equipment_11800001", "name": "逻各斯之眼",
                                  "owned": True, "count": 9}]
    assert _equipment_inventory(gear) == {"逻各斯之眼": 1}
    for section in (mats, gear):
        assert section["scan_complete"] and section["pages_scanned"] == 0
        assert section["source"] == "warehouse_bridge"


@pytest.mark.parametrize("enabled,selected,visual", [
    (False, ["items", "materials", "equipment"], ["items", "materials", "equipment"]),
    (True, ["items"], []),
    (True, ["materials"], []),
    (True, ["equipment"], []),
    (True, ["items", "materials", "equipment"], []),
])
def test_only_selected_bridge_categories_skip_the_visual_path(refresh, enabled, selected, visual):
    run, bridge, store, calls = refresh
    bridge.enabled = enabled
    result = run(*selected)
    direct = set(selected) - set(visual)
    if direct:
        bridge.read_warehouse_inventory.assert_called_once_with(
            items="items" in direct, materials="materials" in direct, equipment="equipment" in direct)
    else:
        bridge.read_warehouse_inventory.assert_not_called()
    for step in ("load", "select", "scan"):
        assert [c[1] for c in calls if c[0] == step] == visual
    assert set(result["inventory"]["categories"]) == set(selected)
    assert result["metadata"]["source"] == ("bridge" if direct else "ocr")
    if "items" in selected:
        balances = {"iron_coins": 5, "birch_stone": 0} if direct else {"iron_coins": 5}
        assert store.read(player.USER_INFO_FILE)["currencies"] == balances


def test_items_use_true_ids_and_new_names_without_combining_lookalikes(refresh):
    run, bridge, store, calls = refresh
    raw = bridge.read_warehouse_inventory.return_value["items"]
    raw.update(size=4, stacks=6)
    raw["rows"].append({"id": 11409999, "count": 7, "name": "新道具", "stacks": 1})
    result = run("items")
    items = result["inventory"]["categories"]["items"]
    assert items["matched_item_count"] == 4 and items["matched_stack_count"] == 6
    assert {r["item_id"]: r["count"] for r in items["items"]} == {
        "iron_alliance_coin": 5, "item_11400139": 6, "stamina_lollipop": 4, "item_11409999": 7,
    }
    assert store.read(player.USER_INFO_FILE)["currencies"] == {"iron_coins": 5, "birch_stone": 0}
    assert not any(isinstance(c, tuple) for c in calls)


def test_restored_tab_binds_only_the_item_list(refresh):
    run, bridge, _, calls = refresh
    initial = snapshot()
    initial["items"] = {"error": "items_tab"}
    bridge.read_warehouse_inventory.side_effect = [initial, {"status": "ready", "items": snapshot()["items"]}]
    result = run("items", "equipment")
    assert [c for c in calls if isinstance(c, tuple)] == [("select", "items")]
    assert bridge.read_warehouse_inventory.call_count == 2
    bridge.read_warehouse_inventory.assert_called_with(items=True, materials=False, equipment=False)
    assert set(result["inventory"]["categories"]) == {"items", "equipment"}


def test_missing_items_cannot_zero_wallet_or_erase_valid_equipment(refresh):
    run, bridge, store, _ = refresh
    store.set(player.USER_INFO_FILE, [], {"currencies": {"iron_coins": 300},
                                        "metadata": {"inventory_category_updated_at": {"items": "old"}}})
    bridge.read_warehouse_inventory.return_value["items"]["stacks"] = 1
    with pytest.raises(StopTaskException, match="inventory.items"):
        run("items", "equipment")
    data = store.read(player.USER_INFO_FILE)
    assert data["currencies"] == {"iron_coins": 300}
    assert data["metadata"]["inventory_category_updated_at"]["items"] == "old"
    assert data["inventory"]["categories"]["equipment"]["equipment_instance_count"] == 9


def test_characters_only_use_confirmed_main_screen_without_menu_or_portraits(refresh, monkeypatch):
    run, bridge, store, calls = refresh
    monkeypatch.setattr(player, "load_character_catalog", lambda **kw: pytest.fail("loaded portraits"))
    bridge.read_player_characters.side_effect = [{"status": "waiting"}, roster()]
    result = run(stages=["characters"])
    assert calls == ["_wait_for_any_marker"]
    assert result["metadata"]["source"] == "bridge"
    assert result["characters"]["pages_scanned"] == 0
    assert _character_inventory(result["characters"]) == {"丽桑德拉": 5, "梅贝尔": 0}
    assert store.read(player.USER_INFO_FILE)["characters"] == result["characters"]
    bridge.read_warehouse_inventory.assert_not_called()


def test_character_system_mode_preserves_existing_path(refresh, monkeypatch):
    run, bridge, _, calls = refresh
    bridge.enabled = False
    monkeypatch.setattr(player, "load_character_catalog", lambda **kw: calls.append("portraits") or {})
    monkeypatch.setattr(player, "enter_character_page", lambda *a: calls.append("enter") or "first")

    def scan(*args, first_page_image):
        assert first_page_image == "first"
        calls.append("scan")
        return {"entries": [], "scan_complete": True}

    monkeypatch.setattr(player, "read_player_characters", scan)
    assert run(stages=["characters"])["metadata"]["source"] == "ocr"
    assert calls == ["portraits", "_wait_for_any_marker", "_open_profile_panel", "enter", "scan",
                     "back", "_wait_for_profile_panel", "_close_profile_panel_to_main"]
    bridge.read_player_characters.assert_not_called()


@pytest.mark.parametrize("bad", [
    {"size": 0, "rows": []}, {"size": 1}, {"size": True}, {"size": 1, "rows": [None]},
    {"size": 1, "rows": [{"id": 1, "name": "甲", "stars": -1}]},
    {"size": 1, "rows": [{"id": 1, "name": "甲", "stars": True}]},
    {"size": 1, "rows": [{"id": 1, "name": "甲", "stars": 6}]},
    {"size": 2, "rows": [{"id": 1, "name": "甲", "stars": 2}, {"id": 1, "name": "乙", "stars": 3}]},
    {"size": 2, "rows": [{"id": 1, "name": "甲", "stars": 2}, {"id": 2, "name": "甲", "stars": 3}]},
])
def test_invalid_roster_keeps_prior_cache_and_other_categories(refresh, bad):
    run, bridge, store, _ = refresh
    store.set(player.USER_INFO_FILE, [], {"characters": {"entries": ["old"]},
                                        "metadata": {"section_updated_at": {"characters": "old"}}})
    bridge.read_player_characters.return_value = {"status": "ready", **bad}
    with pytest.raises(StopTaskException, match="characters"):
        run("items", stages=["inventory", "characters"])
    data = store.read(player.USER_INFO_FILE)
    assert data["characters"]["entries"] == ["old"]
    assert data["metadata"]["section_updated_at"]["characters"] == "old"
    assert data["inventory"]["categories"]["items"]["matched_stack_count"] == 5


def test_direct_roster_is_saved_before_entering_warehouse(refresh, monkeypatch):
    run, _, store, _ = refresh

    def enter(*args):
        assert store.read(player.USER_INFO_FILE)["characters"]["matched_character_count"] == 2

    monkeypatch.setattr(player, "_enter_warehouse_page", enter)
    result = run("items", stages=["inventory", "characters"])
    assert result["metadata"]["source"] == "bridge"
    assert set(result["metadata"]["section_updated_at"]) == {"inventory", "characters"}


def test_invalid_gear_total_preserves_old_gear_and_saves_good_materials(refresh):
    run, bridge, store, calls = refresh
    store.set(player.USER_INFO_FILE, [], {
        "inventory": {"categories": {"equipment": {"equipment": ["old"]}}},
        "metadata": {"inventory_category_updated_at": {"equipment": "old"},
                     "section_updated_at": {"inventory": "old"}},
    })
    bridge.read_warehouse_inventory.return_value["equipment"]["instances"] = 8
    with pytest.raises(StopTaskException, match="inventory.equipment") as error:
        run("materials", "equipment")
    assert error.value.details["saved_inventory_categories"] == ["materials"]
    saved = store.read(player.USER_INFO_FILE)
    assert saved["inventory"]["categories"]["equipment"] == {"equipment": ["old"]}
    assert saved["metadata"]["inventory_category_updated_at"]["equipment"] == "old"
    assert saved["metadata"]["section_updated_at"]["inventory"] == "old"
    assert ("scan", "equipment") not in calls


@pytest.mark.parametrize("bad", [
    None, {"error": "unavailable"}, {"size": 0}, {"size": False, "rows": []},
    {"size": 1, "rows": []}, {"size": 1, "rows": [{"id": 11700002, "count": False}]},
    {"size": 1, "rows": [{"id": 11700002, "count": -1}]},
    {"size": 1, "rows": [{"id": 99999999, "count": 3}]},
    {"size": 2, "rows": [{"id": 11700002, "count": 1}, {"id": 11700002, "count": 1}]},
])
def test_incomplete_or_unrecognizable_section_cannot_become_empty_stock(bad):
    with pytest.raises(StopTaskException, match="材料"):
        warehouse.warehouse_category({"materials": bad}, "materials")


def test_confirmed_empty_stock_and_partial_catalog_coverage():
    empty = warehouse.warehouse_category({"equipment": {"rows": {}, "size": 0, "instances": 0}}, "equipment")
    assert empty["equipment"] == [] and empty["scan_complete"] is True
    data = snapshot()
    data["materials"]["size"] += 1
    data["materials"]["rows"].append({"id": 99999999, "count": 6})
    result = warehouse.warehouse_category(data, "materials")
    assert result["unmapped_record_ids"] == [99999999]
    assert result["matched_stack_count"] == 2 and result["materials"][0]["count"] == 10


def test_retry_waiting_without_input_and_never_scroll_on_failure(refresh):
    run, bridge, store, calls = refresh
    bridge.read_warehouse_inventory.side_effect = [{"status": "waiting"}, snapshot()]
    run("materials")
    original = store.read(player.USER_INFO_FILE)
    bridge.read_warehouse_inventory.side_effect = None
    bridge.read_warehouse_inventory.return_value = {"status": "waiting"}
    with pytest.raises(StopTaskException, match="inventory.materials"):
        run("materials")
    assert bridge.read_warehouse_inventory.call_count == 6
    assert not any(isinstance(c, tuple) for c in calls)
    assert store.read(player.USER_INFO_FILE) == original


def test_old_host_cannot_silently_start_visual_scan(refresh):
    run, bridge, store, calls = refresh
    bridge.read_warehouse_inventory.side_effect = TargetRuntimeError("warehouse_inventory_unsupported", "请更新桥接器")
    with pytest.raises(StopTaskException) as error:
        run("equipment", "items")
    assert "请更新桥接器" in error.value.details["failed_sections"]["inventory.equipment"]
    assert "inventory.items" in error.value.details["failed_sections"]
    assert not any(isinstance(call, tuple) for call in calls)
    assert not (store.root / player.USER_INFO_FILE).exists()


def test_cancel_after_read_does_not_commit_or_start_another_scan(refresh, monkeypatch):
    run, bridge, store, calls = refresh
    def cancelled():
        return bool(bridge.read_warehouse_inventory.call_count)

    monkeypatch.setattr(player, "is_current_task_cancel_requested", cancelled)
    monkeypatch.setattr("plans.resonance_pc.src.actions.player_recovery_pc_actions.is_current_task_cancel_requested",
                        cancelled)
    with pytest.raises(StopTaskException, match="cancelled"):
        run("items", "equipment")
    assert not (store.root / player.USER_INFO_FILE).exists()
    assert ("scan", "items") not in calls and "back" not in calls


def test_protocol_log_keeps_sizes_without_inventory_contents_or_mutating_reply():
    data = snapshot()
    original = deepcopy(data)
    assert _read_only("warehouse_inventory", {"materials": True, "equipment": True})
    logged = _outcome("warehouse_inventory", {"warehouse": data})
    assert logged["warehouse"]["items"] == {"size": 3, "stacks": 5}
    assert logged["warehouse"]["materials"] == {"size": 2}
    assert logged["warehouse"]["equipment"] == {"size": 1, "instances": 9}
    assert data == original
    chars = roster()
    assert _read_only("player_characters", {})
    assert "rows" not in _outcome("player_characters", {"characters": chars})["characters"]
    assert chars == roster()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows bridge session")
def test_bridge_capability_viewport_and_schema(monkeypatch):
    from plans.resonance_pc.src.services.input_bridge_service import ResonancePcInputBridgeService

    monkeypatch.setenv("AURA_GUI_INPUT_BRIDGE", "1")
    service = ResonancePcInputBridgeService(config={})
    monkeypatch.setattr(service, "_ready", lambda: None)
    service._client = Mock()
    service._viewport = {"generation": 23}
    args = {"items": True, "materials": True, "equipment": False}
    with pytest.raises(TargetRuntimeError, match="不支持仓库直读"):
        service.read_warehouse_inventory(**args)
    service._client.request.assert_not_called()
    service._capabilities["warehouse_inventory"] = True
    data = snapshot()
    service._client.request.return_value = {"result": {"warehouse": data}}
    assert service.read_warehouse_inventory(**args) == data
    service._client.request.assert_called_once_with("warehouse_inventory", args, viewport=service._viewport, timeout=3.0)
    data["schema"] = "other"
    with pytest.raises(TargetRuntimeError, match="无效"):
        service.read_warehouse_inventory(**args)
    with pytest.raises(TargetRuntimeError, match="不支持角色直读"):
        service.read_player_characters()
    service._capabilities["player_characters"] = True
    service._client.request.return_value = {"result": {"characters": roster()}}
    assert service.read_player_characters() == roster()
    service._client.request.assert_called_with("player_characters", {}, viewport=service._viewport, timeout=3.0)
