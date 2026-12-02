"""Book-state migration and GUI dispatch; recording runners never touch the game."""
from __future__ import annotations

from copy import deepcopy


import pytest
from packages.resonance_desktop.portable_settings import PortableSettings

from packages.resonance_desktop_host.bridge import RunnerBridge
from packages.resonance_desktop.config_repository import ResonanceConfigRepository, TRADE_PREVIEW_INPUT_KEYS
from packages.resonance_desktop.logic import normalize_trade_task_inputs


@pytest.fixture
def repository(tmp_path):
    return ResonanceConfigRepository(PortableSettings(str(tmp_path / "books.ini")))


class RecordingRunner:
    def __init__(self):
        self.calls = []

    def run_task(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        return {"status": "queued", "cid": "offline-freight"}


def recording_bridge(monkeypatch):
    runner = RecordingRunner()
    bridge = RunnerBridge(lambda: runner)
    monkeypatch.setattr(bridge, "_start_polling", lambda: None)
    return runner, bridge


def test_defaults_seed_and_new_unlimited_preview_state(repository):
    assert repository.load_trade_inputs()["book_budget"] == 0
    assert repository.load_trade_inputs()["book_profit_threshold"] == 500000
    repository.save_trade_inputs({"books_enabled": True, "books_unlimited": True,
                                  "finite_book_budget": 17, "book_budget": None, "book_profit_threshold": 15000})
    preview = repository.load_trade_preview_inputs()
    assert preview["book_budget"] is None
    assert preview["finite_book_budget"] == 17
    assert preview["books_unlimited"] is True
    assert "auto_book" not in preview
    assert preview["book_profit_threshold"] == 15000
    assert set(preview) == set(TRADE_PREVIEW_INPUT_KEYS)


@pytest.mark.parametrize("budget", [0, 17, None])
def test_normalize_preserves_total_book_budget_without_mutating_source(budget):
    inputs = {"trade_mode": "free", "book_budget": budget,
              "book_policy": "fill", "negotiation_policy": "disabled",
              "recovery_snapshot": {"sentinel": [1]}}
    before = deepcopy(inputs)
    output = normalize_trade_task_inputs(inputs)
    assert output["book_budget"] == budget
    if budget == 0:
        assert "book_policy" not in output
    else:
        assert output["book_policy"] == "fill"
    assert output["negotiation_policy"] == "disabled"
    assert inputs == before


def test_unlimited_recovery_dispatch_keeps_validated_projection(monkeypatch):
    runner, bridge = recording_bridge(monkeypatch)
    snapshot = {"status": {"fatigue": {"current": 120, "max": 800}, "unrelated": 123},
                "recovery": {"sparkling_water": {"remaining_free_uses": 6, "daily_free_limit": 6}},
                "metadata": {"persisted": True, "unrelated": "private"}}
    source = {"trade_mode": "free", "book_budget": None, "auto_sparkling_water": True,
              "recovery_snapshot": snapshot}
    before = deepcopy(source)
    bridge.run_pc_trade(source)
    actual = runner.calls[0]["inputs"]
    assert actual["book_budget"] is None
    assert actual["recovery_snapshot"] == {
        "status": {"fatigue": {"current": 120, "max": 800}},
        "recovery": {"sparkling_water": {"remaining_free_uses": 6, "daily_free_limit": 6, "requires_refresh": False}},
        "metadata": {"persisted": True}}
    assert source == before
