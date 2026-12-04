from pathlib import Path
import inspect

import pytest
import yaml
from jinja2.nativetypes import NativeEnvironment

from packages.aura_core.scheduler.validation import InputValidator
from plans.resonance_pc.src.actions.bento_auto_recovery_pc_actions import resonance_pc_consume_bentos_to_floor


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_THRESHOLDS = {"bento_start_threshold": 600, "bento_stop_threshold": 100}
THRESHOLDS = set(DEFAULT_THRESHOLDS)
LEGACY_CONTROLS = {"target_recovery_amount", "allow_exceed_target", "base_fatigue_reserve"}


def task():
    return yaml.safe_load((ROOT / "plans/resonance_pc/tasks/bento_consumption_pc.yaml").read_text(encoding="utf-8"))["bento_consumption_pc"]


def test_independent_task_is_also_callable_from_freight():
    spec = task()
    assert spec["meta"]["role"] == "internal" and spec["meta"]["entry_point"] is False
    assert spec["meta"]["concurrency"] == "exclusive"
    assert spec["steps"]["consume"]["action"] == "resonance_pc.consume_bentos_to_floor"
    assert {"success", "status", "reason", "page_state", "consumed_count", "completed_count",
            "requires_refresh", "recovered_fatigue", "initial_fatigue", "final_fatigue",
            "items", *THRESHOLDS} <= spec["returns"].keys()
    assert "computed_fatigue" not in spec["returns"]
    assert not LEGACY_CONTROLS.intersection(spec["returns"])
    parameters = inspect.signature(resonance_pc_consume_bentos_to_floor).parameters
    assert all(parameters[key].default == DEFAULT_THRESHOLDS[key] for key in THRESHOLDS)
    assert not LEGACY_CONTROLS.intersection(parameters)
    assert {row["name"] for row in spec["meta"]["inputs"]} == {
        "eat_work_meals", "eat_love_bentos", "bento_priority", *THRESHOLDS,
    }
    assert set(spec["steps"]["consume"]["params"]) == {
        "eat_work_meals", "eat_love_bentos", "bento_priority", *THRESHOLDS,
    }


@pytest.mark.parametrize("provided", [
    {"eat_work_meals": True, "eat_love_bentos": False, "bento_priority": ["work_meals"]},
])
def test_child_task_parameters_validate_and_forward(provided):
    provided = {**provided, "bento_start_threshold": 500, "bento_stop_threshold": 100}
    spec = task()
    ok, validated = InputValidator(None).validate_inputs_against_meta(spec["meta"]["inputs"], provided)
    assert ok is True
    rendered = {key: NativeEnvironment().from_string(value).render(inputs=validated)
                for key, value in spec["steps"]["consume"]["params"].items()}
    assert rendered == provided


def test_standalone_defaults_match_freight_thresholds():
    spec = task()
    ok, values = InputValidator(None).validate_inputs_against_meta(spec["meta"]["inputs"], {})
    assert ok is True
    assert values["bento_priority"] == ["work_meals", "love_bentos"]
    for key in THRESHOLDS:
        assert values[key] == DEFAULT_THRESHOLDS[key]
        schema = next(row for row in spec["meta"]["inputs"] if row["name"] == key)
        assert schema["default"] == DEFAULT_THRESHOLDS[key] and schema["nullable"] is True
        assert schema["strict_integer"] is True and schema["min"] == 0


def test_items_return_is_data_not_dict_method():
    items = [{"meal": {"kind": "work_meals"}, "consumed": True}]
    result = NativeEnvironment().from_string(task()["returns"]["items"]).render(
        nodes={"consume": {"output": {"items": items}}})
    assert result == items


def test_final_fatigue_return_preserves_live_value_or_unknown():
    fatigue = 215
    result = NativeEnvironment().from_string(task()["returns"]["final_fatigue"]).render(
        nodes={"consume": {"output": {"final_fatigue": fatigue}}})
    assert result is None if fatigue is None else result == fatigue
