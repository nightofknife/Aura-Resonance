"""Dedicated settings workspace for the Resonance GUI."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QTimer, Qt, Signal, Slot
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

from ..config_repository import (
    ResonanceConfigRepository,
    TARGET_EXECUTABLE_PATH_KEY,
    TRADE_INPUTS_KEY,
    normalize_target_executable_path,
)
from ..hotkeys import validate_hotkeys
from .hotkey_edit import HotkeyEdit
from .toggle_button import ToggleButton as QCheckBox


GAME_DISPLAY_NAME = "雷索纳斯"
GAME_EXECUTABLE_NAME = "雷索纳斯.exe"


class SettingsHubPage(QWidget):
    backRequested = Signal()
    settingsSaved = Signal()
    gamePathSaved = Signal(str)
    targetExecutablePathSaved = Signal(str)
    hotkeyRecordingChanged = Signal(bool)
    inputBridgeEnabledChanged = Signal(bool)
    inputBridgeStatusRequested = Signal()
    inputBridgeReinstallRequested = Signal()

    def __init__(self, settings: ResonanceConfigRepository, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._hotkey_binder: Callable[[str, str], Callable[[], None]] | None = None
        self._bridge_status_pending = False
        self._bridge_reinstalling = False
        self._bridge_task_active = False
        self._bridge_refresh_timer = QTimer(self)
        self._bridge_refresh_timer.setInterval(5000)
        self._bridge_refresh_timer.timeout.connect(self._refresh_input_bridge)
        self._build_ui()
        self.stack.currentChanged.connect(self._refresh_input_bridge)
        self.load_values()
        for signal in (
            self.executable_path.textChanged, self.target_executable_path.textChanged,
            self.launch_if_needed.toggled,
            self.window_timeout.valueChanged, self.settle_rounds.valueChanged,
            self.close_mode.currentIndexChanged, self.close_timeout.valueChanged,
            self.close_on_failure.toggled, self.trade_arrival_timeout.valueChanged,
            self.start_hotkey.shortcutChanged, self.stop_hotkey.shortcutChanged,
        ):
            signal.connect(self._show_draft_status)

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
        cancel = QPushButton("放弃未保存更改", self)
        cancel.clicked.connect(self._cancel)
        actions.addWidget(self.save_button)
        actions.addWidget(cancel)
        actions.addStretch(1)
        note = QLabel("点击保存后在本机生效", self)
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
        self.executable_path.setToolTip("可以手动填写、浏览或检测游戏路径，点击保存设置后生效。")
        program_layout.addWidget(self.detect_result)
        target_row = QHBoxLayout()
        self.target_executable_path = QLineEdit(program)
        self.target_executable_path.setPlaceholderText("留空则自动连接")
        self.target_executable_path.setToolTip("填入后只连接此 EXE 启动的游戏窗口。")
        self.target_browse_button = QPushButton("浏览…", program)
        self.target_browse_button.clicked.connect(self._browse_target_executable)
        target_row.addWidget(QLabel("指定连接目标", program))
        target_row.addWidget(self.target_executable_path, 1)
        target_row.addWidget(self.target_browse_button)
        program_layout.addLayout(target_row)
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
        self.input_bridge_panel = panel = QFrame(parent)
        panel.setObjectName("linenInset")
        layout = QVBoxLayout(panel)
        layout.addWidget(self._section("桥接器", panel))
        self.use_input_bridge = QCheckBox("使用桥接输入器", panel)
        self.use_input_bridge.setToolTip("切换后立即保存，供下一次任务使用。")
        self.use_input_bridge.clicked.connect(self._change_input_bridge_enabled)
        layout.addWidget(self.use_input_bridge)
        bridge_save_note = QLabel("更改后立即保存，下次任务生效。", panel)
        bridge_save_note.setProperty("caption", True)
        layout.addWidget(bridge_save_note)

        self.bridge_status = QLabel("等待检测", panel)
        self.bridge_status.setTextFormat(Qt.TextFormat.PlainText)
        self.bridge_status.setWordWrap(True)
        self.bridge_loaded_version = QLabel("—", panel)
        self.bridge_bundled_version = QLabel("—", panel)
        form = QFormLayout()
        form.addRow("当前游戏状态", self.bridge_status)
        form.addRow("游戏内宿主版本", self.bridge_loaded_version)
        form.addRow("本包宿主版本", self.bridge_bundled_version)
        layout.addLayout(form)

        actions = QHBoxLayout()
        self.bridge_reinstall_button = QPushButton("重装桥接器", panel)
        self.bridge_reinstall_button.setToolTip("将本包的桥接宿主加载到当前游戏。")
        self.bridge_reinstall_button.clicked.connect(self._request_input_bridge_reinstall)
        actions.addWidget(self.bridge_reinstall_button)
        self.bridge_refresh_button = QPushButton("刷新状态", panel)
        self.bridge_refresh_button.setObjectName("quietButton")
        self.bridge_refresh_button.clicked.connect(self._refresh_input_bridge)
        actions.addWidget(self.bridge_refresh_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.bridge_feedback = QLabel(panel)
        self.bridge_feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.bridge_feedback.setWordWrap(True)
        self.bridge_feedback.hide()
        layout.addWidget(self.bridge_feedback)
        return panel

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self._refresh_input_bridge)
        self._bridge_refresh_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._bridge_refresh_timer.stop()
        super().hideEvent(event)

    @Slot()
    def _refresh_input_bridge(self) -> None:
        if not self.input_bridge_panel.isVisible() or self._bridge_status_pending or self._bridge_reinstalling:
            return
        self._bridge_status_pending = True
        self.bridge_refresh_button.setEnabled(False)
        self.inputBridgeStatusRequested.emit()

    def set_input_bridge_task_active(self, active: bool) -> None:
        self._bridge_task_active = active
        self._sync_input_bridge_controls()

    def _sync_input_bridge_controls(self) -> None:
        self.use_input_bridge.setEnabled(not self._bridge_task_active and not self._bridge_reinstalling)
        self.target_executable_path.setEnabled(not self._bridge_task_active and not self._bridge_reinstalling)
        self.target_browse_button.setEnabled(self.target_executable_path.isEnabled())
        self.bridge_reinstall_button.setEnabled(not self._bridge_task_active and not self._bridge_reinstalling)
        self.bridge_refresh_button.setEnabled(not self._bridge_status_pending and not self._bridge_reinstalling)

    @Slot(dict)
    def show_input_bridge_status(self, payload: dict) -> None:
        self._bridge_status_pending = False
        self._sync_input_bridge_controls()
        state = payload.get("state")
        label = {
            "no_game": "未找到游戏窗口",
            "not_detected": "未检测到桥接器",
            "bootstrap_only": "引导器已加载，运行模块待加载",
            "starting": "运行模块已加载，正在初始化",
            "ready": "桥接器已加载，可用",
            "capture_unsupported": "桥接器已加载，当前配置不支持桥接截图",
            "transition": "桥接器正在加载或卸载",
            "failed": "桥接器初始化失败",
            "restart_required": "游戏中的桥接器版本较旧，请重启游戏",
            "unreachable": "无法读取桥接器状态",
        }.get(state, "状态未知")
        error = payload.get("error")
        self.bridge_status.setText(f"{label}。{self._bridge_error_text(error)}" if error else label)

        loaded = payload.get("host_hash") or ""
        bundled = payload.get("bundled_hash") or ""
        comparison = ""
        if loaded and bundled:
            comparison = "（与本包一致）" if loaded == bundled else "（与本包不同）"
        self.bridge_loaded_version.setText(f"{loaded[:12]}{comparison}" if loaded else "—")
        self.bridge_loaded_version.setToolTip(loaded)
        self.bridge_loaded_version.setProperty("status", "warning" if loaded and bundled and loaded != bundled else "")
        self.bridge_loaded_version.style().unpolish(self.bridge_loaded_version)
        self.bridge_loaded_version.style().polish(self.bridge_loaded_version)
        self.bridge_bundled_version.setText(bundled[:12] if bundled else "无法读取")
        self.bridge_bundled_version.setToolTip(bundled or str(payload.get("bundle_error") or ""))

    @staticmethod
    def _bridge_error_text(message: str) -> str:
        if "No profile matches GameAssembly, UnityPlayer and metadata fingerprints" in message:
            return "当前游戏客户端与桥接器配置不匹配。如果刚更新过桥接器，请重启游戏后再试。"
        return message.removeprefix("TargetRuntimeError: ")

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

    def _change_input_bridge_enabled(self, checked: bool) -> None:
        previous = self._bool_value("game/use_input_bridge", False)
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
            self._settings.set_value("game/use_input_bridge", previous)
            self.use_input_bridge.setChecked(previous)
            self._show_bridge_feedback(f"输入桥接设置保存失败：{exc}", error=True)
            return
        self.inputBridgeEnabledChanged.emit(checked)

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
            self._check_game_path(path)

    def _browse_target_executable(self) -> None:
        current = self.target_executable_path.text().strip() or self.executable_path.text().strip()
        start = str(Path(current).parent) if current else ""
        path, _ = QFileDialog.getOpenFileName(self, "选择脚本要连接的游戏", start, "程序 (*.exe)")
        if path:
            self.target_executable_path.setText(path)

    def _check_game_path(self, value: str, *, message: str = "路径有效，点击保存后生效") -> bool:
        path = validate_executable_path(value, executable_name=GAME_EXECUTABLE_NAME)
        if path is None:
            self._set_detection_status("请选择有效的雷索纳斯.exe", "warning")
            return False
        self.executable_path.setText(str(path))
        self._set_detection_status(message, "success")
        return True

    def _detect_executable(self) -> None:
        entered = self.executable_path.text().strip()
        if entered:
            self._check_game_path(entered)
            return

        matches = find_registry_executables(
            display_name_fragment=GAME_DISPLAY_NAME,
            executable_name=GAME_EXECUTABLE_NAME,
        )
        if not matches:
            self._set_detection_status("注册表中未找到游戏，请使用“浏览…”选择", "warning")
            return
        suffix = "" if len(matches) == 1 else f"（找到 {len(matches)} 个安装记录，已使用第一个）"
        self._check_game_path(str(matches[0]), message=f"已检测到游戏{suffix}，点击保存后生效")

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
        self.target_executable_path.setText(str(self._settings.value(TARGET_EXECUTABLE_PATH_KEY, "") or ""))
        self.launch_if_needed.setChecked(self._bool_value("game/launch_if_not_running", True))
        self.use_input_bridge.setChecked(self._bool_value("game/use_input_bridge", False))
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
        self._saved_values = self._form_values()
        self.save_result.clear()

    def _form_values(self) -> tuple[object, ...]:
        return (self.executable_path.text().strip(), self.target_executable_path.text().strip(),
                self.launch_if_needed.isChecked(),
                self.window_timeout.value(), self.settle_rounds.value(),
                self.close_mode.currentData(), self.close_timeout.value(),
                self.close_on_failure.isChecked(), self.trade_arrival_timeout.value(),
                self.start_hotkey.shortcut(), self.stop_hotkey.shortcut())

    def _show_draft_status(self, *_args: object) -> None:
        pending = sum(current != saved for current, saved in zip(self._form_values(), self._saved_values))
        self.save_result.setText(f"{pending} 项更改待保存，离开设置将放弃这些更改。" if pending else "")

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
        previous_path = str(self._settings.value("game/executable_path", "") or "")
        if path and path != previous_path and not self._check_game_path(path):
            self.save_result.setText("请检查游戏路径后再保存。")
            return
        path = self.executable_path.text().strip()
        previous_target = str(self._settings.value(TARGET_EXECUTABLE_PATH_KEY, "") or "")
        try:
            target_path = normalize_target_executable_path(self.target_executable_path.text())
        except ValueError as exc:
            self.save_result.setText(str(exc))
            return
        if target_path != previous_target and (self._bridge_task_active or self._bridge_reinstalling):
            self.save_result.setText("请先停止任务，再更改连接目标。")
            return
        updates = {
            "game/executable_path": path,
            TARGET_EXECUTABLE_PATH_KEY: target_path,
            "game/launch_if_not_running": self.launch_if_needed.isChecked(),
            "game/window_timeout_sec": self.window_timeout.value(),
            "game/max_settle_rounds": self.settle_rounds.value(),
            "game/force_after_timeout": bool(self.close_mode.currentData()),
            "game/graceful_timeout_sec": self.close_timeout.value(),
            "workflow/close_on_failure": self.close_on_failure.isChecked(),
        }
        storage = self._settings.settings
        prior_values = {key: storage.value(key) for key in (
            *updates, TRADE_INPUTS_KEY, "trade/city_defaults_version", "execution/hotkeys_json",
        )}
        undo_hotkeys: Callable[[], None] | None = None
        if self._hotkey_binder is not None:
            try:
                undo_hotkeys = self._hotkey_binder(start, stop)
            except ValueError as exc:
                self.show_hotkey_status(f"快捷键未保存：{exc}", error=True)
                self.save_result.setText(f"请修改快捷键后再保存：{exc}")
                return
        try:
            trade_inputs = self._settings.load_trade_inputs()
            trade_inputs["arrival_timeout_seconds"] = self.trade_arrival_timeout.value() * 60
            for key, value in updates.items():
                storage.setValue(key, value)
            self._settings.save_trade_inputs(trade_inputs)
            self._settings.save_hotkeys(start, stop)
        except (ValueError, OSError) as exc:
            for key, previous in prior_values.items():
                if previous is None:
                    storage.remove(key)
                else:
                    storage.setValue(key, previous)
            storage.sync()
            rollback = ""
            if undo_hotkeys is not None:
                try:
                    undo_hotkeys()
                except ValueError as restore_error:
                    rollback = f"；原快捷键恢复失败：{restore_error}"
            self.save_result.setText(f"设置保存失败：{exc}{rollback}")
            return
        self.start_hotkey.set_shortcut(start)
        self.stop_hotkey.set_shortcut(stop)
        self.target_executable_path.setText(target_path)
        self._saved_values = self._form_values()
        self.save_result.setText("设置已保存")
        self._set_detection_status("路径已保存" if path else "未设置游戏路径", "")
        self.gamePathSaved.emit(path)
        if target_path != previous_target:
            self.targetExecutablePathSaved.emit(target_path)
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
        return self._bool_value("workflow/close_on_failure", False)

    def trade_arrival_timeout_seconds(self) -> int:
        return self.trade_arrival_timeout.value() * 60

    def discard_draft(self) -> None:
        self.load_values()
        self._reset_detection_status()
        self.save_result.clear()

    def _cancel(self) -> None:
        self.discard_draft()
        self.backRequested.emit()

    def _bool_value(self, key: str, default: bool) -> bool:
        value = self._settings.value(key, default)
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
