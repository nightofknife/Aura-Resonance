"""Opted-in recovery gates the GUI workflow without running the game."""
from __future__ import annotations

import json

import pytest

from packages.resonance_desktop.config_repository import TRADE_INPUTS_KEY
from packages.resonance_desktop.logic import PC_PLAYER_DATA_REFRESH_TASK_REF
from packages.resonance_desktop_host.bridge import RunnerBridge


def payload(remaining=6, count=2):
    return {
        "status": "success", "cid": "refresh-cid",
        "gui_item": {"task_ref": PC_PLAYER_DATA_REFRESH_TASK_REF, "kind": "workflow_task"},
        "user_data": {"player_data": {
            "status": {"fatigue": {"current": 120, "max": 800}},
            "recovery": {
                "sparkling_water": {"remaining_free_uses": remaining, "daily_free_limit": 6},
                "bento_count": {"count": count},
            },
            "metadata": {"persisted": True, "executed_stages": ["profile"], "executed_profile_sections": ["fatigue", "sparkling_water", "bento_count"], "profile_section_updated_at": {
                "fatigue": "2026-09-06T09:59:59Z",
                "sparkling_water": "2026-09-06T10:00:00Z",
                "bento_count": "2026-09-06T10:00:01Z",
            }},
        }},
    }


def test_bridge_preserves_actual_trade_recovery_inputs(monkeypatch):
    bridge = RunnerBridge(runner_factory=lambda: pytest.fail("must not launch a live runner"))
    dispatched = []
    monkeypatch.setattr(bridge, "_run_item", dispatched.append)
    source = {"recovery_snapshot": payload()["user_data"]["player_data"],
              "auto_sparkling_water": True, "auto_bento": True,
              "bento_priority": ["love_bentos", "work_meals"]}
    bridge.run_pc_trade(source)
    assert dispatched[0]["inputs"] == source


def test_desktop_host_drops_legacy_prison_inputs_for_freight_and_preview(tmp_path):
    from packages.resonance_desktop_host.settings import Settings
    from packages.resonance_desktop_host.tasks import freight_inputs, prepare_workflow

    settings = Settings(tmp_path)
    old = settings.get("trade")
    old.update(prison_product_goods=["113"], prison_products={"goods": [{"quantity": 12}]},
               recovery_snapshot={"prison_products": {"goods": []}})
    settings.storage.setValue(TRADE_INPUTS_KEY, json.dumps(old))
    requests, _ = prepare_workflow(settings, [{"id": "trade", "inputs": old}], {})
    assert [request.kind for request in requests] == ["trade_run"]
    preview = freight_inputs(settings, {**old, "start_city_id": old["available_city_ids"][0]}, preview=True)
    for request in [requests[0].inputs, preview]:
        assert not {"prison_product_goods", "prison_products", "recovery_snapshot"}.intersection(request)


@pytest.mark.parametrize(("manual", "feature", "expected"), [
    (["sparkling_water"], {}, ["sparkling_water"]),
    (["bento_count"], {}, ["bento_count"]),
    (["cargo", "city_reputation"], {}, ["cargo", "city_reputation"]),
    ([], {"auto_sparkling_water": True}, ["fatigue", "sparkling_water"]),
    ([], {"plan_sparkling_water": True}, ["fatigue", "sparkling_water"]),
    ([], {"auto_bento": True}, ["fatigue", "bento_count"]),
    ([], {"use_fatigue_medicine": True}, ["fatigue"]),
])
def test_desktop_host_schedules_exact_startup_profile_sections(tmp_path, manual, feature, expected):
    from packages.resonance_desktop_host.settings import Settings
    from packages.resonance_desktop_host.tasks import prepare_workflow

    settings = Settings(tmp_path)
    supplied = {"startup_refresh": manual, **feature}
    requests, _ = prepare_workflow(settings, [{"id": "trade", "inputs": supplied}], {})
    refresh, freight = requests
    assert refresh.inputs == {"stages": ["profile"], "profile_sections": expected}
    assert freight.inputs.get("startup_refresh", []) == manual


def test_manual_water_refresh_projects_a_snapshot_without_fatigue():
    from packages.resonance_desktop.logic import recovery_snapshot_task_input, validate_recovery_refresh

    result = payload(remaining=4)["user_data"]
    player = result["player_data"]
    del player["status"]
    player["metadata"]["executed_profile_sections"] = ["sparkling_water"]

    verified = validate_recovery_refresh(result, ["sparkling_water"])
    projected = recovery_snapshot_task_input(verified)
    assert projected == {
        "metadata": {"persisted": True},
        "recovery": {"sparkling_water": {
            "remaining_free_uses": 4, "daily_free_limit": 6, "requires_refresh": False,
        }},
    }


def freight_event(sequence, stage, state, **fields):
    from packages.resonance_desktop.logic import TRADE_PROGRESS_EVENT, TRADE_PROGRESS_SCHEMA

    return {"name": TRADE_PROGRESS_EVENT, "payload": {
        "schema": TRADE_PROGRESS_SCHEMA, "cid": "freight-gui", "sequence": sequence,
        "stage": stage, "state": state, **fields,
    }}


def test_disabled_bento_not_added_to_planned_city_phases():
    from packages.resonance_desktop.logic import reduce_workflow_freight_progress

    event = freight_event(0, "planning", "completed", data={"route": [
        {"from_city": "海角城", "to_city": "岚心城"},
    ]})
    progress = reduce_workflow_freight_progress(None, event)
    assert all(phase.key != "bento" for city in progress.cities for phase in city.phases)
    progress = reduce_workflow_freight_progress(
        progress, freight_event(1, "final_sale", "completed", city_index=1)
    )
    progress = reduce_workflow_freight_progress(
        progress, freight_event(2, "bento", "failed", city_index=1)
    )
    assert progress.active_phase == "bento"
    assert next(phase for phase in progress.cities[-1].phases if phase.key == "final_sale").state == "completed"
