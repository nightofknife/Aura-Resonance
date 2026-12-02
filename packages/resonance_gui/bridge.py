"""Qt bindings for the legacy widgets. The desktop host owns the runner lifecycle."""

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal, Slot

from packages.resonance_desktop_host.bridge import (
    DEEP_DIVE_PLANNED_RUN_PROGRESS_EVENT,
    RunnerBridge as DesktopRunnerBridge,
    RunnerFactory,
)


class RunnerBridge(DesktopRunnerBridge, QObject):
    tasksLoaded = Signal(list)
    historyLoaded = Signal(list)
    taskStarted = Signal(dict)
    taskDispatched = Signal(dict)
    runUpdated = Signal(dict)
    taskFinished = Signal(dict)
    taskFailed = Signal(dict)
    tradeProgress = Signal(dict)
    battleProgress = Signal(dict)
    calculationRecordingProgress = Signal(dict)
    eternalScuffleProgress = Signal(dict)
    affixRefreshProgress = Signal(dict)
    deepDiveLoopProgress = Signal(dict)
    deepDivePlannedRunProgress = Signal(dict)
    targetStatusChanged = Signal(dict)
    inputBridgeStatusChanged = Signal(dict)
    inputBridgeReinstallFinished = Signal(str)
    cancelRequested = Signal(dict)
    busyChanged = Signal(bool)
    logMessage = Signal(str)
    closeCompleted = Signal()
    closeFailed = Signal(str)

    def __init__(self, runner_factory: RunnerFactory | None = None, parent: QObject | None = None) -> None:
        QObject.__init__(self, parent)
        DesktopRunnerBridge.__init__(self, runner_factory)
        self._qt_poll_timer: QTimer | None = None

    def _emit(self, event, *args):
        getattr(self, event).emit(*args)

    set_input_bridge_enabled = Slot(bool)(DesktopRunnerBridge.set_input_bridge_enabled)
    set_target_executable_path = Slot(str)(DesktopRunnerBridge.set_target_executable_path)
    initialize = Slot()(DesktopRunnerBridge.initialize)
    refresh_tasks = Slot()(DesktopRunnerBridge.refresh_tasks)
    refresh_history = Slot()(DesktopRunnerBridge.refresh_history)
    refresh_target = Slot()(DesktopRunnerBridge.refresh_target)
    refresh_input_bridge = Slot()(DesktopRunnerBridge.refresh_input_bridge)
    reinstall_input_bridge = Slot()(DesktopRunnerBridge.reinstall_input_bridge)
    run_pc_task = Slot(str, object, object, float)(DesktopRunnerBridge.run_pc_task)
    run_pc_trade = Slot(object, float)(DesktopRunnerBridge.run_pc_trade)
    preview_pc_trade = Slot(object, float)(DesktopRunnerBridge.preview_pc_trade)
    run_pc_battle = Slot(object, float)(DesktopRunnerBridge.run_pc_battle)
    cancel_current = Slot()(DesktopRunnerBridge.cancel_current)
    poll_current = Slot()(DesktopRunnerBridge.poll_current)
    close = Slot()(DesktopRunnerBridge.close)

    def _ensure_poll_timer(self) -> QTimer | None:
        if self._qt_poll_timer is not None:
            return self._qt_poll_timer
        if QCoreApplication.instance() is None:
            return None
        self._qt_poll_timer = QTimer(self)
        self._qt_poll_timer.setInterval(500)
        self._qt_poll_timer.timeout.connect(self.poll_current)
        return self._qt_poll_timer

    def _start_polling(self) -> None:
        timer = self._ensure_poll_timer()
        if timer is not None and not timer.isActive():
            timer.start()

    def _stop_polling(self) -> None:
        if self._qt_poll_timer is not None:
            self._qt_poll_timer.stop()
