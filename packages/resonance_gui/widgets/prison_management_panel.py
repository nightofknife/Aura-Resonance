"""Goal and stock controls for a scheduled visit from the train main screen."""
import json

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QHeaderView, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QSpinBox, QStackedWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from packages.resonance_shared.prison_management import normalize_prison_management, normalize_prison_stages, prison_order_products


STAGE_OPTIONS = {
    "capture": ("限额抓捕", {"route_id": "", "max_sweeps": 1, "warrant_budget": 1}),
    "inspect_people": ("检查人员", {}), "admit": ("办理囚犯入住", {}),
    "facility": ("设施巡检与建设", {"room_name": "财务中心", "operation": "inspect"}),
    "procurement": ("原料采购", {"target_products": [], "max_starts": 0, "max_claims": 0}),
    "maintain_raw": ("维护四间原料车间", {}),
    "collect_raw": ("领取原料", {"room_name": "植物纤维原料车间"}),
    "staff": ("成品车间补人", {"room_name": "1号生产车间"}), "collect_products": ("领取成品", {}),
    "schedule": ("安排成品生产", {"room_name": "1号生产车间", "recipe": "", "duration_hours": 8}),
    "verify_production": ("核对开工工位", {"room_name": "1号生产车间", "recipe": "牛仔裤", "duration_hours": 2,
                                    "slots": [{"row": 1, "column": 1}]}),
    "read_orders": ("查看普通订单", {}),
    "deliver_orders": ("交付普通订单", {"allowed_products": [], "reserve_quantities": {}, "max_deliveries": 1}),
    "weekly_orders": ("管理周订单", {"target_products": [], "accept_orders": False, "deliver_batches": 0, "claim_rewards": False}),
    "inventory": ("盘点可见成品", {}), "withdraw": ("成品取货到列车", {"goods": [], "quantity_threshold": 1}),
}


class PrisonManagementPanel(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.addWidget(QLabel("从列车主界面进入整顿中心，结束后返回主界面。", self))
        self.mode = QComboBox(self)
        self.mode.addItem("日常经营目标", "management")
        self.mode.addItem("自定义环节", "custom")
        self.mode.setAccessibleName("经营模式")
        mode_row = QFormLayout()
        mode_row.addRow("经营模式", self.mode)
        root.addLayout(mode_row)
        pages = QStackedWidget(self)
        root.addWidget(pages, 1)
        daily = QWidget(pages)
        pages.addWidget(daily)
        layout = QVBoxLayout(daily)
        self.goals = {key: QCheckBox(text, self) for key, text in (
            ("collect_products", "收取生产车间成品"), ("read_orders", "查看普通订单"),
            ("inventory", "读取当前可见库存"))}
        for check in self.goals.values():
            layout.addWidget(check)
            check.toggled.connect(lambda _: self.changed.emit())
        self.limit = QSpinBox(self)
        self.limit.setRange(0, 100)
        self.limit.setSpecialValueText("不交付")
        self.limit.valueChanged.connect(lambda _: self.changed.emit())
        form = QFormLayout()
        form.addRow("本轮最多交付的普通订单数", self.limit)
        layout.addLayout(form)
        layout.addWidget(QLabel("勾选允许交付的商品，并填写交付后要保留的数量。", self))
        self.products = QTableWidget(0, 2, self)
        self.products.setHorizontalHeaderLabels(["允许交付", "保留量"])
        self.products.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.products.verticalHeader().hide()
        self.products.itemChanged.connect(lambda _: self.changed.emit())
        layout.addWidget(self.products)
        custom = QWidget(pages)
        pages.addWidget(custom)
        stages_layout = QVBoxLayout(custom)
        chooser = QHBoxLayout()
        self.operation = QComboBox(custom)
        for key, (title, _) in STAGE_OPTIONS.items():
            self.operation.addItem(title, key)
        chooser.addWidget(self.operation)
        self.add_stage = QPushButton("加入执行顺序", custom)
        self.add_stage.clicked.connect(self._append_stage)
        chooser.addWidget(self.add_stage)
        stages_layout.addLayout(chooser)
        stages_layout.addWidget(QLabel("按列表顺序执行。可修改环节参数、移动或删除整项。", custom))
        self.stages_editor = QPlainTextEdit(custom)
        self.stages_editor.setAccessibleName("监狱经营执行顺序与参数")
        stages_layout.addWidget(self.stages_editor)
        self.custom_note = QLabel("", custom)
        stages_layout.addWidget(self.custom_note)
        self.stages_editor.textChanged.connect(self.custom_note.clear)
        self.mode.currentIndexChanged.connect(pages.setCurrentIndex)
        self.mode.currentIndexChanged.connect(lambda _: self.changed.emit())
        self.stages_editor.textChanged.connect(self.changed.emit)

    def _json_stages(self):
        def unique_object(pairs):
            fields = {}
            for key, value in pairs:
                if key in fields:
                    raise ValueError(f"自定义经营环节中有重复字段：{key}")
                fields[key] = value
            return fields

        try:
            value = json.loads(self.stages_editor.toPlainText(), object_pairs_hook=unique_object)
        except json.JSONDecodeError as error:
            raise ValueError("请检查自定义经营环节的 JSON 格式。") from error
        if not isinstance(value, list):
            raise ValueError("自定义经营环节必须为 JSON 数组。")
        return value

    def _append_stage(self):
        try:
            value = self._json_stages()
        except ValueError as error:
            self.custom_note.setText(str(error))
            return
        key = self.operation.currentData()
        sample = STAGE_OPTIONS[key][1]
        stage = {"operation": key, **({"inputs": sample} if sample else {})}
        value.insert(0 if key == "capture" else len(value), stage)
        self.stages_editor.setPlainText(json.dumps(value, ensure_ascii=False, indent=2))
        self.custom_note.clear()

    def load(self, saved):
        with QSignalBlocker(self):
            self._set_fields(saved["prison_management"])
            self.mode.setCurrentIndex(self.mode.findData(saved["prison_mode"]))
            self.stages_editor.setPlainText(json.dumps(saved["prison_stages"], ensure_ascii=False, indent=2))

    def task_inputs(self):
        if self.mode.currentData() == "custom":
            return {"start_page": "main", "stages": normalize_prison_stages(self._json_stages())}
        return {"start_page": "main", "management": self.management()}

    def settings_patch(self):
        mode = self.mode.currentData()
        patch = {"prison_mode": mode}
        try:
            patch["prison_management"] = self.management()
        except ValueError:
            if mode == "management":
                raise
        try:
            patch["prison_stages"] = normalize_prison_stages(self._json_stages(), allow_empty=mode != "custom")
        except ValueError:
            if mode == "custom":
                raise
        return patch

    def _set_fields(self, policy):
        products = self.products
        for key, check in self.goals.items():
            check.setChecked(policy[key])
        self.limit.setValue(policy["max_deliveries"])
        names = prison_order_products()
        products.setRowCount(len(names))
        for row, name in enumerate(names):
            item = QTableWidgetItem(name)
            item.setFlags((item.flags() | Qt.ItemFlag.ItemIsUserCheckable) & ~Qt.ItemFlag.ItemIsEditable)
            item.setCheckState(Qt.CheckState.Checked if name in policy["allowed_products"] else Qt.CheckState.Unchecked)
            products.setItem(row, 0, item)
            products.setItem(row, 1, QTableWidgetItem(str(policy["reserve_quantities"].get(name, 0))))

    def management(self):
        allowed, reserves = [], {}
        for row in range(self.products.rowCount()):
            product = self.products.item(row, 0)
            name = product.text()
            if product.checkState() == Qt.CheckState.Checked:
                allowed.append(name)
            value = self.products.item(row, 1).text().strip()
            if not value.isdecimal():
                raise ValueError(f"{name}的保留量必须为非负整数。")
            if int(value):
                reserves[name] = int(value)
        return normalize_prison_management({
            **{key: check.isChecked() for key, check in self.goals.items()},
            "max_deliveries": self.limit.value(), "allowed_products": allowed, "reserve_quantities": reserves,
        })
