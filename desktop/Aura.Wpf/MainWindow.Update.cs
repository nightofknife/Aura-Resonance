using System.IO;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Interop;

namespace Aura.Wpf;

public partial class MainWindow
{
    private static readonly TimeSpan UpdateShutdownTimeout = TimeSpan.FromSeconds(30);
    private readonly DesktopUpdateCoordinator _update;
    private Task? _updateHostShutdown;
    private int _updateCloseAttempt;
    private bool _updateClosePending;
    private bool _updateFinalClose;
    private bool _updateOwnerClosed;
    private string _titleBeforeUpdate = "";

    private bool CleanUpdateHostExit => _updateHostShutdown?.IsCompletedSuccessfully == true &&
        _session.HasExited && _session.ExitCode is 0;

    private async void RestartForUpdate()
    {
        if (_closing || _promptOpen || ComponentDispatcher.IsThreadModal)
            return;
        if (!_update.CanApply)
        {
            SettingsPage.ShowUpdateRestartIssue("更新器已经退出，请重试下载。");
            return;
        }
        var reason = UpdateRestartBlockReason();
        if (reason.Length > 0)
        {
            SettingsPage.ShowUpdateRestartIssue(reason);
            return;
        }
        if (_updateHostShutdown is null && (!_startupComplete || _session.HasExited))
        {
            SettingsPage.ShowUpdateRestartIssue("无法确认执行端状态。请重新打开应用再安装更新。");
            return;
        }

        ClosePicker();
        var confirmation = $"Aura 将关闭并安装 {_update.Latest}，随后重新启动。";
        if (!Confirm("重启并安装更新", confirmation, "稍后安装", "重启并安装") || _closing || _closeReady)
            return;
        if (!_update.CanApply)
        {
            SettingsPage.ShowUpdateRestartIssue("更新器已经退出，请重试下载。");
            return;
        }

        int attempt = ++_updateCloseAttempt;
        _titleBeforeUpdate = Title;
        _updateClosePending = _closing = true;
        SetUpdateCloseControls(enabled: false);
        Title = $"{WindowTitle} — 正在准备安装";
        SetRunState("正在退出执行端", "WarningBrush");
        SetStatus("正在确认执行端空闲并安全退出…");
        SettingsPage.ShowUpdateRestartIssue("正在等待执行端安全退出…");
        try
        {
            if (_updateHostShutdown is null)
            {
                // Refresh after freezing dispatch from the UI and its hotkeys.
                var state = await _session.CallAsync("get_state").WaitAsync(UpdateShutdownTimeout);
                if (!IsCurrentUpdateClose(attempt))
                    return;
                if (state["busy"] is not JsonValue busy || !busy.TryGetValue<bool>(out _) ||
                    state["workflow_active"] is not JsonValue active || !active.TryGetValue<bool>(out _))
                    throw new IOException("执行端未返回有效的任务状态。");
                reason = UpdateRestartBlockReason();
                if (reason.Length > 0)
                    throw new IOException(reason);
                if (!_update.CanApply)
                    throw new IOException("更新器已经退出，请重试下载。");
                _updateHostShutdown = StopHostForUpdateAsync();
            }

            await _updateHostShutdown.WaitAsync(UpdateShutdownTimeout);
            if (!IsCurrentUpdateClose(attempt))
                return;
            if (!_update.CanApply)
                throw new IOException("更新器已经退出，请重试下载。");
            reason = UpdateRestartBlockReason();
            if (reason.Length > 0)
                throw new IOException(reason);
            // Keep the process alive after Closed until the helper acknowledges the command.
            var app = Application.Current;
            var previousShutdownMode = app.ShutdownMode;
            app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
            // A close veto keeps Closed from running. The permission is scoped to this exact Close call.
            _updateFinalClose = true;
            try { Close(); }
            finally
            {
                _updateFinalClose = false;
                if (!_updateOwnerClosed)
                    app.ShutdownMode = previousShutdownMode;
            }
            if (!_updateOwnerClosed)
            {
                AbortUpdateClose(_update.CanApply ? "窗口关闭已取消，请重新下载更新后再安装。" :
                    "更新器已经退出，请重试下载。");
                _update.Cancel();
            }
        }
        catch (TimeoutException)
        {
            if (IsCurrentUpdateClose(attempt))
                AbortUpdateClose("等待执行端安全退出超时。可以稍后重试安装。");
        }
        catch (Exception error)
        {
            if (IsCurrentUpdateClose(attempt))
                AbortUpdateClose(error.Message);
        }
    }

    private string UpdateRestartBlockReason()
    {
        var state = _session.LastState;
        if (_workflow.HasUpdateBlockingRun || _tools.HasUpdateBlockingRun ||
            ShellJson.Flag(state, "busy") || ShellJson.Flag(state, "workflow_active") ||
            ShellJson.Flag(state, "stopping") || IsBattleActive(state))
            return "请先等待运行中的工作流程或工具结束，再安装更新。";
        if (_settings?.HasUpdateBlockingDraft == true || _workflow.HasUpdateBlockingDraft || _tools.HasUpdateBlockingDraft)
            return "请先处理设置、工作流程或工具中未保存的更改，再安装更新。";
        return "";
    }

    private async Task StopHostForUpdateAsync()
    {
        if (_session.HasExited)
            throw new IOException("执行端已断开，无法确认安全退出。");
        await _session.RequestShutdownAsync(force: false);
        if (!ShellJson.Flag(_session.LastState, "shutting_down"))
            throw new IOException("执行端未确认关闭请求。");
        await _session.WaitForExitAsync();
        if (_session.ExitCode is not 0 || ShellJson.Text(_session.LastState, "shutdown_error").Length > 0)
            throw new IOException("执行端未正常退出，安装已暂停。");
    }

    private bool IsCurrentUpdateClose(int attempt) => _updateClosePending && _updateCloseAttempt == attempt;

    private void UpdateHelperChanged()
    {
        if (_updateClosePending && !_updateFinalClose && !_update.CanApply)
            AbortUpdateClose("更新器已退出，请重试下载。");
    }

    private static async Task FinishUpdateShutdownAsync(Task<bool>? approval)
    {
        bool accepted = false;
        try
        {
            accepted = approval is not null && await approval.WaitAsync(TimeSpan.FromSeconds(5));
        }
        catch (TimeoutException) { }
        if (!accepted)
            MessageBox.Show("未能通知更新器安装。请重新打开 Aura 后重试。", WindowTitle,
                MessageBoxButton.OK, MessageBoxImage.Error);
        Application.Current.Shutdown(accepted ? 0 : 1);
    }

    private void AbortUpdateClose(string message)
    {
        _updateClosePending = _closing = false;
        Title = _titleBeforeUpdate;
        SetUpdateCloseControls(enabled: true);
        if (_session.IsShuttingDown)
            SetRunState("执行端已停止接收任务", "WarningBrush");
        else
            UpdateRunState();
        SetStatus(message, "WarningBrush");
        SettingsPage.ShowUpdateRestartIssue(message);
    }

    private void SetUpdateCloseControls(bool enabled)
    {
        NavigationPane.IsEnabled = enabled;
        Header.IsEnabled = enabled;
        PageHost.IsEnabled = enabled;
        RuntimeStatusButton.IsEnabled = enabled;
        FailureButton.IsEnabled = enabled;
    }
}
