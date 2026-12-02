"""Two-mode freight form contracts; no game client or runner actions."""


import pytest

from packages.resonance_desktop.logic import normalize_trade_task_inputs, trade_result_summary


def test_host_keeps_island_action_in_execution_only(tmp_path):
    from packages.resonance_desktop_host.settings import Settings
    from packages.resonance_desktop_host.tasks import freight_inputs
    from packages.resonance_desktop.config_repository import TRADE_INPUTS_KEY

    settings = Settings(tmp_path)
    assert freight_inputs(settings, {})["cape_island_actions"] == ["invest"]
    settings.repository.set_value(TRADE_INPUTS_KEY, '{"cape_island_action": "collect_income", "auto_cape_island_investment": false}')
    migrated = settings.get("trade")
    assert migrated["cape_island_actions"] == ["collect_income"]
    assert migrated["auto_cape_island_investment"] is False
    settings.save("trade", {"cape_island_actions": ["invest", "collect_garbage", "invest"]})
    assert freight_inputs(Settings(tmp_path), {})["cape_island_actions"] == ["collect_garbage", "invest"]
    assert freight_inputs(settings, {"cape_island_action": "collect_income"})["cape_island_actions"] == ["collect_income"]
    settings.save("trade", {"cape_island_action": "collect_income"})
    assert freight_inputs(Settings(tmp_path), {})["cape_island_actions"] == ["collect_income"]
    assert freight_inputs(settings, {"cape_island_action": "invest", "cape_island_actions": []})["cape_island_actions"] == []
    with pytest.raises(ValueError, match="海岛操作"):
        freight_inputs(settings, {"cape_island_action": "invalid"})
    for invalid in ("collect_income", ["unknown"], [False], [[]]):
        with pytest.raises(ValueError, match="海岛操作"):
            freight_inputs(settings, {"cape_island_actions": invalid})
    preview = freight_inputs(settings, {"start_city_id": "1", "cape_island_actions": ["collect_income"]}, preview=True)
    assert not {"cape_island_actions", "cape_island_action", "auto_cape_island_investment"} & preview.keys()


def test_normalization_preserves_null_and_drops_only_ui_and_inapplicable_fields():
    inputs = {"trade_mode": "fixed", "book_budget": None, "auto_book": True,
              "available_city_ids": ["1", "2"], "required_end_city_ids": ["1"],
              "target_profit": 1, "fixed_route_city_ids": ["1", "2", "1"]}
    out = normalize_trade_task_inputs(inputs)
    assert out == {"trade_mode": "fixed", "book_budget": None,
                   "fixed_route_city_ids": ["1", "2", "1"]}
    assert inputs["auto_book"] is True


def test_new_result_fields_survive_summary_projection():
    result = {"status": "planned", "trade_mode": "fixed", "planning_status": "ok",
              "reposition": {"expected_fatigue": 5}, "book_budget": None,
              "actual_profit": None, "target_reached": False,
              "error": {"code": "new_backend_code", "message": "详细原因"}}
    summary = trade_result_summary(result)
    for field in ("trade_mode", "planning_status", "reposition", "book_budget", "actual_profit", "target_reached", "error"):
        assert summary[field] == result[field]
