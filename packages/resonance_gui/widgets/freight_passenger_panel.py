"""Edit the user-managed settings for freight passenger service."""
from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QDoubleSpinBox, QFormLayout, QLabel, QSpinBox, QVBoxLayout, QWidget

from packages.resonance_shared.passenger_parameters import DEFAULT_PASSENGER_SETTINGS, normalize_passenger_settings
from .freight_parameter_widgets import FreightSwitch, parameter_row


class FreightPassengerPanel(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._restoring = False
        self._available = True
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.enabled = FreightSwitch("附加客运", self)
        self.enabled.setToolTip("货运开始时读取客运信息。客舱为空时才安排本趟揽客。")
        parameter_row(outer, "附加客运", self.enabled)
        self.notice = QLabel("固定线路暂不支持附加客运。", self)
        self.notice.setProperty("caption", True)
        outer.addWidget(self.notice)

        self.fields = QWidget(self)
        form = QFormLayout(self.fields)
        form.setContentsMargins(0, 0, 0, 0)
        self.max_flyers = QSpinBox(self.fields)
        self.max_flyers.setSuffix(" 张")
        self.max_flyers.setToolTip("整趟累计用量上限。每站按最大用量招募，超出剩余额度就跳过。0 张表示本趟跳过揽客。")
        self.min_trip_revenue = QSpinBox(self.fields)
        self.min_trip_revenue.setToolTip("一批乘客从揽客到结算的预计总收益须达到此值。")
        for field in (self.max_flyers, self.min_trip_revenue):
            field.setRange(0, 2_147_483_647)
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
            self.max_flyers.setValue(values["max_flyers"])
            self.min_trip_revenue.setValue(values["min_trip_revenue"])
            self.seat_level.setValue(values["seat_level"])
            self.furniture_bonus_bps.setValue(values["furniture_bonus_bps"] / 100)
        finally:
            self._restoring = False
        self._sync_fields()

    def collect_options(self) -> dict[str, int]:
        return {
            "max_flyers": self.max_flyers.value(),
            "min_trip_revenue": self.min_trip_revenue.value(),
            "seat_level": self.seat_level.value(),
            "furniture_bonus_bps": round(self.furniture_bonus_bps.value() * 100),
        }
