"""Canonical freight book budgets and generated registration; no GUI or live input."""
from __future__ import annotations

from pathlib import Path

import yaml

from packages.aura_core.scheduler.validation import InputValidator

ROOT = Path(__file__).resolve().parents[2]
TASK_ROOT = ROOT / "plans/resonance_pc/tasks"


def task(name):
    return yaml.safe_load((TASK_ROOT / f"{name}.yaml").read_text("utf-8"))[name]


def test_canonical_budget_contract_is_exposed_by_both_tasks():
    name = "auto_cycle_trade_pc"
    spec = task(name)
    inputs = {row["name"]: row for row in spec["meta"]["inputs"]}
    assert inputs["book_budget"]["nullable"] is True
    assert inputs["book_budget"]["default"] == 0
    assert inputs["book_profit_threshold"]["default"] == 500000
    assert inputs["book_waste_limit"]["default"] == 0
    assert inputs["book_waste_limit"]["strict_integer"] is True
    assert inputs["trade_mode"]["enum"] == ["free", "fixed"]
    assert "auto_book" not in inputs and "auto_book" not in spec["returns"]
    assert {"book_budget", "book_budget_unlimited", "book_profit_threshold", "book_waste_limit",
            "book_incremental_profit", "average_book_profit", "planning_status",
            "city_visits", "reposition"} <= spec["returns"].keys()


def test_schema_keeps_explicit_budget():
    budget = 7
    ok, inputs = InputValidator(None).validate_inputs_against_meta(
        task("preview_trade_plan_pc")["meta"]["inputs"], {"start_city_id": "1", "book_budget": budget})
    assert ok and inputs["book_budget"] == budget


def test_old_auto_book_is_not_an_accepted_task_field():
    ok, _ = InputValidator(None).validate_inputs_against_meta(
        task("preview_trade_plan_pc")["meta"]["inputs"], {"start_city_id": "1", "auto_book": True})
    assert not ok


def test_old_modes_are_not_runtime_aliases():
    mode = "profit"
    ok, _ = InputValidator(None).validate_inputs_against_meta(
        task("preview_trade_plan_pc")["meta"]["inputs"], {"start_city_id": "1", "trade_mode": mode})
    assert not ok


def test_free_mode_accepts_optional_target():
    goal = None
    ok, inputs = InputValidator(None).validate_inputs_against_meta(
        task("preview_trade_plan_pc")["meta"]["inputs"],
        {"start_city_id": "1", "trade_mode": "free", "target_profit": goal})
    assert ok and inputs["target_profit"] == goal
