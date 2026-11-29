"""Navigation, task editors and an independent-task progress inspector."""

from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..config_repository import ResonanceConfigRepository
from ..independent_progress_controller import IndependentProgressController
from ..logic import (
    PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF,
    PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF,
)
from .calculation_recording_panel import CalculationRecordingPanel
from .consciousness_deep_dive_panel import ConsciousnessDeepDivePanel
from .eternal_scuffle_panel import EternalScufflePanel
from .independent_progress_panel import IndependentProgressPanel
from .affix_refresh_panel import AffixRefreshPanel
from .daily_rewards_panel import DailyRewardsPanel
from .player_data_panel import PlayerDataPanel
from .team_recommendation_panel import TeamRecommendationPanel
from .trade_page import TradePage


USER_DATA_TASK_ID = "player_data_refresh"
TEAM_RECOMMENDATION_TASK_ID = "team_recommendation"
CONSCIOUSNESS_DEEP_DIVE_TASK_ID = "consciousness_deep_dive"
CALCULATION_RECORDING_TASK_ID = "calculation_recording"
ETERNAL_SCUFFLE_TASK_ID = "eternal_scuffle"
AFFIX_REFRESH_TASK_ID = "affix_refresh"
DAILY_REWARDS_TASK_ID = "daily_rewards"
TRADE_PREVIEW_TASK_ID = "trade_preview"
SMALL_TASKS: tuple[tuple[str, str], ...] = (
    (USER_DATA_TASK_ID, "刷新用户数据"),
    (TRADE_PREVIEW_TASK_ID, "货运试算"),
    (TEAM_RECOMMENDATION_TASK_ID, "配队推荐"),
    (CONSCIOUSNESS_DEEP_DIVE_TASK_ID, "识海深潜"),
    (CALCULATION_RECORDING_TASK_ID, "虚演刻录"),
    (ETERNAL_SCUFFLE_TASK_ID, "无垠乱斗"),
    (AFFIX_REFRESH_TASK_ID, "刷新词缀"),
    (DAILY_REWARDS_TASK_ID, "日常奖励收集"),
)
TASK_TOOLTIPS = {
    USER_DATA_TASK_ID: "选择更新范围并刷新用户数据；在数据快照中查看最近一次结果。",
    TRADE_PREVIEW_TASK_ID: "使用所选城市和货运参数计算交易方案，不执行游戏中的买卖。",
    TEAM_RECOMMENDATION_TASK_ID: "根据最新角色与仓库装备数据匹配固定配队，不自动配置队伍。",
    CONSCIOUSNESS_DEEP_DIVE_TASK_ID: "从活动首页完整下潜，或从当前关卡开始自动运行。",
    CALCULATION_RECORDING_TASK_ID: "扫描虚演刻录关卡，按目标进度挑战并保存进度。",
    ETERNAL_SCUFFLE_TASK_ID: "按每局投入和运行次数执行无垠乱斗。",
    AFFIX_REFRESH_TASK_ID: "按目标和胶卷上限自动刷新词缀，命中后停止，由你手动替换。",
    DAILY_REWARDS_TASK_ID: "从站场主界面分别启动每日任务奖励或通行证奖励收集。",
}


class _SmallTaskColumn(QFrame):
    def __init__(self, title: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("smallTaskPanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        heading = QLabel(title, self)
        heading.setObjectName("smallTaskColumnTitle")
        heading.setContentsMargins(16, 14, 16, 12)
        layout.addWidget(heading)

        self.body = QWidget(self)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(10, 10, 10, 10)
        self.body_layout.setSpacing(8)
        layout.addWidget(self.body, 1)


class _TaskNavigationColumn(_SmallTaskColumn):
    """A narrow navigation rail with a predictable preferred width."""

    def sizeHint(self) -> QSize:
        return QSize(170, super().sizeHint().height())


class SmallTasksPage(QWidget):
    """Select, configure and run non-workflow tasks."""

    runPlayerDataRequested = Signal(object)
    previewTradeRequested = Signal(object, float)
    returnToTradeRequested = Signal()
    runTeamRecommendationRequested = Signal()
    runConsciousnessDeepDiveScanRequested = Signal()
    runConsciousnessDeepDivePlanRequested = Signal(object)
    runConsciousnessDeepDivePlannedRunRequested = Signal(object)
    runConsciousnessDeepDiveLoopRequested = Signal(object)
    runCalculationRecordingRequested = Signal(object)
    runEternalScuffleRequested = Signal(object)
    readAffixRefreshRequested = Signal()
    runAffixRefreshRequested = Signal(object)
    runDailyMissionRewardsRequested = Signal()
    runBattlePassRewardsRequested = Signal()
    cancelRequested = Signal()
    cacheRequested = Signal()

    def __init__(
        self,
        settings: ResonanceConfigRepository,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._runner_busy = False
        self._active_task_id = ""
        self._stopping_task = ""
        self._settings = settings
        self.deep_dive_developer_panel = None
        self._developer_available = False
        self._task_pages: dict[str, QWidget] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(6)
        workspace = QHBoxLayout()
        workspace.setSpacing(8)
        root.addLayout(workspace, 1)

        self.task_panel = _TaskNavigationColumn("功能", self)
        self.task_panel.setMinimumWidth(140)
        self.task_panel.setMaximumWidth(210)
        self.task_panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.task_list = QListWidget(self.task_panel.body)
        self.task_list.setObjectName("smallTaskList")
        self.task_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for task_id, label in SMALL_TASKS:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, task_id)
            item.setToolTip(TASK_TOOLTIPS[task_id])
            item.setSizeHint(QSize(0, 42))
            self.task_list.addItem(item)
        self.task_panel.body_layout.addWidget(self.task_list)
        self.developer_button = QPushButton("开发与维护…", self.task_panel.body)
        self.developer_button.setToolTip("识海深潜手动布局扫描和离线规划")
        self.developer_button.clicked.connect(self.show_developer_tools)
        self.developer_button.hide()
        self.task_panel.body_layout.addWidget(self.developer_button)

        self.detail_panel = _SmallTaskColumn("任务详情", self)
        self.detail_panel.setMinimumWidth(0)
        self.mode_bar = QWidget(self.detail_panel.body)
        mode_layout = QHBoxLayout(self.mode_bar)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        mode_layout.addWidget(QLabel("运行方式", self.mode_bar))
        self.mode_select = QComboBox(self.mode_bar)
        self.mode_select.setAccessibleName("独立任务运行方式")
        mode_layout.addWidget(self.mode_select)
        mode_layout.addStretch(1)
        self.detail_panel.body_layout.addWidget(self.mode_bar)
        self.detail_stack = QStackedWidget(self.detail_panel.body)
        self.detail_stack.setObjectName("smallTaskDetailStack")
        editor_scroll = QScrollArea(self.detail_panel.body)
        editor_scroll.setFrameShape(QFrame.Shape.NoFrame)
        editor_scroll.setWidgetResizable(True)
        editor_scroll.setWidget(self.detail_stack)
        self.detail_panel.body_layout.addWidget(editor_scroll, 1)

        self.player_task_page = QWidget(self.detail_stack)
        player_layout = QVBoxLayout(self.player_task_page)
        player_layout.setContentsMargins(0, 0, 0, 0)
        player_layout.setSpacing(8)
        self.player_data_panel = PlayerDataPanel(
            settings,
            self.player_task_page,
            title_text="刷新用户数据",
        )
        self.player_data_panel.cacheRequested.connect(self.cacheRequested.emit)
        player_layout.addWidget(self.player_data_panel, 1)
        self._build_player_action_band(player_layout)
        self.detail_stack.addWidget(self.player_task_page)
        self._task_pages[USER_DATA_TASK_ID] = self.player_task_page

        self.team_recommendation_panel = TeamRecommendationPanel(self.detail_stack)
        self.team_recommendation_panel.runRequested.connect(
            self.runTeamRecommendationRequested.emit
        )
        self.team_recommendation_panel.cancelRequested.connect(self.cancelRequested.emit)
        self.detail_stack.addWidget(self.team_recommendation_panel)
        self._task_pages[TEAM_RECOMMENDATION_TASK_ID] = self.team_recommendation_panel

        self.consciousness_deep_dive_panel = ConsciousnessDeepDivePanel(
            self.detail_stack, settings=settings,
        )
        self.consciousness_deep_dive_panel.runLoopRequested.connect(self.runConsciousnessDeepDiveLoopRequested.emit)
        self.consciousness_deep_dive_panel.runPlannedRunRequested.connect(
            self.runConsciousnessDeepDivePlannedRunRequested.emit
        )
        self.consciousness_deep_dive_panel.cancelRequested.connect(
            self.cancelRequested.emit
        )
        self.detail_stack.addWidget(self.consciousness_deep_dive_panel)
        self._task_pages[CONSCIOUSNESS_DEEP_DIVE_TASK_ID] = (
            self.consciousness_deep_dive_panel
        )

        self.calculation_recording_panel = CalculationRecordingPanel(settings, self.detail_stack)
        self.calculation_recording_panel.runRequested.connect(self.runCalculationRecordingRequested.emit)
        self.calculation_recording_panel.cancelRequested.connect(self.cancelRequested.emit)
        self.detail_stack.addWidget(self.calculation_recording_panel)
        self._task_pages[CALCULATION_RECORDING_TASK_ID] = self.calculation_recording_panel

        self.eternal_scuffle_panel = EternalScufflePanel(settings, self.detail_stack)
        self.eternal_scuffle_panel.runRequested.connect(self.runEternalScuffleRequested.emit)
        self.eternal_scuffle_panel.cancelRequested.connect(self.cancelRequested.emit)
        self.detail_stack.addWidget(self.eternal_scuffle_panel)
        self._task_pages[ETERNAL_SCUFFLE_TASK_ID] = self.eternal_scuffle_panel

        self.affix_refresh_panel = AffixRefreshPanel(settings, self.detail_stack)
        self.affix_refresh_panel.readRequested.connect(self.readAffixRefreshRequested.emit)
        self.affix_refresh_panel.runRequested.connect(self.runAffixRefreshRequested.emit)
        self.affix_refresh_panel.cancelRequested.connect(self.cancelRequested.emit)
        self.detail_stack.addWidget(self.affix_refresh_panel)
        self._task_pages[AFFIX_REFRESH_TASK_ID] = self.affix_refresh_panel

        self.daily_rewards_panel = DailyRewardsPanel(self.detail_stack)
        self.daily_rewards_panel.runRequested.connect(self.runDailyMissionRewardsRequested.emit)
        self.daily_rewards_panel.runBattlePassRequested.connect(self.runBattlePassRewardsRequested.emit)
        self.daily_rewards_panel.cancelRequested.connect(self.cancelRequested.emit)
        self.detail_stack.addWidget(self.daily_rewards_panel)
        self._task_pages[DAILY_REWARDS_TASK_ID] = self.daily_rewards_panel

        self.trade_preview_panel = TradePage(settings, self.detail_stack, preview_mode=True)
        self.return_to_trade_button = QPushButton("← 返回货运", self.trade_preview_panel)
        self.return_to_trade_button.setObjectName("quietButton")
        self.return_to_trade_button.setToolTip("返回任务流程中的货运参数页，不执行交易。")
        self.return_to_trade_button.clicked.connect(self.returnToTradeRequested.emit)
        self.trade_preview_panel.layout().insertWidget(0, self.return_to_trade_button)
        self.trade_preview_panel.previewRequested.connect(self.previewTradeRequested.emit)
        self.trade_preview_panel.cancelRequested.connect(self.cancelRequested.emit)
        self.detail_stack.addWidget(self.trade_preview_panel)
        self._task_pages[TRADE_PREVIEW_TASK_ID] = self.trade_preview_panel

        self.inspector = IndependentProgressPanel(self)
        self._progress_views: dict[str, tuple[Mapping[str, Any], str]] = {}
        self.progress_controller = IndependentProgressController(self.set_task_progress)
        self._deep_mode = ""
        workspace.addWidget(self.task_panel)
        self.workspace_splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.workspace_splitter.setChildrenCollapsible(False)
        self.workspace_splitter.addWidget(self.detail_panel)
        self.workspace_splitter.addWidget(self.inspector)
        self.workspace_splitter.setStretchFactor(0, 3)
        self.workspace_splitter.setStretchFactor(1, 2)
        self.workspace_splitter.setSizes([620, 360])
        workspace.addWidget(self.workspace_splitter, 1)

        self.actions = QStackedWidget(self)
        self.actions.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        root.addWidget(self.actions)
        self._action_pages: dict[QWidget, QWidget] = {}
        self._action_buttons: dict[QWidget, tuple[QPushButton, ...]] = {}
        self._add_actions(self.player_task_page, self.cancel_button, self.run_button)
        team = self.team_recommendation_panel
        self._add_actions(team, team.cancel_button, team.run_button)
        dive = self.consciousness_deep_dive_panel
        self._add_actions(dive, dive.cancel_button, dive.planned_run_button, dive.loop_button)
        recording = self.calculation_recording_panel
        self._add_actions(recording, recording.stop_button, recording.run_button)
        scuffle = self.eternal_scuffle_panel
        self._add_actions(scuffle, scuffle.cancel_button, scuffle.run_button)
        affix = self.affix_refresh_panel
        self._add_actions(affix, affix.cancel_button, affix.read_button, affix.run_button)
        rewards = self.daily_rewards_panel
        self._add_actions(rewards, rewards.cancel_button, rewards.battle_pass_button, rewards.run_button)
        trade = self.trade_preview_panel
        self._add_actions(trade, trade.cancel_button, trade.preview_button)
        # Preserve individual reports while leaving the centre pane for task inputs and results.
        for status in (self.run_status, team.run_status, dive.run_status):
            status.parentWidget().hide()
        task_titles = dict(SMALL_TASKS)
        self.inspector.attach_details(task_titles[USER_DATA_TASK_ID], self.run_status)
        self.inspector.attach_details(task_titles[TEAM_RECOMMENDATION_TASK_ID], team.status_label)
        self.inspector.attach_details(task_titles[CONSCIOUSNESS_DEEP_DIVE_TASK_ID], dive.status_label, dive.summary_label)
        self.inspector.attach_details(task_titles[CALCULATION_RECORDING_TASK_ID], recording.status_label, recording.detail_label)
        self.inspector.attach_details(task_titles[ETERNAL_SCUFFLE_TASK_ID], scuffle.status_label, scuffle.summary_label)
        self.inspector.attach_details(task_titles[AFFIX_REFRESH_TASK_ID], affix.status_label, affix.summary_label)
        self.inspector.attach_details(task_titles[DAILY_REWARDS_TASK_ID], rewards.status_label, rewards.summary_label)
        self.inspector.attach_details(task_titles[TRADE_PREVIEW_TASK_ID], trade.run_status_value.parentWidget())
        self._run_modes = {
            dive: (("完整循环", dive.loop_button), ("关卡内自动运行", dive.planned_run_button)),
            affix: (("自动刷新", affix.run_button), ("只读当前界面", affix.read_button)),
            rewards: (("每日任务奖励", rewards.run_button), ("通行证奖励", rewards.battle_pass_button)),
        }
        self._selected_modes: dict[QWidget, int] = {}
        self._mode_editor: QWidget | None = None
        for button in (team.run_button, recording.run_button, scuffle.run_button, trade.preview_button):
            button.setText("立即运行")
            button.setObjectName("primaryButton")
        for modes in self._run_modes.values():
            for name, button in modes:
                button.setText("立即运行")
                button.setAccessibleName("立即运行：" + name)
                button.setObjectName("primaryButton")
        self.mode_select.currentIndexChanged.connect(self._select_mode)
        self._bind_idle_inputs()

        self.detail_stack.currentChanged.connect(self._sync_task_display)
        self.cancelRequested.connect(self.mark_stop_requested)
        self.task_list.currentItemChanged.connect(self._task_changed)
        self.task_list.setCurrentRow(0)
        self._sync_task_display()

    def _add_actions(self, editor: QWidget, *buttons: QPushButton) -> None:
        band = QFrame(self.actions)
        band.setObjectName("smallTaskRunBand")
        layout = QHBoxLayout(band)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addStretch(1)
        for button in buttons:
            # Move the wired button itself, keeping validation and cancellation gates.
            button.setParent(band)
            layout.addWidget(button)
            button.show()
        self.actions.addWidget(band)
        self._action_pages[editor] = band
        self._action_buttons[editor] = buttons

    def _bind_idle_inputs(self) -> None:
        player = self.player_data_panel
        scuffle = self.eternal_scuffle_panel
        affix = self.affix_refresh_panel
        dive = self.consciousness_deep_dive_panel
        trade = self.trade_preview_panel
        signals = {
            USER_DATA_TASK_ID: [check.toggled for group in (player._stage_checks, player._inventory_category_checks,
                                                            player._profile_section_checks) for check in group.values()],
            CONSCIOUSNESS_DEEP_DIVE_TASK_ID: [dive.loop_count_spin.valueChanged, dive.dive_depth_combo.currentIndexChanged,
                                               dive.opening_strategy_combo.currentIndexChanged, dive.planned_run_safety_limit_spin.valueChanged],
            CALCULATION_RECORDING_TASK_ID: [self.calculation_recording_panel.target_combo.currentIndexChanged],
            ETERNAL_SCUFFLE_TASK_ID: [scuffle.coins_spin.valueChanged, scuffle.run_count_spin.valueChanged],
            AFFIX_REFRESH_TASK_ID: [affix.target_combo.currentTextChanged, affix.comparison_combo.currentIndexChanged,
                                    affix.threshold_edit.textChanged, affix.film_spin.valueChanged],
            TRADE_PREVIEW_TASK_ID: [trade.start_city.currentIndexChanged, *(button.toggled for button in trade.mode_buttons.values())],
        }
        for task, monitored in signals.items():
            for signal in monitored:
                signal.connect(lambda *_args, key=task: self._configuration_changed(key))

    def _configuration_changed(self, task_id: str) -> None:
        if self._runner_busy or self.progress_controller.active_task_id:
            return
        self._progress_views.pop(task_id, None)
        if self.current_task_id == task_id:
            self._sync_task_display()

    def _idle_progress(self, task_id: str) -> Mapping[str, Any]:
        index = self._selected_modes.get(self._task_pages[task_id], 0)
        mode = ""
        inputs: Mapping[str, Any] = {}
        try:
            if task_id == CONSCIOUSNESS_DEEP_DIVE_TASK_ID:
                panel = self.consciousness_deep_dive_panel
                mode = "planned" if index else "loop"
                inputs = ({"safety_round_limit": panel.planned_run_safety_limit_spin.value()} if index
                          else panel._collect_loop_inputs())
            elif task_id == USER_DATA_TASK_ID:
                inputs = self.player_data_panel.collect_inputs()
            elif task_id == TRADE_PREVIEW_TASK_ID:
                inputs = self.trade_preview_panel.collect_inputs(_draft=True)
            elif task_id == DAILY_REWARDS_TASK_ID:
                mode = "battle_pass" if index else "daily_mission"
                inputs = {"component": mode}
            elif task_id == AFFIX_REFRESH_TASK_ID:
                mode = "read" if index else "run"
                inputs = {} if index else self.affix_refresh_panel.collect_inputs()
            elif task_id == ETERNAL_SCUFFLE_TASK_ID:
                inputs = self.eternal_scuffle_panel.collect_inputs()
            elif task_id == CALCULATION_RECORDING_TASK_ID:
                inputs = {"target_progress": self.calculation_recording_panel.target_combo.currentData()}
        except ValueError as exc:
            return {"headline": str(exc)}
        return self.progress_controller.idle(task_id, inputs, mode=mode)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "workspace_splitter"):
            orientation = Qt.Orientation.Vertical if self.width() < 930 else Qt.Orientation.Horizontal
            if self.workspace_splitter.orientation() != orientation:
                self.workspace_splitter.setOrientation(orientation)
                self.workspace_splitter.setSizes([350, 200] if self.width() < 930 else [620, 360])

    def set_task_progress(self, task_id: str, view: Mapping[str, Any], state: str) -> None:
        if task_id == self._stopping_task and state != "running":
            self._stopping_task = ""
        if self._progress_views.get(task_id) == (view, state):
            return
        self._progress_views[task_id] = (dict(view), state)
        if state == "running" and self.current_task_id != task_id:
            self.show_task(task_id)
        if task_id == self.current_task_id:
            self._sync_task_display()

    def mark_stop_requested(self) -> None:
        task = self.progress_controller.active_task_id
        if task:
            self._stopping_task = task
            self._sync_task_display()

    def show_cancel_error(self, message: str) -> None:
        task = self.progress_controller.active_task_id
        self._stopping_task = ""
        if task:
            view, state = self._progress_views.get(task, ({}, "running"))
            self.set_task_progress(task, {**view, "note": str(message)}, state)
            self._sync_task_display()

    def _sync_task_display(self, *_args: object) -> None:
        editor = self.detail_stack.currentWidget()
        band = self._action_pages.get(editor)
        if band is not None:
            self.actions.setCurrentWidget(band)
        if self._mode_editor is not editor:
            self._mode_editor = editor
            modes = self._run_modes.get(editor, ())
            self.mode_bar.setVisible(bool(modes))
            self.mode_select.blockSignals(True)
            self.mode_select.clear()
            self.mode_select.addItems([name for name, _button in modes])
            index = self._selected_modes.get(editor, 0)
            self.mode_select.setCurrentIndex(index)
            self.mode_select.blockSignals(False)
            if modes:
                self._select_mode(index)
        developer = self.deep_dive_developer_panel is not None and editor is self.deep_dive_developer_panel
        self.inspector.setVisible(not developer)
        task = self.current_task_id
        if task and not developer:
            cached = self._progress_views.get(task)
            view, state = cached if cached is not None else (self._idle_progress(task), "idle")
            if task == self._stopping_task:
                view = {**view, "headline": "正在停止，等待执行端确认", "badge": "停止中"}
                state = "stopping"
            self.inspector.display(dict(SMALL_TASKS)[task], view, state)
            self._sync_footer(editor, task)

    def _sync_footer(self, editor: QWidget, task: str) -> None:
        buttons = self._action_buttons[editor]
        self.actions.setEnabled(self._stopping_task != task)
        active = self._active_task_id == task or self.progress_controller.active_task_id == task
        cached = self._progress_views.get(task)
        if cached and cached[1] in {"success", "failed", "cancelled"}:
            active = False
        buttons[0].setVisible(active)
        modes = self._run_modes.get(editor)
        if modes:
            for position, (_name, button) in enumerate(modes):
                button.setVisible(not active and position == self._selected_modes.get(editor, 0))
        else:
            buttons[-1].setVisible(not active)

    def _select_mode(self, index: int) -> None:
        editor = self.detail_stack.currentWidget()
        modes = self._run_modes.get(editor, ())
        if 0 <= index < len(modes):
            previous = self._selected_modes.get(editor, 0)
            self._selected_modes[editor] = index
            if editor is self.consciousness_deep_dive_panel:
                self.consciousness_deep_dive_panel.show_run_options(planned=index == 1)
            elif editor is self.affix_refresh_panel:
                self.affix_refresh_panel.show_read_options(read_only=index == 1)
            if previous != index:
                self._configuration_changed(self.current_task_id)

    @property
    def current_task_id(self) -> str:
        developer_panel = self.deep_dive_developer_panel
        if developer_panel is not None and self.detail_stack.currentWidget() is developer_panel:
            return CONSCIOUSNESS_DEEP_DIVE_TASK_ID
        item = self.task_list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item is not None else ""

    def show_trade_preview(self) -> None:
        self.show_task(TRADE_PREVIEW_TASK_ID)

    def show_task(self, task_id: str) -> None:
        """Select a registered task without rebuilding the navigation list."""
        active = self._active_task_id or self.progress_controller.active_task_id
        if active and active != task_id:
            return
        for index in range(self.task_list.count()):
            if self.task_list.item(index).data(Qt.ItemDataRole.UserRole) == task_id:
                self.task_list.setCurrentRow(index)
                self.detail_stack.setCurrentWidget(self._task_pages[task_id])
                return

    def set_available_tasks(self, rows: list[dict[str, Any]]) -> None:
        available = {str(row.get("task_ref") or "") for row in rows if row.get("role") == "developer"}
        required = {
            PC_CONSCIOUSNESS_DEEP_DIVE_SCAN_TASK_REF,
            PC_CONSCIOUSNESS_DEEP_DIVE_PLAN_TASK_REF,
        }
        self._developer_available = required <= available
        self.developer_button.setVisible(self._developer_available)

    def show_developer_tools(self) -> None:
        if not self._developer_available or self._runner_busy or self._active_task_id:
            return
        if self.deep_dive_developer_panel is None:
            panel = ConsciousnessDeepDivePanel(self.detail_stack, developer_mode=True)
            panel.runScanRequested.connect(self.runConsciousnessDeepDiveScanRequested.emit)
            panel.runPlanRequested.connect(self.runConsciousnessDeepDivePlanRequested.emit)
            panel.cancelRequested.connect(self.cancelRequested.emit)
            self.detail_stack.addWidget(panel)
            panel.set_runner_busy(self._runner_busy)
            self.deep_dive_developer_panel = panel
            self._add_actions(panel, panel.cancel_button, panel.scan_button, panel.plan_button)
        self.detail_stack.setCurrentWidget(self.deep_dive_developer_panel)

    def _build_player_action_band(self, parent_layout: QVBoxLayout) -> None:
        run_band = QFrame(self.player_task_page)
        run_band.setObjectName("smallTaskRunBand")
        run_layout = QHBoxLayout(run_band)
        run_layout.setContentsMargins(0, 9, 0, 0)
        run_layout.setSpacing(8)
        self.run_status = QLabel("待运行", run_band)
        self.run_status.setObjectName("smallTaskRunStatus")
        self.run_status.setProperty("status", "waiting")
        run_layout.addWidget(self.run_status)
        run_layout.addStretch(1)
        self.cancel_button = QPushButton("取消", run_band)
        self.cancel_button.setObjectName("dangerButton")
        self.cancel_button.setEnabled(False)
        self.cancel_button.setToolTip("请求取消当前正在运行的任务，不会关闭游戏。")
        self.cancel_button.clicked.connect(self.cancelRequested.emit)
        run_layout.addWidget(self.cancel_button)
        self.run_button = QPushButton("立即运行", run_band)
        self.run_button.setObjectName("primaryButton")
        self.run_button.setToolTip("按当前更新设置读取游戏中的用户数据并保存最新快照。")
        self.run_button.clicked.connect(self._request_player_data_run)
        run_layout.addWidget(self.run_button)
        parent_layout.addWidget(run_band)


    def _task_changed(
        self,
        current: QListWidgetItem | None,
        _previous: QListWidgetItem | None,
    ) -> None:
        if current is None:
            return
        task_id = str(current.data(Qt.ItemDataRole.UserRole) or "")
        page = self._task_pages.get(task_id)
        if page is not None:
            self.detail_stack.setCurrentWidget(page)

    def _request_player_data_run(self) -> None:
        if self._runner_busy:
            return
        try:
            inputs = self.player_data_panel.collect_inputs()
        except ValueError as exc:
            self.show_player_data_error(str(exc))
            return
        self.runPlayerDataRequested.emit(inputs)

    def _finish(self, task_id: str, payload: Mapping[str, Any], success: bool) -> None:
        state = "success" if success else "cancelled" if payload.get("status") == "cancelled" else "failed"
        self.progress_controller.finish(task_id, payload, state=state)

    def _error(self, task_id: str, message: str, cancelled: bool = False) -> None:
        state = "cancelled" if cancelled else "failed"
        if not self.progress_controller.active_task_id:
            self.set_task_progress(task_id, {"headline": message}, state)
        else:
            self.progress_controller.finish(task_id, {"message": message, "reason": message, "status": state}, state=state)

    def apply_task_progress(self, task_id: str, event: Mapping[str, Any]) -> None:
        if self._active_task_id != task_id:
            return
        handlers = {
            AFFIX_REFRESH_TASK_ID: self.affix_refresh_panel.apply_progress,
            CALCULATION_RECORDING_TASK_ID: self.calculation_recording_panel.apply_progress,
            ETERNAL_SCUFFLE_TASK_ID: self.eternal_scuffle_panel.apply_progress,
        }
        if task_id == CONSCIOUSNESS_DEEP_DIVE_TASK_ID:
            if self._deep_mode == "loop":
                handler = self.consciousness_deep_dive_panel.apply_loop_progress
            elif self._deep_mode == "planned":
                handler = self.consciousness_deep_dive_panel.apply_planned_run_progress
            else:
                return
        else:
            handler = handlers.get(task_id)
        payload = event.get("payload", event)
        if handler and isinstance(payload, Mapping):
            handler(event)
            self.progress_controller.progress(task_id, payload)

    def apply_planned_run_progress(self, event: Mapping[str, Any]) -> None:
        if self._deep_mode == "planned":
            self.apply_task_progress(CONSCIOUSNESS_DEEP_DIVE_TASK_ID, event)

    def begin_player_data_run(self, inputs: Mapping[str, Any] | None = None) -> None:
        self._active_task_id = USER_DATA_TASK_ID
        self.progress_controller.begin(USER_DATA_TASK_ID, inputs or {})
        self._set_player_status("正在刷新用户数据……", "running")
        self._sync_controls()

    def apply_refresh_result(
        self,
        player_data: Mapping[str, Any],
        *,
        mark_complete: bool = True,
    ) -> None:
        self.player_data_panel.apply_refresh_result(player_data)
        if mark_complete:
            self._active_task_id = ""
            self._finish(USER_DATA_TASK_ID, player_data, True)
            self._set_player_status("刷新完成", "success")
        self._sync_controls()

    def set_snapshot(self, player_data: Mapping[str, Any]) -> None:
        self.player_data_panel.set_snapshot(player_data)

    def show_player_data_error(self, message: str, *, cancelled: bool = False) -> None:
        self._active_task_id = ""
        self._error(USER_DATA_TASK_ID, message, cancelled)
        self.player_data_panel.show_error(message)
        self._set_player_status(f"刷新失败：{str(message or '未知错误')}", "error")
        self._sync_controls()

    def begin_team_recommendation_run(self) -> None:
        self._active_task_id = TEAM_RECOMMENDATION_TASK_ID
        self.progress_controller.begin(TEAM_RECOMMENDATION_TASK_ID, {})
        self.team_recommendation_panel.begin_run()
        self._sync_controls()

    def apply_team_recommendation_result(self, payload: Mapping[str, Any]) -> None:
        self._active_task_id = ""
        self.team_recommendation_panel.apply_result(payload)
        self._finish(TEAM_RECOMMENDATION_TASK_ID, payload, payload.get("status") == "success"
                     and isinstance(payload.get("recommendations"), list))
        self._sync_controls()

    def show_team_recommendation_error(self, message: str, *, cancelled: bool = False) -> None:
        self._active_task_id = ""
        self._error(TEAM_RECOMMENDATION_TASK_ID, message, cancelled)
        self.team_recommendation_panel.show_error(message)
        self._sync_controls()

    def begin_affix_refresh(self, mode: str, inputs: Mapping[str, Any] | None = None) -> None:
        self._active_task_id = AFFIX_REFRESH_TASK_ID
        self.progress_controller.begin(AFFIX_REFRESH_TASK_ID, inputs or {}, mode=mode)
        self.affix_refresh_panel.begin(mode, inputs)
        self._sync_controls()

    def apply_affix_refresh_result(self, payload: Mapping[str, Any]) -> None:
        self._active_task_id = ""
        self.affix_refresh_panel.apply_result(payload)
        self._finish(AFFIX_REFRESH_TASK_ID, payload, payload.get("success") is True)
        self._sync_controls()

    def show_affix_refresh_error(self, message: str, *, cancelled: bool = False) -> None:
        self._active_task_id = ""
        self._error(AFFIX_REFRESH_TASK_ID, message, cancelled)
        self.affix_refresh_panel.show_error(message, cancelled=cancelled)
        self._sync_controls()

    def begin_calculation_recording_run(self, inputs: Mapping[str, Any]) -> None:
        self._active_task_id = CALCULATION_RECORDING_TASK_ID
        self.progress_controller.begin(CALCULATION_RECORDING_TASK_ID, inputs)
        self.calculation_recording_panel.begin_run(inputs)
        self._sync_controls()

    def apply_calculation_recording_result(self, payload: Mapping[str, Any]) -> None:
        self._active_task_id = ""
        self.calculation_recording_panel.apply_result(payload)
        self._finish(CALCULATION_RECORDING_TASK_ID, payload, payload.get("status") == "completed")
        self._sync_controls()

    def show_calculation_recording_error(self, message: str, *, cancelled: bool = False) -> None:
        self._active_task_id = ""
        self._error(CALCULATION_RECORDING_TASK_ID, message, cancelled)
        self.calculation_recording_panel.show_error(message, cancelled=cancelled)
        self._sync_controls()

    def begin_eternal_scuffle_run(self, inputs: Mapping[str, Any]) -> None:
        self._active_task_id = ETERNAL_SCUFFLE_TASK_ID
        self.progress_controller.begin(ETERNAL_SCUFFLE_TASK_ID, inputs)
        self.eternal_scuffle_panel.begin_run(inputs)
        self._sync_controls()

    def begin_daily_rewards_run(self, component: str = "daily_mission") -> None:
        self._active_task_id = DAILY_REWARDS_TASK_ID
        self.progress_controller.begin(DAILY_REWARDS_TASK_ID, {"component": component}, mode=component)
        self.daily_rewards_panel.begin_run(component)
        self._sync_controls()

    def apply_daily_rewards_result(self, payload: Mapping[str, Any]) -> None:
        self._active_task_id = ""
        self.daily_rewards_panel.apply_result(payload)
        self._finish(DAILY_REWARDS_TASK_ID, payload, payload.get("success") is True
                     and payload.get("component") == self.daily_rewards_panel._component
                     and payload.get("returned_to_main") is True
                     and payload.get("status") in {"collected", "nothing_to_claim", "skipped_no_reminder"})
        self._sync_controls()

    def show_daily_rewards_error(self, message: str, *, cancelled: bool = False) -> None:
        self._active_task_id = ""
        self._error(DAILY_REWARDS_TASK_ID, message, cancelled)
        self.daily_rewards_panel.show_error(message, cancelled=cancelled)
        self._sync_controls()

    def apply_eternal_scuffle_result(self, payload: Mapping[str, Any]) -> None:
        self._active_task_id = ""
        self.eternal_scuffle_panel.apply_result(payload)
        self._finish(ETERNAL_SCUFFLE_TASK_ID, payload, self.eternal_scuffle_panel._state.get("status") == "completed")
        self._sync_controls()

    def show_eternal_scuffle_error(self, message: str, *, cancelled: bool = False) -> None:
        self._active_task_id = ""
        self._error(ETERNAL_SCUFFLE_TASK_ID, message, cancelled)
        self.eternal_scuffle_panel.show_error(message, cancelled=cancelled)
        self._sync_controls()


    def begin_consciousness_deep_dive_scan(self) -> None:
        self._deep_mode = "scan"
        self._active_task_id = CONSCIOUSNESS_DEEP_DIVE_TASK_ID
        self.deep_dive_developer_panel.begin_scan()
        self._sync_controls()

    def begin_consciousness_deep_dive_plan(self) -> None:
        self._deep_mode = "plan"
        self._active_task_id = CONSCIOUSNESS_DEEP_DIVE_TASK_ID
        self.deep_dive_developer_panel.begin_plan()
        self._sync_controls()

    def begin_deep_dive_loop(self, inputs: Mapping[str, Any]) -> None:
        self._deep_mode = "loop"
        self._active_task_id = CONSCIOUSNESS_DEEP_DIVE_TASK_ID
        self.progress_controller.begin(CONSCIOUSNESS_DEEP_DIVE_TASK_ID, inputs, mode="loop")
        self.consciousness_deep_dive_panel.begin_loop()
        self._sync_controls()

    def apply_deep_dive_loop_result(self, payload: Mapping[str, Any]) -> None:
        self._active_task_id = ""
        self.consciousness_deep_dive_panel.apply_loop_result(payload)
        self._finish(CONSCIOUSNESS_DEEP_DIVE_TASK_ID, payload, payload.get("success") is True)
        self._sync_controls()

    def show_deep_dive_loop_error(self, message: str, *, cancelled: bool = False) -> None:
        self._active_task_id = ""
        self.consciousness_deep_dive_panel.show_loop_error(message)
        self._error(CONSCIOUSNESS_DEEP_DIVE_TASK_ID, message, cancelled)
        self._sync_controls()

    def begin_consciousness_deep_dive_planned_run(self, inputs: Mapping[str, Any] | None = None) -> None:
        self._deep_mode = "planned"
        self._active_task_id = CONSCIOUSNESS_DEEP_DIVE_TASK_ID
        self.progress_controller.begin(CONSCIOUSNESS_DEEP_DIVE_TASK_ID, inputs or {}, mode="planned")
        self.consciousness_deep_dive_panel.begin_planned_run()
        self._sync_controls()

    def apply_consciousness_deep_dive_planned_run_result(self, payload: Mapping[str, Any]) -> None:
        self._active_task_id = ""
        self.consciousness_deep_dive_panel.apply_planned_run_result(payload)
        self._finish(CONSCIOUSNESS_DEEP_DIVE_TASK_ID, payload, payload.get("success") is True
                     and payload.get("terminal_reached") is True and payload.get("status") == "completed")
        self._sync_controls()

    def show_consciousness_deep_dive_planned_run_error(self, message: str, *, cancelled: bool = False) -> None:
        self._active_task_id = ""
        self._error(CONSCIOUSNESS_DEEP_DIVE_TASK_ID, message, cancelled)
        self.consciousness_deep_dive_panel.show_planned_run_error(message)
        self._sync_controls()

    def apply_consciousness_deep_dive_plan_result(self, payload: Mapping[str, Any]) -> None:
        self._active_task_id = ""
        self.deep_dive_developer_panel.apply_plan_result(payload)
        self._sync_controls()

    def show_consciousness_deep_dive_plan_error(self, message: str) -> None:
        self._active_task_id = ""
        self.deep_dive_developer_panel.show_plan_error(message)
        self._sync_controls()

    def apply_consciousness_deep_dive_scan_result(self, payload: Mapping[str, Any]) -> None:
        self._active_task_id = ""
        self.deep_dive_developer_panel.apply_scan_result(payload)
        self._sync_controls()

    def show_consciousness_deep_dive_scan_error(self, message: str) -> None:
        self._active_task_id = ""
        self.deep_dive_developer_panel.show_scan_error(message)
        self._sync_controls()

    def set_runner_busy(self, busy: bool) -> None:
        self._runner_busy = bool(busy)
        self.player_data_panel.set_runner_busy(busy)
        self.team_recommendation_panel.set_runner_busy(busy)
        self.consciousness_deep_dive_panel.set_runner_busy(busy)
        self.calculation_recording_panel.set_runner_busy(busy)
        self.eternal_scuffle_panel.set_runner_busy(busy)
        self.affix_refresh_panel.set_runner_busy(busy)
        self.daily_rewards_panel.set_runner_busy(busy)
        if self.deep_dive_developer_panel is not None:
            self.deep_dive_developer_panel.set_runner_busy(busy)
        self.trade_preview_panel.set_busy(busy)
        self._sync_controls()

    def _sync_controls(self) -> None:
        selection_enabled = not self._runner_busy and not self._active_task_id
        self.mode_select.setEnabled(selection_enabled)
        self.developer_button.setEnabled(selection_enabled)
        self.task_list.setEnabled(selection_enabled)
        player_running = self._active_task_id == USER_DATA_TASK_ID
        self.run_button.setEnabled(selection_enabled)
        self.cancel_button.setEnabled(self._runner_busy and player_running)

    def _set_player_status(self, text: str, status: str) -> None:
        self.run_status.setText(text)
        self.run_status.setProperty("status", status)
        self.run_status.style().unpolish(self.run_status)
        self.run_status.style().polish(self.run_status)


__all__ = [
    "AFFIX_REFRESH_TASK_ID",
    "CONSCIOUSNESS_DEEP_DIVE_TASK_ID",
    "DAILY_REWARDS_TASK_ID",
    "SMALL_TASKS",
    "SmallTasksPage",
    "TEAM_RECOMMENDATION_TASK_ID",
    "USER_DATA_TASK_ID",
]
