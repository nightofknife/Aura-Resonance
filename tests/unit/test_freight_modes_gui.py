"""Two-mode freight form contracts; no game client or runner actions."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QSettings, Qt, QCoreApplication, QEvent
from PySide6.QtWidgets import QAbstractButton, QApplication, QDialog, QDialogButtonBox, QSpinBox

from packages.resonance_gui.config_repository import (
    PC_TRADE_CITY_OPTIONS, ResonanceConfigRepository, TRADE_PREVIEW_REQUEST_KEYS,
)
from packages.resonance_gui.logic import normalize_trade_task_inputs, trade_result_summary
from packages.resonance_gui.widgets.trade_page import TradePage, ProductUnlockDialog
from packages.resonance_gui.widgets.toggle_button import ToggleButton
from packages.resonance_gui.trade_catalog import TradeProduct, TradeProductGroup


@pytest.fixture
def page(tmp_path):
    app = QApplication.instance() or QApplication([])
    repository = ResonanceConfigRepository(QSettings(str(tmp_path / "freight.ini"), QSettings.Format.IniFormat))
    widget = TradePage(repository)
    yield widget
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _edit_city_dialog(button, monkeypatch, edit, result):
    errors = []

    def edit_without_modal_loop(dialog):
        try:
            assert dialog.windowTitle() == "参与城市与最低到达次数"
            edit(dialog)
        except Exception as error:
            errors.append(error)
            return QDialog.DialogCode.Rejected
        return result

    with monkeypatch.context() as scoped:
        scoped.setattr(QDialog, "exec", edit_without_modal_loop)
        button.click()
    if errors:
        raise errors[0]


def test_default_contract(page):
    inputs = page.collect_task_inputs()
    assert inputs["trade_mode"] == "free"
    assert inputs["fatigue_budget"] == 700
    assert inputs["cargo_capacity"] == 750
    assert inputs["book_budget"] == 0
    assert "book_profit_threshold" not in inputs
    assert "book_waste_limit" not in inputs
    assert page.book_waste_limit.value() == 0
    assert page.book_waste_limit.suffix() == ""
    assert inputs["arrival_timeout_seconds"] == 3600
    assert inputs["auto_cape_island_investment"] is True
    assert inputs["cape_island_actions"] == ["invest"]
    assert "cape_island_action" not in inputs
    assert not {"start_city_id", "auto_book", "trade_level", "active_events"} & inputs.keys()


def test_island_actions_persist_while_disabled_and_restore_after_running(page):
    checks = page.cape_island_checks
    checks["collect_income"].setChecked(True)
    checks["collect_garbage"].setChecked(True)
    selected = ["collect_garbage", "collect_income", "invest"]
    assert page.collect_task_inputs()["cape_island_actions"] == selected
    page.auto_cape_island_investment.setChecked(False)
    assert all(not check.isEnabled() for check in checks.values())
    saved = page._settings.load_trade_inputs()
    assert saved["auto_cape_island_investment"] is False
    assert saved["cape_island_actions"] == selected
    page.set_inputs(saved)
    page.auto_cape_island_investment.setChecked(True)
    page.set_busy(True)
    assert all(not check.isEnabled() for check in checks.values())
    page.set_busy(False)
    assert all(check.isEnabled() and check.isChecked() for check in checks.values())
    for check in checks.values():
        check.setChecked(False)
    assert page.collect_task_inputs()["cape_island_actions"] == []
    assert page._settings.load_trade_inputs()["cape_island_actions"] == []
    page.start_city.setCurrentIndex(page.start_city.findData("1"))
    assert "cape_island_actions" not in page.collect_task_inputs(preview=True)


def test_host_keeps_island_action_in_execution_only(tmp_path):
    from packages.resonance_desktop_host.settings import Settings
    from packages.resonance_desktop_host.tasks import freight_inputs
    from packages.resonance_gui.config_repository import TRADE_INPUTS_KEY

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


def test_arrival_dialog_persists_minimum_counts_and_only_dispatches_for_free(page, monkeypatch):
    page._set_available_cities(set(page.selected_city_ids()) - {"9"})

    def set_counts(dialog):
        fields = {field.accessibleName(): field for field in dialog.findChildren(QSpinBox)}
        fields["岚心城最低到达次数"].setValue(2)
        fields["淘金乐园最低到达次数"].setValue(1)
        apply_button = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save)
        assert not apply_button.isEnabled()
        fallback = next(button for button in dialog.findChildren(QAbstractButton)
                        if button.text() == "无法满足到达次数时，按普通跑商规划")
        fallback.setChecked(True)
        assert apply_button.isEnabled()

    _edit_city_dialog(page.arrivals_button, monkeypatch, set_counts, QDialog.DialogCode.Accepted)
    task = page.collect_task_inputs()
    assert task["required_arrivals"] == {"15": 2, "9": 1}
    assert "9" not in task["available_city_ids"] and task["ignore_unmet_arrivals"] is True
    assert page._settings.load_trade_inputs()["required_arrivals"] == task["required_arrivals"]
    assert "岚心城 ≥ 2 次" in page.arrivals_note.text()
    page.restore_inputs(dict(page.collect_ui_state(), trade_mode="fixed", fixed_route_city_ids=["1", "2"]))
    assert page.nonfixed_panel.isHidden()
    assert not {"required_arrivals", "ignore_unmet_arrivals"} & page.collect_task_inputs().keys()
    page.mode_buttons["free"].setChecked(True)
    assert page.collect_task_inputs()["required_arrivals"] == task["required_arrivals"]


def test_all_freight_toggle_buttons_have_hover_explanations(page):
    buttons = page.findChildren(ToggleButton)
    assert buttons
    assert all(button.toolTip().strip() for button in buttons)


@pytest.mark.parametrize("preview", [False, True])
def test_route_summary_and_city_dialog_commit_only_on_apply(page, preview, monkeypatch):
    widget = TradePage(page._settings, preview_mode=True) if preview else page
    widget.resize(1440, 1000)
    widget.show()
    QApplication.processEvents()
    assert widget.cities_button.text() == "选择城市"
    assert "20 / 21" in widget.cities_note.text()
    assert widget.end_city_note.text() == "由程序自动选择"
    assert widget.arrivals_note.text() == "不限"
    city_top = widget.cities_button.mapTo(widget.parameter_panel, QPoint()).y()
    for control in (widget.fatigue_budget, widget.cargo_capacity):
        assert control.mapTo(widget.parameter_panel, QPoint()).y() < city_top
    before = widget.selected_city_ids()
    observed_drafts = []

    def edit_cities(dialog):
        city_name = dict(PC_TRADE_CITY_OPTIONS)["1"]
        checkbox = next(button for button in dialog.findChildren(QAbstractButton)
                        if button.accessibleName() == f"{city_name}参与规划")
        checkbox.click()
        observed_drafts.append(widget.selected_city_ids())

    _edit_city_dialog(widget.cities_button, monkeypatch, edit_cities, QDialog.DialogCode.Rejected)
    assert widget.selected_city_ids() == before
    _edit_city_dialog(widget.cities_button, monkeypatch, edit_cities, QDialog.DialogCode.Accepted)
    assert observed_drafts == [before, before]
    assert "19 / 21" in widget.cities_note.text()
    assert widget.selected_city_ids() == [city for city in before if city != "1"]
    if preview:
        widget.close()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("key,value", [("fatigue_budget", True), ("cargo_capacity", 1.5),
                                        ("book_budget", -1), ("book_budget", False),
                                        ("book_waste_limit", -1), ("book_waste_limit", True), ("book_waste_limit", 1.5),
                                        ("negotiation_max_attempts", 2.5)])
def test_restore_rejects_noninteger_resource_inputs(page, key, value):
    with pytest.raises(ValueError):
        page.restore_inputs({key: value})


def test_book_limit_unlimited_and_restore(page):
    page.book_budget.setValue(17)
    page.book_usage.setCurrentIndex(page.book_usage.findData("finite"))
    assert page.collect_task_inputs()["book_budget"] == 17
    page.book_usage.setCurrentIndex(page.book_usage.findData("unlimited"))
    assert page.collect_task_inputs()["book_budget"] is None
    assert not page.book_budget.isVisibleTo(page.parameter_panel)
    state = page.collect_ui_state()
    page._settings.save_trade_inputs(state)
    loaded = page._settings.load_trade_inputs()
    assert loaded["book_budget"] is None
    assert loaded["finite_book_budget"] == 17
    page.restore_inputs(loaded)
    page.book_usage.setCurrentIndex(page.book_usage.findData("finite"))
    assert page.book_budget.value() == 17
    page.book_usage.setCurrentIndex(page.book_usage.findData("none"))
    assert page.collect_task_inputs()["book_budget"] == 0
    assert page.book_budget.value() == 17


def test_money_uses_four_decimals_and_decimal_conversion(page):
    page.book_usage.setCurrentIndex(page.book_usage.findData("unlimited"))
    page.book_profit_threshold.setValue(50.0001)
    assert page.collect_task_inputs()["book_profit_threshold"] == 500001
    page.mode_buttons["free"].setChecked(True)
    page.target_profit_enabled.setChecked(True)
    with pytest.raises(ValueError, match="正的预计收益目标"):
        page.collect_task_inputs()
    page.target_profit.setValue(123.4567)
    assert page.collect_task_inputs()["target_profit"] == 1234567
    page.target_profit_enabled.setChecked(False)
    assert "target_profit" not in page.collect_task_inputs()
    page.mode_buttons["free"].setChecked(True)
    page.target_profit_enabled.setChecked(True)
    assert page.collect_task_inputs()["target_profit"] == 1234567


def test_fill_does_not_force_negotiation_and_preferences_survive_mode_switch(page):
    page.book_usage.setCurrentIndex(page.book_usage.findData("unlimited"))
    page.book_policy.setCurrentIndex(page.book_policy.findData("fill"))
    page.negotiation_policy.setCurrentIndex(page.negotiation_policy.findData("disabled"))
    inputs = page.collect_task_inputs()
    assert inputs["book_policy"] == "fill"
    assert inputs["book_waste_limit"] == 0
    assert "book_profit_threshold" not in inputs
    assert inputs["negotiation_policy"] == "disabled"
    assert page.book_policy.currentText() == "优先满仓"
    assert page.book_policy.isEnabled()
    page.mode_buttons["fixed"].setChecked(True)
    page.mode_buttons["free"].setChecked(True)
    assert page.book_policy.currentData() == "fill"
    assert page.negotiation_policy.currentData() == "disabled"


def test_fixed_route_retains_repeats_and_excludes_other_mode_fields(page):
    page.mode_buttons["fixed"].setChecked(True)
    with pytest.raises(ValueError, match="至少"):
        page.collect_task_inputs()
    for city in ("1", "2", "1", "3"):
        page.add_route_city(city)
    item = page.fixed_route.takeItem(3)
    page.fixed_route.insertItem(1, item)
    inputs = page.collect_task_inputs()
    assert inputs["fixed_route_city_ids"] == ["1", "3", "2", "1"]
    assert inputs["reposition_to_route"] is False
    assert not {"available_city_ids", "required_end_city_ids", "target_profit", "fixed_route_repeat_count"} & inputs.keys()
    page.start_city.setCurrentIndex(page.start_city.findData("11"))
    assert page.collect_task_inputs(preview=True)["start_city_id"] == "11"
    assert "start_city_id" not in page.collect_task_inputs()


def test_multiple_endpoints_and_preview_run_share_parameters(page):
    page._set_end_city_selection({"1", "11"})
    page.negotiation_max_attempts.setValue(3)
    page.start_city.setCurrentIndex(page.start_city.findData("1"))
    page.market_proxy_mode.setCurrentIndex(page.market_proxy_mode.findData("manual"))
    page.market_proxy_port.setText("7890")
    assert page.market_source_mode.currentData() == "automatic"
    page.market_source_mode.setCurrentIndex(page.market_source_mode.findData("mirror"))
    page.reload_market_proxy()
    run = page.collect_task_inputs()
    preview = page.collect_task_inputs(preview=True)
    assert run["required_end_city_ids"] == ["1", "11"]
    assert preview.pop("start_city_id") == "1"
    assert preview["market_proxy_mode"] == "manual"
    assert preview["market_proxy_port"] == 7890
    assert preview["market_source_mode"] == "mirror"
    assert preview["negotiation_max_attempts"] == run["negotiation_max_attempts"] == 3
    assert preview == {key: value for key, value in run.items() if key in TRADE_PREVIEW_REQUEST_KEYS}


def test_normalization_preserves_null_and_drops_only_ui_and_inapplicable_fields():
    inputs = {"trade_mode": "fixed", "book_budget": None, "auto_book": True,
              "available_city_ids": ["1", "2"], "required_end_city_ids": ["1"],
              "target_profit": 1, "fixed_route_city_ids": ["1", "2", "1"]}
    out = normalize_trade_task_inputs(inputs)
    assert out == {"trade_mode": "fixed", "book_budget": None,
                   "fixed_route_city_ids": ["1", "2", "1"]}
    assert inputs["auto_book"] is True


def test_result_distinguishes_plan_actual_reposition_and_error(page):
    page._render_result({"status": "planned", "trade_mode": "free", "planning_status": "target_unreachable",
                         "expected_profit": 500, "expected_fatigue_used": 20,
                         "reposition": {"expected_fatigue": 5}, "actual_profit": None,
                         "error": {"code": "target_unreachable", "message": "预算不足"}})
    assert page.result_values["actual_profit"].text() == "未知"
    assert page.result_values["reposition_fatigue"].text() == "5"
    assert page.result_values["planning_status"].text() == "目标不可达"
    assert "预算不足" in page.reason_label.text()


def test_new_result_fields_survive_summary_projection():
    result = {"status": "planned", "trade_mode": "fixed", "planning_status": "ok",
              "reposition": {"expected_fatigue": 5}, "book_budget": None,
              "actual_profit": None, "target_reached": False,
              "error": {"code": "new_backend_code", "message": "详细原因"}}
    summary = trade_result_summary(result)
    for field in ("trade_mode", "planning_status", "reposition", "book_budget", "actual_profit", "target_reached", "error"):
        assert summary[field] == result[field]


def test_legacy_auto_book_does_not_enable_unlimited_books(page):
    page._settings.save_trade_inputs({"auto_book": True, "book_budget": 17})
    state = page._settings.load_trade_inputs()
    assert state["books_enabled"] is True
    assert state["books_unlimited"] is False
    assert state["finite_book_budget"] == 17
    assert state["book_budget"] == 17
    assert "auto_book" not in state
    page.restore_inputs(state)
    assert page.collect_task_inputs()["book_budget"] == 17


def test_inactive_mode_state_persists_and_restores(page):
    page.book_budget.setValue(13)
    page.add_route_city("1")
    page.add_route_city("2")
    page.target_profit.setValue(25.0001)
    page.save_ui_state()
    page.restore_inputs(page._settings.load_trade_inputs())
    page.mode_buttons["fixed"].setChecked(True)
    assert page.collect_task_inputs()["fixed_route_city_ids"] == ["1", "2"]
    page.mode_buttons["free"].setChecked(True)
    page.target_profit_enabled.setChecked(True)
    assert page.collect_task_inputs()["target_profit"] == 250001
    assert page.book_budget.value() == 13


def test_product_unlock_buttons_sync_shared_products_and_city_counts(page):
    groups = (TradeProductGroup("1", "甲城", (TradeProduct("x", "共享货物"), TradeProduct("y", "甲城货物"))),
              TradeProductGroup("2", "乙城", (TradeProduct("x", "共享货物"), TradeProduct("z", "乙城货物"))))
    dialog = ProductUnlockDialog(groups, set())
    assert dialog.unlocked_product_ids() == set()
    for items in dialog._items_by_product_id.values():
        for item in items:
            assert not item.flags() & Qt.ItemFlag.ItemIsUserCheckable
            assert isinstance(dialog.tree.itemWidget(item, 1), ToggleButton)
    dialog._buttons_by_product_id["x"][0].setChecked(True)
    assert dialog.unlocked_product_ids() == {"x"}
    assert all(button.isChecked() for button in dialog._buttons_by_product_id["x"])
    assert dialog._city_items[0].text(2) == "1/2"
    dialog._city_buttons["2"].setChecked(True)
    assert dialog.unlocked_product_ids() == {"x", "z"}
    dialog._set_all_products(True)
    assert dialog.unlocked_product_ids() == {"x", "y", "z"}
    dialog._set_all_products(False)
    assert dialog.unlocked_product_ids() == set()
    dialog.search.setText("甲城货物")
    assert dialog._city_items[1].isHidden()
    assert not dialog._city_items[0].isHidden()
    dialog.close()
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
