using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

namespace Aura.Wpf;

public partial class SettingsView
{
    private readonly DesktopUpdateCoordinator _update;

    internal event Action? RestartForUpdateRequested;
    internal bool HasUpdateBlockingDraft => PendingChanges > 0 || IsRecording || _saving || _updatingBridge ||
        _reinstallingBridge || _locating || AppearanceSaveIssue.Visibility == Visibility.Visible;

    internal void ShowUpdateRestartIssue(string message)
    {
        UpdateRestartIssue.Visibility = ShowWhen(message.Length > 0);
        SetNote(UpdateRestartIssue, message, "WarningBrush");
    }

    private void SyncUpdate()
    {
        var channel = _update.InstalledChannel == "experimental" ? "测试版" : "正式版";
        UpdateCurrentVersion.Text = _update.Current.Length > 0 ? $"{_update.Current} · {channel}" : "无法读取";
        UpdateLatestVersion.Text = _update.Latest.Length > 0 ? _update.Latest : "—";
        UpdateChannel.SelectedValue = _update.Channel;
        UpdateChannel.IsEnabled = _update.CanSelectChannel;
        var method = _update.SelectedMethod;
        UpdateMethod.SelectedValue = method?.ToString();
        UpdateMethod.IsEnabled = _update.CanSelectMethod;
        UpdateMethodIncremental.IsEnabled = _update.IncrementalAvailable;
        UpdateMethodFull.IsEnabled = _update.FullAvailable;
        var methodNote = (_update.IncrementalAvailable, _update.FullAvailable) switch
        {
            (false, true) => "此版本仅支持完整包更新。",
            (true, false) => "此版本仅支持增量更新。",
            (false, false) when _update.CanCheckHere &&
                (_update.State is DesktopUpdateState.Idle or DesktopUpdateState.Checking) => "检查更新后显示可用方式。",
            _ => ""
        };
        UpdateMethodNote.Visibility = ShowWhen(methodNote.Length > 0);
        SetNote(UpdateMethodNote, methodNote);
        UpdateLocationNote.Text = _update.LocationNote;
        UpdateLocationNote.Visibility = ShowWhen(_update.LocationNote.Length > 0);

        var brush = _update.State switch
        {
            DesktopUpdateState.Error => "ErrorBrush",
            DesktopUpdateState.Ready => "SuccessBrush",
            _ => "ForegroundBrush"
        };
        SetNote(UpdateStatus, _update.Status, brush);
        var downloading = _update.State == DesktopUpdateState.Downloading;
        UpdateProgress.Visibility = ShowWhen(downloading || _update.HasProgress);
        UpdateProgress.IsIndeterminate = downloading && _update.Total == 0;
        UpdateProgress.Value = _update.State == DesktopUpdateState.Ready ? 1 :
            _update.Total > 0 ? (double)_update.Done / _update.Total : 0;
        AutomationProperties.SetName(UpdateProgress, method == DesktopUpdateMethod.Full ? "完整包下载进度" : "增量下载进度");
        UpdateBytes.Visibility = ShowWhen(_update.HasProgress && (_update.Total > 0 || _update.Done > 0));
        if (_update.HasProgress)
            UpdateBytes.Text = _update.Total > 0 ? $"已传输 {_update.Done:N0} / {_update.Total:N0} 字节" :
                $"已传输 {_update.Done:N0} 字节";

        UpdateCheck.IsEnabled = _update.CanCheck;
        UpdateDownload.Content = method == DesktopUpdateMethod.Full ? "下载完整包" : "下载增量更新";
        UpdateDownload.Visibility = ShowWhen(_update.CanDownload);
        UpdateRetry.Content = method switch
        {
            DesktopUpdateMethod.Full => "重试完整包下载",
            DesktopUpdateMethod.Incremental => "重试增量下载",
            _ => "重试检查"
        };
        UpdateRetry.Visibility = ShowWhen(_update.CanRetry);
        UpdateInstall.Visibility = ShowWhen(_update.State == DesktopUpdateState.Ready);
        UpdateInstall.IsEnabled = _update.CanApply;
        UpdateCancel.Visibility = ShowWhen(_update.CanCancel);
    }

    private void UpdateChannelChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!ReferenceEquals(sender, e.Source) || UpdateChannel.SelectedValue is not string channel ||
            channel == _update.Channel)
            return;
        ShowUpdateRestartIssue("");
        _update.SelectChannel(channel);
    }

    private void UpdateMethodChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!ReferenceEquals(sender, e.Source) || UpdateMethod.SelectedValue is not string value ||
            !Enum.TryParse<DesktopUpdateMethod>(value, out var method) || method == _update.SelectedMethod)
            return;
        _update.SelectMethod(method);
    }

    private void UpdateCheckClicked(object sender, RoutedEventArgs e)
    {
        ShowUpdateRestartIssue("");
        _update.Check();
    }

    private void UpdateDownloadClicked(object sender, RoutedEventArgs e)
    {
        ShowUpdateRestartIssue("");
        _update.Download();
    }

    private void UpdateRetryClicked(object sender, RoutedEventArgs e)
    {
        ShowUpdateRestartIssue("");
        _update.Retry();
    }

    private void UpdateCancelClicked(object sender, RoutedEventArgs e)
    {
        ShowUpdateRestartIssue("");
        _update.Cancel();
    }

    private void UpdateInstallClicked(object sender, RoutedEventArgs e) => RestartForUpdateRequested?.Invoke();

    private static Visibility ShowWhen(bool visible) => visible ? Visibility.Visible : Visibility.Collapsed;
}
