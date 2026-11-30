"""Retired public tasks stay unavailable while attached-passenger contracts remain."""
from pathlib import Path

import pytest
import yaml
from jinja2.nativetypes import NativeEnvironment

from packages.aura_core.scheduler.validation import InputValidator


ROOT = Path(__file__).resolve().parents[2] / "plans/resonance_pc"


def test_retired_passenger_tasks_and_actions_are_not_discoverable():
    manifest = yaml.safe_load((ROOT / "manifest.yaml").read_text(encoding="utf-8"))
    actions = {row["name"] for row in manifest["exports"]["actions"]}
    tasks = {row["id"] for row in manifest["exports"]["tasks"]}
    for name in ("auto_passenger_trips_pc", "auto_combined_commerce_pc"):
        assert not (ROOT / "tasks" / f"{name}.yaml").exists()
        assert not any(task.startswith(name + "/") for task in tasks)
    assert "resonance_pc.auto_passenger_trips_flow" not in actions
    assert "resonance_pc.auto_combined_commerce_flow" not in actions
    assert "resonance_pc.recruit_passengers_by_flyer" in actions
    assert "resonance_pc.enter_city_and_settle_passengers" in actions


def test_freight_keeps_attached_passenger_inputs_and_shared_assets():
    for name in ("auto_cycle_trade_pc", "preview_trade_plan_pc"):
        task = yaml.safe_load((ROOT / "tasks" / f"{name}.yaml").read_text(encoding="utf-8"))[name]
        inputs = {row["name"]: row for row in task["meta"]["inputs"]}
        assert inputs["auto_passenger"]["default"] is False
        options = inputs["passenger_options"]["properties"]
        assert {key: schema["default"] for key, schema in options.items()} == {
            "max_flyers": 0, "min_trip_revenue": 0, "seat_level": 5, "furniture_bonus_bps": 0,
            "recruitment_city_ids": None,
        }
        assert options["max_flyers"]["nullable"] is True
        assert options["max_flyers"]["min"] == 0
        assert options["seat_level"]["min"] == 1
        assert options["seat_level"]["max"] == 5
        assert options["furniture_bonus_bps"]["min"] == 0
        assert options["recruitment_city_ids"]["type"] == "list"
        assert options["recruitment_city_ids"]["nullable"] is True
    for path in ("data/meta/passenger_commerce_model.json",
                 "data/meta/passenger_destination_templates.json",
                 "templates/passenger/settlement/revenue.png"):
        assert (ROOT / path).is_file()


@pytest.mark.parametrize("name,extra", [
    ("auto_cycle_trade_pc", {}),
    ("preview_trade_plan_pc", {"start_city_id": "11"}),
])
@pytest.mark.parametrize("maximum", [None, 0, 79])
def test_freight_task_forwards_passenger_options_without_rewriting_auto(name, extra, maximum):
    task = yaml.safe_load((ROOT / "tasks" / f"{name}.yaml").read_text(encoding="utf-8"))[name]
    options = {
        "max_flyers": maximum, "min_trip_revenue": 5000, "seat_level": 4, "furniture_bonus_bps": 1000,
        "recruitment_city_ids": ["11"],
    }
    ok, inputs = InputValidator(None).validate_inputs_against_meta(
        task["meta"]["inputs"], {**extra, "auto_passenger": True, "passenger_options": options},
    )

    assert ok, inputs
    params = task["steps"]["run"]["params"]
    rendered = NativeEnvironment().from_string(params["passenger_options"]).render(inputs=inputs)
    assert rendered == options
