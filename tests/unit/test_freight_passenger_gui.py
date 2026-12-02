"""Attached freight passengers retain portable settings and confirmed runtime evidence."""
from __future__ import annotations

import json
from copy import deepcopy

import pytest
from packages.resonance_desktop.portable_settings import PortableSettings

from packages.resonance_desktop.config_repository import (
    TRADE_INPUTS_KEY, TRADE_PREVIEW_INPUTS_KEY, ResonanceConfigRepository,
)
from packages.resonance_desktop.logic import (
    TRADE_PROGRESS_EVENT,
    TRADE_PROGRESS_SCHEMA,
    freight_passenger_summary_text,
    reduce_trade_progress,
    reduce_workflow_freight_progress,
    extract_freight_passenger_cleanup_evidence,
)


def event(sequence, stage, state="completed", **kwargs):
    return {"name": TRADE_PROGRESS_EVENT, "payload": {
        "schema": TRADE_PROGRESS_SCHEMA, "cid": "attached", "sequence": sequence,
        "stage": stage, "state": state, **kwargs,
    }}


@pytest.mark.parametrize("old_limit, city_ids, new_limit", [
    (0, None, None), (91, ["11"], 91), (91, [], 91),
])
def test_legacy_settings_migrate_limits_and_keep_manual_inputs(tmp_path, old_limit, city_ids, new_limit):
    store = PortableSettings(tmp_path / "legacy.ini")
    settings = ResonanceConfigRepository(store)
    legacy = {
        "auto_passenger": True,
        "passenger_options": {
            "flyer_target": old_limit,
            "seat_capacity": 64,
            "recruitment_city_ids": city_ids,
            "transport_level": 29,
            "scores": {"comfort": 5943},
            "seat_level": 2,
            "furniture_bonus_bps": 275,
        },
    }
    for key in (TRADE_INPUTS_KEY, TRADE_PREVIEW_INPUTS_KEY):
        store.setValue(key, json.dumps(legacy))

    expected = {
        "max_flyers": new_limit, "min_trip_revenue": 0, "seat_level": 2, "furniture_bonus_bps": 275,
        "recruitment_city_ids": city_ids,
    }
    for inputs in (settings.load_trade_inputs(), settings.load_trade_preview_inputs()):
        assert inputs["auto_passenger"] is True
        assert inputs["passenger_options"] == expected
    settings.save_trade_inputs(settings.load_trade_inputs())
    settings.save_trade_preview_inputs(settings.load_trade_preview_inputs())
    for key in (TRADE_INPUTS_KEY, TRADE_PREVIEW_INPUTS_KEY):
        assert json.loads(store.value(key))["passenger_options"] == expected


def test_passenger_startup_skip_and_preview_explain_current_status():
    occupied = {
        "enabled": True, "status": "skipped", "stop_reason": "cabin_occupied",
        "startup": {"occupied_seats": 14, "seat_capacity": 64, "flyers_remaining": 455},
    }
    state = reduce_workflow_freight_progress(
        None, event(1, "passenger_startup", "skipped", data={"passenger": occupied}),
        expected_cid="attached",
    )
    assert state.state == "running"
    assert state.summary["passenger"] == occupied
    assert "本趟跳过附加客运" in state.preparation_detail
    assert "14 / 64" in freight_passenger_summary_text(occupied)

    preview = {"enabled": True, "status": "skipped", "stop_reason": "live_data_required",
               "max_flyers": 100, "min_trip_revenue": 25000}
    text = freight_passenger_summary_text(preview)
    assert "正式运行时读取客舱和传单库存" in text
    assert "本趟传单上限 100 张" in text and "单次收益下限 25,000" in text
    automatic = freight_passenger_summary_text({**preview, "max_flyers": None})
    assert "本趟传单上限按客运等级自动计算" in automatic
    assert "单次收益下限 25,000" in automatic


def test_progress_updates_attachment_without_replacing_freight_route_or_revision():
    route = [{"from_city": "A", "to_city": "B"}, {"from_city": "B", "to_city": "C"}]
    visits = [{"city_index": i, "city_count": 3, "city_name": name,
               "phases": [{"key": "travel" if i < 2 else "final_sale", "status": "waiting"}]} for i, name in enumerate("ABC")]
    state = reduce_workflow_freight_progress(None, event(1, "planning", data={
        "route": route, "city_visits": visits, "route_revision": 1, "summary": {"expected_profit": 123}}), expected_cid="attached")
    original = deepcopy(state.route)
    passenger = {"target": 150, "consumed": 70, "remaining_target": 80, "inventory": 200,
                 "loaded_destination": {"city_name": "C"}, "expected_revenue": 777}
    update = event(2, "passenger_recruit", city_index=0, data={"route_revision": 1, "passenger": passenger})
    state = reduce_workflow_freight_progress(state, update, expected_cid="attached")
    assert state.route == original and state.route_revision == 1
    assert not state.route_history
    assert state.summary["expected_profit"] == 123
    assert state.summary["passenger"] == passenger
    assert "C" in state.cities[0].phases[0].detail
    basic = reduce_trade_progress(None, update, expected_cid="attached")
    assert basic.summary["passenger"] == passenger
    state = reduce_workflow_freight_progress(state, event(3, "passenger_planning", data={
        "route_revision": 1, "passenger": {"plan": {"trips": [
            {"from_index": 1, "to_index": 2, "from_city": "B", "to_city": "C"}
        ]}}}), expected_cid="attached")
    assert state.route == original and state.route_revision == 1 and not state.route_history
    assert next(p for p in state.cities[0].phases if p.key == "passenger_recruit").state == "completed"
    assert next(p for p in state.cities[1].phases if p.key == "passenger_recruit").state == "waiting"
    assert next(p for p in state.cities[2].phases if p.key == "passenger_settlement").state == "waiting"
    state = reduce_workflow_freight_progress(state, event(4, "passenger_planning", data={
        "route_revision": 1, "passenger": {"plan": {"trips": []}}}), expected_cid="attached")
    assert next(p for p in state.cities[1].phases if p.key == "passenger_recruit").state == "skipped"


def pending_passenger():
    return {"enabled": True, "target": 150, "flyers_used": 0,
            "remaining_target": 150, "inventory": 200,
            "loaded_destination": {"city_name": "C", "state": "submitted_unknown"},
            "requires_manual_completion": True, "stop_reason": "cancelled"}


def test_terminal_framework_evidence_is_read_only_and_run_bound():
    receipt = pending_passenger()
    payload = {"cid": "attached", "status": "cancelled", "detail": {
        "framework_data": {"freight_passenger": receipt}}}
    copy = deepcopy(payload)
    assert extract_freight_passenger_cleanup_evidence(payload, expected_cid="attached") == receipt
    assert extract_freight_passenger_cleanup_evidence(payload, expected_cid="other") == {}
    assert payload == copy


@pytest.mark.parametrize("terminal", ["cancelled", "failed"])
def test_interrupted_passenger_planning_preserves_phases_and_terminal_state(terminal):
    visits = [{"city_index": i, "city_count": 2, "city_name": name,
               "phases": [{"key": "passenger_recruit" if i == 0 else "passenger_settlement",
                           "status": "waiting"}]} for i, name in enumerate("AC")]
    state = reduce_workflow_freight_progress(None, event(1, "planning", data={
        "route": [{"from_city": "A", "to_city": "C"}], "city_visits": visits,
        "route_revision": 1}), expected_cid="attached")
    state = reduce_workflow_freight_progress(state, event(2, "passenger_recruit", "started", city_index=0),
                                            expected_cid="attached")
    snapshot = pending_passenger()
    snapshot["plan"] = {"trips": []}
    state = reduce_workflow_freight_progress(state, event(3, "passenger_planning", terminal,
        data={"passenger": snapshot}), expected_cid="attached")
    assert state.state == terminal
    assert state.cities[0].phases[0].state == terminal
    assert state.cities[1].phases[0].state == "waiting"
    assert state.summary["passenger"] == snapshot
    assert state.route_revision == 1 and not state.route_history
