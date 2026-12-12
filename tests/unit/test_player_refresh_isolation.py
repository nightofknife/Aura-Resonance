"""Only confirmed values can replace a snapshot; only confirmed pages authorize more input."""
from __future__ import annotations

from types import SimpleNamespace as NS

import cv2
import numpy as np
import pytest

from packages.aura_core.context.persistence.persistent_data_service import PersistentDataService
from packages.aura_core.observability.failure_evidence import evidence_from
from packages.aura_core.utils.exceptions import StopTaskException
from plans.aura_base.src.services.vision_service import VisionService
from plans.resonance_pc.src.actions import love_bento_pc_actions as love
from plans.resonance_pc.src.actions import player_data_pc_actions as player


@pytest.fixture
def run(tmp_path, monkeypatch):
    store = PersistentDataService(tmp_path)
    calls = []
    for name in ("_wait_for_any_marker", "_open_profile_panel", "_close_profile_panel_to_main",
                 "_wait_for_profile_panel", "_enter_warehouse_page"):
        monkeypatch.setattr(player, name, lambda *a, key=name, **k: calls.append(key))
    monkeypatch.setattr(player.time, "sleep", lambda *_: None)
    monkeypatch.setattr(player, "prepare_inventory_catalog", lambda category, vision: {"category": category})
    monkeypatch.setattr(player, "_select_inventory_category", lambda app, category: calls.append(category))
    monkeypatch.setattr(player, "_capture_ocr_items", lambda *a: [{"text": "荒原站"}])
    monkeypatch.setattr(player, "load_recovery_layout", lambda vision: {})
    monkeypatch.setattr(player, "_read_region_text", lambda *a: "20/928")

    def execute(stages, **params):
        return player.resonance_pc_player_data_refresh(
            stages=stages, app=NS(click=lambda **k: calls.append("back")), ocr=object(),
            vision=object(), interaction=object(), persistent_data=store, **params)
    return store, calls, execute


@pytest.mark.parametrize("text", ["", "访问地区", "START ENGINE", "本周活动", "仓库", "假城市"])
def test_invalid_location_keeps_value_and_timestamp(run, monkeypatch, text):
    store, calls, execute = run
    old = {"location": {"current_city": "海角城"}, "metadata": {"section_updated_at": {"location": "old"}}}
    store.set(player.USER_INFO_FILE, [], old)
    monkeypatch.setattr(player, "_capture_ocr_items", lambda *a: [{"text": text}])
    with pytest.raises(StopTaskException, match="未确认当前城市"):
        execute(["location"])
    assert store.read(player.USER_INFO_FILE) == old
    assert calls == ["_wait_for_any_marker"]


def test_location_retries_ambiguous_or_button_only_frames(run, monkeypatch):
    store, _, execute = run
    frames = iter([[{"text": "启程"}], [{"text": "修格里城"}, {"text": "荒原站"}],
                   [{"text": "访问地区"}, {"text": "7号"}, {"text": "自由港"}]])
    monkeypatch.setattr(player, "_capture_ocr_items", lambda *a: next(frames))
    assert execute(["location"])["location"]["current_city"] == "七号自由港"
    assert store.read(player.USER_INFO_FILE)["location"]["current_city"] == "七号自由港"


def test_failed_recovery_cannot_erase_confirmed_profile_or_prevent_verified_inventory(run, monkeypatch):
    store, calls, execute = run
    store.set(player.USER_INFO_FILE, [], {
        "metadata": {"section_updated_at": {"profile": "old"}},
        "recovery": {"love_bentos": {"count": 3, "items": []}},
    })
    monkeypatch.setattr(love, "load_love_bento_catalog", lambda vision: {})

    def read(self, sections, *, on_result, on_updated, **kwargs):
        saved = store.read(player.USER_INFO_FILE)
        assert saved["location"]["current_city"] == "荒原站"
        assert saved["status"]["cargo"]["max"] == 928
        on_result("bento_count", {"count": 9})
        on_updated("bento_count")
        exc = StopTaskException("untrusted card", success=False)
        exc.failure_evidence = [{"evidence_id": "card-1"}]
        raise exc

    monkeypatch.setattr(player.RecoveryReader, "read", read)
    monkeypatch.setattr(player, "_scan_inventory_stage", lambda *a, **k: {"scan_complete": True, "items": []})
    with pytest.raises(StopTaskException) as caught:
        execute(["location", "profile", "inventory"], profile_sections=["cargo", "bento_count", "love_bentos"])
    assert caught.value.success is False
    assert evidence_from(caught.value) == [{"evidence_id": "card-1"}]
    assert calls.index("_wait_for_profile_panel") < calls.index("_enter_warehouse_page")
    saved = store.read(player.USER_INFO_FILE)
    assert saved["metadata"]["section_updated_at"]["profile"] == "old"
    assert set(saved["metadata"]["profile_section_updated_at"]) == {"cargo", "bento_count"}
    assert saved["recovery"]["love_bentos"]["requires_refresh"] is True
    assert saved["inventory"]["categories"]["items"]["scan_complete"]
    assert "profile.recovery" in caught.value.details["failed_sections"]


def test_failed_warehouse_category_keeps_other_completed_scans(run, monkeypatch):
    store, calls, execute = run
    store.set(player.USER_INFO_FILE, [], {
        "inventory": {"categories": {"materials": {"materials": ["old"]}}},
        "metadata": {"inventory_category_updated_at": {"materials": "old"}},
    })

    def scan(*args, category, **kwargs):
        if category == "materials":
            assert store.read(player.USER_INFO_FILE)["currencies"]["iron_coins"] == 5
            raise StopTaskException("bad digits", success=False)
        return {"scan_complete": True, category: [{"item_id": "iron_alliance_coin", "count": 5}]}

    monkeypatch.setattr(player, "_scan_inventory_stage", scan)
    monkeypatch.setattr(player, "_grid_visible", lambda *a: True)
    with pytest.raises(StopTaskException, match="inventory.materials"):
        execute(["inventory"], inventory_categories=["items", "materials", "equipment"])
    doc = store.read(player.USER_INFO_FILE)
    assert "equipment" in calls
    assert doc["inventory"]["categories"]["materials"]["materials"] == ["old"]
    assert set(doc["inventory"]["categories"]) == {"items", "materials", "equipment"}
    assert doc["metadata"]["inventory_category_updated_at"]["materials"] == "old"
    assert "inventory" not in doc["metadata"]["section_updated_at"]


def test_unknown_page_does_not_start_next_module(run, monkeypatch):
    store, calls, execute = run
    def fail(*a, **kw):
        raise StopTaskException("lost page", success=False)
    monkeypatch.setattr(player, "_wait_for_profile_panel", fail)
    monkeypatch.setattr(player.RecoveryReader, "read", fail)
    monkeypatch.setattr(player, "_best_effort_return_to_main", lambda *a: None)
    with pytest.raises(StopTaskException, match="lost page"):
        execute(["location", "profile", "inventory"], profile_sections=["cargo", "work_meals"])
    assert "_enter_warehouse_page" not in calls and "back" not in calls
    assert store.read(player.USER_INFO_FILE)["status"]["cargo"]["current"] == 20


def test_cancellation_does_not_recover_or_write_pending_data(run, monkeypatch):
    store, calls, execute = run
    def fail(*a, **kw):
        monkeypatch.setattr(player, "is_current_task_cancel_requested", lambda: True)
        raise StopTaskException("cancelled", success=False)
    monkeypatch.setattr(player.RecoveryReader, "read", fail)
    with pytest.raises(StopTaskException, match="cancelled"):
        execute(["profile", "inventory"], profile_sections=["bento_count"])
    assert "back" not in calls and "_enter_warehouse_page" not in calls
    assert not store.exists(player.USER_INFO_FILE)


def test_love_bento_catalog_covers_both_confirmed_foods():
    catalog = love.load_love_bento_catalog(VisionService())
    role = next(r for r in catalog["roles"] if r["id"] == 10001478)
    assert set(role["food_ids"]) == {83300018, 83300019}


def test_constant_incompatible_bento_captures_only_its_card(monkeypatch):
    frame = np.zeros((551, 724, 3), np.uint8)
    vision = NS(find_all_templates=lambda **k: NS(matches=[NS(top_left=(15, 236))]))
    scanner = love.LoveBentoScanner(NS(vision=vision), love.load_love_bento_catalog(VisionService()))
    frames = []
    captures = []
    monkeypatch.setattr(scanner, "stable_frame", lambda: frames.append(1) or frame)
    fake = {"items": {"id": 1}, "roles": {"id": 2, "food_ids": [3]}, "days": {"value": 1}}
    monkeypatch.setattr(scanner, "classify", lambda img, xy, section: fake[section])
    def save(png):
        captures.append(cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR))
        return {"evidence_id": "card", "status": "saved"}
    monkeypatch.setattr(love, "save_evidence_png", save)
    with pytest.raises(StopTaskException, match="incompatible") as caught:
        scanner.read_page()
    assert len(frames) == 3 and len(captures) == 1
    assert captures[0].shape == (197, 223, 3)
    assert evidence_from(caught.value)[0]["evidence_id"] == "card"
