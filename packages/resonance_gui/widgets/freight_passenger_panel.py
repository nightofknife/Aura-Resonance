"""Edit the user-managed settings for freight passenger service."""
from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QDialog, QDoubleSpinBox, QFormLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from packages.resonance_shared.passenger_parameters import DEFAULT_PASSENGER_SETTINGS, normalize_passenger_settings
from ..trade_catalog import load_passenger_recruitment_city_options
from .freight_city_dialog import FreightCityDialog
from .freight_parameter_widgets import FreightSwitch, parameter_row


_AUTO_FLYER_LIMIT = -1


class FreightPassengerPanel(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._restoring = False
        self._available = True
        self._recruitment_city_options = load_passenger_recruitment_city_options()
        self._eligible_recruitment_city_ids = {city_id for city_id, _ in self._recruitment_city_options}
        self._recruitment_city_ids: list[str] | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.enabled = FreightSwitch("附加客运", self)
        self.enabled.setToolTip("货运开始时读取客运信息。客舱为空时按货运净收益与客运收入合计选路，并遵守传单上限和单批收益下限。")
        parameter_row(outer, "附加客运", self.enabled)
        self.notice = QLabel("固定线路暂不支持附加客运。", self)
        self.notice.setProperty("caption", True)
        outer.addWidget(self.notice)

        self.fields = QWidget(self)
        form = QFormLayout(self.fields)
        form.setContentsMargins(0, 0, 0, 0)
        self.recruitment_cities_button = QPushButton(self.fields)
        self.recruitment_cities_button.setToolTip("仅在勾选的站点揽客。清空后，本次货运跳过揽客。")
        self.recruitment_cities_button.clicked.connect(self._edit_recruitment_cities)
        form.addRow("揽客站点", self.recruitment_cities_button)

        self.max_flyers = QSpinBox(self.fields)
        self.max_flyers.setRange(_AUTO_FLYER_LIMIT, 2_147_483_647)
        self.max_flyers.setSpecialValueText("按客运等级自动计算")
        self.max_flyers.setSuffix(" 张")
        self.max_flyers.setToolTip(
            "派发前按退券后的预计扣券量核对剩余额度，派发后按实际扣券记账。"
            "自动上限按开局客运等级计算。0 张表示本趟跳过揽客。"
        )
        self.min_trip_revenue = QSpinBox(self.fields)
        self.min_trip_revenue.setRange(0, 2_147_483_647)
        self.min_trip_revenue.setToolTip("一批乘客从揽客到结算的预计总收益须达到此值。")
        for field in (self.max_flyers, self.min_trip_revenue):
            field.setGroupSeparatorShown(True)

        self.seat_level = QSpinBox(self.fields)
        self.seat_level.setRange(1, 5)
        self.seat_level.setToolTip("用于估算客运票价和乘客需求，默认 5 级。")
        self.furniture_bonus_bps = QDoubleSpinBox(self.fields)
        self.furniture_bonus_bps.setRange(0, 10_000)
        self.furniture_bonus_bps.setDecimals(2)
        self.furniture_bonus_bps.setSuffix(" %")
        self.furniture_bonus_bps.setToolTip("用于估算客运消费收益的平均家具加成，默认 0%。")
        for label, field in (
            ("本次传单用量上限", self.max_flyers),
            ("单次客运收益下限", self.min_trip_revenue),
            ("硬座等级", self.seat_level),
            ("家具收益加成", self.furniture_bonus_bps),
        ):
            form.addRow(label, field)
            field.valueChanged.connect(self._changed)
        outer.addWidget(self.fields)
        self.enabled.toggled.connect(self._changed)
        self.set_options(False, DEFAULT_PASSENGER_SETTINGS)
        self.set_available(True)

    def _sync_fields(self):
        visible = self._available and self.enabled.isChecked()
        self.fields.setVisible(visible)
        self.fields.setEnabled(visible and self.enabled.isEnabled())

    def _changed(self, *_):
        self._sync_fields()
        if not self._restoring:
            self.changed.emit()

    def _set_recruitment_cities(self, city_ids: list[str] | None) -> None:
        self._recruitment_city_ids = None if city_ids is None else list(city_ids)
        total = len(self._eligible_recruitment_city_ids)
        count = total if city_ids is None else len(self._eligible_recruitment_city_ids.intersection(city_ids))
        text = f"全部 {total} 站" if count == total else f"已选 {count} / {total} 站"
        self.recruitment_cities_button.setText(text)

    def _edit_recruitment_cities(self) -> None:
        eligible = self._eligible_recruitment_city_ids
        current = set(eligible) if self._recruitment_city_ids is None else eligible.intersection(self._recruitment_city_ids)
        dialog = FreightCityDialog(
            self, current, city_options=self._recruitment_city_options,
            title="选择揽客站点", selection_hint="仅在所选站点揽客",
        )
        if dialog.exec() == QDialog.DialogCode.Accepted and self.recruitment_cities_button.isEnabled():
            selected = dialog.selected_city_ids()
            if selected != current:
                ordered = [city_id for city_id, _ in self._recruitment_city_options if city_id in selected]
                self._set_recruitment_cities(None if selected == eligible else ordered)
                self._changed()
        dialog.deleteLater()

    def set_available(self, available: bool, *, busy: bool = False):
        self._available = available
        self.enabled.setEnabled(available and not busy)
        self.notice.setVisible(not available)
        self._sync_fields()

    def set_options(self, enabled: bool, options: Mapping[str, Any] | None):
        values = normalize_passenger_settings(options, migrate_legacy=True)
        self._restoring = True
        try:
            self.enabled.setChecked(bool(enabled))
            self._set_recruitment_cities(values["recruitment_city_ids"])
            max_flyers = values["max_flyers"]
            self.max_flyers.setValue(_AUTO_FLYER_LIMIT if max_flyers is None else max_flyers)
            self.min_trip_revenue.setValue(values["min_trip_revenue"])
            self.seat_level.setValue(values["seat_level"])
            self.furniture_bonus_bps.setValue(values["furniture_bonus_bps"] / 100)
        finally:
            self._restoring = False
        self._sync_fields()

    def collect_options(self) -> dict[str, int | list[str] | None]:
        city_ids = self._recruitment_city_ids
        max_flyers = self.max_flyers.value()
        return {
            "recruitment_city_ids": None if city_ids is None else list(city_ids),
            "max_flyers": None if max_flyers == _AUTO_FLYER_LIMIT else max_flyers,
            "min_trip_revenue": self.min_trip_revenue.value(),
            "seat_level": self.seat_level.value(),
            "furniture_bonus_bps": round(self.furniture_bonus_bps.value() * 100),
        }
