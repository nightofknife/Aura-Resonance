"""Deep-dive task wiring preserves existing entry points and business status."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QSettings
from PySide6.QtWidgets import QApplication, QMessageBox

from packages.resonance_gui.bridge import RunnerBridge, DEEP_DIVE_PLANNED_RUN_PROGRESS_EVENT
from packages.resonance_gui.config_repository import ResonanceConfigRepository
from packages.resonance_gui.logic import (
    PC_CONSCIOUSNESS_DEEP_DIVE_LOOP_TASK_REF,
    PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF,
    PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF,
    PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF,
    PC_GAME_NAME,
)
from packages.resonance_gui.main_window import ResonanceMainWindow


@pytest.fixture
def window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(ResonanceMainWindow, "_wire_bridge", lambda self: None)
    settings = ResonanceConfigRepository(QSettings(str(tmp_path / "deep-dive.ini"), QSettings.IniFormat))
    widget = ResonanceMainWindow(settings=settings, initialize_on_startup=False)
    yield widget
    widget._close_ready = True
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def open_developer(page):
    page.set_available_tasks([{"role": "developer", "task_ref": ref} for ref in (
        PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF, PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF,
    )])
    page.show_developer_tools()


@pytest.mark.parametrize("button_name,task_ref,developer", [
    ("loop_button", PC_CONSCIOUSNESS_DEEP_DIVE_LOOP_TASK_REF, False),
    ("planned_run_button", PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF, False),
    ("scan_button", PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF, True),
    ("plan_button", PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF, True),
])
def test_deep_dive_launch_requires_saved_bridge_setting(window, monkeypatch, button_name, task_ref, developer):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, title, message: warnings.append((title, message)))
    launches = []

    class RecordingRunner:
        def __init__(self):
            self.env_overrides = {}

        def run_task(self, **request):
            launches.append((request, self.env_overrides["AURA_GUI_INPUT_BRIDGE"]))
            return {"status": "queued", "cid": "deep-dive-test"}

    monkeypatch.setattr("packages.resonance_desktop_host.bridge.SubprocessGameRunner", RecordingRunner)
    bridge = RunnerBridge(runner_factory=RecordingRunner, parent=window)
    monkeypatch.setattr(bridge, "_start_polling", lambda: None)
    accepted = []
    bridge.taskDispatched.connect(accepted.append)
    window.requestInputBridgeEnabled.connect(bridge.set_input_bridge_enabled)
    window.requestRunPcTask.connect(bridge.run_pc_task)

    page = window.small_tasks_page
    if developer:
        open_developer(page)
    panel = page.deep_dive_developer_panel if developer else page.consciousness_deep_dive_panel
    button = getattr(panel, button_name)

    button.click()
    assert len(warnings) == 1
    assert "使用桥接输入器" in warnings[0][1]
    assert not launches and not accepted
    assert window._small_task_active_ref == "" and not panel._task_running

    window.settings_page.use_input_bridge.click()
    window.settings_page.save_values()
    warnings.clear()
    button.click()

    assert not warnings
    assert len(launches) == len(accepted) == 1
    assert launches[0][0]["task_ref"] == task_ref
    assert launches[0][1] == "1"
    assert accepted[0]["cid"] == "deep-dive-test"
    assert window._small_task_active_ref == task_ref and panel._task_running


def test_plan_button_dispatches_selected_layout_and_strategy(window):
    window._settings.set_value("game/use_input_bridge", True)
    open_developer(window.small_tasks_page)
    panel = window.small_tasks_page.deep_dive_developer_panel
    panel.plan_strategy_combo.setCurrentIndex(panel.plan_strategy_combo.findData("inspiration"))
    panel.plan_turn_budget_spin.setValue(8)
    panel.plan_layout_edit.setText("chosen-layout.json")
    calls = []
    window.requestRunPcTask.connect(lambda *args: calls.append(args))
    panel.plan_button.click()
    assert len(calls) == 1
    assert calls[0][0] == PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF
    assert calls[0][1] == {"strategy": "inspiration", "turn_budget": 8,
                           "layout_path": "chosen-layout.json", "time_budget_sec": 30}
    assert calls[0][3] == 0.0
    assert panel._task_running and not panel.plan_button.isEnabled()
    # The mocked bridge does not emit the busy transition after dispatch.
    panel.set_runner_busy(True)
    assert panel.cancel_button.isEnabled()


def test_planned_run_uses_its_safety_limit_and_consumes_progress_snapshot(window):
    window._settings.set_value("game/use_input_bridge", True)
    panel = window.small_tasks_page.consciousness_deep_dive_panel
    panel.planned_run_safety_limit_spin.setValue(19)
    panel.run_strategy_combo.setCurrentIndex(panel.run_strategy_combo.findData("speedrun"))
    calls = []
    window.requestRunPcTask.connect(lambda *args: calls.append(args))
    panel.planned_run_button.click()
    assert calls[0][0] == PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF
    assert calls[0][1] == {"strategy": "speedrun", "safety_round_limit": 19,
                            "interval_policy": panel.interval_settings.policy(),
                            "battle_retry_limit": 0, "shop_policy": panel.shop_settings.policy(),
                            "event_option_policy": []}
    assert calls[0][3] == 0.0
    window._active_game_name = PC_GAME_NAME
    window._on_run_updated({"user_data": {"deep_dive_planned_run": {
        "schema": "resonance_pc.deep_dive_planned_run.v1", "phase": "scan_turn",
        "strategy": "speedrun",
        "scan_progress": {"view_index": 2}, "turns_completed": 3}}})
    assert "视角 2/4" in panel.status_label.text()
    assert "速通" in panel.summary_label.text()
    assert "已完成回合：3" in panel.summary_label.text()


@pytest.mark.parametrize("task_ref,field,result,runner_status,expected", [
    (PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF, "deep_dive_plan",
     {"success": True, "status": "solved"}, "success", "success"),
    (PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF, "deep_dive_plan",
     {"success": False, "status": "search_budget_exhausted"}, "success", "error"),
    (PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF, "deep_dive_planned_run",
     {"success": True, "status": "completed", "terminal_reached": False}, "success", "error"),
    (PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF, "deep_dive_planned_run",
     {"success": True, "status": "completed", "terminal_reached": True}, "success", "success"),
    (PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF, "deep_dive_planned_run",
     {"success": True, "status": "completed", "terminal_reached": True}, "cancelled", "error"),
])
def test_task_completion_renders_business_status_and_preserves_runner_cancellation(
        window, task_ref, field, result, runner_status, expected):
    window._active_game_name = PC_GAME_NAME
    window._small_task_active_ref = task_ref
    if field == "deep_dive_plan":
        open_developer(window.small_tasks_page)
        window.small_tasks_page.begin_consciousness_deep_dive_plan()
    else:
        window.small_tasks_page.begin_consciousness_deep_dive_planned_run()
    window._on_task_finished({"status": runner_status, "gui_item": {"task_ref": task_ref, "kind": "pc_task"},
                              "user_data": {field: result}})
    panel = (window.small_tasks_page.deep_dive_developer_panel if field == "deep_dive_plan"
             else window.small_tasks_page.consciousness_deep_dive_panel)
    assert panel.status_label.property("resultState") == expected
    assert not panel._task_running
    assert window._small_task_active_ref == ""
    if runner_status == "cancelled":
        assert "取消" in panel.status_label.text()


def test_planned_run_bridge_ignores_stale_foreign_and_duplicate_events(window):
    bridge = RunnerBridge()
    bridge._current_cid = "current"
    bridge._current_item = {"task_ref": PC_CONSCIOUSNESS_DEEP_DIVE_PLANNED_RUN_TASK_REF}
    events = []
    bridge.deepDivePlannedRunProgress.connect(events.append)

    def event(cid, sequence, schema="resonance_pc.deep_dive_planned_run.v1"):
        return {"name": DEEP_DIVE_PLANNED_RUN_PROGRESS_EVENT,
                "payload": {"cid": cid, "sequence": sequence, "schema": schema, "phase": "scan_turn"}}

    bridge._consume_events([event("foreign", 9), event("current", 1), event("current", 1),
                            event("current", 0), event("current", 2, "wrong"), event("current", 2)])
    assert [row["payload"]["sequence"] for row in events] == [1, 2]
    bridge._current_item = {"task_ref": PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF}
    bridge._consume_events([event("current", 3)])
    assert len(events) == 2
    bridge.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
