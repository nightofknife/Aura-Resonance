"""Attached passenger UI persists drafts and leaves freight dispatch independent."""
from __future__ import annotations

import json
import os
from copy import deepcopy

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QDialog, QFormLayout

from packages.resonance_gui.config_repository import (
    TRADE_INPUTS_KEY, TRADE_PREVIEW_INPUTS_KEY, ResonanceConfigRepository,
)
from packages.resonance_gui.logic import (
    PC_GAME_NAME, TRADE_PROGRESS_EVENT, TRADE_PROGRESS_SCHEMA, normalize_trade_task_inputs,
    reduce_trade_progress, reduce_workflow_freight_progress,
    freight_passenger_summary_text, trade_result_summary,
    extract_freight_passenger_cleanup_evidence,
)
from packages.resonance_gui.trade_catalog import load_passenger_recruitment_city_options
from packages.resonance_gui.widgets.freight_city_dialog import FreightCityDialog
from packages.resonance_gui.widgets.trade_page import TradePage
from tests.unit.test_workflow_recovery_refresh import window


@pytest.fixture
def page(tmp_path):
    app = QApplication.instance() or QApplication([])
    repository = ResonanceConfigRepository(QSettings(str(tmp_path / "attached.ini"), QSettings.IniFormat))
    widget = TradePage(repository)
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def event(sequence, stage, state="completed", **kwargs):
    return {"name": TRADE_PROGRESS_EVENT, "payload": {
        "schema": TRADE_PROGRESS_SCHEMA, "cid": "attached", "sequence": sequence,
        "stage": stage, "state": state, **kwargs,
    }}


def test_passenger_inputs_and_draft_round_trip(page):
    panel = page.passenger_panel
    assert not page.auto_passenger.isChecked()
    assert page.collect_task_inputs()["auto_passenger"] is False
    page.auto_passenger.setChecked(True)
    assert not page._form_error()
    assert panel.collect_options() == {
        "max_flyers": 0, "min_trip_revenue": 0, "seat_level": 5, "furniture_bonus_bps": 0,
        "recruitment_city_ids": None,
    }
    form = panel.fields.layout()
    assert [form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget().text()
            for row in range(form.rowCount())] == [
        "揽客站点", "本次传单用量上限", "单次客运收益下限", "硬座等级", "家具收益加成",
    ]

    panel.max_flyers.setValue(91)
    panel.min_trip_revenue.setValue(21000)
    panel.seat_level.setValue(3)
    panel.furniture_bonus_bps.setValue(5.25)
    expected = {
        "max_flyers": 91, "min_trip_revenue": 21000, "seat_level": 3, "furniture_bonus_bps": 525,
        "recruitment_city_ids": None,
    }
    assert page.collect_task_inputs()["passenger_options"] == expected
    page.save_ui_state()
    draft = page._settings.load_trade_inputs()
    assert draft["auto_passenger"] is True
    assert draft["passenger_options"] == expected
    panel.seat_level.setValue(1)
    panel.furniture_bonus_bps.setValue(0)
    page.set_inputs(draft)
    assert panel.seat_level.value() == 3
    assert panel.furniture_bonus_bps.value() == pytest.approx(5.25)
    assert page.collect_task_inputs()["passenger_options"] == expected


def test_fixed_mode_disables_attached_without_erasing_free_draft(page):
    page.passenger_panel.set_options(True, {
        "max_flyers": 128, "seat_level": 4, "recruitment_city_ids": ["11"],
    })
    page.mode_buttons["fixed"].setChecked(True)
    page.add_route_city("1")
    page.add_route_city("2")
    assert not page.auto_passenger.isEnabled()
    assert page.collect_task_inputs()["auto_passenger"] is False
    assert page.collect_ui_state()["auto_passenger"] is True
    page.save_ui_state()
    page.set_inputs(page._settings.load_trade_inputs())
    assert page.auto_passenger.isChecked()
    page.mode_buttons["free"].setChecked(True)
    assert page.auto_passenger.isEnabled()
    assert page.collect_task_inputs()["auto_passenger"] is True
    assert page.passenger_panel.max_flyers.value() == 128
    assert page.passenger_panel.seat_level.value() == 4
    assert page.collect_task_inputs()["passenger_options"]["recruitment_city_ids"] == ["11"]
    with pytest.raises(ValueError, match="固定线路"):
        normalize_trade_task_inputs({"trade_mode": "fixed", "auto_passenger": True,
                                    "passenger_options": {"max_flyers": 128}})


@pytest.mark.parametrize("old_limit, city_ids, new_limit", [
    (0, None, None), (91, ["11"], 91), (91, [], 91),
])
def test_legacy_settings_migrate_limits_and_keep_manual_inputs(tmp_path, old_limit, city_ids, new_limit):
    store = QSettings(str(tmp_path / "legacy.ini"), QSettings.IniFormat)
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


def test_legacy_auto_flyer_limit_restores_and_round_trips_separately_from_manual_zero(page):
    settings = page._settings
    settings.set_value(TRADE_INPUTS_KEY, json.dumps({
        "auto_passenger": True, "passenger_options": {"flyer_target": 0},
    }))
    page.set_inputs(settings.load_trade_inputs())
    spin = page.passenger_panel.max_flyers
    assert spin.text() == "按客运等级自动计算"
    assert page.collect_task_inputs()["passenger_options"]["max_flyers"] is None
    page.save_ui_state()
    assert json.loads(settings.value(TRADE_INPUTS_KEY))["passenger_options"]["max_flyers"] is None

    spin.setValue(0)
    assert spin.text() == "0 张"
    assert page.collect_task_inputs()["passenger_options"]["max_flyers"] == 0
    page.save_ui_state()
    page.set_inputs(settings.load_trade_inputs())
    assert spin.value() == 0
    assert page.collect_task_inputs()["passenger_options"]["max_flyers"] == 0


def test_recruitment_city_dialog_persists_edits_without_changing_freight_cities(page, monkeypatch):
    panel = page.passenger_panel
    page.auto_passenger.setChecked(True)
    freight_cities = page.selected_city_ids()

    def choose_cape_city(dialog):
        assert dialog.selected_city_ids() == dialog.city_buttons.keys()
        assert "17" not in dialog.city_buttons
        assert "7" in dialog.city_buttons
        dialog._set_all(False)
        dialog.city_buttons["11"].setChecked(True)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(FreightCityDialog, "exec", choose_cape_city)
    panel.recruitment_cities_button.click()
    page.save_ui_state()
    page.set_inputs(page._settings.load_trade_inputs())
    assert page.collect_task_inputs()["passenger_options"]["recruitment_city_ids"] == ["11"]

    def clear_selection(dialog):
        assert dialog.selected_city_ids() == {"11"}
        dialog._set_all(False)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(FreightCityDialog, "exec", clear_selection)
    panel.recruitment_cities_button.click()
    page.save_ui_state()
    page.set_inputs(page._settings.load_trade_inputs())
    assert page.collect_task_inputs()["passenger_options"]["recruitment_city_ids"] == []
    assert page.selected_city_ids() == freight_cities


def test_restoring_explicit_all_stations_keeps_the_list(page, monkeypatch):
    panel = page.passenger_panel
    saved = [city_id for city_id, _ in load_passenger_recruitment_city_options()]
    panel.set_options(True, {"recruitment_city_ids": saved})

    def leave_selection_unchanged(dialog):
        assert dialog.selected_city_ids() == set(saved)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(FreightCityDialog, "exec", leave_selection_unchanged)
    panel.recruitment_cities_button.click()
    assert panel.collect_options()["recruitment_city_ids"] == saved


def test_preview_keeps_attachment_inputs_independent_of_normal_freight(tmp_path):
    app = QApplication.instance() or QApplication([])
    settings = ResonanceConfigRepository(QSettings(str(tmp_path / "preview.ini"), QSettings.IniFormat))
    assert settings.load_trade_inputs()["auto_passenger"] is False
    widget = TradePage(settings, preview_mode=True)
    try:
        expected = {
            "max_flyers": 100, "min_trip_revenue": 25000, "seat_level": 3, "furniture_bonus_bps": 125,
            "recruitment_city_ids": ["11"],
        }
        widget.passenger_panel.set_options(True, expected)
        widget.start_city.setCurrentIndex(widget.start_city.findData("1"))
        snapshot = widget.collect_task_inputs(preview=True)
        assert snapshot["auto_passenger"] is True
        assert snapshot["passenger_options"] == expected
        assert "auto_trailer" not in snapshot
        widget.save_ui_state()
        assert settings.load_trade_preview_inputs()["passenger_options"] == expected
        assert settings.load_trade_inputs()["auto_passenger"] is False
        assert settings.load_trade_inputs()["passenger_options"] == {
            "max_flyers": 0, "min_trip_revenue": 0, "seat_level": 5, "furniture_bonus_bps": 0,
            "recruitment_city_ids": None,
        }
    finally:
        widget.close()
        app.processEvents()


def test_workflow_keeps_attached_passenger_on_freight_without_budget_reallocation(window, monkeypatch):
    panel = window.trade_page.passenger_panel
    expected = {
        "max_flyers": 100, "min_trip_revenue": 25000, "seat_level": 3, "furniture_bonus_bps": 125,
        "recruitment_city_ids": ["11"],
    }
    panel.set_options(True, expected)
    window.trade_page.fatigue_budget.setValue(701)
    for key, check in window.workflow_page._task_checks.items():
        check.setChecked(key == "trade")
    monkeypatch.setattr(window, "_dispatch_next_workflow_task", lambda: None)
    window._start_workflow()
    assert [row["dispatch"] for row in window._workflow_pending] == ["trade"]
    inputs = window._workflow_pending[0]["inputs"]
    assert inputs["fatigue_budget"] == 701 and inputs["auto_passenger"] is True
    assert inputs["passenger_options"] == expected
    assert "passenger" not in window.workflow_page._task_checks
    panel.seat_level.setValue(5)
    panel.furniture_bonus_bps.setValue(0)
    assert inputs["passenger_options"] == expected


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


def test_workflow_can_render_joint_income_from_the_terminal_result(window):
    workflow = window.workflow_page
    workflow.update_freight_market_result({"expected_profit": 0, "expected_passenger_revenue": 700,
                                          "expected_combined_profit": 700, "passenger": {"expected_revenue": 700}})
    assert workflow.runtime_plan_profit_caption.text() == "预计货运净收益"
    assert workflow.runtime_plan_values["expected_profit"].text() == "0"
    assert "预计客运收入 700" in workflow.runtime_passenger_summary.text()
    assert "预计合计 700" in workflow.runtime_passenger_summary.text()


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


def test_summary_keeps_unknown_revenue_and_freight_profit_separate(page):
    passenger = {"target": 150, "consumed": 100, "remaining_target": 50, "inventory": 0,
                 "expected_revenue": 500, "ticket_revenue": None, "extra_revenue": 200,
                 "total_revenue": None, "stop_reason": "route_exhausted"}
    summary = trade_result_summary({"status": "completed", "expected_profit": 1000, "passenger": passenger,
                                    "expected_passenger_revenue": 500, "expected_combined_profit": 1500})
    assert summary["passenger"] == passenger
    text = freight_passenger_summary_text(passenger)
    assert "未知" in text and "货运行程已结束" in text
    page._render_result(summary)
    assert page.result_values["expected_profit"].text() == "1,000"
    assert "500" in page.passenger_summary_label.text()
    assert "预计合计 1,500" in page.passenger_summary_label.text()

    passenger['revenue_reading_enabled'] = False
    text = freight_passenger_summary_text(passenger)
    assert '已结算票款' not in text and '额外收入' not in text
    assert '客运预计收入 500' in text


def pending_passenger():
    return {"enabled": True, "target": 150, "flyers_used": 0,
            "remaining_target": 150, "inventory": 200,
            "loaded_destination": {"city_name": "C", "state": "submitted_unknown"},
            "requires_manual_completion": True, "stop_reason": "cancelled"}


def test_cancel_and_empty_terminal_preserve_pending_passenger_evidence(page):
    page._current_cid = "attached"
    page.apply_progress(event(1, "passenger_recruit", "cancelled", data={"passenger": pending_passenger()}))
    page.cancel_requested({})
    assert "可能已载客" in page.stage_detail.text() and "C" in page.stage_detail.text()
    page.finish_run({"cid": "attached", "status": "cancelled"})
    assert page._current_plan["passenger"]["loaded_destination"]["state"] == "submitted_unknown"
    assert "需要人工" in page.passenger_summary_label.text()
    assert "勿重复揽客" in page.stage_detail.text()
    # An explicit fresh receipt that confirmed settlement replaces old uncertainty.
    settled = {"enabled": True, "loaded_destination": None, "requires_manual_completion": False,
               "flyers_used": 70, "stop_reason": "target_met"}
    page.finish_run({"cid": "attached", "status": "cancelled", "passenger": settled})
    assert page._current_plan["passenger"] == settled
    assert "可能已载客" not in page.passenger_summary_label.text()


def test_terminal_framework_evidence_is_read_only_and_run_bound():
    receipt = pending_passenger()
    payload = {"cid": "attached", "status": "cancelled", "detail": {
        "framework_data": {"freight_passenger": receipt}}}
    copy = deepcopy(payload)
    assert extract_freight_passenger_cleanup_evidence(payload, expected_cid="attached") == receipt
    assert extract_freight_passenger_cleanup_evidence(payload, expected_cid="other") == {}
    assert payload == copy


def test_workflow_accepts_pending_receipt_while_stopping(window):
    workflow = window.workflow_page
    workflow._busy = True
    workflow._freight_progress.cid = "attached"
    workflow.set_stopping()
    workflow.apply_progress_event("trade", event(1, "passenger_recruit", "cancelled", data={
        "passenger": pending_passenger()}))
    assert workflow._freight_progress.summary["passenger"]["requires_manual_completion"] is True
    assert "可能已载客" in workflow.current_operation_label.text()
    workflow.finish_workflow(success=False, message="执行端已停止")
    assert "C" in workflow.current_operation_label.text() and "需要人工" in workflow.current_operation_label.text()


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


def test_workflow_terminal_framework_receipt_keeps_manual_completion_warning(window):
    window._active_game_name = PC_GAME_NAME
    window._active_kind = "trade_run"
    window._workflow_active = True
    window._workflow_stopping = True
    window._workflow_current = {"step": "trade", "dispatch": "trade", "inputs": {}}
    window.workflow_page.begin_workflow(["trade"], {})
    window.workflow_page.set_stopping()
    window.trade_page._current_cid = "attached"
    window._on_task_finished({"cid": "attached", "status": "cancelled", "detail": {
        "framework_data": {"freight_passenger": pending_passenger()}}})
    assert window.workflow_page._freight_progress.summary["passenger"] == pending_passenger()
    window._on_busy_changed(False)
    text = window.workflow_page.current_operation_label.text()
    assert "可能已载客" in text and "C" in text and "需要人工" in text
