"""Offline checks for Witches priorities, desktop storage and workflow inputs."""

import asyncio
from pathlib import Path

import pytest
import yaml

from packages.aura_core.config.template import TemplateRenderer
from packages.aura_core.scheduler.validation import InputValidator
from packages.resonance_desktop.logic import PC_WITCHES_TASK_REF
from packages.resonance_desktop_host.settings import Settings
from packages.resonance_desktop_host.tasks import prepare_tool
from packages.resonance_shared import witches_strategy
from packages.resonance_shared.witches_strategy import normalize_witches_strategy, witches_catalog


def test_presets_are_independent_and_customization_keeps_their_routes():
    catalog = witches_catalog()
    assert {key: len(rows) for key, rows in catalog.items()} == {
        "books": 35, "flames": 35, "tea": 11, "routes": 14, "presets": 4,
    }
    assert sum(book["safe"] for book in catalog["books"].values()) == 27
    assert normalize_witches_strategy() == normalize_witches_strategy({}) == catalog["presets"]["balanced"]["strategy"]
    for preset in ("balanced", "tokens", "score", "energy"):
        saved = normalize_witches_strategy({"preset": preset})
        assert saved == catalog["presets"][preset]["strategy"]
        edited = normalize_witches_strategy({"boss_attempts": 2}, saved=saved)
        assert edited == {**saved, "boss_attempts": 2, "preset": "custom"}
        assert normalize_witches_strategy(edited) == edited
        edited["route_priority"].append("common")
        assert "common" not in saved["route_priority"]
        assert "common" not in normalize_witches_strategy({"preset": preset})["route_priority"]


@pytest.mark.parametrize("invalid", [
    [], {"mode": "run"}, {"preset": "unknown"}, {"route_priority": ["unknown"]},
    {"book_priority": "60200106"}, {"book_priority": [60200106.0]}, {"upgrade_priority": [60200142]},
    {"blocked_books": [0]}, {"tea_priority": [60800055]}, {"flame_priority": [12303145]},
    {"free_refresh": 1}, {"upgrade_follow_books": "false"}, {"boss_attempts": True},
    {"boss_attempts": 0}, {"boss_attempts": 4}, {"boss_mode": "unknown"}, {"boss_target": 999},
])
def test_invalid_strategy_is_rejected(invalid):
    with pytest.raises(ValueError):
        normalize_witches_strategy(invalid)


def test_priorities_survive_reopening_and_partial_edits_until_preset_reset(tmp_path):
    settings = Settings(tmp_path)
    assert settings.get("tools", "witches") == normalize_witches_strategy()
    tokens = settings.save("tools", {"preset": "tokens"}, "witches")
    assert tokens["route_priority"][:3] == ["convoy", "npc", "treasure"]
    settings.save("tools", {"witches": {
        "book_priority": [60200142, 60200106, 60200142],
        "upgrade_priority": [60200129, 60200106],
        "blocked_books": [60200106, 60200106],
        "upgrade_follow_books": False, "free_refresh": False,
        "flame_priority": [60800069, 60800055], "tea_priority": [12303145, 12303146],
        "boss_mode": "target", "boss_target": 5_000_000_000, "boss_attempts": 1,
    }})
    settings.save("tools", {"upgrade_follow_books": True}, "witches")
    reopened = Settings(tmp_path)
    assert reopened.get("tools")["witches"] == {
        **tokens, "preset": "custom",
        "book_priority": [60200142, 60200106], "upgrade_priority": [60200129, 60200106],
        "blocked_books": [60200106], "upgrade_follow_books": True, "free_refresh": False,
        "flame_priority": [60800069, 60800055], "tea_priority": [12303145, 12303146],
        "boss_mode": "target", "boss_target": 5_000_000_000, "boss_attempts": 1,
    }
    assert reopened.save("tools", {"preset": "balanced"}, "witches") == normalize_witches_strategy()


def test_damaged_settings_fall_back_and_invalid_save_keeps_previous_choice(tmp_path):
    settings = Settings(tmp_path)
    for raw in ("{", '{"tea_priority":[0]}'):
        settings.storage.setValue("witches/strategy_json", raw)
        assert settings.get("tools", "witches") == normalize_witches_strategy()
    settings.save("tools", {"preset": "energy"}, "witches")
    with pytest.raises(ValueError):
        settings.save("tools", {"boss_attempts": 0}, "witches")
    assert Settings(tmp_path).get("tools", "witches")["preset"] == "energy"


def test_missing_catalog_does_not_block_other_settings_or_allow_a_run(tmp_path, monkeypatch):
    monkeypatch.setattr(witches_strategy, "resolve_pc_meta_path", lambda filename, **_: tmp_path / filename)
    settings = Settings(tmp_path)
    monkeypatch.setattr(settings, "input_bridge_enabled", lambda: True)
    assert settings.get("tools")["witches"] == {}
    with pytest.raises(ValueError, match="图鉴"):
        prepare_tool(settings, "witches", "run", {})


@pytest.mark.parametrize("task_ref", ["witches", PC_WITCHES_TASK_REF])
def test_only_explicit_run_can_receive_a_strategy(tmp_path, monkeypatch, task_ref):
    settings = Settings(tmp_path)
    saved = settings.save("tools", {"preset": "score"}, "witches")
    monkeypatch.setattr(settings, "input_bridge_enabled", lambda: False)
    for mode in ("inspect", "run"):
        with pytest.raises(ValueError, match="桥接"):
            prepare_tool(settings, task_ref, mode, {})
    monkeypatch.setattr(settings, "input_bridge_enabled", lambda: True)
    for mode in ("", "inspect"):
        assert prepare_tool(settings, task_ref, mode, {}).inputs == {"mode": "inspect"}
        for invalid in ({"mode": "run"}, {"boss_attempts": 2}, {"strategy": saved}):
            with pytest.raises(ValueError):
                prepare_tool(settings, task_ref, mode, invalid)
    assert prepare_tool(settings, task_ref, "run", {}).inputs == {"mode": "run", "strategy": saved}
    run = prepare_tool(settings, task_ref, "run", {"free_refresh": False})
    assert run.task_ref == PC_WITCHES_TASK_REF
    assert run.inputs == {"mode": "run", "strategy": {**saved, "preset": "custom", "free_refresh": False}}
    assert prepare_tool(settings, task_ref, "run", run.inputs).inputs == run.inputs
    assert settings.get("tools", "witches") == saved


def test_workflow_preserves_typed_priorities_and_large_damage_threshold():
    _, filename, task_name = PC_WITCHES_TASK_REF.split(":")
    source = Path(__file__).resolve().parents[2] / "plans/resonance_pc/tasks" / filename
    spec = yaml.safe_load(source.read_text(encoding="utf-8"))[task_name]
    strategy = normalize_witches_strategy({
        "preset": "energy", "book_priority": [60200142], "upgrade_priority": [60200129],
        "blocked_books": [60200106], "flame_priority": [60800055], "tea_priority": [12303145],
        "boss_mode": "target", "boss_target": 10_000_000_000, "free_refresh": False,
    })
    for supplied in ({}, {"mode": "run", "strategy": strategy}):
        ok, inputs = InputValidator(None).validate_inputs_against_meta(spec["meta"]["inputs"], supplied)
        assert ok, inputs
        params = asyncio.run(TemplateRenderer(None, None).render(spec["steps"]["run"]["params"], {"inputs": inputs}))
        assert params == (supplied or {"mode": "inspect", "strategy": {}})
        if supplied:
            assert normalize_witches_strategy(params["strategy"]) == strategy
