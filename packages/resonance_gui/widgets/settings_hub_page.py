"""Dedicated settings workspace for the Resonance GUI."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from packages.aura_game.executable_locator import (
    find_registry_executables,
    validate_executable_path,
)

from ..config_repository import ResonanceConfigRepository
from ..hotkeys import validate_hotkeys
from .hotkey_edit import HotkeyEdit
from .toggle_button import ToggleButton as QCheckBox


GAME_DISPLAY_NAME = "雷索纳斯"
GAME_EXECUTABLE_NAME = "雷索纳斯.exe"


class SettingsHubPage(QWidget):
    backRequested = Signal()
    settingsSaved = Signal()
    gamePathSaved = Signal(str)
    hotkeyRecordingChanged = Signal(bool)
    inputBridgeEnabledChanged = Signal(bool)
    inputBridgeRefreshRequested = Signal()
    inputBridgeReinstallRequested = Signal()

    def __init__(self, settings: ResonanceConfigRepository, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._hotkey_binder: Callable[[str, str], Callable[[], None]] | None = None
        self._saved_input_bridge_enabled = False
        self._input_bridge_version: dict = {}
        self._bridge_reinstalling = False
        self._bridge_task_active = False
        self._build_ui()
        self.load_values()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)
        heading = QHBoxLayout()
        back = QPushButton("← 返回任务流程", self)
        back.clicked.connect(self.backRequested.emit)
        title = QLabel("设置", self)
        title.setObjectName("workflowTitle")
        heading.addWidget(back)
        heading.addWidget(title)
        heading.addStretch(1)
        root.addLayout(heading)

        body = QHBoxLayout()
        body.setSpacing(14)
        self.categories = QListWidget(self)
        self.categories.setObjectName("settingsCategories")
        self.categories.setFixedWidth(190)
        for label in ("游戏与启动", "执行设置"):
            self.categories.addItem(label)
        body.addWidget(self.categories)
        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_game_page())
        self.stack.addWidget(self._build_execution_page())
        self.categories.currentRowChanged.connect(self.stack.setCurrentIndex)
        body.addWidget(self.stack, 1)
        root.addLayout(body, 1)

        actions = QHBoxLayout()
        self.save_button = QPushButton("保存设置", self)
        self.save_button.setObjectName("primaryButton")
        self.save_button.clicked.connect(self.save_values)
        cancel = QPushButton("取消", self)
        cancel.clicked.connect(self._cancel)
        actions.addWidget(self.save_button)
        actions.addWidget(cancel)
        actions.addStretch(1)
        note = QLabel("设置仅保存在本机", self)
        note.setProperty("caption", True)
        actions.addWidget(note)
        root.addLayout(actions)
        self.save_result = QLabel("", self)
        self.save_result.setWordWrap(True)
        root.addWidget(self.save_result)
        self.categories.setCurrentRow(0)

    def _build_execution_page(self) -> QWidget:
        page = QFrame(self)
        page.setObjectName("workflowPanel")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)
        title = QLabel("设置 · 执行设置", page)
        title.setObjectName("workflowTitle")
        layout.addWidget(title)
        layout.addWidget(self._section("全局快捷键", page))
        explanation = QLabel("点击显示框开始录制，按下快捷键后，再次点击同一显示框结束。保存后生效。", page)
        explanation.setWordWrap(True)
        explanation.setProperty("caption", True)
        layout.addWidget(explanation)
        self.start_hotkey = HotkeyEdit(page)
        self.stop_hotkey = HotkeyEdit(page)
        form = QFormLayout()
        form.setVerticalSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
        form.addRow("启动任务", self.start_hotkey)
        form.addRow("停止任务", self.stop_hotkey)
        layout.addLayout(form)
        for editor in (self.start_hotkey, self.stop_hotkey):
            editor.recordingChanged.connect(self._on_hotkey_recording_changed)
        scope = QLabel("启动：运行工作流程中已勾选的任务。\n停止：停止当前任务，取消后续流程。\n游戏在前台或界面最小化时也有效；录制期间暂不可用。", page)
        scope.setWordWrap(True)
        layout.addWidget(scope)
        self.hotkey_status = QLabel("未设置快捷键", page)
        self.hotkey_status.setWordWrap(True)
        self.hotkey_status.setProperty("caption", True)
        layout.addWidget(self.hotkey_status)
        layout.addStretch(1)
        return page

    def _on_hotkey_recording_changed(self, _recording: bool) -> None:
        self.hotkeyRecordingChanged.emit(self.start_hotkey.recording or self.stop_hotkey.recording)

    def set_hotkey_binder(self, callback: Callable[[str, str], Callable[[], None]]) -> None:
        self._hotkey_binder = callback

    def show_hotkey_status(self, text: str, *, error: bool = False) -> None:
        self.hotkey_status.setText(text)
        self.hotkey_status.setProperty("status", "error" if error else "")
        self.hotkey_status.style().unpolish(self.hotkey_status)
        self.hotkey_status.style().polish(self.hotkey_status)

    def _build_game_page(self) -> QWidget:
        page = QFrame(self)
        page.setObjectName("workflowPanel")
        layout = QVBoxLayout(page)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        layout.setContentsMargins(22, 20, 22, 20)
        title = QLabel("设置 · 游戏与启动", page)
        title.setObjectName("workflowTitle")
        layout.addWidget(title)

        program = QFrame(page)
        program.setObjectName("linenInset")
        program_layout = QVBoxLayout(program)
        program_layout.addWidget(self._section("游戏程序", program))
        path_row = QHBoxLayout()
        self.executable_path = QLineEdit(program)
        self.executable_path.setPlaceholderText("选择雷索纳斯 PC 客户端程序")
        self.executable_path.textChanged.connect(self._reset_detection_status)
        browse = QPushButton("浏览…", program)
        browse.clicked.connect(self._browse_executable)
        detect = QPushButton("检测", program)
        detect.clicked.connect(self._detect_executable)
        path_row.addWidget(QLabel("游戏程序路径", program))
        path_row.addWidget(self.executable_path, 1)
        path_row.addWidget(browse)
        path_row.addWidget(detect)
        program_layout.addLayout(path_row)
        self.detect_result = QLabel("未检测", program)
        self.detect_result.setProperty("caption", True)
        self.detect_result.setWordWrap(True)
        self.executable_path.setToolTip("浏览选择或检测成功后自动保存；手动输入后请点击检测或保存设置")
        program_layout.addWidget(self.detect_result)
        layout.addWidget(program)

        two_columns = QHBoxLayout()
        startup = QFrame(page)
        startup.setObjectName("linenInset")
        startup_layout = QVBoxLayout(startup)
        startup_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        startup_layout.addWidget(self._section("进入主界面", startup))
        startup_form = QFormLayout()
        startup_form.setVerticalSpacing(10)
        startup_form.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.launch_if_needed = QCheckBox("自动启动游戏", startup)
        self.launch_if_needed.setToolTip("游戏未运行时，使用已保存的程序路径启动游戏")
        self.window_timeout = QSpinBox(startup)
        self.window_timeout.setRange(1, 600)
        self.window_timeout.setSuffix(" 秒")
        self.settle_rounds = QSpinBox(startup)
        self.settle_rounds.setRange(1, 3600)
        startup_form.addRow(self.launch_if_needed)
        startup_form.addRow("窗口等待上限", self.window_timeout)
        startup_form.addRow("识别轮次", self.settle_rounds)
        startup_layout.addLayout(startup_form)
        two_columns.addWidget(startup, 1)

        close = QFrame(page)
        close.setObjectName("linenInset")
        close_layout = QVBoxLayout(close)
        close_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        close_layout.addWidget(self._section("关闭游戏", close))
        close_form = QFormLayout()
        close_form.setVerticalSpacing(10)
        close_form.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.close_mode = QComboBox(close)
        self.close_mode.addItem("正常关闭，失败时结束进程", True)
        self.close_mode.addItem("仅正常关闭", False)
        self.close_timeout = QSpinBox(close)
        self.close_timeout.setRange(0, 120)
        self.close_timeout.setSuffix(" 秒")
        self.close_on_failure = QCheckBox("失败后关闭游戏", close)
        self.close_on_failure.setToolTip("流程失败时仍执行关闭游戏步骤，使用上方选择的关闭方式")
        close_form.addRow("关闭方式", self.close_mode)
        close_form.addRow("等待退出时间", self.close_timeout)
        close_form.addRow(self.close_on_failure)
        close_layout.addLayout(close_form)
        two_columns.addWidget(close, 1)
        layout.addLayout(two_columns)

        layout.addWidget(self._build_input_bridge_panel(page))

        advanced = QPushButton("高级参数  ›", page)
        advanced.setObjectName("quietButton")
        advanced.setCheckable(True)
        advanced.setToolTip("调整通常无需修改的底层运行参数")
        advanced.toggled.connect(self._toggle_advanced)
        layout.addWidget(advanced)
        self.advanced_button = advanced
        self.advanced_panel = QFrame(page)
        self.advanced_panel.setObjectName("linenInset")
        advanced_form = QFormLayout(self.advanced_panel)
        self.trade_arrival_timeout = QSpinBox(self.advanced_panel)
        self.trade_arrival_timeout.setRange(1, 240)
        self.trade_arrival_timeout.setSuffix(" 分钟")
        self.trade_arrival_timeout.setToolTip(
            "超过该时间仍未识别到站按钮或城市主页时，货运任务判定为到站超时"
        )
        advanced_form.addRow("货运到站等待上限", self.trade_arrival_timeout)
        self.advanced_panel.hide()
        layout.addWidget(self.advanced_panel)
        layout.addStretch(1)
        scroll = QScrollArea(self)
        scroll.setObjectName("settingsGameScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        return scroll

    def _toggle_advanced(self, expanded: bool) -> None:
        self.advanced_panel.setVisible(expanded)
        self.advanced_button.setText("高级参数  ﹀" if expanded else "高级参数  ›")

    def _build_input_bridge_panel(self, parent: QWidget) -> QWidget:
        panel = QFrame(parent)
        panel.setObjectName("linenInset")
        layout = QVBoxLayout(panel)
        layout.addWidget(self._section("桥接器", panel))

        self.use_input_bridge = QCheckBox("使用桥接输入器", panel)
        self.use_input_bridge.setToolTip("切换后立即保存，供下一次任务使用。")
        self.use_input_bridge.clicked.connect(self._change_input_bridge_enabled)
        actions = QHBoxLayout()
        actions.addWidget(self.use_input_bridge)
        actions.addStretch(1)
        self.bridge_reinstall_button = QPushButton("重装桥接器", panel)
        self.bridge_reinstall_button.setToolTip("将本包的桥接宿主加载到当前游戏。")
        self.bridge_reinstall_button.clicked.connect(self._request_input_bridge_reinstall)
        actions.addWidget(self.bridge_reinstall_button)
        self.bridge_refresh_button = QPushButton("刷新状态", panel)
        self.bridge_refresh_button.setObjectName("quietButton")
        self.bridge_refresh_button.clicked.connect(self.inputBridgeRefreshRequested.emit)
        actions.addWidget(self.bridge_refresh_button)
        layout.addLayout(actions)

        self.input_bridge_status = QLabel(panel)
        self.input_bridge_status.setTextFormat(Qt.TextFormat.PlainText)
        self.input_bridge_status.setWordWrap(True)
        self.bridge_bundled_version = QLabel("随包桥接版本未确认", panel)
        self.bridge_bundled_version.setProperty("caption", True)
        self.bridge_feedback = QLabel(panel)
        self.bridge_feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.bridge_feedback.setWordWrap(True)
        self.bridge_feedback.hide()
        layout.addWidget(self.input_bridge_status)
        layout.addWidget(self.bridge_bundled_version)
        layout.addWidget(self.bridge_feedback)
        return panel

    def _change_input_bridge_enabled(self, checked: bool) -> None:
        if checked:
            QMessageBox.warning(
                self,
                "风险提示",
                "有违规风险，自行使用。\n\n"
                "切换后立即保存，下一次桥接任务会自动加载输入器。"
                "如果游戏中仍加载着不支持热更新的旧版桥接器，需要重启游戏一次。",
            )
        try:
            self._settings.set_value("game/use_input_bridge", checked)
            self._settings.sync_checked()
        except OSError as exc:
            self._settings.set_value("game/use_input_bridge", self._saved_input_bridge_enabled)
            self.use_input_bridge.setChecked(self._saved_input_bridge_enabled)
            self._show_bridge_feedback(f"输入设置保存失败。{exc}", error=True)
            return
        self._saved_input_bridge_enabled = checked
        self._refresh_input_bridge_status()
        self.inputBridgeEnabledChanged.emit(checked)

    def set_input_bridge_task_active(self, active: bool) -> None:
        self._bridge_task_active = active
        self._sync_input_bridge_controls()

    def _sync_input_bridge_controls(self) -> None:
        editable = not self._bridge_task_active and not self._bridge_reinstalling
        self.use_input_bridge.setEnabled(editable)
        self.bridge_reinstall_button.setEnabled(editable)
        self.bridge_refresh_button.setEnabled(not self._bridge_reinstalling)

    def _request_input_bridge_reinstall(self) -> None:
        self._bridge_reinstalling = True
        self._sync_input_bridge_controls()
        self._show_bridge_feedback("正在重装桥接器…")
        self.inputBridgeReinstallRequested.emit()

    @Slot(str)
    def finish_input_bridge_reinstall(self, error: str) -> None:
        self._bridge_reinstalling = False
        self._sync_input_bridge_controls()
        if error:
            self._show_bridge_feedback(f"重装失败。{self._bridge_error_text(error)}", error=True)
        else:
            self._show_bridge_feedback("已加载本包的桥接宿主。")

    def _show_bridge_feedback(self, text: str, *, error: bool = False) -> None:
        self.bridge_feedback.setText(text)
        self.bridge_feedback.setProperty("status", "error" if error else "")
        self.bridge_feedback.style().unpolish(self.bridge_feedback)
        self.bridge_feedback.style().polish(self.bridge_feedback)
        self.bridge_feedback.show()

    @staticmethod
    def _bridge_error_text(message: str) -> str:
        if "No profile matches GameAssembly, UnityPlayer and metadata fingerprints" in message:
            return "当前游戏客户端与桥接器配置不匹配。如果刚更新过桥接器，请重启游戏后再试。"
        return message.removeprefix("TargetRuntimeError: ").removeprefix("RuntimeError: ")

    def set_input_bridge_version(self, version: dict | None) -> None:
        self._input_bridge_version = version if isinstance(version, dict) else {"state": "unknown"}
        self._refresh_input_bridge_status()

    def _refresh_input_bridge_status(self) -> None:
        enabled = self._saved_input_bridge_enabled
        text = "已启用" if enabled else "未启用"
        tooltip = "输入开关决定下一次任务使用的方式。"
        state = self._input_bridge_version.get("state")
        host = self._input_bridge_version.get("host_hash")
        bundled = self._input_bridge_version.get("bundled_hash")
        appearance = "success" if enabled else ""
        if state and state != "loaded":
            version_text = {
                "no_target": "未检测到游戏",
                "unavailable": "未检测到桥接器",
                "unloaded": "桥接器未加载",
                "bootstrap_only": "引导器已加载，运行模块待加载",
                "transition": "桥接器切换中",
                "starting": "桥接器正在初始化",
                "legacy": "旧版桥接器 · 版本未知",
                "failed": "桥接器初始化或卸载失败",
                "capture_unsupported": "桥接器已加载，当前配置不支持桥接截图",
            }.get(state, "桥接版本未确认")
            text += f" · {version_text}"
            if state in {"legacy", "failed", "capture_unsupported"}:
                appearance = "warning"
        if host:
            text += f" · 游戏内版本 {host[:10]}"
            tooltip += f"\n游戏内桥接版本 SHA-256 {host}"
            if bundled:
                matches = host == bundled
                text += "（与随包一致）" if matches else "（与随包不同）"
                tooltip += f"\n随包桥接版本 SHA-256 {bundled}"
                if not matches:
                    appearance = "warning"
        if error := self._input_bridge_version.get("error"):
            text += f"。{self._bridge_error_text(error)}"
            appearance = "warning"
        self.input_bridge_status.setText(text)
        self.input_bridge_status.setToolTip(tooltip)
        self.input_bridge_status.setProperty("status", appearance)
        self.input_bridge_status.style().unpolish(self.input_bridge_status)
        self.input_bridge_status.style().polish(self.input_bridge_status)
        self.bridge_bundled_version.setText(f"随包桥接版本 {bundled[:10]}" if bundled else "随包桥接版本未确认")
        self.bridge_bundled_version.setToolTip(bundled or "")

    @staticmethod
    def _section(text: str, parent: QWidget) -> QLabel:
        label = QLabel(text, parent)
        label.setObjectName("sectionTitle")
        return label


    def _browse_executable(self) -> None:
        current = self.executable_path.text().strip()
        start = str(Path(current).parent) if current else ""
        path, _ = QFileDialog.getOpenFileName(self, "选择游戏程序", start, "程序 (*.exe);;所有文件 (*)")
        if path:
            self.executable_path.setText(path)
            self._save_game_path(path)

    def _save_game_path(self, value: str, *, message: str = "游戏路径已保存") -> bool:
        path = validate_executable_path(value, executable_name=GAME_EXECUTABLE_NAME)
        if path is None:
            self._set_detection_status("路径不存在或不是雷索纳斯.exe，未保存", "warning")
            return False
        self.executable_path.setText(str(path))
        try:
            self._settings.set_value("game/executable_path", str(path))
            self._settings.sync_checked()
        except OSError as exc:
            self._set_detection_status(f"游戏路径保存失败：{exc}", "warning")
            return False
        self._set_detection_status(message, "success")
        self.gamePathSaved.emit(str(path))
        return True

    def _detect_executable(self) -> None:
        entered = self.executable_path.text().strip()
        if entered:
            self._save_game_path(entered, message="用户路径验证通过，已保存")
            return

        matches = find_registry_executables(
            display_name_fragment=GAME_DISPLAY_NAME,
            executable_name=GAME_EXECUTABLE_NAME,
        )
        if not matches:
            self._set_detection_status("注册表中未找到游戏，请使用“浏览…”选择", "warning")
            return
        suffix = "" if len(matches) == 1 else f"（找到 {len(matches)} 个安装记录，已使用第一个）"
        self._save_game_path(str(matches[0]), message=f"已从注册表检测到游戏并保存{suffix}")

    def _reset_detection_status(self) -> None:
        self._set_detection_status("未检测", "")

    def _set_detection_status(self, text: str, status: str) -> None:
        self.detect_result.setText(text)
        self.detect_result.setProperty("status", status)
        self.detect_result.style().unpolish(self.detect_result)
        self.detect_result.style().polish(self.detect_result)

    def load_values(self) -> None:
        hotkeys = self._settings.load_hotkeys()
        invalid_hotkey = ""
        for key, editor in (("start", self.start_hotkey), ("stop", self.stop_hotkey)):
            editor.cancel_recording()
            try:
                editor.set_shortcut(hotkeys[key])
            except ValueError as exc:
                editor.set_shortcut("")
                invalid_hotkey = str(exc)
        if invalid_hotkey:
            self.show_hotkey_status(f"保存的快捷键无效，请重新设置：{invalid_hotkey}", error=True)
        self.executable_path.setText(str(self._settings.value("game/executable_path", "") or ""))
        self.launch_if_needed.setChecked(self._bool_value("game/launch_if_not_running", True))
        self._saved_input_bridge_enabled = self._bool_value("game/use_input_bridge", False)
        self.use_input_bridge.setChecked(self._saved_input_bridge_enabled)
        self._refresh_input_bridge_status()
        self.window_timeout.setValue(int(self._settings.value("game/window_timeout_sec", 90)))
        self.settle_rounds.setValue(int(self._settings.value("game/max_settle_rounds", 300)))
        force = self._bool_value("game/force_after_timeout", True)
        self.close_mode.setCurrentIndex(0 if force else 1)
        self.close_timeout.setValue(int(self._settings.value("game/graceful_timeout_sec", 10)))
        self.close_on_failure.setChecked(self._bool_value("workflow/close_on_failure", False))
        trade_inputs = self._settings.load_trade_inputs()
        self.trade_arrival_timeout.setValue(
            max(int(trade_inputs.get("arrival_timeout_seconds", 3600)) // 60, 1)
        )

    def save_values(self) -> None:
        if self.start_hotkey.recording or self.stop_hotkey.recording:
            self.save_result.setText("请再次点击快捷键显示框结束录制，再保存设置。")
            return
        try:
            start, stop = validate_hotkeys(self.start_hotkey.shortcut(), self.stop_hotkey.shortcut())
        except ValueError as exc:
            self.save_result.setText(f"快捷键无效：{exc}")
            return
        path = self.executable_path.text().strip()
        if path and not self._save_game_path(path):
            self.save_result.setText("设置未全部保存，请检查游戏路径及保存提示。")
            return
        try:
            if not path:
                self._settings.set_value("game/executable_path", "")
            self._settings.set_value("game/launch_if_not_running", self.launch_if_needed.isChecked())
            self._settings.set_value("game/window_timeout_sec", self.window_timeout.value())
            self._settings.set_value("game/max_settle_rounds", self.settle_rounds.value())
            self._settings.set_value("game/force_after_timeout", bool(self.close_mode.currentData()))
            self._settings.set_value("game/graceful_timeout_sec", self.close_timeout.value())
            self._settings.set_value("workflow/close_on_failure", self.close_on_failure.isChecked())
            trade_inputs = self._settings.load_trade_inputs()
            trade_inputs["arrival_timeout_seconds"] = self.trade_arrival_timeout.value() * 60
            self._settings.save_trade_inputs(trade_inputs)
            self._settings.sync_checked()
        except OSError as exc:
            self.save_result.setText(f"设置保存失败：{exc}")
            return
        if not path:
            self.gamePathSaved.emit("")
        undo_hotkeys: Callable[[], None] | None = None
        try:
            if self._hotkey_binder is not None:
                undo_hotkeys = self._hotkey_binder(start, stop)
            self._settings.save_hotkeys(start, stop)
        except (ValueError, OSError) as exc:
            rollback = ""
            if undo_hotkeys is not None:
                try:
                    undo_hotkeys()
                except ValueError as restore_error:
                    rollback = f"；原快捷键恢复失败：{restore_error}"
            self.show_hotkey_status(f"快捷键未保存：{exc}{rollback}", error=True)
            self.save_result.setText(f"快捷键保存失败：{exc}{rollback}")
            return
        self.start_hotkey.set_shortcut(start)
        self.stop_hotkey.set_shortcut(stop)
        self.save_result.setText("设置已保存")
        self.settingsSaved.emit()

    def startup_inputs(self) -> dict[str, object]:
        return {
            "executable_path": self.executable_path.text().strip() or None,
            "launch_if_not_running": self.launch_if_needed.isChecked(),
            "window_timeout_sec": self.window_timeout.value(),
            "max_settle_rounds": self.settle_rounds.value(),
            "round_interval_sec": 1.0,
        }

    def close_inputs(self) -> dict[str, object]:
        return {
            "graceful_timeout_sec": self.close_timeout.value(),
            "force_after_timeout": bool(self.close_mode.currentData()),
        }

    def close_on_failure_enabled(self) -> bool:
        return self.close_on_failure.isChecked()

    def trade_arrival_timeout_seconds(self) -> int:
        return self.trade_arrival_timeout.value() * 60

    def _cancel(self) -> None:
        self.load_values()
        self.save_result.clear()
        self.backRequested.emit()

    def _bool_value(self, key: str, default: bool) -> bool:
        value = self._settings.value(key, default)
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
